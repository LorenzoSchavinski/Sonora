from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import enrichment_cascade
from app.catalog.alias_index import TrackAliasIndex
from app.catalog.enrichment_v2 import enrich_candidates
from app.catalog.mb_lookup import MusicBrainzUnavailable
from app.catalog.search.candidate import CandidateTrack
from app.catalog.search.deezer_search import search_deezer
from app.catalog.search.itunes_search import search_itunes
from app.catalog.search.spotify_search import search_spotify
from app.catalog.search.youtube_search import search_youtube
from app.catalog.text_normalize import normalize_dedup_key
from app.config import get_settings
from app.llm import get_llm_provider
from app.llm.base import extract_json_object
from app.llm.fallback_telemetry import fallback_counts
from app.llm.prompts.query_prompt import build_query_prompt
from app.llm.prompts.recommendation_prompt import build_recommendation_prompt
from app.llm.prompts.responder_prompt import ShortageFacts
from app.models.profile import UserProfile
from app.services import ranker_v2, responder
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
from app.services.constraints.model import ResolvedArtist
from app.services.dedup import dedup_and_merge
from app.services.fuzzy_genre import any_overlap
from app.services.gates import apply_gates, genre_vector
from app.services.memory_service import MemoryService
from app.services.output_validation import (
    RepairedPick,
    k_deliver_for,
    repair_picks,
    shortage_sentence,
)
from app.services.planner import PlanDecision
from app.services.proposer import ProposalBatch, ProposerFailure, propose_tracks
from app.services.ranker import rank_candidates
from app.services.request_telemetry import (
    DeliveredTrack,
    NoveltyOverlap,
    RequestRecord,
    persisting,
)


class QueryGenerationError(Exception):
    pass


logger = logging.getLogger(__name__)


_PER_PROVIDER_LIMIT = 10
_ENRICH_CAP = 100
_ENRICH_CONCURRENCY = 10
_LLM_TOP_K = 25
_DEFAULT_LIMIT = 5
_LIMIT_MIN = 1
_LIMIT_MAX = 10
_DEFAULT_SUMMARY = "Tracks selected from your profile."
_DEFAULT_REASON = "Selected from your profile."
# §12 band boundary [TUNE]: below this the top-up lane would fire (OWNER-6:
# lane deferred; TOPUP_LANE_ENABLED gates the eventual build).
_TOPUP_TRIGGER = 12
_MAX_QUERIES = 8
_KNOWN_PROVIDERS = ("deezer", "itunes", "youtube", "spotify")
# §15 funnel key prefix for the more_by discography fallback, completed with
# the serving source ("lastfm" | "deezer"). One key per source rather than a
# flag: the funnel is int-valued, and which catalog answered is the part worth
# reading back.
_DISCOGRAPHY_FALLBACK_PREFIX = "discography_fallback_"
# §15 count of non-MB catalogs that ANSWERED about a more_by artist, held tracks
# or not. The prefix above says which one served; this says how many were asked
# at all, which is the difference between "they hold nothing for that artist"
# and "nobody was ever asked" (§12, `_focus_cause`).
_DISCOGRAPHY_LISTED = "discography_listed"


def _provider_order() -> list[str]:
    raw = get_settings().CATALOG_PROVIDERS or ""
    return [
        provider
        for provider in (part.strip().lower() for part in raw.split(","))
        if provider in _KNOWN_PROVIDERS
    ]


def _source_counts(candidates: list[CandidateTrack]) -> dict[str, int]:
    return dict(Counter(candidate.source for candidate in candidates))


def _verification_counts(
    proposed_count: int, verification: VerificationBatch
) -> dict[str, int]:
    counts = verification.counts
    return {
        "proposed": proposed_count,
        "strict_resolved": counts.strict_resolved,
        # Distinct tracks the verifier delivered. `strict_resolved` counts
        # PROPOSALS it matched, so two spellings of one track count twice there
        # and once here; the batch is already deduped (TrackAliasIndex), so its
        # length is the only per-track number downstream may quote.
        "verified_unique": len(verification.candidates),
        "ambiguous": counts.ambiguous,
        "hallucinated": counts.hallucinated,
        "dropped_no_preview": counts.dropped_no_preview,
        "dropped_invalid_source_id": counts.dropped_invalid_source_id,
        "search_error": counts.search_error,
    }


def _proposer_drop_counts(batch: ProposalBatch) -> dict[str, int]:
    """§15 funnel for what the proposal source offered before cleaning — the
    model's own list, or the focus artist's discography on the more_by branch.
    Zeros stay out (omit-when-zero, as with the degraded keys), so a clean run
    adds nothing; `proposer_raw` present alongside `proposed == 0` is exactly
    the cleaned-to-nothing case the §12 cause line has to name."""
    if not batch.blocklisted and not batch.malformed:
        # Nothing was dropped on the way out, so `proposer_raw` would just
        # restate `proposed` — the clean-run case the docstring promises adds
        # nothing to the funnel.
        return {}
    counts = {
        "proposer_raw": batch.raw_count,
        "proposer_blocklisted": batch.blocklisted,
        "proposer_malformed": batch.malformed,
    }
    return {key: value for key, value in counts.items() if value}


