from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Sequence
from contextlib import nullcontext as _nullcontext
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog.alias_index import TrackAliasIndex
from app.catalog.enrichment_v2 import enrich_candidates
from app.catalog.mb_lookup import MusicBrainzUnavailable
from app.catalog.search.candidate import CandidateTrack
from app.catalog.search.providers import enabled_providers
from app.catalog.text_normalize import normalize_dedup_key
from app.config import get_settings
from app.llm.prompts.responder_prompt import ShortageFacts
from app.models.conversation import Conversation
from app.models.profile import UserProfile
from app.services import conversation_service, ranker_v2, responder
from app.services.artist_discography import more_by_artist_proposals
from app.services.candidate_roles import (
    MORE_BY_ARTIST,
    UNVERIFIED_COUNTRY,
    UNVERIFIED_GENRE,
    VALIDATION_BACKFILL,
    seed_neighbor,
)
from app.services.catalog_verifier import VerificationBatch, verify_proposals
from app.services.constraints import ConstraintSet
from app.services.constraints.model import BUILDER_TIMEOUT, MemorySnapshot
from app.services.fuzzy_genre import any_overlap
from app.services.gates import apply_gates, genre_vector
from app.services.memory_service import MemoryService
from app.services.output_validation import (
    RepairedPick,
    k_deliver_for,
    repair_picks,
    shortage_sentence,
)
from app.services.persistence_outbox import PersistenceEnqueueError
from app.services.planner import PlanDecision
from app.services.proposer import (
    ProposalBatch,
    ProposerFailure,
    propose_raw_tracks,
    propose_tracks,
)
from app.services.reply_text import text
from app.services.shortage_causes import (
    DISCOGRAPHY_FALLBACK_PREFIX,
    DISCOGRAPHY_LISTED,
    discography_fallback_served,
    failed_lookup_count,
    focus_unlistable,
    no_candidate_facts,
    request_descriptor,
    shortage_facts,
    technical_cause,
)
from app.services.request_telemetry import (
    RAW_LLM,
    DeliveredTrack,
    PoolTrack,
    ProfileGenreOverlap,
    RequestRecord,
    apply_arm,
    persisting,
)


logger = logging.getLogger(__name__)


_DEFAULT_LIMIT = 5
_LIMIT_MIN = 1
_LIMIT_MAX = 10
# Below this the top-up lane would fire; the lane is deferred behind
# TOPUP_LANE_ENABLED. [TUNE]
_TOPUP_TRIGGER = 12


def _source_counts(candidates: list[CandidateTrack]) -> dict[str, int]:
    return dict(Counter(candidate.source for candidate in candidates))


def _verification_counts(
    proposed_count: int, verification: VerificationBatch
) -> dict[str, int]:
    counts = verification.counts
    result = {
        "proposed": proposed_count,
        "strict_resolved": counts.strict_resolved,
        # `strict_resolved` counts matched PROPOSALS before the drops below;
        # `verified_unique` is the deduped deliverable batch.
        "verified_unique": len(verification.candidates),
        "ambiguous": counts.ambiguous,
        "hallucinated": counts.hallucinated,
        "dropped_no_preview": counts.dropped_no_preview,
        "dropped_invalid_source_id": counts.dropped_invalid_source_id,
        "search_error": counts.search_error,
    }
    # Which tier won each resolved proposal; `resolved_tiers` only holds tiers
    # that fired, so this omits zeros like the keys below.
    for tier, count in verification.resolved_tiers.items():
        result[f"resolved_tier_{tier}"] = count
    if counts.total_failure:
        result["total_failure"] = counts.total_failure
    if counts.mixed_failure:
        result["mixed_failure"] = counts.mixed_failure
    if counts.provider_parse_error:
        result["provider_parse_error"] = counts.provider_parse_error
    # Proposals whose iTunes storefront hint died. Stage-prefixed because the
    # bare name reads like an iTunes outage; this is a narrower search.
    if counts.itunes_storefront_failed:
        result["verify_itunes_storefront_failed"] = counts.itunes_storefront_failed
    return result


def _empty_verification_counts() -> dict[str, int]:
    """Funnel shape for a valid empty proposal batch: no verifier call runs, so
    every catalog outcome is zero rather than manufactured."""
    return {
        "proposed": 0,
        "strict_resolved": 0,
        "verified_unique": 0,
        "ambiguous": 0,
        "hallucinated": 0,
        "dropped_no_preview": 0,
        "dropped_invalid_source_id": 0,
        "search_error": 0,
    }


