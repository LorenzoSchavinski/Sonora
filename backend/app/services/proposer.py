from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field

from app.catalog.alias_index import TrackAliasIndex
from app.config import get_settings
from app.llm.base import LLMMessage, is_retryable, retry_delay_seconds
from app.llm.prompts.proposer_prompt import build_proposer_prompt
from app.llm.fallback_telemetry import record_fallback
from app.llm.roles import get_fallback_llm_for_role, get_llm_for_role
from app.services.constraints.model import ConstraintSet
from app.services.planner import PlanDecision
from app.services.request_telemetry import (
    PROPOSER_NAIVE_WORDING,
    LLMStage,
    RequestRecord,
    apply_arm,
    llm_stage,
    served,
)

logger = logging.getLogger(__name__)
# Flat wait when the provider names no Retry-After of its own; the bounds that
# cap a named one live in config (PROPOSER_RETRY_*).
_RETRY_BACKOFF_SECONDS = 0.2
# Proposal generation: some spread, long list (doctrine parameter table). Named
# because the fallback provider must be called on identical terms.
_TEMPERATURE = 0.4
_MAX_TOKENS = 4096
_MAX_CLEANED_PROPOSALS = 30
_PROPOSAL_RESPONSE_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "proposed_tracks",
        "strict": True,
        "schema": {
            # Top-level object, not array: some OpenAI-compatible providers
            # (Groq) reject a top-level array under strict json_schema mode.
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
    """The proposer produced no usable proposal list after the §14 retry.

    Distinct from a legitimately empty proposal (the model answered, nothing
    survived cleaning): this is a technical failure — transport exhausted or
    unparseable output — and the pipeline must report it as such instead of
    reading `proposed == 0` as a shortage the listener caused.
    """


@dataclass(frozen=True)
class ProposedTrack:
    artist: str
    title: str


@dataclass(frozen=True)
class ProposalBatch:
    """The cleaned proposals plus what cleaning removed to get there.

    `tracks` being empty has two opposite meanings, and only the drop counts
    separate them: the source offered nothing at all (`raw_count == 0`), or it
    offered tracks and every one was blocklisted or malformed. Reporting the
    second as the first tells the listener the model stayed silent when it did
    not — or, on the more_by branch (artist_discography fills this same shape
    from an artist's MB recordings), that the artist has no catalog when the
    listener has simply heard all of it (§12 cause lines, §15 funnel).
    """
    tracks: list[ProposedTrack]
    raw_count: int      # entries the source offered, before cleaning
    blocklisted: int    # dropped by §7's unconditional no-repeat rule
    malformed: int      # dropped for shape: not an object, or a missing/blank field
    # Which non-MB source listed a more_by artist MusicBrainz does not hold:
    # "lastfm" | "deezer" (artist_discography's fallback). None for the LLM
    # proposer and for a discography that came from MB. Carried here because it
    # is the only evidence downstream has that a listing ran at all for an
    # artist with no MB row id — without it the §12/§15 dead-end reporting says
    # the catalog was never read (recommendation_service).
    fallback_source: str | None = None
    # Every non-MB source that ANSWERED about a more_by artist, whether or not
    # it held anything. Distinct from `fallback_source`, which names only the one
    # that served tracks: without this, two catalogs answering "we hold nothing"
    # are indistinguishable from two catalogs nobody asked, and §12 reports the
    # artist's recordings as never listed after listing them twice
    # (recommendation_service._focus_cause).
    listed_by: list[str] = field(default_factory=list)
    # At least one of those sources never answered. Distinct from the source
    # name because the two answer different questions: which catalog may the
    # claim speak for, and is this emptiness a fact about the artist at all. An
    # unreachable source makes it a fact about us, which §12 owes the listener
    # as a technical cause rather than a dead end of their own making.
    fallback_unavailable: bool = False


def _parse_tracks(content: object) -> list[object] | None:
    if not isinstance(content, str):
        return None
    text = content.strip()
    if text.startswith("```"):
        lines = text.split("\n")
        text = "\n".join(lines[1:-1]).strip()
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
    count = min(constraints.proposer.desired_count, _MAX_CLEANED_PROPOSALS)
    raw_count = len(raw_tracks)
    if count <= 0:
        return ProposalBatch(tracks=[], raw_count=raw_count, blocklisted=0, malformed=0)

    # The persisted blocklist keys stay exact; the membership test widens so a
    # proposal spelled in the other script than the stored row is still caught.
    # The whole proposal list is parsed and registered with the index before the
    # first test, because that widening only holds when a romanization names one
    # proposal (see alias_index): two proposals sharing one, matched against a
    # single stored row, would cost the listener a track they have never seen.
    pairs = [_proposed_pair(raw_track) for raw_track in raw_tracks]
    blocklist = TrackAliasIndex(
        constraints.proposer.active_blocklist,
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
        # Entries past the cap are neither dropped nor kept: the request only
        # ever needed `count`, so they are not counted as a loss.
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
    constraints: ConstraintSet,
    stage: LLMStage,
    record: RequestRecord | None,
) -> ProposalBatch | None:
    """One attempt on the proposer's configured fallback provider (OWNER-13),
    after the primary exhausted its retry on an outage. None means there is no
    fallback configured, or it failed too — either way the caller raises the
    same §14 ProposerFailure it would have raised without the mechanism.

    Not tried on unparseable primary output: that is a prompt/model-contract
    failure, and whether another model helps or hurts there is a question for
    the bakeoff the §15 activation telemetry is meant to feed.
    """
    try:
        # Provider acquisition is inside the guard, as it is for the primary: a
        # fallback naming a keyless provider fails like the outage it is.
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
        logger.warning("[proposer] fallback provider failed: %s", exc)
        return None
    raw_tracks = _parse_tracks(response.content)
    if raw_tracks is None:
        # An unusable answer from the fallback counts as a failed fallback: what
        # broke this turn is still the primary's outage, and that is the failure
        # the caller reports.
        logger.warning("[proposer] fallback response was not a parseable payload")
        return None
    # Acceptance: a parsed batch is the answer verification runs against.
    served(record, "proposer", by_fallback=True)
    return _clean_tracks(raw_tracks, constraints)


async def propose_tracks(
    plan: PlanDecision, constraints: ConstraintSet, record: RequestRecord | None = None
) -> ProposalBatch:
    """The cleaned proposal batch, possibly with no tracks when the model
    answered with nothing usable. Raises ProposerFailure when it never answered
    usably at all — the two cases mean opposite things downstream.

    `record` is the §15 request record when the caller keeps one; this stage
    publishes its retry/backoff/fallback accounting onto it."""
    # §15 arm 2 is marked here rather than where the prompt is written, because
    # this is the only frame that builds one: the more_by branch skips the
    # proposer whole (§5.3), and its row must not claim an ablated prompt no
    # model ever saw.
    prompt = build_proposer_prompt(
        plan, constraints, naive_wording=apply_arm(record, PROPOSER_NAIVE_WORDING)
    )
    messages = [LLMMessage(role="user", content=prompt)]

    # Whether *any* attempt failed retryable-class. Sticky on purpose: a retry
    # that dies non-retryably (a 400 from a provider already degraded) does not
    # turn the turn back into a refusal, and the primary is exhausted either way.
    saw_outage = False
    stage = llm_stage(record, "proposer")
    for attempt in (1, 2):
        try:
            stage.attempts += 1
            response = await get_llm_for_role("proposer").generate(
                messages,
                temperature=_TEMPERATURE,
                max_tokens=_MAX_TOKENS,
                response_format=_PROPOSAL_RESPONSE_FORMAT,
            )
        except Exception as exc:
            logger.warning(
                "proposer attempt %d provider failure: %s", attempt, exc
            )
            # An outage, as opposed to a refusal: the only class of failure
            # worth either another attempt or another provider.
            retryable = is_retryable(exc)
            saw_outage = saw_outage or retryable
            if attempt == 1 and retryable:
                settings = get_settings()
                delay = retry_delay_seconds(
                    exc,
                    default=_RETRY_BACKOFF_SECONDS,
                    max_delay=settings.PROPOSER_RETRY_MAX_DELAY_SECONDS,
                    skip_above=settings.PROPOSER_RETRY_SKIP_ABOVE_SECONDS,
                )
                # None means the requested backoff overruns this stage's bound:
                # fail now rather than spend the wall on a retry the provider
                # would refuse anyway.
                if delay is not None:
                    stage.backoff_seconds += delay
                    await asyncio.sleep(delay)
                    continue
            if saw_outage:
                # The primary is out of attempts against what looks like an
                # outage, so the same prompt may well be answerable elsewhere:
                # one guarded attempt on the fallback provider, with no backoff
                # of its own, before the §14 degradation below.
                #
                # The licensing rule, decided and shared by all three LLM
                # stages: an outage-class failure licenses the fallback only
                # while the primary never gave a usable answer. This stage is
                # the strict reading of it — a parse failure on ANY attempt ends
                # the chain, because an unparseable payload raises below,
                # outside this handler, and never returns to the loop. So a 429
                # followed by an unparseable retry never reaches this gate, and
                # neither does the reverse order (unlike planner and responder,
                # which do retry after a parse failure). The primary DID answer
                # that time; it answered off-contract, which is a prompt/model
                # question for the bakeoff, not a failover.
                batch = await _propose_via_fallback(
                    messages, constraints, stage, record
                )
                if batch is not None:
                    _log_batch(batch)
                    return batch
            raise ProposerFailure("provider_error") from exc

        raw_tracks = _parse_tracks(response.content)
        if raw_tracks is None:
            logger.warning("[proposer] response was not a parseable {\"tracks\": [...]} payload")
            raise ProposerFailure("unparseable_output")
        served(record, "proposer")
        batch = _clean_tracks(raw_tracks, constraints)
        _log_batch(batch)
        return batch

    # Unreachable today: every path through the loop body either returns, raises,
    # or continues only on attempt 1. Kept so a future edit to the retry policy
    # degrades honestly instead of falling out with None against the
    # ProposalBatch return type.
    raise ProposerFailure("provider_error")