def _proposer_failure_counts() -> dict[str, int]:
    """§15 funnel for the §14 proposer-degradation path: every pipeline stage
    is zero because none of them ran, and `proposer_failed` records why —
    without it the funnel is indistinguishable from a model that answered
    with an empty list."""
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
    profile: UserProfile,
    message: str | None,
    limit: int | None,
    session_id: str,
    db: AsyncSession,
    plan: PlanDecision | None = None,
    constraints: ConstraintSet | None = None,
    record: RequestRecord | None = None,
) -> dict:
    # §15: the caller that keeps a record (the route, the measurement harness)
    # also owns the planner and constraint-builder stage timings, which happen
    # before this call, and owns the emission. One is built here regardless
    # because the funnel lives on it.
    if record is None:
        record = RequestRecord()
    taste_features = _parse_taste_features(profile.taste_features)
    final_limit = _clamp_limit(limit)
    profile_text = (profile.profile_text or profile.display_text or "").strip()
    source_counts: dict[str, int] = {}

    memory = MemoryService(db)
    # The user message (when any) was already persisted by planner.plan, which
    # reads the conversation context first (spec §3 ordering) — never here, so
    # it is saved exactly once.

    if plan is None or constraints is None:
        blocklist = await memory.active_blocklist(session_id)
        recent_labels = await memory.recent_recommendation_labels(session_id)
        llm = get_llm_provider()
        queries = await _generate_queries(
            llm, message, profile_text, taste_features, recent_labels
        )
        flat_candidates, source_counts = await _fan_out_searches(queries)
        flat_candidates = [
            candidate
            for candidate in flat_candidates
            if isinstance(candidate.source_id, str) and candidate.source_id.strip()
        ]
        for candidate in flat_candidates:
            if isinstance(candidate.primary_artist, str):
                primary_artist = candidate.primary_artist.strip()
                if primary_artist:
                    candidate.artist = primary_artist
    else:
        funnel = record.funnel
        proposer_counts: dict[str, int] = {}
        if constraints.gates.focus_artist is not None:
            focus = constraints.gates.focus_artist
            try:
                # §7's no-repeat rule applies to the discography before the
                # sample is drawn, so repeated "more by X" turns rotate through
                # the artist's catalog instead of re-drawing a fixed sample.
                with record.stage("proposer"):
                    sample = await more_by_artist_proposals(
                        focus,
                        session_id,
                        constraints.proposer.desired_count,
                        blocklist=constraints.proposer.active_blocklist,
                        degraded=constraints.degraded,
                    )
            except MusicBrainzUnavailable as exc:
                # The discography query never ran, so the empty proposal list
                # says nothing about the artist's catalog. Flagging the
                # reference keeps §12's more_by cause on its technical branch
                # instead of inventing an artist with no recordings.
                logger.warning("[recommend-v2] discography lookup failed: %s", exc)
                focus.lookup_failed = True
                constraints.degraded.append("mb_unavailable")
                proposals = []
            else:
                proposals = sample.tracks
                proposer_counts = _proposer_drop_counts(sample)
                if sample.listed_by:
                    # §15: the catalogs that answered about this artist. Written
                    # even when none of them held anything — that is exactly the
                    # case §12 must not report as a catalog nobody read.
                    proposer_counts[_DISCOGRAPHY_LISTED] = len(sample.listed_by)
                if sample.fallback_source is not None:
                    # §15: MB holds no entry for this artist and a non-MB source
                    # listed them instead. The narrower of the two markers — this
                    # one names the catalog a claim about these tracks may speak
                    # for (`_discography_fallback_served`), the one above only
                    # says who answered.
                    proposer_counts[
                        _DISCOGRAPHY_FALLBACK_PREFIX + sample.fallback_source
                    ] = 1
                    # That listing is proof the reference names a real artist,
                    # which MB's miss alone could not settle. The turn is
                    # grounded on it for §12's purposes — the not-found line
                    # would be false behind a catalog that just named tracks.
                    focus.resolved = True
                if sample.fallback_unavailable:
                    # §15/§12: a source that never answered, so an empty listing
                    # here is a gap in our reach and not in the artist's
                    # catalog. Deliberately NOT under _DISCOGRAPHY_FALLBACK_PREFIX,
                    # whose keys mean "a listing was served".
                    proposer_counts["discography_unavailable"] = 1
        else:
            try:
                with record.stage("proposer"):
                    batch = await propose_tracks(plan, constraints, record)
            except ProposerFailure as exc:
                # §14 proposer degradation: the LLM never produced a usable
                # list, so there is nothing to verify. Reporting this as
                # `proposed = 0` would let the cause builder blame the
                # request; `proposer_failed` keeps it a technical failure.
                logger.warning("[recommend-v2] proposer failed: %s", exc)
                funnel.update(_proposer_failure_counts())
                return await _finish_v2(
                    message or "", plan, constraints, [], final_limit,
                    source_counts, memory, session_id, db, gate_batch=[], record=record,
                )
            proposals = batch.tracks
            proposer_counts = _proposer_drop_counts(batch)
        with record.stage("verification"):
            verification = await verify_proposals(
                proposals,
                _provider_order(),
                per_name_limit=5,
                record=record,
            )
        flat_candidates = verification.candidates
        funnel.update(_verification_counts(len(proposals), verification))
        funnel.update(proposer_counts)
        source_counts = _source_counts(flat_candidates)
        if not flat_candidates:
            # §12 ranked=0, zero-verified path: the funnel still reports every
            # downstream stage (all zero) and the reply is a real responder
            # call in no-candidates mode (OWNER-8), not a fixed template.
            funnel["post_seen_filter"] = 0
            funnel["post_gates"] = 0
            funnel["ranked"] = 0
            return await _finish_v2(
                message or "", plan, constraints, [], final_limit,
                source_counts, memory, session_id, db, gate_batch=[], record=record,
            )

    if plan is None or constraints is None:
        deduped = dedup_and_merge(flat_candidates, profile.preferred_catalog)
        deduped, dropped = _filter_blocked(deduped, blocklist)
        print(
            f"[recommend-filter] dropped {dropped} candidates already seen or recommended "
            f"(kept {len(deduped)})",
            flush=True,
        )
        deduped = deduped[:_ENRICH_CAP]
        await _enrich_candidates(deduped)

        ranked = rank_candidates(deduped, taste_features)

        # Dev visibility: dump every ranked candidate with its score + enrichment
        # before the top-K slice, so ranking quality (and the long tail dropped
        # before the selector LLM) is inspectable from the uvicorn console.
        total_ranked = len(ranked)
        print(
            f"[recommend-rank] {total_ranked} candidates ranked, top {_LLM_TOP_K} sent to selector",
            flush=True,
        )
        for idx, c in enumerate(ranked, start=1):
            genres = getattr(c, "genres", None) or []
            tags = getattr(c, "tags", None) or []
            instruments = getattr(c, "instruments", None) or []
            genres_str = ",".join(genres) if genres else "-"
            tags_str = ",".join(tags) if tags else "-"
            instruments_str = ",".join(instruments) if instruments else "-"
            rank_score = getattr(c, "rank_score", 0.0) or 0.0
            print(
                f"[recommend-rank] {idx}/{total_ranked} | rank={rank_score:.3f} | "
                f"{c.source}:{c.source_id} | {c.artist} — {c.title} | "
                f"genres={genres_str} | tags={tags_str} | instruments={instruments_str}",
                flush=True,
            )

        top_ranked = ranked[:_LLM_TOP_K]
    else:
        # v2 stage order (§2): verify → seen filter → enrich → gates → rank.
        # The builder already read the blocklist this turn (§10); reuse it
        # instead of a second DB read. Verifier in-batch dedups via
        # TrackAliasIndex, so dedup_and_merge is a proven no-op here and is
        # skipped.
        with record.stage("seen_filter"):
            kept, dropped_seen = _filter_blocked(
                flat_candidates, constraints.proposer.active_blocklist
            )
        funnel["post_seen_filter"] = len(kept)
        logger.info(
            "[recommend-v2] seen filter dropped %d, kept %d", dropped_seen, len(kept)
        )

        with record.stage("enrichment"):
            await enrich_candidates(kept, db, record)
        logger.info("[recommend-v2] enriched %d candidates", len(kept))
        # `kept` stays the pre-gate batch: it is the population the gates judged
        # cross-script identity against, and §13's re-assertion of those same
        # gates has to be judged against it too (see output_validation).
        with record.stage("gates"):
            gated, gate_drops = apply_gates(
                kept, constraints.gates, constraints.ranker, constraints.ranker_context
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
        # §15 funnel: `ranked` counts the full ranked list before the K_POOL
        # slice — the ranker itself never drops (diversity overflows to the
        # tail), so it always equals post_gates.
        funnel["ranked"] = len(ranked)
        logger.info(
            "[recommend-v2] %d gated candidates ranked, top %d to responder, gate drops %s",
            len(ranked),
            len(top_ranked),
            gate_drops,
        )
        logger.info("[recommend-v2] ranked %d, delivering top %d", len(ranked), len(top_ranked))
        # §13 responder evidence: seed_neighbor / more_by_artist roles are
        # stamped on the pool the responder and the repair loop will see.
        _stamp_responder_roles(top_ranked, constraints)
        return await _finish_v2(
            message or "", plan, constraints, top_ranked, final_limit,
            source_counts, memory, session_id, db, gate_batch=kept, record=record,
        )

    llm_picks, summary = await _ask_llm(
        llm, profile_text, message, top_ranked, final_limit, taste_features
    )

    selected_ids = _select_final_ids(llm_picks, top_ranked, final_limit)
    reasons = {pick["id"]: pick.get("reason") or _DEFAULT_REASON for pick in llm_picks}
    by_id = {c.id: c for c in top_ranked}

    selected = [by_id[cid] for cid in selected_ids if cid in by_id]
    items = [_candidate_to_item(c, reasons.get(c.id, _DEFAULT_REASON)) for c in selected]
    summary_text = summary or _DEFAULT_SUMMARY

    await memory.save_assistant_message(
        session_id,
        summary_text,
        [_candidate_to_recommendation(c, reasons.get(c.id, _DEFAULT_REASON)) for c in selected],
    )
    await db.commit()

    return {
        "items": items,
        "summary": summary_text,
        "source_counts": source_counts,
        # The §15 funnel is a v2-only artifact; the legacy branch has none.
        "verification_counts": None,
    }


# Static `degraded` tags the constraint builder ever appends (builder.py,
# hints.py, seed_resolution.py) — each gets its own funnel counter. Dynamic
# per-entity tags (e.g. `seed_unresolved:{name}`) fold into one combined
# `degraded_other` count instead of one key per entity.
_KNOWN_DEGRADED_TAGS = (
    "builder_timeout",
    "hints_timeout",
    "bio_timeout",
    "bio_unavailable",
    "hint_failed",
    "mb_unavailable",
    "lastfm_unavailable",
    "deezer_unavailable",
    "discography_timeout",
)


@dataclass
class _V2Response:
    """What the v2 responder stage hands the persistence tail: repaired picks,
    the user-facing summary, and its §15 funnel contributions (all int)."""
    picks: list[RepairedPick]
    summary: str
    counts: dict[str, int]


async def _finish_v2(
    user_message: str,
    plan: PlanDecision,
    constraints: ConstraintSet,
    pool: list[CandidateTrack],
    limit: int,
    source_counts: dict[str, int],
    memory: MemoryService,
    session_id: str,
    db: AsyncSession,
    *,
    gate_batch: Sequence[CandidateTrack],
    record: RequestRecord,
) -> dict:
    """v2 persistence tail shared by both §12 zero paths and the normal path:
    respond, fold the responder-stage counters into the funnel, persist, and
    fill in the §15 record's per-track rows. Emission belongs to whoever
    created the record: this frame is reachable on one planner action out of
    four, and §15 wants a row for every request.

    `gate_batch` is the population `apply_gates` judged, carried through for
    §13's re-assertion of those gates (see output_validation.repair_picks); the
    zero paths never gated anything, so theirs is empty."""
    funnel = record.funnel
    # §15: how many references the constraint builder could not look up at all
    # (MB errored). Zero is the normal case and stays out of the funnel, per
    # the omit-when-zero convention the degraded keys below follow.
    failed_lookups = _failed_lookup_count(constraints)
    if failed_lookups:
        funnel["seed_lookup_failed"] = failed_lookups
    # §15: a more_by turn whose focus artist MB confirmed it has no entry for
    # AND that no non-MB source listed either, so no discography was ever read
    # (`_focus_unlistable`). A served fallback means the artist's tracks WERE
    # listed, just not by MB, so the marker does not apply; `discography_unavailable`
    # alongside it is what separates "nobody holds them" from "nobody answered".
    # Same omit-when-zero convention.
    focus = constraints.gates.focus_artist
    if (
        focus is not None
        and _focus_unlistable(focus)
        and not _discography_fallback_served(funnel)
    ):
        funnel["focus_not_indexed"] = 1
    response = await _respond_v2(
        user_message, plan, constraints, pool, limit,
        gate_batch=gate_batch, record=record,
    )
    record.tracks = [_delivered_track(pick) for pick in response.picks]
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
    # §15: `llm_fallback_<role>` for each stage that had to reach its secondary
    # provider this turn (OWNER-13). Read after the responder call above so it
    # covers that stage too; empty on a clean turn, same omit-when-zero
    # convention as the degraded keys.
    funnel.update(fallback_counts())
    # §15 no_persist: these rows ARE the active blocklist and the exposure
    # counts the next run reads, so a campaign that wrote them would measure its
    # own drift — seen-filter drops rising monotonically, novelty rising by
    # construction. Guarded outside the stage rather than inside it: a persist
    # that never ran is not a fast persist, and §14's budget comes from exactly
    # these timings.
    if persisting(record):
        with record.stage("persist"):
            await memory.save_assistant_message(
                session_id,
                response.summary,
                [
                    _candidate_to_recommendation(pick.candidate, pick.justification)
                    for pick in response.picks
                ],
            )
            await db.commit()
    logger.info("[recommend-v2] funnel=%s", funnel)
    return {
        "items": [
            _candidate_to_item(pick.candidate, pick.justification)
            for pick in response.picks
        ],
        "summary": response.summary,
        # The POST-VERIFICATION population, per provider — not what was
        # delivered. §15's provider distribution of the delivered tracks is
        # `RequestRecord.delivered_sources`.
        "source_counts": source_counts,
        "verification_counts": funnel,
    }


async def _no_candidates_response(
    user_message: str, constraints: ConstraintSet, record: RequestRecord
) -> _V2Response:
    """§12's empty-handed reply: a real responder call in no-candidates mode fed
    the cause facts (OWNER-8), with the deterministic English templates
    surviving only when that call fails (OWNER-7).

    Two ways in — the ranked=0 bands, and a §13 repair that left nothing
    deliverable — because the listener is owed the same honest explanation
    either way, and the cause builders already tell the two apart from the
    funnel.
    """
    funnel = record.funnel
    # §15: whichever §12 zero path arrived here — nothing verified, nothing
    # ranked, the proposer down, or §13 repair rejecting every pick — the turn
    # delivers no track and its stage timings stop early. Marked once, at the
    # single frame all of them pass through.
    record.degraded = True
    facts = _no_candidate_facts(constraints, funnel)
    technical_failure = _technical_failure(constraints, funnel)
    try:
        with record.stage("responder"):
            summary = await responder.respond_no_candidates(
                user_message, facts, technical_failure=technical_failure, record=record
            )
        return _V2Response(picks=[], summary=summary, counts={"delivered": 0})
    except responder.ResponderFailure as exc:
        logger.warning("v2 responder no-candidates fallback: %s", exc)
        if technical_failure:
            # Our failure, not a bad request: asking the listener to broaden
            # here would blame them for our outage.
            summary = " ".join([
                "We hit a technical problem while working on "
                f"{_request_descriptor(constraints)}.",
                *facts,
                "Please try the same request again in a moment.",
            ])
        else:
            summary = " ".join([
                "We could not find any tracks matching "
                f"{_request_descriptor(constraints)}.",
                *facts,
                "Could you broaden or adjust the request?",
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
) -> _V2Response:
    """§12 band classification + §13 responder call + repair (OWNER-6/7/8).

    NEVER pads off-intent, relaxes gates, or switches pipelines: shortage is
    delivered honestly (delivered ≤ ranked), and the 5..11 top-up band is
    deferred behind TOPUP_LANE_ENABLED (OWNER-6). Cause facts feed the prompt;
    the deterministic English templates survive only on failure paths.
    """
    funnel = record.funnel
    ranked = funnel.get("ranked", 0)
    k_deliver = k_deliver_for(limit)
    gates = constraints.gates

    if ranked == 0:
        return await _no_candidates_response(user_message, constraints, record)

    counts: dict[str, int] = {}
    shortage: ShortageFacts | None = None
    if ranked < k_deliver:
        # §12 band 1-4: deliver all ranked; the shortage travels as a
        # mandatory prompt instruction with injected facts (OWNER-8).
        # Keyed to k_deliver, not the fixed 5: with a route limit below 5 a
        # pool of 4 still fills the request, so claiming a shortage would be
        # false. Same predicate as the fallback path's `shortage_sentence`.
        shortage = ShortageFacts(found=ranked, facts=_shortage_facts(constraints, funnel))
    elif ranked < _TOPUP_TRIGGER:
        if get_settings().TOPUP_LANE_ENABLED:
            logger.warning(
                "TOPUP_LANE_ENABLED is on but the §12 top-up lane is not "
                "implemented yet (OWNER-6); proceeding without top-up"
            )
        else:
            counts["topup_skipped_disabled"] = 1

    summary: str | None
    try:
        with record.stage("responder"):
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
        # §15: the picks still ship, but every one of them is a §13 backfill
        # with a templated justification and the message is a template too.
        record.degraded = True

    with record.stage("output_validation"):
        repair = repair_picks(raw_picks, pool, gates, limit, gate_batch=gate_batch)
    counts.update(repair.counts)
    if not repair.picks:
        # §13 rejected every ranked track — the focus identity test and the
        # gate re-assertion have no backfill left to fall through to. Keeping
        # the responder's message would announce recommendations we are not
        # making, so the turn re-enters the honest no-candidates path. The
        # marker goes into `funnel` because that is where the cause builders
        # read it, and it is the same dict §15 is assembled in.
        funnel["validation_dropped_all"] = 1
        # Nothing of that answer ships — not a pick, and not its message — so
        # the §15 credit for it goes with it. The no-candidates call below
        # re-stamps whoever answers that one, or leaves the role uncredited.
        record.discard_served("responder")
        logger.warning(
            "[recommend-v2] §13 repair delivered nothing out of %d ranked "
            "candidate(s); answering through the no-candidates path", ranked,
        )
        empty = await _no_candidates_response(user_message, constraints, record)
        # Summed, not overwritten: both responder calls can degrade in one turn
        # and each activation is its own event. `delivered` is zero on both.
        for key, value in empty.counts.items():
            counts[key] = counts.get(key, 0) + value
        return _V2Response(picks=[], summary=empty.summary, counts=counts)
    if summary is None:
        # Deterministic English fallback (OWNER-7), parameterized from the
        # request; §13's shortage sentence survives only here (OWNER-8).
        summary = (
            f"We found {repair.counts['delivered']} verified track(s) matching "
            f"{_request_descriptor(constraints)}."
        )
        extra = shortage_sentence(
            delivered=repair.counts["delivered"], ranked=ranked, k_deliver=k_deliver
        )
        if extra:
            summary += f" {extra}"

    counts.update(_warning_counts(repair.picks, constraints, record))
    return _V2Response(picks=repair.picks, summary=summary, counts=counts)


def _request_descriptor(constraints: ConstraintSet) -> str:
    """A short English clause naming what was searched — parameterized from
    the ConstraintSet, nothing genre-, market- or language-hardcoded (OWNER-7)."""
    gates = constraints.gates
    if gates.focus_artist is not None:
        return f"more tracks by {gates.focus_artist.name}"
    grounding = constraints.grounding
    seeds = [artist.name for artist in grounding.seed_artists]
    seeds += [song.canonical_title or song.query_title for song in grounding.seed_songs]
    if seeds:
        return f"music similar to {', '.join(seeds)}"
    if constraints.ranker.target_genres:
        return f"{', '.join(constraints.ranker.target_genres)} tracks"
    if constraints.ranker.target_countries:
        return f"tracks from {', '.join(constraints.ranker.target_countries)}"
    return "your request"


def _constraint_facts(constraints: ConstraintSet) -> list[str]:
    """English lines naming the binding constraints (OWNER-8 prompt input)."""
    ranker = constraints.ranker
    facts: list[str] = []
    if ranker.target_genres:
        scope = "exclusively" if ranker.exclusive_genres else "preferably"
        facts.append(f"Requested genres ({scope}): {', '.join(ranker.target_genres)}.")
    if ranker.target_countries:
        scope = "exclusively" if ranker.exclusive_countries else "preferably"
        facts.append(
            f"Requested artist countries ({scope}): {', '.join(ranker.target_countries)}."
        )
    if constraints.gates.exclude_genres:
        facts.append(f"Excluded genres: {', '.join(constraints.gates.exclude_genres)}.")
    return facts


def _verification_outage(funnel: dict[str, int]) -> bool:
    """True when EVERY proposal's catalog lookup errored out: the verifier
    counts `search_error` only for a proposal no provider answered at all, so
    `search_error == proposed` means the catalogs were unreachable, not that
    the tracks do not exist. A partial outage (some proposals searched fine
    and simply found nothing) stays below this bar and keeps the normal
    shortage causes."""
    proposed = funnel.get("proposed", 0)
    return proposed > 0 and funnel.get("search_error", 0) == proposed


@dataclass(frozen=True)
class _UnresolvedReference:
    """One planner reference the constraint builder could not canonicalize.

    Typed on purpose: a flat list of display names cannot say whether "Björk"
    was the SONG whose lookup failed or the ARTIST that genuinely is not in our
    data, so the two used to borrow each other's cause line.
    """
    kind: str            # "artist" | "song" — rendered, so the listener sees which
    name: str            # the planner's own string for this reference
    lookup_failed: bool  # never looked up, as opposed to looked up and missing


def _unresolved_references(constraints: ConstraintSet) -> list[_UnresolvedReference]:
    """Every seed reference that did not resolve. The focus artist is not one
    of these: §5.10 skips seed resolution on the more_by branch, and its own
    dead-end cause (`_focus_cause`) already speaks for it."""
    grounding = constraints.grounding
    return [
        *(
            _UnresolvedReference("artist", artist.query, artist.lookup_failed)
            for artist in grounding.seed_artists
            if not artist.resolved
        ),
        *(
            _UnresolvedReference("song", song.query_title, song.lookup_failed)
            for song in grounding.seed_songs
            if not song.resolved
        ),
    ]


def _failed_lookup_count(constraints: ConstraintSet) -> int:
    """How many references never got an answer — the MB query errored, or the
    builder's deadline cancelled it (`lookup_failed`). They must never be
    reported to the listener as unknown: the lookup did not happen, the artist
    is not missing."""
    count = sum(
        1 for reference in _unresolved_references(constraints) if reference.lookup_failed
    )
    focus = constraints.gates.focus_artist
    if focus is not None and focus.lookup_failed:
        count += 1
    return count


def _resolution_outage(constraints: ConstraintSet) -> bool:
    """True when the empty pool traces back to MB being unavailable or too slow
    rather than to a request nothing matches: the focus artist could not be
    looked up at all, or no seed reference resolved and at least one of them
    never got an answer. A failed lookup alongside a resolved seed still leaves the
    request grounded and genuinely searched, so that stays a normal shortage —
    the failed reference gets a truthful fact line either way, but only a
    request we never managed to ground earns the technical reply mode."""
    focus = constraints.gates.focus_artist
    if focus is not None:
        return focus.lookup_failed
    references = [*constraints.grounding.seed_artists, *constraints.grounding.seed_songs]
    return not any(reference.resolved for reference in references) and any(
        reference.lookup_failed for reference in references
    )


def _dropped_match_reasons(funnel: dict[str, int]) -> list[str]:
    """English fragments for catalog matches the verifier discarded as
    undeliverable (§8): counted per reason, so the reply can name them."""
    reasons: list[str] = []
    no_preview = funnel.get("dropped_no_preview", 0)
    if no_preview:
        reasons.append(f"{no_preview} had no playable link or preview")
    invalid_id = funnel.get("dropped_invalid_source_id", 0)
    if invalid_id:
        reasons.append(f"{invalid_id} had no usable catalog id")
    return reasons


def _usable_matches(funnel: dict[str, int]) -> int:
    """Distinct tracks that reached the seen filter. `strict_resolved` is a
    per-PROPOSAL count that also includes the matches the verifier then
    discarded for a missing preview/link or source id, so it overstates this
    twice: subtracting the drops still counts two proposals naming one track as
    two tracks. `verified_unique` is the verifier's own post-dedup delivery."""
    return funnel.get("verified_unique", 0)


def _technical_failure(constraints: ConstraintSet, funnel: dict[str, int]) -> bool:
    """Whether the empty pool is our fault (MB down, proposer down, the non-MB
    discography sources unreachable, catalogs unreachable) rather than a genuine
    absence of matching music. Drives both the responder mode and the cause
    line. The discography term is qualified by `_discography_fallback_served`:
    an outage on one source while another listed the artist cost the turn
    nothing."""
    return (
        _resolution_outage(constraints)
        or bool(funnel.get("proposer_failed"))
        or (
            bool(funnel.get("discography_unavailable"))
            and not _discography_fallback_served(funnel)
        )
        or _verification_outage(funnel)
    )


def _focus_unlistable(focus: ResolvedArtist) -> bool:
    """MusicBrainz confirmed it holds no entry for the focus artist, so it
    cannot list a discography for them at all and the turn depends entirely on
    artist_discography's non-MB fallback; what that fallback did is two further
    questions — whether it served tracks (`_discography_fallback_served`) and
    whether it answered at all (`_discography_answered`) — and only a fallback
    that did neither means the catalog was never listed."""
    return focus.mb_absent


def _discography_fallback_served(funnel: dict[str, int]) -> bool:
    """Whether a non-MB source listed the focus artist's tracks this turn.

    Reads the marker the more_by branch writes from `ProposalBatch.fallback_source`.
    True only alongside `_focus_unlistable` — MB-resolved artists never use the
    fallback — and it is what keeps the "never listed" reporting off a turn
    where a listing did run, just not MusicBrainz's.
    """
    return any(key.startswith(_DISCOGRAPHY_FALLBACK_PREFIX) for key in funnel)


def _discography_answered(funnel: dict[str, int]) -> bool:
    """Whether the whole non-MB chain answered about the focus artist — every
    configured catalog was asked and none of them failed.

    A narrower question than `_discography_fallback_served`, and a different one:
    that asks which catalog a claim may speak for, this asks whether an empty
    listing is a fact about the ARTIST at all. Only a chain that answered in
    full earns "those catalogs hold nothing for them"; one source down leaves
    the emptiness unestablished (`_discography_partly_answered`).
    """
    return funnel.get(_DISCOGRAPHY_LISTED, 0) > 0 and not funnel.get(
        "discography_unavailable"
    )


def _discography_partly_answered(funnel: dict[str, int]) -> bool:
    """Whether the non-MB chain half-answered: at least one catalog answered
    about the focus artist and at least one never did.

    The state between `_discography_answered` and a chain that established
    nothing, and neither of their lines is true in it. "They hold nothing for
    that artist" speaks for a catalog that never spoke; "their catalog was never
    checked" denies the one that did. What is left is the honest answer — one
    catalog holds nothing, another could not be reached, so the emptiness is
    unestablished — and `_focus_cause` says exactly that.
    """
    return funnel.get(_DISCOGRAPHY_LISTED, 0) > 0 and bool(
        funnel.get("discography_unavailable")
    )


def _focus_cause(focus: ResolvedArtist, funnel: dict[str, int]) -> str:
    """§12 more_by dead-end discriminator — each cause its own English fact
    line for the prompt (or the fallback template). The technical branches come
    first at every stage: a failed MB lookup is not an unknown artist, and
    blaming the request when no lookup ever reached a provider — or when the
    matches we did get were discarded as undeliverable — would be a fabricated
    cause.

    Four states of the non-MB chain split the lines that speak about the
    artist's catalog, and each has its own wording: it served tracks
    (`fallback_served`), it answered in full and held nothing (`answered` — the
    emptiness is then a fact about the artist and may be stated as one), it
    half-answered (`partly_answered` — one catalog empty, one unreachable, so
    the emptiness stays unestablished), or it established nothing at all, which
    is the only state the never-checked and never-listed lines belong to.

    Track counts quoted to the listener are `verified_unique` (see
    `_usable_matches`); the drop lines quote no match count at all, because they
    only fire when that number is zero. Everything else counted here is in
    PROPOSAL units — sampled recordings and the verifier's per-proposal drop
    reasons — so no line mixes the two. `proposer_blocklisted` is in a third
    unit (discography recordings) and is only ever tested, never quoted."""
    proposed = funnel.get("proposed", 0)
    fallback_served = _discography_fallback_served(funnel)
    answered = _discography_answered(funnel)
    partly_answered = _discography_partly_answered(funnel)
    if focus.lookup_failed and not fallback_served:
        # Qualified exactly as the `discography_unavailable` branch below is: a
        # non-MB source that listed this artist did check a catalog, so the
        # never-checked claim would be false behind it. Everything the
        # qualification lets through is a line about the listing that ran; the
        # not-indexed and no-recordings lines stay unreachable while MB is the
        # side that failed, since both are themselves gated on no listing having
        # run (`_focus_unlistable`, and a served fallback implying recordings).
        if answered:
            # The catalogs served no tracks, but they were asked and they
            # answered, so their emptiness is a fact about the artist and may be
            # stated. Only MB's side of the turn is still unknown. "we can
            # reach" rather than a count: the chain is one or two sources
            # depending on whether Last.fm is configured, and a bare plural
            # would over-claim on the one-source chain.
            return (
                f'Looking up "{focus.query}" in our music database failed with a '
                "technical error, and the other music catalogs we can reach hold "
                "no tracks for that artist."
            )
        if partly_answered:
            # Half the chain answered. Neither the emptiness above nor the
            # never-checked line below is ours to state: one catalog WAS read.
            return (
                f'Looking up "{focus.query}" in our music database failed with a '
                "technical error, one of the other music catalogs holds no tracks "
                "for that artist and another could not be reached, so we cannot "
                "be sure."
            )
        return (
            f'Looking up "{focus.query}" in our music database failed with a '
            "technical error, so that artist's catalog was never checked."
        )
    if funnel.get("discography_unavailable") and not fallback_served:
        if partly_answered:
            # Same half-answered chain under a confirmed MB absence: the
            # never-listed line below denies the catalog that did answer, and
            # the answered-and-empty line speaks for the one that did not.
            return (
                f'Our music database has no entry for "{focus.query}", one of the '
                "other music catalogs holds no tracks for that artist and another "
                "could not be reached, so we cannot be sure."
            )
        # Our database has no entry for the artist and the catalogs that could
        # have listed them anyway never answered. Calling the artist unknown
        # here — or their catalog empty — would state a search we could not run.
        return (
            f'Our music database has no entry for "{focus.query}", and the other '
            "music catalogs could not be reached, so that artist's recordings "
            "were never listed."
        )
    if not focus.resolved:
        return f'The artist "{focus.query}" could not be found in our music database.'
    if proposed == 0:
        if _focus_unlistable(focus) and not fallback_served:
            if answered:
                # MB has no entry and the other catalogs answered that they hold
                # nothing either. That IS the zero-recordings fact, sourced to
                # the catalogs that established it — the never-listed line below
                # would deny the listings that ran. "we can reach" rather than a
                # count, for the same reason as the outage variant above.
                return (
                    f"Our music database has no entry for {focus.name}, and the "
                    "other music catalogs we can reach hold no tracks for them "
                    "either."
                )
            # No listing established anything — MB has no entry, and every other
            # catalog either was unreachable (`discography_unavailable`, handled
            # above) or could not confirm it was answering about this artist at
            # all (artist_discography's skipped source, which is recorded
            # nowhere in the funnel precisely because it settled nothing). So
            # neither zero-recordings line is a fact we hold: this is a gap in
            # our index, not in the artist's catalog, and the listener is told
            # which one it is.
            return (
                f"We could not look up {focus.name}'s full catalog: our music "
                "database has no entry for that artist, so their recordings "
                "were never listed."
            )
        if funnel.get("proposer_blocklisted"):
            if fallback_served:
                # Same exhaustion, but the listing that ran was the fallback's.
                # The claim may only cover what those catalogs hold for the
                # artist — our own database either never had an entry to search
                # or, after an outage, never answered about one, and stating the
                # first when it was the second invents a search result.
                unread = (
                    "could not be reached about"
                    if focus.lookup_failed
                    else "has no entry for"
                )
                return (
                    f"Our music database {unread} {focus.name}, and you "
                    "have already heard every track the other catalogs list for "
                    "them."
                )
            # The no-repeat rule emptied the discography before the sample was
            # drawn (artist_discography), which means the listing DID run and
            # returned only tracks the listener has already had. Unlike the
            # sample-scoped line below, "everything we can find" is a fact here:
            # the whole catalog MB holds for the artist was the population.
            return (
                f"You have already heard every {focus.name} track we can find "
                "in our music database; there is nothing left to recommend."
            )
        return f"We found no recordings by {focus.name} in our music database."
    if _verification_outage(funnel):
        return (
            f"All {proposed} catalog lookups for {focus.name}'s recordings failed "
            "with a technical error, so nothing could be checked."
        )
    if _usable_matches(funnel) == 0:
        reasons = _dropped_match_reasons(funnel)
        if reasons:
            return (
                f"None of {focus.name}'s {proposed} sampled recordings came back "
                f"usable: {', '.join(reasons)}."
            )
        return (
            f"None of {focus.name}'s {proposed} sampled recordings could be "
            "verified as playable in the music catalogs."
        )
    if funnel.get("post_seen_filter", 0) == 0:
        # What emptied the list is the SAMPLE of the discography this turn drew,
        # not the artist's catalog: for a prolific artist the two are nowhere
        # near the same thing, and "everything we can find" would state a search
        # we never ran — the exhaustion line above is where that claim is
        # earned. The sample was already filtered against the blocklist under MB
        # spellings, so what survives to here is the residue the verifier
        # renamed into keys the listener had after all.
        return (
            f"You have already heard all of the {focus.name} tracks we pulled "
            "up this session; nothing new was left to recommend."
        )
    if funnel.get("validation_dropped_all"):
        # §13 rejected every ranked track. On this branch that is the focus
        # identity test: the catalogs answered our searches with other artists'
        # music, and passing it off as the requested artist's is the one thing
        # the more_by turn may never do.
        return (
            f"The tracks the catalogs returned could not be confirmed as "
            f"{focus.name}'s own recordings, so none of them were safe to "
            "recommend."
        )
    return f"Every verifiable track by {focus.name} was removed by the request's filters."


def _zero_proposal_cause(funnel: dict[str, int]) -> str:
    """The two opposite meanings of `proposed == 0`: the model suggested
    nothing, or it suggested tracks and cleaning dropped every one. Reporting
    the second as the first credits the model with a silence it never had, and
    hides that the listener's own history is what emptied the list."""
    dropped = [
        (funnel.get("proposer_blocklisted", 0), "had already been recommended to you"),
        (funnel.get("proposer_malformed", 0), "came back malformed"),
    ]
    named = [f"{count} {reason}" for count, reason in dropped if count]
    if named:
        return (
            f"{funnel['proposer_raw']} track suggestion(s) were produced, but none "
            f"survived our checks: {', '.join(named)}."
        )
    return "No track suggestions at all were produced for this request."


def _pipeline_cause(constraints: ConstraintSet, funnel: dict[str, int]) -> str:
    """Which stage emptied the pool, as an English fact line, earliest failing
    stage first. The technical causes are tested before the shortage lines:
    with MB or the proposer down, or every catalog lookup erroring, those lines
    would state a search result we never obtained. The verifier-drop cause
    likewise precedes the seen-filter one — matches discarded for a missing
    preview or source id never reached the seen filter, so reporting them as
    already heard invents a history the listener does not have.

    Track counts quoted to the listener are `verified_unique` (see
    `_usable_matches`); the drop line quotes no match count at all, because it
    only fires when that number is zero. Everything else counted here is in
    PROPOSAL units — suggested tracks and the verifier's per-proposal drop
    reasons — so no line mixes the two."""
    proposed = funnel.get("proposed", 0)
    if _resolution_outage(constraints):
        return (
            "Looking up the references in this request failed with a technical "
            "error in our music database, so the request was never properly grounded."
        )
    if funnel.get("proposer_failed"):
        return (
            "A technical problem stopped us from putting together any track "
            "suggestions this time; the request itself was never searched."
        )
    if _verification_outage(funnel):
        return (
            f"All {proposed} catalog lookups failed with a technical error, so "
            "none of the suggested tracks could be checked."
        )
    if proposed == 0:
        # Not a failure: the model answered, and nothing it said made it out of
        # the proposer. Verification never ran, so no verification line applies.
        return _zero_proposal_cause(funnel)
    usable = _usable_matches(funnel)
    if usable == 0:
        reasons = _dropped_match_reasons(funnel)
        if reasons:
            return (
                f"None of the {proposed} suggested tracks came back usable: "
                f"{', '.join(reasons)}."
            )
        return (
            f"None of the {proposed} suggested tracks could be verified as "
            "playable in the music catalogs."
        )
    if funnel.get("post_seen_filter", 0) == 0:
        return f"All {usable} verified track(s) had already been recommended or heard."
    if funnel.get("validation_dropped_all"):
        # The gates passed these tracks and the ranker ordered them; §13's final
        # re-check is what rejected every one. A filter line here would name a
        # stage that let them through.
        return (
            "Every ranked track failed our final delivery checks, so none of "
            "them could be recommended."
        )
    return f"All {usable} verified track(s) were removed by the request's filters."


def _reference_facts(constraints: ConstraintSet) -> list[str]:
    """One line per unresolved seed reference, built from the typed references
    rather than the `seed_unresolved:` degraded strings — those are display
    names, so a failed song lookup and an unknown artist sharing a name are
    indistinguishable once flattened."""
    facts: list[str] = []
    for reference in _unresolved_references(constraints):
        if reference.lookup_failed:
            facts.append(
                f'The {reference.kind} reference "{reference.name}" was never looked '
                "up: the query failed with a technical error, so nothing is known "
                "about it either way."
            )
        else:
            facts.append(
                f'The {reference.kind} reference "{reference.name}" could not be '
                "found in our data."
            )
    return facts


def _no_candidate_facts(constraints: ConstraintSet, funnel: dict[str, int]) -> list[str]:
    """ranked=0 facts (OWNER-8): constraints + cause + unresolved references."""
    focus = constraints.gates.focus_artist
    if focus is not None:
        # more_by has no seed references (§5.10); its cause is the whole story.
        return [_focus_cause(focus, funnel)]
    return [
        *_constraint_facts(constraints),
        _pipeline_cause(constraints, funnel),
        *_reference_facts(constraints),
    ]


def _shortage_facts(constraints: ConstraintSet, funnel: dict[str, int]) -> list[str]:
    """§12 band 1-4 facts, focus-aware on the more_by branch."""
    ranked = funnel.get("ranked", 0)
    focus = constraints.gates.focus_artist
    if focus is not None:
        return [
            f"Only {ranked} track(s) by {focus.name} could be verified as "
            "playable and passed the filters."
        ]
    return [
        *_constraint_facts(constraints),
        f"Only {ranked} track(s) passed verification and the request's filters.",
    ]


def _warning_counts(
    picks: list[RepairedPick], constraints: ConstraintSet, record: RequestRecord
) -> dict[str, int]:
    """Warn-level delivery telemetry: §5.8 novelty overlap and the OWNER-3
    unverified-claim instrumentation. Warn-only — never drops a pick."""
    counts: dict[str, int] = {}
    if constraints.ranker.novelty and picks and constraints.ranker_context.profile_genres:
        profile = set(constraints.ranker_context.profile_genres)
        overlapping = sum(
            1
            for pick in picks
            if any_overlap(set(genre_vector(pick.candidate)), profile)
        )
        # §15 keeps the pair the warn threshold below reduces to a flag: the
        # novelty metric is measured on every turn novelty was requested, not
        # only on the ones that crossed 50%.
        record.novelty_overlap = NoveltyOverlap(
            overlapping=overlapping, delivered=len(picks)
        )
        if overlapping * 2 > len(picks):
            logger.warning(
                "[recommend-v2] novelty overlap: %d/%d delivered picks overlap "
                "profile genres (§5.8 warn threshold 50%%)",
                overlapping,
                len(picks),
            )
            counts["novelty_overlap_warning"] = 1
    claims = _unverified_claim_count(picks, constraints.gates)
    if claims:
        logger.warning(
            "[recommend-v2] %d justification(s) claim an exclusive-gate term "
            "on unverified picks (OWNER-3 instrumentation)",
            claims,
        )
        counts["unverified_claim_warning"] = claims
    return counts


def _unverified_claim_count(picks: list[RepairedPick], gates) -> int:
    """OWNER-3: a justification naming the exclusive-gate target term while
    its pick carries unverified_genre / unverified_country is an unverified
    claim. Both genre terms and country codes match only as whole words —
    substring matching false-positives inside ordinary words ("pop" inside
    "popular", "rap" inside "wrap")."""
    count = 0
    for pick in picks:
        text = pick.justification.lower()
        roles = pick.candidate.roles
        genre_claim = (
            UNVERIFIED_GENRE in roles
            and gates.genre_gate is not None
            and any(
                re.search(rf"\b{re.escape(term.lower())}\b", text)
                for term in gates.genre_gate
            )
        )
        country_claim = (
            UNVERIFIED_COUNTRY in roles
            and gates.country_gate is not None
            and any(
                re.search(rf"\b{re.escape(code.lower())}\b", text)
                for code in gates.country_gate
            )
        )
        if genre_claim or country_claim:
            count += 1
    return count


# Enrichment's last-resort fallbacks (spec §9): iTunes broad-genre and the
# catalog search result's own release date, used only when nothing upstream
# in the MB -> Last.fm -> Deezer -> Discogs cascade had the field.
_WEAK_PROVENANCE_SOURCES = frozenset({"itunes", "catalog"})


def _weak_provenance_count(picks: list[RepairedPick]) -> int:
    """§15 telemetry: how many delivered picks leaned on a last-resort
    fallback for at least one field, rather than a curated source."""
    return sum(
        1
        for pick in picks
        if any(
            source in _WEAK_PROVENANCE_SOURCES
            for source in pick.candidate.provenance.values()
        )
    )


def _delivered_track(pick: RepairedPick) -> DeliveredTrack:
    """§15 per-track row. Built in `_finish_v2` because that is the last frame
    holding the ranking and enrichment evidence: `_candidate_to_item` and
    `_candidate_to_recommendation` both drop provenance, roles, score_band,
    rank_score and the genre vector."""
    candidate = pick.candidate
    return DeliveredTrack(
        artist=candidate.artist,
        title=candidate.title,
        artist_key=normalize_dedup_key(candidate.artist),
        source=candidate.source,
        alt_sources=list(candidate.alt_sources),
        provenance=dict(candidate.provenance),
        roles=list(candidate.roles),
        score_band=candidate.score_band,
        rank_score=candidate.rank_score,
        genres=genre_vector(candidate),
        country=candidate.country,
        release_year=candidate.release_year,
        has_preview=bool(candidate.preview_url),
        validation_backfill=VALIDATION_BACKFILL in candidate.roles,
        justification=pick.justification,
    )


def _add_role(candidate: CandidateTrack, role: str) -> None:
    if role not in candidate.roles:
        candidate.roles.append(role)


def _stamp_responder_roles(
    candidates: list[CandidateTrack], constraints: ConstraintSet
) -> None:
    """§13 role stamping the gates cannot do (they never see the grounding):
    more_by_artist on the focus branch (§5.3 — every survivor is the focus
    artist's by construction); seed_neighbor(seed=X) per seed by genre overlap
    on similar_to requests, with the union form as fallback so the seed
    context is never invisible to the responder. Unresolved seeds contribute
    framing lines only (rendered by the prompt), never roles."""
    if constraints.gates.focus_artist is not None:
        for candidate in candidates:
            _add_role(candidate, MORE_BY_ARTIST)
        return
    seeds: list[tuple[str, set[str]]] = []
    for artist in constraints.grounding.seed_artists:
        if artist.resolved:
            evidence = {g.strip().lower() for g in (*artist.genres, *artist.tags) if g.strip()}
            seeds.append((artist.name, evidence))
    for song in constraints.grounding.seed_songs:
        if song.resolved:
            label = song.canonical_title or song.query_title
            if song.artist_name:
                label += f" by {song.artist_name}"
            evidence = {t.strip().lower() for t in song.tag_vector if t.strip()}
            seeds.append((label, evidence))
    if not seeds:
        return
    union = ", ".join(label for label, _ in seeds)
    for candidate in candidates:
        vector = set(genre_vector(candidate))
        matched = False
        for label, evidence in seeds:
            if evidence and any_overlap(vector, evidence):
                _add_role(candidate, seed_neighbor(label))
                matched = True
        if not matched:
            _add_role(candidate, seed_neighbor(union))


async def _generate_queries(
    llm,
    message: str | None,
    profile_text: str,
    taste_features: dict,
    recent_labels: list[str],
) -> list[str]:
    """LLM-driven artist query generation. Raises QueryGenerationError on failure."""
    messages = build_query_prompt(message, profile_text, taste_features, recent_labels)
    # Two transport paths against the same LLM: structured JSON mode first,
    # then plain text + manual JSON extraction. Both failing means the
    # provider is unreachable or broken.
    try:
        data = await llm.generate_json(messages, temperature=0.4)
    except Exception as primary_exc:
        try:
            response = await llm.generate(messages, temperature=0.4)
            data = json.loads(extract_json_object(response.content))
        except Exception as fallback_exc:
            raise QueryGenerationError(str(fallback_exc) or str(primary_exc)) from fallback_exc

    if not isinstance(data, dict):
        raise QueryGenerationError("LLM returned no usable search queries")
    raw = data.get("search_queries")
    if not isinstance(raw, list):
        raise QueryGenerationError("LLM returned no usable search queries")
    queries: list[str] = []
    seen: set[str] = set()
    for q in raw:
        if not isinstance(q, str):
            continue
        clean = q.strip()
        key = clean.lower()
        if not clean or key in seen:
            continue
        seen.add(key)
        queries.append(clean)
        if len(queries) >= _MAX_QUERIES:
            break
    if not queries:
        raise QueryGenerationError("LLM returned no usable search queries")
    return queries


def _parse_taste_features(raw: str | None) -> dict:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _filter_blocked(
    candidates: list[CandidateTrack],
    blocklist: set[tuple[str, str]],
) -> tuple[list[CandidateTrack], int]:
    """Drop candidates whose canonical key is on the memory blocklist.
    Returns (filtered_candidates, dropped_count).

    The stored keys stay exact; the membership test widens across scripts, so a
    track already delivered under its romanized credit is still blocked when a
    provider now spells it natively. The batch is registered with the index
    first: that widening only holds when a romanization names one candidate, so
    two candidates sharing one are both kept rather than both dropped on a
    single stored row (see alias_index)."""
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


_PROVIDER_SEARCHERS = {
    "deezer": search_deezer,
    "itunes": search_itunes,
    "youtube": search_youtube,
    "spotify": search_spotify,
}


async def _fan_out_searches(
    queries: list[str],
) -> tuple[list[CandidateTrack], dict[str, int]]:
    enabled = _provider_order()
    if not enabled:
        raise RuntimeError("No catalog providers enabled (CATALOG_PROVIDERS is empty)")
    searchers = [_PROVIDER_SEARCHERS[name] for name in enabled]

    async def _one_query(
        query: str,
    ) -> list[list[CandidateTrack]]:
        provider_results = await asyncio.gather(
            *[fn(query, _PER_PROVIDER_LIMIT) for fn in searchers],
            return_exceptions=True,
        )
        healthy_results: list[list[CandidateTrack]] = []
        for provider_name, tracks in zip(enabled, provider_results):
            if isinstance(tracks, Exception):
                logger.warning(
                    "legacy catalog provider %s failed for %r: %s",
                    provider_name,
                    query,
                    tracks,
                )
                continue
            healthy_results.append(tracks)
        return healthy_results

    per_query = await asyncio.gather(*[_one_query(q) for q in queries])

    flat: list[CandidateTrack] = []
    counts: Counter[str] = Counter()
    for provider_results in per_query:
        for tracks in provider_results:
            for track in tracks:
                flat.append(track)
                counts[track.source] += 1
    return flat, dict(counts)


async def _enrich_candidates(candidates: list[CandidateTrack]) -> None:
    if not candidates:
        return
    sem = asyncio.Semaphore(_ENRICH_CONCURRENCY)

    async def _one(cand: CandidateTrack) -> None:
        async with sem:
            try:
                enriched, _stats = await enrichment_cascade.enrich_track(
                    {
                        "title": cand.title,
                        "artist": cand.artist,
                        "deezer_album_id": cand.deezer_album_id,
                    }
                )
            except Exception as exc:
                print(
                    f"[recommend-enrich] failed for {cand.artist} — {cand.title}: "
                    f"{type(exc).__name__}: {exc}",
                    flush=True,
                )
                return
            cand.genres = list(enriched.get("genres") or [])
            cand.tags = list(enriched.get("tags") or [])
            cand.instruments = list(enriched.get("instruments") or [])
            cand.bpm = enriched.get("bpm") or cand.bpm
            country = enriched.get("country")
            if not country and enriched.get("isrc"):
                isrc = enriched["isrc"]
                if isinstance(isrc, str) and len(isrc) >= 2:
                    country = isrc[:2].upper()
            cand.country = country or cand.country
        # post-cascade itunes fallback: cascade decides "enough signal" from
        # genres + tags, so merging the iTunes broad label earlier would
        # short-circuit deeper sources. Only fold it in once enrichment is done.
        if not cand.genres and (cand.itunes_broad_genre or cand.itunes_genres):
            cand.genres = _merge_itunes_genres(cand)

    await asyncio.gather(*[_one(c) for c in candidates])


def _merge_itunes_genres(cand: CandidateTrack) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    if cand.itunes_broad_genre:
        key = cand.itunes_broad_genre.strip().lower()
        if key:
            out.append(cand.itunes_broad_genre.strip())
            seen.add(key)
    for g in cand.itunes_genres or []:
        if not isinstance(g, str):
            continue
        clean = g.strip()
        key = clean.lower()
        if not clean or key in seen:
            continue
        out.append(clean)
        seen.add(key)
    return out


async def _ask_llm(
    llm,
    profile_text: str,
    message: str | None,
    top_ranked: list[CandidateTrack],
    limit: int,
    taste_features: dict,
) -> tuple[list[dict], str]:
    candidates_text = _format_candidates_text(top_ranked)
    messages = build_recommendation_prompt(
        profile_text=profile_text,
        user_message=message or "",
        candidates_text=candidates_text,
        requested_count=limit,
        taste_features=taste_features,
    )

    try:
        data = await llm.generate_json(messages, temperature=0.4)
    except Exception:
        try:
            response = await llm.generate(messages, temperature=0.4)
            data = json.loads(extract_json_object(response.content))
        except Exception:
            return [], ""

    if not isinstance(data, dict):
        return [], ""

    valid_ids = {c.id for c in top_ranked}
    items: list[dict] = []
    seen: set[str] = set()
    recs_raw = data.get("recommendations")
    if isinstance(recs_raw, list):
        for rec in recs_raw:
            if not isinstance(rec, dict):
                continue
            source = rec.get("source")
            source_id = rec.get("source_id")
            if not source or source_id is None:
                continue
            # LLM emits source + source_id separately; CandidateTrack.id is
            # "{source}:{source_id}", so we recompose to match.
            cid = f"{source}:{source_id}"
            if cid not in valid_ids or cid in seen:
                continue
            seen.add(cid)
            items.append({"id": cid, "reason": rec.get("explanation")})

    summary = data.get("text", "")
    return items, str(summary or "")


def _format_candidates_text(candidates: list[CandidateTrack]) -> str:
    """Render the candidate list as the per-line bracket format the prompt expects."""
    lines: list[str] = []
    for c in candidates:
        parts = [f"[{c.source}:{c.source_id}] {c.artist} - {c.title}"]
        if c.genres:
            parts.append(f"[genres:{','.join(c.genres[:3])}]")
        if c.tags:
            parts.append(f"[tags:{','.join(c.tags[:3])}]")
        if c.instruments:
            parts.append(f"[instruments:{','.join(c.instruments[:3])}]")
        lines.append(" ".join(parts))
    return "\n".join(lines)


def _select_final_ids(
    llm_picks: list[dict],
    top_ranked: list[CandidateTrack],
    limit: int,
) -> list[str]:
    valid_ids = {c.id for c in top_ranked}
    selected: list[str] = []
    seen: set[str] = set()
    for pick in llm_picks:
        cid = pick["id"]
        if cid in valid_ids and cid not in seen:
            selected.append(cid)
            seen.add(cid)
            if len(selected) >= limit:
                return selected
    for cand in top_ranked:
        if cand.id in seen:
            continue
        selected.append(cand.id)
        seen.add(cand.id)
        if len(selected) >= limit:
            break
    return selected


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
        "alt_sources": list(cand.alt_sources),
        "genres": list(cand.genres),
        "styles": list(cand.styles),
        "tags": list(cand.tags),
        "instruments": list(cand.instruments),
        "country": cand.country,
        "bpm": cand.bpm,
        "reason": reason,
    }


def _candidate_to_recommendation(cand: CandidateTrack, reason: str) -> dict:
    """Shape MemoryService.save_assistant_message persists as a Recommendation row."""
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
        "genres": cand.genres,
    }