def _proposer_drop_counts(batch: ProposalBatch) -> dict[str, int]:
    """Funnel for what the proposal source offered before cleaning — the model's
    list, or the focus artist's discography on the more_by branch."""
    if not batch.blocklisted and not batch.malformed:
        # Nothing dropped, so `proposer_raw` would just restate `proposed`.
        return {}
    counts = {
        "proposer_raw": batch.raw_count,
        "proposer_blocklisted": batch.blocklisted,
        "proposer_malformed": batch.malformed,
    }
    return {key: value for key, value in counts.items() if value}


def _proposer_failure_counts() -> dict[str, int]:
    """Funnel for the proposer-degradation path: every stage is zero because none
    ran, and `proposer_failed` separates it from an empty model answer."""
    return {
        "proposed": 0,
        "strict_resolved": 0,
        "verified_unique": 0,
        "ambiguous": 0,
        "hallucinated": 0,
        "dropped_no_preview": 0,
        "dropped_invalid_source_id": 0,
        "search_error": 0,
        "post_seen_filter": 0,
        "post_gates": 0,
        "ranked": 0,
        "proposer_failed": 1,
    }


async def generate_recommendations(
    message: str,
    limit: int | None,
    profile_id: int,
    db: AsyncSession,
    conversation: Conversation,
    plan: PlanDecision,
    constraints: ConstraintSet,
    record: RequestRecord | None = None,
    outbox=None,
    preferred_catalog: str | None = None,
    language: str = "en",
) -> dict:
    """The pipeline: propose, verify, seen filter, enrich, gate, rank, respond,
    persist. `message` is the listener's own text, persisted beside the reply."""
    # A caller keeping a record owns the earlier timings and the emission; one is
    # built here regardless because the funnel lives on it.
    if record is None:
        record = RequestRecord()
    final_limit = _clamp_limit(limit)
    memory = MemoryService(db)
    if apply_arm(record, RAW_LLM):
        return await _recommend_raw_llm(
            message, constraints, final_limit, memory, profile_id, db,
            record=record, conversation=conversation, outbox=outbox,
            preferred_catalog=preferred_catalog,
        )
    funnel = record.funnel
    proposer_counts: dict[str, int] = {}
    source_counts: dict[str, int] = {}
    # iTunes partitions its catalog by storefront (US by default); a more_by
    # focus takes its MB country as the hint, LLM batches keep the default.
    storefront_country: str | None = None
    if constraints.gates.focus_artist is not None:
        focus = constraints.gates.focus_artist
        storefront_country = focus.country
        try:
            # The no-repeat rule applies before the sample is drawn, so
            # repeated "more by X" turns rotate through the catalog.
            with record.stage("more_by_retrieval"):
                sample = await more_by_artist_proposals(
                    focus,
                    profile_id,
                    constraints.proposer.desired_count,
                    blocklist=constraints.proposer.active_blocklist,
                    degraded=constraints.degraded,
                )
        except MusicBrainzUnavailable as exc:
            # The query never ran, so the empty list says nothing about the
            # artist's catalog; the flag keeps the cause on its technical branch.
            logger.warning("[recommend-v2] discography lookup failed: %s", exc)
            focus.lookup_failed = True
            constraints.degraded.append("mb_unavailable")
            proposals = []
        else:
            proposals = sample.tracks
            proposer_counts = _proposer_drop_counts(sample)
            if sample.listed_by:
                # The catalogs that answered, written even when none held anything.
                proposer_counts[DISCOGRAPHY_LISTED] = len(sample.listed_by)
            if sample.fallback_source is not None:
                # Narrower than the marker above: names the catalog a claim may
                # speak for, MB holding no entry.
                proposer_counts[
                    DISCOGRAPHY_FALLBACK_PREFIX + sample.fallback_source
                ] = 1
                # That listing proves the reference names a real artist, which
                # MB's miss alone could not settle.
                focus.resolved = True
            if sample.fallback_unavailable:
                # A source that never answered; deliberately NOT under
                # DISCOGRAPHY_FALLBACK_PREFIX, whose keys mean a listing served.
                proposer_counts["discography_unavailable"] = 1
    else:
        try:
            with record.stage("proposer"):
                batch = await propose_tracks(plan, constraints, record)
        except ProposerFailure as exc:
            # Nothing to verify. `proposed = 0` would let the cause builder blame
            # the request; `proposer_failed` keeps it technical.
            logger.warning("[recommend-v2] proposer failed: %s", exc)
            funnel.update(_proposer_failure_counts())
            return await _finish_v2(
                message, plan, constraints, [], final_limit,
                source_counts, memory, profile_id, db, gate_batch=[], record=record,
                conversation=conversation, outbox=outbox, language=language,
            )
        proposals = batch.tracks
        proposer_counts = _proposer_drop_counts(batch)
    if not proposals:
        # A valid empty proposer answer is a request outcome, not a
        # verifier result. Do not fan out an empty batch to catalog APIs.
        flat_candidates = []
        funnel.update(_empty_verification_counts())
    else:
        with record.stage("verification"):
            verification = await verify_proposals(
                proposals,
                enabled_providers(),
                per_name_limit=5,
                record=record,
                storefront_country=storefront_country,
                preferred=preferred_catalog,
            )
        flat_candidates = verification.candidates
        funnel.update(_verification_counts(len(proposals), verification))
    funnel.update(proposer_counts)
    source_counts = _source_counts(flat_candidates)
    if not flat_candidates:
        # Zero-verified path: the funnel still reports every downstream stage
        # (all zero) and the reply is a real responder call, not a template.
        funnel["post_seen_filter"] = 0
        funnel["post_gates"] = 0
        funnel["ranked"] = 0
        return await _finish_v2(
            message, plan, constraints, [], final_limit,
            source_counts, memory, profile_id, db, gate_batch=[], record=record,
            conversation=conversation, outbox=outbox, language=language,
        )

    # The builder already read the blocklist this turn, so reuse it instead of
    # a second DB read. The verifier already deduped in-batch.
    with record.stage("seen_filter"):
        kept, dropped_seen = _filter_blocked(
            flat_candidates, constraints.proposer.active_blocklist
        )
    funnel["post_seen_filter"] = len(kept)
    logger.info(
        "[recommend-v2] seen filter dropped %d, kept %d", dropped_seen, len(kept)
    )

    record.defer_enrichment_cache = True
    with record.stage("enrichment"):
        await enrich_candidates(kept, db, record)
    logger.info("[recommend-v2] enriched %d candidates", len(kept))
    # `kept` stays the pre-gate batch: the population the gates judged cross-script
    # identity against, which output validation re-asserts them against.
    with record.stage("gates"):
        gated, gate_drops = apply_gates(
            kept,
            constraints.gates,
            constraints.ranker,
            constraints.ranker_context,
        )
    funnel["post_gates"] = len(gated)
    for reason, count in gate_drops.items():
        funnel[f"gate_{reason}"] = count
    logger.info("[recommend-v2] gates kept %d dropped %s", len(gated), gate_drops)

    with record.stage("ranker"):
        ranked = ranker_v2.rank(
            gated,
            constraints.ranker,
            constraints.ranker_context,
            constraints.gates.focus_artist,
            datetime.now().year,
        )
    top_ranked = ranked[:ranker_v2.K_POOL]
    # The full ranked list before the K_POOL slice. The ranker never drops
    # (diversity overflows to the tail), so this always equals post_gates.
    funnel["ranked"] = len(ranked)
    logger.info(
        "[recommend-v2] %d gated candidates ranked, top %d to responder, gate drops %s",
        len(ranked),
        len(top_ranked),
        gate_drops,
    )
    # Responder evidence: seed_neighbor / more_by_artist roles, stamped on the
    # pool the responder and the repair loop will see.
    _stamp_responder_roles(top_ranked, constraints)
    return await _finish_v2(
        message, plan, constraints, top_ranked, final_limit,
        source_counts, memory, profile_id, db, gate_batch=kept, ranked=ranked,
        record=record,
        conversation=conversation,
        outbox=outbox,
        language=language,
    )


