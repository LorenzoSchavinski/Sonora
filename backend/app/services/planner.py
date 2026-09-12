"""LLM intent extraction with deterministic parsing and fallbacks. parse_plan is
pure; plan() owns the LLM call. Conflict validation lives in the constraint
builder, where canonical names are available.
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession

from app.llm.base import (
    LLMMessage,
    extract_json_object,
    is_retryable,
    retry_delay_seconds,
)
from app.llm.prompts.planner_prompt import build_planner_prompt
from app.llm.fallback_telemetry import record_fallback, reset_fallback_counts
from app.llm.roles import get_fallback_llm_for_role, get_llm_for_role
from app.models.feedback import SENTIMENTS
from app.services import profile_service
from app.services.memory_service import MemoryService
from app.services.request_telemetry import LLMStage, RequestRecord, llm_stage, served

logger = logging.getLogger(__name__)

ACTIONS = frozenset({"recommend", "ask_followup", "update_profile", "chitchat"})

# Flat wait before the one retry when the provider names no Retry-After.
_RETRY_BACKOFF_SECONDS = 0.2
# Intent extraction wants near-deterministic, short output. Named because the
# fallback provider must be called on identical terms.
_TEMPERATURE = 0.1
_MAX_TOKENS = 1024

# Per-flag list caps; over-limit lists keep the head, logged.
_LIMITS = {
    "similar_to_artists": 3,
    "similar_to_songs": 3,
    "exclude_artists": 10,
    "exclude_genres": 10,
    "genres_wanted.values": 5,
    "countries.values": 3,
    "track_feedback": 3,
}

# Fixed user-facing templates for the failure paths. Deterministic fallbacks
# are English; only LLM output mirrors the user's language.
FALLBACK_FOLLOWUP_EN = (
    "I couldn't quite understand your request. Could you rephrase it, "
    "saying what you'd like to listen to?"
)
OUTAGE_APOLOGY_EN = (
    "We're having technical trouble right now. Please try again in a moment."
)


@dataclass
class ScopedValues:
    """A genres_wanted / countries flag: values plus the exclusive switch."""
    values: list[str] = field(default_factory=list)
    exclusive: bool = False


@dataclass(frozen=True)
class TrackFeedback:
    """One reaction to an already-recommended track, named as the planner's
    <recent_recommendations> block spelled it."""
    artist: str
    title: str
    sentiment: str  # one of SENTIMENTS


@dataclass
class PlanFlags:
    """The intent flags; empty means inactive."""
    similar_to_artists: list[str] = field(default_factory=list)
    similar_to_songs: list[dict] = field(default_factory=list)  # {"artist", "title"}
    more_by_artist: str | None = None
    exclude_artists: list[str] = field(default_factory=list)
    exclude_genres: list[str] = field(default_factory=list)
    genres_wanted: ScopedValues = field(default_factory=ScopedValues)
    countries: ScopedValues = field(default_factory=ScopedValues)
    wants_novelty: bool = False
    wants_fresh: bool = False


@dataclass
class PlanDecision:
    action: str = "recommend"
    followup_question: str | None = None
    feedback_summary: str | None = None
    flags: PlanFlags = field(default_factory=PlanFlags)
    # Reactions to earlier recommendations; a side channel that never moves the action.
    track_feedback: tuple[TrackFeedback, ...] = ()
    # Set when a deterministic fallback replaced the LLM's answer:
    # "invalid_output" (unusable JSON after retry) | "provider_error" (outage).
    fallback_reason: str | None = None


def _str_list(raw, limit_key: str) -> list[str]:
    """Parse one bounded string list without guessing through bad schema data."""
    if not isinstance(raw, list):
        raise ValueError(f"planner flag {limit_key} is not a list")
    if any(not isinstance(item, str) for item in raw):
        raise ValueError(f"planner flag {limit_key} contains a non-string item")
    items = [s.strip() for s in raw]
    if any(not item for item in items):
        raise ValueError(f"planner flag {limit_key} contains an empty item")
    limit = _LIMITS[limit_key]
    if len(items) > limit:
        logger.info("planner: %s over limit (%d > %d), truncated", limit_key, len(items), limit)
        items = items[:limit]
    return items


def _song_list(raw) -> list[dict]:
    """similar_to_songs entries: title required, artist may be empty."""
    if not isinstance(raw, list):
        raise ValueError("planner flag similar_to_songs is not a list")
    items: list[dict] = []
    for entry in raw:
        if not isinstance(entry, dict):
            raise ValueError("planner similar_to_songs contains a non-object entry")
        if set(entry) != {"artist", "title"}:
            raise ValueError("planner similar_to_songs entry has an invalid shape")
        title = entry["title"]
        if not isinstance(title, str) or not title.strip():
            raise ValueError("planner similar_to_songs entry has no title")
        artist = entry["artist"]
        if not isinstance(artist, str):
            raise ValueError("planner similar_to_songs entry has a non-string artist")
        items.append({"artist": artist.strip() if artist else "", "title": title.strip()})
    limit = _LIMITS["similar_to_songs"]
    if len(items) > limit:
        logger.info("planner: similar_to_songs over limit (%d > %d), truncated", len(items), limit)
        items = items[:limit]
    return items


def _scoped(raw, limit_key: str) -> ScopedValues:
    if not isinstance(raw, dict):
        raise ValueError(f"planner flag {limit_key} is not an object")
    if set(raw) != {"values", "exclusive"}:
        raise ValueError(f"planner flag {limit_key} has an invalid shape")
    values = _str_list(raw.get("values"), limit_key)
    exclusive = raw.get("exclusive")
    if not isinstance(exclusive, bool):
        raise ValueError(f"planner flag {limit_key}.exclusive is not boolean")
    # exclusive with no values is invalid, so the whole flag goes inactive.
    if exclusive and not values:
        logger.info("planner: %s exclusive with empty values, flag dropped", limit_key)
        return ScopedValues()
    return ScopedValues(values=values, exclusive=exclusive)


def _feedback_entry(raw) -> TrackFeedback | None:
    """One track_feedback entry, or None when it is unusable."""
    if not isinstance(raw, dict):
        return None
    artist, title, sentiment = raw.get("artist"), raw.get("title"), raw.get("sentiment")
    if not all(isinstance(value, str) for value in (artist, title, sentiment)):
        return None
    if not artist.strip() or not title.strip() or sentiment not in SENTIMENTS:
        return None
    return TrackFeedback(artist=artist.strip(), title=title.strip(), sentiment=sentiment)


def _track_feedback(raw) -> tuple[TrackFeedback, ...]:
    """Parsed leniently, unlike the flags: a bad side field must not cost the
    turn its whole plan through the invalid_output fallback."""
    if not isinstance(raw, list):
        logger.info("planner: track_feedback missing or not a list, dropped")
        return ()
    items: list[TrackFeedback] = []
    for entry in raw:
        item = _feedback_entry(entry)
        if item is None:
            logger.info("planner: malformed track_feedback entry dropped")
            continue
        items.append(item)
    limit = _LIMITS["track_feedback"]
    if len(items) > limit:
        logger.info("planner: track_feedback over limit (%d > %d), truncated", len(items), limit)
        items = items[:limit]
    return tuple(items)


def parse_plan(raw: str) -> PlanDecision:
    """Parse the planner's raw text into a PlanDecision. JSON wrappers are tolerated
    and off-schema raises for the retry path; only track_feedback degrades to empty."""
    try:
        data = json.loads(extract_json_object(raw))
    except (json.JSONDecodeError, TypeError) as exc:
        raise ValueError(f"planner output is not JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("planner output is not a JSON object")

    required_fields = {"action", "followup_question", "feedback_summary", "flags"}
    missing = required_fields - set(data)
    if missing:
        raise ValueError(
            "planner output is missing fields: " + ", ".join(sorted(missing))
        )
    # track_feedback is in the schema but out of `required_fields`: it is parsed
    # leniently below, so its absence is not a schema violation.
    extra = set(data) - required_fields - {"track_feedback"}
    if extra:
        raise ValueError(
            "planner output has unexpected fields: " + ", ".join(sorted(extra))
        )

    action = data["action"]
    # isinstance first: `action in ACTIONS` on an unhashable value raises
    # TypeError, bypassing this ValueError and the caller's retry path.
    if not isinstance(action, str) or action not in ACTIONS:
        raise ValueError(f"unknown planner action {action!r}")

    followup = data["followup_question"]
    feedback = data["feedback_summary"]
    if action == "ask_followup":
        if not isinstance(followup, str) or not followup.strip():
            raise ValueError("ask_followup without followup_question")
        followup = followup.strip()
    elif followup is not None:
        raise ValueError("non-ask_followup action has a followup_question")
    if action == "update_profile":
        if not isinstance(feedback, str) or not feedback.strip():
            raise ValueError("update_profile without feedback_summary")
        feedback = feedback.strip()
    elif feedback is not None:
        raise ValueError("non-update_profile action has a feedback_summary")

    # "flags" is structural, not a field: a payload without it is a schema
    # violation, so retry rather than assume every intent is inactive.
    raw_flags = data["flags"]
    if not isinstance(raw_flags, dict):
        raise ValueError("planner output has no flags object")
    # A planner that files the side field under flags must not lose its whole
    # turn to the closed-world check below.
    nested_feedback = raw_flags.pop("track_feedback", None)
    required_flags = (
        "similar_to_artists", "similar_to_songs", "more_by_artist",
        "exclude_artists", "exclude_genres", "genres_wanted", "countries",
        "wants_novelty", "wants_fresh",
    )
    missing = [name for name in required_flags if name not in raw_flags]
    if missing:
        raise ValueError(f"planner output is missing flags: {', '.join(missing)}")
    extra = set(raw_flags) - set(required_flags)
    if extra:
        raise ValueError(
            "planner output has unexpected flags: " + ", ".join(sorted(extra))
        )
    more_by = raw_flags["more_by_artist"]
    if more_by is not None and not isinstance(more_by, str):
        raise ValueError("planner flag more_by_artist is not a string or null")
    if isinstance(more_by, str):
        if not more_by.strip():
            raise ValueError("planner flag more_by_artist is blank")
        more_by = more_by.strip()
    wants_novelty = raw_flags["wants_novelty"]
    wants_fresh = raw_flags["wants_fresh"]
    if not isinstance(wants_novelty, bool):
        raise ValueError("planner flag wants_novelty is not boolean")
    if not isinstance(wants_fresh, bool):
        raise ValueError("planner flag wants_fresh is not boolean")
    flags = PlanFlags(
        similar_to_artists=_str_list(raw_flags.get("similar_to_artists"), "similar_to_artists"),
        similar_to_songs=_song_list(raw_flags.get("similar_to_songs")),
        more_by_artist=more_by,
        exclude_artists=_str_list(raw_flags.get("exclude_artists"), "exclude_artists"),
        exclude_genres=_str_list(raw_flags.get("exclude_genres"), "exclude_genres"),
        genres_wanted=_scoped(raw_flags.get("genres_wanted"), "genres_wanted.values"),
        countries=_scoped(raw_flags.get("countries"), "countries.values"),
        wants_novelty=wants_novelty,
        wants_fresh=wants_fresh,
    )
    return PlanDecision(
        action=action,
        followup_question=followup,
        feedback_summary=feedback,
        flags=flags,
        track_feedback=_track_feedback(data.get("track_feedback", nested_feedback)),
    )


def _profile_summary(profile) -> str:
    """recommendation_brief when present, else profile_text, as the query prompt
    prefers them."""
    if profile is None:
        return ""
    try:
        features = json.loads(profile.taste_features) if profile.taste_features else {}
    except ValueError:
        features = {}
    brief = features.get("recommendation_brief") if isinstance(features, dict) else None
    if isinstance(brief, str) and brief.strip():
        return brief.strip()
    return (profile.profile_text or "").strip()


def _active_flag_names(flags: PlanFlags) -> list[str]:
    """Names of the non-empty flags for a terse log — never their values."""
    names = []
    if flags.similar_to_artists:
        names.append("similar_to_artists")
    if flags.similar_to_songs:
        names.append("similar_to_songs")
    if flags.more_by_artist:
        names.append("more_by_artist")
    if flags.exclude_artists:
        names.append("exclude_artists")
    if flags.exclude_genres:
        names.append("exclude_genres")
    if flags.genres_wanted.values:
        names.append("genres_wanted")
    if flags.countries.values:
        names.append("countries")
    if flags.wants_novelty:
        names.append("wants_novelty")
    if flags.wants_fresh:
        names.append("wants_fresh")
    return names


def _report_decision(decision: PlanDecision, record: RequestRecord | None) -> None:
    """Publish the action and which flags fired, names only, to the log and the
    record. Every return from `plan` passes through here, fallbacks included."""
    names = _active_flag_names(decision.flags)
    if decision.track_feedback:
        names.append("track_feedback")
    if record is not None:
        record.planner_action = decision.action
        record.planner_flags = names
        # Both fallbacks are templates, not planned turns.
        if decision.fallback_reason is not None:
            record.degraded = True
    logger.info("[planner] action=%s flags=%s", decision.action, names)


async def _plan_via_fallback(
    messages: list[LLMMessage], stage: LLMStage, record: RequestRecord | None
) -> PlanDecision | None:
    """One attempt on the planner's configured fallback provider, after the primary
    exhausted its retry on an outage. None means unconfigured or failed too."""
    try:
        # Acquisition inside the guard, as for the primary: a fallback naming a
        # keyless provider fails like the outage it is.
        llm = get_fallback_llm_for_role("planner")
        if llm is None:
            return None
        record_fallback("planner")
        stage.attempts += 1
        stage.fallback = True
        logger.warning("planner falling back to its secondary provider")
        response = await llm.generate(
            messages, temperature=_TEMPERATURE, max_tokens=_MAX_TOKENS
        )
        decision = parse_plan(response.content)
    except Exception as exc:
        # An unusable fallback answer is still a failed fallback: what broke
        # the turn remains the primary's outage.
        logger.warning("planner fallback provider failed: %s", exc)
        return None
    served(record, "planner", by_fallback=True)
    return decision


async def plan(
    session_id: str,
    user_message: str,
    db: AsyncSession,
    record: RequestRecord | None = None,
    recent_recommendations: Sequence[str] = (),
) -> PlanDecision:
    """Read context and extract intent. Never raises for LLM/provider/parse
    failures; db errors from the context reads still propagate."""
    # Starts the turn's fallback tally: the planner is itself a stage that can
    # fall back.
    reset_fallback_counts()
    memory = MemoryService(db)
    # Read before this request enters the durable conversation, so the message
    # being planned never appears in its own context window.
    recent = await memory.get_recent_messages(session_id)
    profile = await profile_service.get_profile(db, session_id)

    messages = build_planner_prompt(
        user_message,
        [(m.role, m.content) for m in recent],
        _profile_summary(profile),
        recent_recommendations,
    )

    last_failure = ""
    # Whether any attempt failed retryable-class, i.e. an outage rather than a
    # refusal. Sticky: a later non-retryable death does not undo it.
    saw_outage = False
    stage = llm_stage(record, "planner")
    for attempt in (1, 2):
        try:
            # Acquisition inside the guard: a misconfigured or keyless role
            # fails like an outage, not as an unhandled error.
            stage.attempts += 1
            llm = get_llm_for_role("planner")
            response = await llm.generate(
                messages, temperature=_TEMPERATURE, max_tokens=_MAX_TOKENS
            )
        except Exception as exc:
            last_failure = "provider"
            retryable = is_retryable(exc)
            saw_outage = saw_outage or retryable
            logger.warning("planner attempt %d provider failure: %s", attempt, exc)
            if attempt == 1:
                if not retryable:
                    # A refusal or a misconfigured role answers the same way
                    # next time; the retry would buy nothing but latency.
                    logger.warning(
                        "planner skipping retry: provider failure is not retryable"
                    )
                    break
                delay = retry_delay_seconds(exc, default=_RETRY_BACKOFF_SECONDS)
                if delay is None:
                    # The provider asked for longer than the hang-guard cap, so
                    # falling back beats sleeping through a user request.
                    logger.warning(
                        "planner skipping retry: requested wait exceeds cap"
                    )
                    break
                stage.backoff_seconds += delay
                await asyncio.sleep(delay)
            continue
        try:
            decision = parse_plan(response.content)
        except ValueError as exc:
            # No backoff: waiting cannot fix a parse error, there is no rate
            # limit to clear.
            last_failure = "parse"
            logger.warning("planner attempt %d invalid output: %s", attempt, exc)
            continue
        served(record, "planner")
        _report_decision(decision, record)
        return decision

    if last_failure == "provider":
        # An outage licenses the fallback only while the primary never gave a
        # usable answer, which is why `last_failure` holds the LAST attempt's.
        if saw_outage:
            decision = await _plan_via_fallback(messages, stage, record)
            if decision is not None:
                _report_decision(decision, record)
                return decision
        # Honest apology, never a fake clarification question.
        decision = PlanDecision(action="chitchat", fallback_reason="provider_error")
    else:
        decision = PlanDecision(
            action="ask_followup",
            followup_question=FALLBACK_FOLLOWUP_EN,
            fallback_reason="invalid_output",
        )
    _report_decision(decision, record)
    return decision
