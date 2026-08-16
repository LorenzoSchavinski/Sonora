"""v2 planner (spec §3): LLM intent extraction with deterministic parsing and
fallbacks. parse_plan is pure; plan() owns the LLM call and the §3
read-context-then-persist ordering for the user message. Conflict validation
(spec §6.1) lives in the constraint builder, canonical-aware.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession

from app.llm.base import extract_json_object
from app.llm.prompts.planner_prompt import build_planner_prompt
from app.llm.roles import get_llm_for_role
from app.services import profile_service
from app.services.memory_service import MemoryService

logger = logging.getLogger(__name__)

ACTIONS = frozenset({"recommend", "ask_followup", "update_profile", "chitchat"})

# Per-flag list caps (spec §3.1); over-limit lists keep the head, logged.
_LIMITS = {
    "similar_to_artists": 3,
    "similar_to_songs": 3,
    "exclude_artists": 10,
    "exclude_genres": 10,
    "genres_wanted.values": 5,
    "countries.values": 3,
}

# Fixed user-facing templates (spec §3.1 failure policy). English per OWNER-7:
# deterministic fallbacks are English and parameterized; only LLM output
# mirrors the user's language. Prompts stay English (doctrine rule 4).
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


@dataclass
class PlanFlags:
    """The nine intent flags of spec §3.1, empty = inactive."""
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
    # Set when a deterministic fallback replaced the LLM's answer, so the
    # route can tell an honest apology from a real planner reply (spec §3.1):
    # "invalid_output" (unusable JSON after retry) | "provider_error"
    # (timeout/outage after retry).
    fallback_reason: str | None = None


def _str_list(raw, limit_key: str) -> list[str]:
    """Coerce to a list of non-empty strings, truncated to the §3.1 cap."""
    if not isinstance(raw, list):
        return []
    items = [s.strip() for s in raw if isinstance(s, str) and s.strip()]
    limit = _LIMITS[limit_key]
    if len(items) > limit:
        logger.info("planner: %s over limit (%d > %d), truncated", limit_key, len(items), limit)
        items = items[:limit]
    return items


def _song_list(raw) -> list[dict]:
    """similar_to_songs entries: title required, artist optional (spec §3.1)."""
    if not isinstance(raw, list):
        return []
    items: list[dict] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        title = entry.get("title")
        if not isinstance(title, str) or not title.strip():
            continue
        artist = entry.get("artist")
        items.append({
            "artist": artist.strip() if isinstance(artist, str) else "",
            "title": title.strip(),
        })
    limit = _LIMITS["similar_to_songs"]
    if len(items) > limit:
        logger.info("planner: similar_to_songs over limit (%d > %d), truncated", len(items), limit)
        items = items[:limit]
    return items


def _scoped(raw, limit_key: str) -> ScopedValues:
    if not isinstance(raw, dict):
        return ScopedValues()
    values = _str_list(raw.get("values"), limit_key)
    exclusive = raw.get("exclusive") is True
    # exclusive with no values is INVALID → whole flag inactive (spec §3.1).
    if exclusive and not values:
        logger.info("planner: %s exclusive with empty values, flag dropped", limit_key)
        return ScopedValues()
    return ScopedValues(values=values, exclusive=exclusive)


def parse_plan(raw: str) -> PlanDecision:
    """Tolerant parse of the planner's raw text into a PlanDecision.

    Raises ValueError on anything unusable (no JSON, unknown action, missing
    flags object, missing conditionally-required field) — the caller's retry
    path, never a guess from a broken payload (spec §3.1). Coercion of the
    individual fields inside flags stays tolerant.
    """
    try:
        data = json.loads(extract_json_object(raw))
    except (json.JSONDecodeError, TypeError) as exc:
        raise ValueError(f"planner output is not JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("planner output is not a JSON object")

    action = data.get("action")
    # isinstance check first: `action in ACTIONS` on an unhashable value
    # (list/dict) raises TypeError, which would bypass this ValueError and
    # the caller's retry path entirely.
    if not isinstance(action, str) or action not in ACTIONS:
        raise ValueError(f"unknown planner action {action!r}")

    followup = data.get("followup_question")
    followup = followup.strip() if isinstance(followup, str) and followup.strip() else None
    if action == "ask_followup" and followup is None:
        raise ValueError("ask_followup without followup_question")

    feedback = data.get("feedback_summary")
    feedback = feedback.strip() if isinstance(feedback, str) and feedback.strip() else None
    if action == "update_profile" and feedback is None:
        raise ValueError("update_profile without feedback_summary")

    # "flags" is structural, not a field: a payload without it is a schema
    # violation, so retry rather than assume every intent is inactive.
    raw_flags = data.get("flags")
    if not isinstance(raw_flags, dict):
        raise ValueError("planner output has no flags object")
    more_by = raw_flags.get("more_by_artist")
    more_by = more_by.strip() if isinstance(more_by, str) and more_by.strip() else None
    flags = PlanFlags(
        similar_to_artists=_str_list(raw_flags.get("similar_to_artists"), "similar_to_artists"),
        similar_to_songs=_song_list(raw_flags.get("similar_to_songs")),
        more_by_artist=more_by,
        exclude_artists=_str_list(raw_flags.get("exclude_artists"), "exclude_artists"),
        exclude_genres=_str_list(raw_flags.get("exclude_genres"), "exclude_genres"),
        genres_wanted=_scoped(raw_flags.get("genres_wanted"), "genres_wanted.values"),
        countries=_scoped(raw_flags.get("countries"), "countries.values"),
        wants_novelty=raw_flags.get("wants_novelty") is True,
        wants_fresh=raw_flags.get("wants_fresh") is True,
    )
    return PlanDecision(
        action=action,
        followup_question=followup,
        feedback_summary=feedback,
        flags=flags,
    )


def _profile_summary(profile) -> str:
    """recommendation_brief when present, else profile_text — same preference
    as the query prompt."""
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
    """Names of the non-empty flags (spec §3.1), for a terse skim log —
    never the flag values themselves."""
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


async def plan(session_id: str, user_message: str, db: AsyncSession) -> PlanDecision:
    """Read context, persist the user message, extract intent. Never raises
    for LLM/provider/parse failures — those degrade to the §3.1 deterministic
    fallbacks. Db errors before the retry loop (context reads, the user-
    message commit) are not caught and still propagate, by design.
    """
    memory = MemoryService(db)
    # Context reads happen before the user message is persisted (spec §3), so
    # the request being planned never appears in its own context window.
    recent = await memory.get_recent_messages(session_id)
    profile = await profile_service.get_profile(db, session_id)
    await memory.save_user_message(session_id, user_message)
    # Committed on its own: a failure further down the pipeline must not roll
    # the user's turn out of the conversation history. Safe to keep using
    # `profile`/`recent` after this commit because SessionLocal is built with
    # expire_on_commit=False (database.py:15) — objects stay readable without
    # a re-fetch; with the default (expire_on_commit=True) touching their
    # attributes post-commit would raise MissingGreenlet in async code.
    await db.commit()

    messages = build_planner_prompt(
        user_message,
        [(m.role, m.content) for m in recent],
        _profile_summary(profile),
    )

    last_failure = ""
    for attempt in (1, 2):
        try:
            # Provider acquisition is inside the guard: a misconfigured or
            # keyless role fails like an outage, not as an unhandled error.
            llm = get_llm_for_role("planner")
            response = await llm.generate(messages, temperature=0.1, max_tokens=1024)
        except Exception as exc:
            last_failure = "provider"
            logger.warning("planner attempt %d provider failure: %s", attempt, exc)
            continue
        try:
            decision = parse_plan(response.content)
        except ValueError as exc:
            last_failure = "parse"
            logger.warning("planner attempt %d invalid output: %s", attempt, exc)
            continue
        logger.info(
            "[planner] action=%s flags=%s", decision.action, _active_flag_names(decision.flags)
        )
        return decision

    if last_failure == "provider":
        # Outage: honest apology, never a fake clarification question (spec §3.1).
        return PlanDecision(action="chitchat", fallback_reason="provider_error")
    return PlanDecision(
        action="ask_followup",
        followup_question=FALLBACK_FOLLOWUP_EN,
        fallback_reason="invalid_output",
    )