# Static `degraded` tags, each getting its own funnel counter; the `*_timeout`
# ones guard whole stages. Dynamic per-entity tags fold into `degraded_other`.
_KNOWN_DEGRADED_TAGS = (
    BUILDER_TIMEOUT,
    "bio_absent",
    "bio_unavailable",
    "hint_failed",
    "mb_unavailable",
    "lastfm_unavailable",
    "deezer_unavailable",
    "discography_timeout",
)


@dataclass
class _V2Response:
    """What the responder stage hands the persistence tail: repaired picks, the
    user-facing summary, and its funnel contributions."""
    picks: list[RepairedPick]
    summary: str
    counts: dict[str, int]


async def _finalize_delivery(
    record: RequestRecord,
    profile_id: int,
    db: AsyncSession,
    conversation_id: int,
    message_id: int | None,
    items: list[dict],
    recommendations: list[dict],
    *,
    outbox=None,
) -> None:
    """Commit only the durable enqueue of what hangs off a reply already in the
    transcript, after response evidence is complete."""
    record.set_response_delivery(items)
    with record.stage("persist") if persisting(record) else _nullcontext():
        await record.finalize(
            profile_id=profile_id,
            db=db,
            persistence_payload={
                "kind": "assistant_recommendation_response",
                "conversation_id": conversation_id,
                "message_id": message_id,
                "recommendations": recommendations,
            },
            outbox=outbox,
        )


