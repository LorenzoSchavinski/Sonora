from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field

from app.catalog.alias_index import TrackAliasIndex
from app.llm.base import LLMMessage, is_retryable, retry_delay_seconds, strip_code_fence
from app.llm.prompts.proposer_prompt import build_proposer_prompt
from app.llm.prompts.raw_llm_prompt import build_raw_llm_prompt
from app.llm.fallback_telemetry import record_fallback
from app.llm.roles import get_fallback_llm_for_role, get_llm_for_role
from app.services.constraints.model import ConstraintSet
from app.services.planner import PlanDecision
from app.services.request_telemetry import (
    PROPOSER_MINIMAL,
    LLMStage,
    RequestRecord,
    apply_arm,
    llm_stage,
    served,
)

logger = logging.getLogger(__name__)

# Flat wait before the one retry when the provider names no Retry-After.
_RETRY_BACKOFF_SECONDS = 0.2
# Proposal generation wants some spread over a long list. Named because the
# fallback provider must be called on identical terms.
_TEMPERATURE = 0.4
_MAX_TOKENS = 4096
_MAX_CLEANED_PROPOSALS = 30
_PROPOSAL_RESPONSE_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "proposed_tracks",
        "strict": True,
        "schema": {
            # Object, not array: Groq rejects a top-level array under strict
            # json_schema mode.
            "type": "object",
            "properties": {
                "tracks": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "artist": {"type": "string"},
                            "title": {"type": "string"},
                        },
                        "required": ["artist", "title"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["tracks"],
            "additionalProperties": False,
        },
    },
}


class ProposerFailure(Exception):
    """The proposer produced no usable proposal list after its one retry, as
    distinct from a legitimately empty one."""


@dataclass(frozen=True)
class ProposedTrack:
    artist: str
    title: str


@dataclass(frozen=True)
class ProposalBatch:
    """The cleaned proposals plus what cleaning removed to get there; only the
    drop counts separate an empty source from one cleaned to nothing."""
    tracks: list[ProposedTrack]
    raw_count: int      # entries the source offered, before cleaning
    blocklisted: int    # dropped by the unconditional no-repeat rule
    malformed: int      # dropped for shape: not an object, or a missing/blank field
    # Which non-MB source listed a more_by artist MusicBrainz does not hold;
    # None for the LLM proposer and for an MB discography.
    fallback_source: str | None = None
    # Every non-MB source that ANSWERED about a more_by artist, whether or not it
    # held anything, so an empty answer is distinguishable from no answer.
    listed_by: list[str] = field(default_factory=list)
    # At least one of those sources never answered, making the emptiness a fact
    # about us rather than about the artist.
    fallback_unavailable: bool = False


def _parse_tracks(content: object) -> list[object] | None:
    if not isinstance(content, str):
        return None
    text = strip_code_fence(content.strip())
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return None

    if isinstance(value, dict):
        value = value.get("tracks")
    if not isinstance(value, list):
        return None
    return value


def _proposed_pair(raw_track: object) -> tuple[str, str] | None:
    """The (artist, title) a proposal names, or None when its shape is wrong:
    not an object, a non-string field, or one that is blank."""
    if not isinstance(raw_track, dict):
        return None
    artist = raw_track.get("artist")
    title = raw_track.get("title")
    if not isinstance(artist, str) or not isinstance(title, str):
        return None
    artist, title = artist.strip(), title.strip()
    if not artist or not title:
        return None
    return artist, title


def _clean_tracks(
    raw_tracks: list[object], constraints: ConstraintSet
) -> ProposalBatch:
    return _cleaned(
        raw_tracks,
        min(constraints.proposer.desired_count, _MAX_CLEANED_PROPOSALS),
        constraints.proposer.active_blocklist,
    )


def _cleaned(
    raw_tracks: list[object], count: int, blocklisted_keys: set[tuple[str, str]]
) -> ProposalBatch:
    raw_count = len(raw_tracks)
    if count <= 0:
        return ProposalBatch(tracks=[], raw_count=raw_count, blocklisted=0, malformed=0)

    # Blocklist keys stay exact; the membership test widens across scripts, and
    # the whole list registers first so the widening needs a unique romanization.
    pairs = [_proposed_pair(raw_track) for raw_track in raw_tracks]
    blocklist = TrackAliasIndex(
        blocklisted_keys,
        probes=(pair for pair in pairs if pair is not None),
    )
    tracks: list[ProposedTrack] = []
    blocklisted = 0
    malformed = 0
    for pair in pairs:
        if pair is None:
            malformed += 1
            continue
        artist, title = pair
        if (artist, title) in blocklist:
            blocklisted += 1
            continue
        tracks.append(ProposedTrack(artist=artist, title=title))
        # Entries past the cap are not a loss: only `count` was ever needed.
        if len(tracks) >= count:
            break
    return ProposalBatch(
        tracks=tracks,
        raw_count=raw_count,
        blocklisted=blocklisted,
        malformed=malformed,
    )