async def _finish_v2(
    user_message: str,
    plan: PlanDecision,
    constraints: ConstraintSet,
    pool: list[CandidateTrack],
    limit: int,
    source_counts: dict[str, int],
    memory: MemoryService,
    profile_id: int,
    db: AsyncSession,
    *,
    gate_batch: Sequence[CandidateTrack],
    ranked: Sequence[CandidateTrack] = (),
    record: RequestRecord,
    conversation: Conversation,
    outbox=None,
    language: str,
) -> dict:
    """Persistence tail shared by the zero paths and the normal path: respond,
    fold in the counters, persist. `ranked` is the full pre-slice ranking."""
    funnel = record.funnel
    # References the constraint builder could not look up at all. Zero is the
    # normal case and stays out of the funnel.
    failed_lookups = failed_lookup_count(constraints)
    if failed_lookups:
        funnel["seed_lookup_failed"] = failed_lookups
    # A more_by focus no catalog listed, so no discography was ever read; a
    # served fallback means the tracks WERE listed, just not by MB.
    focus = constraints.gates.focus_artist
    if (
        focus is not None
        and focus_unlistable(focus)
        and not discography_fallback_served(funnel)
    ):
        funnel["focus_not_indexed"] = 1
    response = await _respond_v2(
        user_message, plan, constraints, pool, limit,
        gate_batch=gate_batch, record=record, language=language,
    )
    return await _deliver_v2(
        user_message, constraints, response, source_counts, memory, profile_id, db,
        ranked=ranked, record=record, conversation=conversation, outbox=outbox,
    )


async def _recommend_raw_llm(
    user_message: str,
    constraints: ConstraintSet,
    limit: int,
    memory: MemoryService,
    profile_id: int,
    db: AsyncSession,
    *,
    record: RequestRecord,
    conversation: Conversation,
    outbox,
    preferred_catalog: str | None,
) -> dict:
    """The raw_llm arm: the model's picks in its own order, verified and enriched
    only to be measured. Gates are counted, never applied; no ranker or responder."""
    funnel = record.funnel
    profile = await db.get(UserProfile, profile_id)
    try:
        with record.stage("proposer"):
            batch = await propose_raw_tracks(
                user_message, profile.profile_text, k_deliver_for(limit), record
            )
    except ProposerFailure as exc:
        logger.warning("[recommend-raw] proposer failed: %s", exc)
        funnel.update(_proposer_failure_counts())
        candidates: list[CandidateTrack] = []
    else:
        funnel.update(_proposer_drop_counts(batch))
        if batch.tracks:
            focus = constraints.gates.focus_artist
            storefront_country = focus.country if focus is not None else None
            with record.stage("verification"):
                verification = await verify_proposals(
                    batch.tracks,
                    enabled_providers(),
                    per_name_limit=5,
                    record=record,
                    storefront_country=storefront_country,
                    preferred=preferred_catalog,
                )
            candidates = verification.candidates
            funnel.update(_verification_counts(len(batch.tracks), verification))
        else:
            candidates = []
            funnel.update(_empty_verification_counts())
    if candidates:
        record.defer_enrichment_cache = True
        with record.stage("enrichment"):
            await enrich_candidates(candidates, db, record)
        _, would_gate = apply_gates(
            candidates,
            constraints.gates,
            constraints.ranker,
            constraints.ranker_context,
        )
        funnel["raw_would_gate"] = sum(would_gate.values())
        for reason, count in would_gate.items():
            funnel[f"raw_would_gate_{reason}"] = count
    else:
        cause = technical_cause(constraints, funnel)
        if cause is not None:
            record.degraded = True
            record.outcome = "error"
            record.error = cause
    response = _V2Response(
        picks=[RepairedPick(candidate, justification="") for candidate in candidates],
        summary="",
        counts={"delivered": len(candidates)},
    )
    return await _deliver_v2(
        user_message, constraints, response, _source_counts(candidates), memory,
        profile_id, db, ranked=(), record=record, conversation=conversation,
        outbox=outbox,
    )


async def _deliver_v2(
    user_message: str,
    constraints: ConstraintSet,
    response: _V2Response,
    source_counts: dict[str, int],
    memory: MemoryService,
    profile_id: int,
    db: AsyncSession,
    *,
    ranked: Sequence[CandidateTrack],
    record: RequestRecord,
    conversation: Conversation,
    outbox=None,
) -> dict:
    """Delivery evidence, funnel fold-in and persistence for ready picks.
    `ranked` is the full pre-slice ranking the candidate pool is built from."""
    funnel = record.funnel
    if response.picks:
        constraints.memory = MemorySnapshot(
            persisted_seen_history=await memory.persisted_seen_history(profile_id),
            rejected_history=await memory.rejected_history(profile_id),
        )
    # Separate evidence sources: active decay and permanent rejection affect
    # delivery only.
    core_artists = constraints.ranker_context.core_artist_keys
    persisted_history_artists = (
        None
        if constraints.memory.persisted_seen_history is None
        else {
            artist for artist, _title in constraints.memory.persisted_seen_history
        }
    )
    profile_genres = set(constraints.ranker_context.profile_genres)
    record.tracks = [
        _delivered_track(pick, core_artists, persisted_history_artists, profile_genres)
        for pick in response.picks
    ]
    delivered_ids = {pick.candidate.id for pick in response.picks}
    record.candidate_pool = [
        _pool_track(candidate, delivered=candidate.id in delivered_ids)
        for candidate in ranked
    ]
    for key, value in response.counts.items():
        funnel[key] = value
    funnel["weak_provenance_count"] = _weak_provenance_count(response.picks)
    degraded_counts = Counter(constraints.degraded)
    for tag in _KNOWN_DEGRADED_TAGS:
        count = degraded_counts.pop(tag, 0)
        if count:
            funnel[f"degraded_{tag}"] = count
    degraded_other = sum(degraded_counts.values())
    if degraded_other:
        funnel["degraded_other"] = degraded_other
    # Drained after the responder call so the counts cover it, and the drain
    # clears the task-local source so a route finally block cannot recount.
    record.drain_llm_counts()
    items = [
        _candidate_to_item(pick.candidate, pick.justification)
        for pick in response.picks
    ]
    # Before the enqueue: the transcript must outlive a failure to enqueue what
    # hangs off it, and the reply's id is what those rows key on.
    message_id = (
        await conversation_service.record_turn(
            db, conversation, user_message, response.summary
        )
        if persisting(record)
        else None
    )
    try:
        await _finalize_delivery(
            record,
            profile_id,
            db,
            conversation.id,
            message_id,
            items,
            [
                _candidate_to_recommendation(pick.candidate, pick.justification)
                for pick in response.picks
            ],
            outbox=outbox,
        )
    except PersistenceEnqueueError:
        # Only the durable save failed to enqueue; the recommendation is
        # computed and returned below, and the record carries "enqueue_failed".
        logger.error(
            "durable persistence enqueue failed; returning computed "
            "recommendation (request_id=%s)",
            record.request_id,
        )
    logger.info("[recommend-v2] funnel=%s", funnel)
    return {
        "items": items,
        "summary": response.summary,
        # The POST-VERIFICATION population per provider, not what was
        # delivered — that is `RequestRecord.delivered_sources`.
        "source_counts": source_counts,
        "verification_counts": funnel,
        "conversation_id": conversation.id,
        "message_id": message_id,
    }


async def _no_candidates_response(
    user_message: str, constraints: ConstraintSet, record: RequestRecord, language: str
) -> _V2Response:
    """The empty-handed reply: a real responder call in no-candidates mode fed the
    cause facts, with the fixed templates surviving only when that call fails."""
    funnel = record.funnel
    # Whichever zero path arrived here delivers no track and stops its timings
    # early. Marked once, at the frame all of them pass. A zero-delivery turn we
    # caused is also an error row tagged with the stage that broke, so a run's
    # outages are countable; a genuinely empty pool stays ok and degraded.
    record.degraded = True
    facts = no_candidate_facts(constraints, funnel)
    cause = technical_cause(constraints, funnel)
    our_failure = cause is not None
    if cause is not None:
        record.outcome = "error"
        record.error = cause
    try:
        # The responder runs twice in one turn when repair drops every pick, so
        # the substage split names each call by its mode under one stage total.
        with record.stage("responder"), record.substage("responder", "no_candidates"):
            summary = await responder.respond_no_candidates(
                user_message,
                facts,
                technical_failure=our_failure,
                record=record,
                language=language,
            )
        return _V2Response(picks=[], summary=summary, counts={"delivered": 0})
    except responder.ResponderFailure as exc:
        logger.warning("v2 responder no-candidates fallback: %s", exc)
        # The copy above is prompt input; this one the listener reads directly,
        # so it is rendered in their language.
        facts = no_candidate_facts(constraints, funnel, language)
        descriptor = request_descriptor(constraints, language)
        if our_failure:
            # Our failure, not a bad request: asking the listener to broaden
            # here would blame them for our outage.
            summary = " ".join([
                text("fallback_technical", language).format(descriptor=descriptor),
                *facts,
                text("fallback_technical_retry", language),
            ])
        else:
            summary = " ".join([
                text("fallback_no_match", language).format(descriptor=descriptor),
                *facts,
                text("fallback_no_match_broaden", language),
            ])
        return _V2Response(
            picks=[],
            summary=summary,
            counts={"delivered": 0, "responder_fallback": 1},
        )