def _log_batch(batch: ProposalBatch) -> None:
    logger.info(
        "[proposer] proposed %d track(s) (raw=%d, blocklisted=%d, malformed=%d)",
        len(batch.tracks), batch.raw_count, batch.blocklisted, batch.malformed,
    )
    logger.debug(
        "[proposer] parsed tracks: %s",
        [(t.artist, t.title) for t in batch.tracks],
    )


async def _propose_via_fallback(
    messages: list[LLMMessage],
    clean: Callable[[list[object]], ProposalBatch],
    stage: LLMStage,
    record: RequestRecord | None,
) -> ProposalBatch | None:
    """One attempt on the proposer's configured fallback provider, after the primary
    exhausted its retry on an outage. None means unconfigured or failed too."""
    try:
        # Acquisition inside the guard, as for the primary: a fallback naming a
        # keyless provider fails like the outage it is.
        llm = get_fallback_llm_for_role("proposer")
        if llm is None:
            return None
        record_fallback("proposer")
        stage.attempts += 1
        stage.fallback = True
        logger.warning("[proposer] falling back to the secondary provider")
        response = await llm.generate(
            messages,
            temperature=_TEMPERATURE,
            max_tokens=_MAX_TOKENS,
            response_format=_PROPOSAL_RESPONSE_FORMAT,
        )
    except Exception as exc:
        logger.warning("[proposer] fallback provider failed: %s: %s", type(exc).__name__, exc)
        return None
    raw_tracks = _parse_tracks(response.content)
    if raw_tracks is None:
        # An unusable fallback answer is still a failed fallback: what broke
        # the turn remains the primary's outage.
        logger.warning("[proposer] fallback response was not a parseable payload")
        return None
    served(record, "proposer", by_fallback=True)
    return clean(raw_tracks)


async def propose_tracks(
    plan: PlanDecision, constraints: ConstraintSet, record: RequestRecord | None = None
) -> ProposalBatch:
    """The cleaned proposal batch, possibly with no tracks. Raises ProposerFailure
    when the model never answered at all, which means the opposite downstream."""
    # Marked here, the only frame that builds a prompt: the more_by branch skips
    # the proposer, so its row must not claim an ablation no model ever saw.
    prompt = build_proposer_prompt(
        plan, constraints, minimal=apply_arm(record, PROPOSER_MINIMAL)
    )
    return await _request_batch(
        prompt, lambda raw_tracks: _clean_tracks(raw_tracks, constraints), record
    )


async def propose_raw_tracks(
    message: str, profile_text: str, count: int, record: RequestRecord | None = None
) -> ProposalBatch:
    """The raw_llm arm's batch: request and profile in, only malformed entries
    cleaned out. Same role, settings and failure contract as propose_tracks."""
    prompt = build_raw_llm_prompt(message, profile_text, count)
    return await _request_batch(
        prompt, lambda raw_tracks: _cleaned(raw_tracks, count, set()), record
    )


async def _request_batch(
    prompt: str,
    clean: Callable[[list[object]], ProposalBatch],
    record: RequestRecord | None,
) -> ProposalBatch:
    """The §14 retry policy around one proposer prompt, then the fallback."""
    messages = [LLMMessage(role="user", content=prompt)]

    # Keep the failure class separate from the last attempt. A retryable failure
    # licenses the fallback even when the retry itself is refused, as in planner.
    saw_outage = False
    last_failure = ""
    stage = llm_stage(record, "proposer")
    for attempt in (1, 2):
        try:
            stage.attempts += 1
            llm = get_llm_for_role("proposer")
            response = await llm.generate(
                messages,
                temperature=_TEMPERATURE,
                max_tokens=_MAX_TOKENS,
                response_format=_PROPOSAL_RESPONSE_FORMAT,
            )
        except Exception as exc:
            retryable = is_retryable(exc)
            saw_outage = saw_outage or retryable
            logger.warning(
                "proposer attempt %d provider failure: %s: %s",
                attempt, type(exc).__name__, exc,
            )
            last_failure = "provider"
            if attempt == 1:
                if not retryable:
                    logger.warning(
                        "proposer skipping retry: provider failure is not retryable"
                    )
                    break
                delay = retry_delay_seconds(exc, default=_RETRY_BACKOFF_SECONDS)
                if delay is None:
                    # The provider asked for longer than the hang-guard cap, so
                    # falling back beats sleeping through a user request.
                    logger.warning(
                        "proposer skipping retry: requested wait exceeds cap"
                    )
                    break
                stage.backoff_seconds += delay
                await asyncio.sleep(delay)
            continue

        # A provider answered, but off contract is not an outage: proposer
        # failover is licensed only by provider failure.
        raw_tracks = _parse_tracks(response.content)
        if raw_tracks is None:
            logger.warning("[proposer] response was not a parseable {\"tracks\": [...]} payload")
            raise ProposerFailure("unparseable_output")
        served(record, "proposer")
        batch = clean(raw_tracks)
        _log_batch(batch)
        return batch

    if last_failure == "provider" and saw_outage:
        # The primary is out of attempts against what looks like an outage, so
        # the same prompt may be answerable elsewhere.
        batch = await _propose_via_fallback(messages, clean, stage, record)
        if batch is not None:
            _log_batch(batch)
            return batch
    raise ProposerFailure("provider_error")