async def _respond_v2(
    user_message: str,
    plan: PlanDecision,
    constraints: ConstraintSet,
    pool: list[CandidateTrack],
    limit: int,
    *,
    gate_batch: Sequence[CandidateTrack],
    record: RequestRecord,
    language: str,
) -> _V2Response:
    """Shortage classification, responder call and pick repair. Never pads
    off-intent or relaxes gates: shortage ships honestly, delivered <= ranked."""
    funnel = record.funnel
    ranked = funnel.get("ranked", 0)
    k_deliver = k_deliver_for(limit)
    gates = constraints.gates

    if ranked == 0:
        return await _no_candidates_response(user_message, constraints, record, language)

    counts: dict[str, int] = {}
    shortage: ShortageFacts | None = None
    if ranked < k_deliver:
        # Deliver all ranked; the shortage travels as a mandatory prompt
        # instruction. Keyed to k_deliver, since a lower route limit is no shortage.
        shortage = ShortageFacts(found=ranked, facts=shortage_facts(constraints, funnel))
    elif ranked < _TOPUP_TRIGGER:
        if get_settings().TOPUP_LANE_ENABLED:
            logger.warning(
                "TOPUP_LANE_ENABLED is on but the top-up lane is not "
                "implemented yet; proceeding without top-up"
            )
        else:
            counts["topup_skipped_disabled"] = 1

    summary: str | None
    try:
        # The responder runs twice in one turn when repair drops every pick, so
        # the substage split names each call by its mode under one stage total.
        with record.stage("responder"), record.substage("responder", "recommend"):
            payload = await responder.respond(
                user_message,
                plan.flags,
                constraints.grounding,
                pool,
                k_deliver,
                focus_artist=gates.focus_artist,
                novelty=constraints.novelty_framing,
                profile=constraints.responder,
                shortage=shortage,
                record=record,
                language=language,
            )
        raw_picks = payload.get("picks")
        # Non-blank by the responder's acceptance contract; a blank one raises
        # the ResponderFailure below instead.
        summary = payload["message"]
    except responder.ResponderFailure as exc:
        logger.warning("v2 responder fallback: %s", exc)
        raw_picks = []
        summary = None
        counts["responder_fallback"] = 1
        # Picks still ship, but every one is a backfill with a templated
        # justification, and the message is a template too.
        record.degraded = True

    with record.stage("output_validation"):
        repair = repair_picks(
            raw_picks,
            pool,
            gates,
            limit,
            gate_batch=gate_batch,
            language=language,
            core_context=constraints.ranker_context,
            novelty=constraints.ranker.novelty,
            genre_targets=constraints.ranker.target_genres,
            resolved_seed_labels=_resolved_seed_labels(constraints),
        )
    counts.update(repair.counts)
    if not repair.picks:
        # Validation rejected every ranked track and no backfill is left, so the
        # responder's message would announce recommendations we are not making.
        funnel["validation_dropped_all"] = 1
        # Nothing of that answer ships, so its credit goes with it.
        record.discard_served("responder")
        logger.warning(
            "[recommend-v2] output validation repair delivered nothing out of %d "
            "ranked candidate(s); answering through the no-candidates path", ranked,
        )
        empty = await _no_candidates_response(user_message, constraints, record, language)
        # Summed, not overwritten: both responder calls can degrade in one turn
        # and each activation is its own event. `delivered` is zero on both.
        for key, value in empty.counts.items():
            counts[key] = counts.get(key, 0) + value
        return _V2Response(picks=[], summary=empty.summary, counts=counts)
    if summary is None:
        # Deterministic fallback, parameterized from the request; the templated
        # shortage sentence survives only here.
        summary = text("fallback_delivered", language).format(
            delivered=repair.counts["delivered"],
            descriptor=request_descriptor(constraints, language),
        )
        extra = shortage_sentence(
            delivered=repair.counts["delivered"],
            ranked=ranked,
            k_deliver=k_deliver,
            language=language,
        )
        if extra:
            summary += f" {extra}"

    counts.update(_warning_counts(repair.picks, constraints, record))
    return _V2Response(picks=repair.picks, summary=summary, counts=counts)


def _warning_counts(
    picks: list[RepairedPick], constraints: ConstraintSet, record: RequestRecord
) -> dict[str, int]:
    """Warn-level delivery telemetry: novelty overlap and unverified claims.
    Never drops a pick."""
    counts: dict[str, int] = {}
    if constraints.ranker.novelty and picks and constraints.ranker_context.profile_genres:
        profile = set(constraints.ranker_context.profile_genres)
        overlapping = sum(
            1
            for pick in picks
            if any_overlap(set(genre_vector(pick.candidate)), profile)
        )
        # Keep the raw pair the warn threshold below reduces to a flag: the
        # metric covers every novelty turn, not only those crossing 50%.
        record.profile_genre_overlap = ProfileGenreOverlap(
            overlapping=overlapping, delivered=len(picks)
        )
        if overlapping * 2 > len(picks):
            logger.warning(
                "[recommend-v2] novelty overlap: %d/%d delivered picks overlap "
                "profile genres (warn threshold 50%%)",
                overlapping,
                len(picks),
            )
            counts["novelty_overlap_warning"] = 1
    claims = _unverified_claim_count(picks, constraints.gates)
    if claims:
        logger.warning(
            "[recommend-v2] %d justification(s) claim an exclusive-gate term "
            "on unverified picks",
            claims,
        )
        counts["unverified_claim_warning"] = claims
    return counts


def _unverified_claim_count(picks: list[RepairedPick], gates) -> int:
    """Count justifications naming an exclusive-gate term on an unverified pick.
    Whole-word only: "pop" would otherwise match inside "popular"."""
    count = 0
    for pick in picks:
        justification = pick.justification.lower()
        roles = pick.candidate.roles
        genre_claim = (
            UNVERIFIED_GENRE in roles
            and gates.genre_gate is not None
            and any(
                re.search(rf"\b{re.escape(term.lower())}\b", justification)
                for term in gates.genre_gate
            )
        )
        country_claim = (
            UNVERIFIED_COUNTRY in roles
            and gates.country_gate is not None
            and any(
                re.search(rf"\b{re.escape(code.lower())}\b", justification)
                for code in gates.country_gate
            )
        )
        if genre_claim or country_claim:
            count += 1
    return count


# Enrichment's last-resort fallbacks, used only when nothing upstream in the
# cascade had the field.
_WEAK_PROVENANCE_SOURCES = frozenset({"itunes", "catalog"})


def _weak_provenance_count(picks: list[RepairedPick]) -> int:
    """How many delivered picks leaned on a last-resort fallback for at least
    one field, rather than a curated source."""
    return sum(
        1
        for pick in picks
        if any(
            source in _WEAK_PROVENANCE_SOURCES
            for source in pick.candidate.provenance.values()
        )
    )


def _delivered_track(
    pick: RepairedPick,
    core_artists: set[str],
    persisted_history_artists: set[str] | None,
    profile_genres: set[str],
) -> DeliveredTrack:
    """One per-track telemetry row, built in `_deliver_v2` — the last frame holding
    the ranking and enrichment evidence the response shapes drop."""
    candidate = pick.candidate
    artist_key = normalize_dedup_key(candidate.artist)
    genres = genre_vector(candidate)
    return DeliveredTrack(
        artist=candidate.artist,
        title=candidate.title,
        artist_key=artist_key,
        source=candidate.source,
        provenance=dict(candidate.provenance),
        roles=list(candidate.roles),
        score_band=candidate.score_band,
        rank_score=candidate.rank_score,
        genres=genres,
        country=candidate.country,
        release_year=candidate.release_year,
        has_preview=bool(candidate.preview_url),
        validation_backfill=VALIDATION_BACKFILL in candidate.roles,
        justification=pick.justification,
        spotify_popularity=candidate.spotify_popularity,
        profile_genre_overlap=(
            bool(profile_genres) and any_overlap(set(genres), profile_genres)
        ),
        artist_in_profile=artist_key in core_artists,
        # None when no persisted-history read ran this turn.
        artist_in_known_history=(
            None
            if persisted_history_artists is None
            else artist_key in persisted_history_artists
        ),
        artist_id=candidate.artist_id,
    )


def _pool_track(candidate: CandidateTrack, *, delivered: bool) -> PoolTrack:
    """One candidate-pool row per candidate the ranker ranked, delivered or not.
    `nb_fan` is only inline when a runtime path already held it."""
    return PoolTrack(
        artist=candidate.artist,
        title=candidate.title,
        artist_key=normalize_dedup_key(candidate.artist),
        source=candidate.source,
        rank_score=candidate.rank_score,
        score_band=candidate.score_band,
        spotify_popularity=candidate.spotify_popularity,
        nb_fan=candidate.nb_fan,
        delivered=delivered,
        artist_id=candidate.artist_id,
    )


def _add_role(candidate: CandidateTrack, role: str) -> None:
    if role not in candidate.roles:
        candidate.roles.append(role)


def _resolved_seed_evidence(
    constraints: ConstraintSet,
) -> list[tuple[str, set[str]]]:
    evidence: list[tuple[str, set[str]]] = []
    for artist in constraints.grounding.seed_artists:
        if artist.resolved:
            evidence.append(
                (
                    artist.name,
                    {
                        value.strip().lower()
                        for value in (*artist.genres, *artist.tags)
                        if value.strip()
                    },
                )
            )
    for song in constraints.grounding.seed_songs:
        if song.resolved:
            label = song.canonical_title or song.query_title
            if song.artist_name:
                label += f" by {song.artist_name}"
            evidence.append(
                (
                    label,
                    {value.strip().lower() for value in song.tag_vector if value.strip()},
                )
            )
    return evidence


def _resolved_seed_labels(constraints: ConstraintSet) -> set[str]:
    labels = {
        artist.name
        for artist in constraints.grounding.seed_artists
        if artist.resolved
    }
    for song in constraints.grounding.seed_songs:
        if not song.resolved:
            continue
        label = song.canonical_title or song.query_title
        if song.artist_name:
            label += f" by {song.artist_name}"
        labels.add(label)
    return labels


def _stamp_responder_roles(
    candidates: list[CandidateTrack], constraints: ConstraintSet
) -> None:
    """Role stamping the gates cannot do, never seeing the grounding. Unresolved
    seeds and candidates with no genre overlap get no role at all."""
    if constraints.gates.focus_artist is not None:
        if constraints.gates.focus_artist.resolved:
            for candidate in candidates:
                _add_role(candidate, MORE_BY_ARTIST)
        return
    seeds = _resolved_seed_evidence(constraints)
    if not seeds:
        return
    for candidate in candidates:
        vector = set(genre_vector(candidate))
        for label, evidence in seeds:
            if evidence and any_overlap(vector, evidence):
                _add_role(candidate, seed_neighbor(label))


def _filter_blocked(
    candidates: list[CandidateTrack],
    blocklist: set[tuple[str, str]],
) -> tuple[list[CandidateTrack], int]:
    """Drop candidates whose canonical key is on the memory blocklist, returning
    (kept, dropped_count). The membership test widens across scripts."""
    if not blocklist:
        return candidates, 0

    blocked = TrackAliasIndex(
        blocklist, probes=((cand.artist, cand.title) for cand in candidates)
    )
    kept: list[CandidateTrack] = []
    dropped = 0
    for cand in candidates:
        if (cand.artist, cand.title) in blocked:
            dropped += 1
            continue
        kept.append(cand)
    return kept, dropped


def _clamp_limit(limit: int | None) -> int:
    if limit is None:
        return _DEFAULT_LIMIT
    try:
        value = int(limit)
    except (TypeError, ValueError):
        return _DEFAULT_LIMIT
    if value < _LIMIT_MIN or value > _LIMIT_MAX:
        return _DEFAULT_LIMIT
    return value


def _candidate_to_item(cand: CandidateTrack, reason: str) -> dict:
    return {
        "id": cand.id,
        "title": cand.title,
        "artist": cand.artist,
        "album": cand.album,
        "cover_url": cand.cover_url,
        "preview_url": cand.preview_url,
        "external_url": cand.external_url,
        "source": cand.source,
        "source_id": cand.source_id,
        "genres": list(cand.genres),
        "styles": list(cand.styles),
        "tags": list(cand.tags),
        "instruments": list(cand.instruments),
        "country": cand.country,
        "bpm": cand.bpm,
        "reason": reason,
    }


def _candidate_to_recommendation(cand: CandidateTrack, reason: str) -> dict:
    """Shape MemoryService.save_recommendations persists as a Recommendation row."""
    return {
        "source": cand.source,
        "source_id": cand.source_id,
        "title": cand.title,
        "artist": cand.artist,
        "album": cand.album,
        "cover_url": cand.cover_url,
        "preview_url": cand.preview_url,
        # external_url is NOT NULL on the row; catalog searches may omit it.
        "external_url": cand.external_url or "",
        "explanation": reason,
        # Plain genres plus the full vector, tags included, so a tag-driven
        # exposure reaches the genre axis the ranker probes.
        "genres": [*cand.genres, *genre_vector(cand)],
    }
