from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import enrichment_cascade
from app.catalog.enrichment_v2 import enrich_candidates
from app.catalog.search.candidate import CandidateTrack
from app.catalog.search.deezer_search import search_deezer
from app.catalog.search.itunes_search import search_itunes
from app.catalog.search.spotify_search import search_spotify
from app.catalog.search.youtube_search import search_youtube
from app.catalog.text_normalize import track_key
from app.config import get_settings
from app.llm import get_llm_provider
from app.llm.base import extract_json_object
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
from app.services.proposer import propose_tracks
from app.services.ranker import rank_candidates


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
        "ambiguous": counts.ambiguous,
        "hallucinated": counts.hallucinated,
        "dropped_no_preview": counts.dropped_no_preview,
        "dropped_invalid_source_id": counts.dropped_invalid_source_id,
        "search_error": counts.search_error,
    }


async def generate_recommendations(
    profile: UserProfile,
    message: str | None,
    limit: int | None,
    session_id: str,
    db: AsyncSession,
    plan: PlanDecision | None = None,
    constraints: ConstraintSet | None = None,
) -> dict:
    taste_features = _parse_taste_features(profile.taste_features)
    final_limit = _clamp_limit(limit)
    profile_text = (profile.profile_text or profile.display_text or "").strip()
    verification_counts: dict[str, int] | None = None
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
        if constraints.gates.focus_artist is not None:
            proposals = await more_by_artist_proposals(
                constraints.gates.focus_artist,
                session_id,
                constraints.proposer.desired_count,
            )
        else:
            proposals = await propose_tracks(plan, constraints)
        verification = await verify_proposals(
            proposals,
            _provider_order(),
            per_name_limit=5,
        )
        flat_candidates = verification.candidates
        verification_counts = _verification_counts(len(proposals), verification)
        source_counts = _source_counts(flat_candidates)
        if not flat_candidates:
            # §12 ranked=0, zero-verified path: the funnel still reports every
            # downstream stage (all zero) and the reply is a real responder
            # call in no-candidates mode (OWNER-8), not a fixed template.
            verification_counts["post_seen_filter"] = 0
            verification_counts["post_gates"] = 0
            verification_counts["ranked"] = 0
            return await _finish_v2(
                message or "", plan, constraints, [], verification_counts,
                final_limit, source_counts, memory, session_id, db,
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
        # instead of a second DB read. Verifier in-batch dedups by track_key,
        # so dedup_and_merge is a proven no-op here and is skipped.
        kept, dropped_seen = _filter_blocked(
            flat_candidates, constraints.proposer.active_blocklist
        )
        verification_counts["post_seen_filter"] = len(kept)
        logger.info(
            "[recommend-v2] seen filter dropped %d, kept %d", dropped_seen, len(kept)
        )

        await enrich_candidates(kept, db)
        logger.info("[recommend-v2] enriched %d candidates", len(kept))
        kept, gate_drops = apply_gates(
            kept, constraints.gates, constraints.ranker, constraints.ranker_context
        )
        verification_counts["post_gates"] = len(kept)
        for reason, count in gate_drops.items():
            verification_counts[f"gate_{reason}"] = count
        logger.info("[recommend-v2] gates kept %d dropped %s", len(kept), gate_drops)

        ranked = ranker_v2.rank(
            kept,
            constraints.ranker,
            constraints.ranker_context,
            constraints.gates.focus_artist,
            datetime.now().year,
        )
        top_ranked = ranked[:ranker_v2.K_POOL]
        # §15 funnel: `ranked` counts the full ranked list before the K_POOL
        # slice — the ranker itself never drops (diversity overflows to the
        # tail), so it always equals post_gates.
        verification_counts["ranked"] = len(ranked)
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
            message or "", plan, constraints, top_ranked, verification_counts,
            final_limit, source_counts, memory, session_id, db,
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
        "verification_counts": verification_counts,
    }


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
    funnel: dict[str, int],
    limit: int,
    source_counts: dict[str, int],
    memory: MemoryService,
    session_id: str,
    db: AsyncSession,
) -> dict:
    """v2 persistence tail shared by both §12 zero paths and the normal path:
    respond, fold the responder-stage counters into the funnel, persist."""
    response = await _respond_v2(user_message, plan, constraints, pool, funnel, limit)
    for key, value in response.counts.items():
        funnel[key] = value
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
        "source_counts": source_counts,
        "verification_counts": funnel,
    }


async def _respond_v2(
    user_message: str,
    plan: PlanDecision,
    constraints: ConstraintSet,
    pool: list[CandidateTrack],
    funnel: dict[str, int],
    limit: int,
) -> _V2Response:
    """§12 band classification + §13 responder call + repair (OWNER-6/7/8).

    NEVER pads off-intent, relaxes gates, or switches pipelines: shortage is
    delivered honestly (delivered ≤ ranked), and the 5..11 top-up band is
    deferred behind TOPUP_LANE_ENABLED (OWNER-6). Cause facts feed the prompt;
    the deterministic English templates survive only on failure paths.
    """
    ranked = funnel.get("ranked", 0)
    k_deliver = k_deliver_for(limit)
    gates = constraints.gates

    if ranked == 0:
        facts = _no_candidate_facts(constraints, funnel)
        try:
            payload = await responder.respond_no_candidates(user_message, facts)
            summary = _payload_message(payload)
            if summary is None:
                raise responder.ResponderFailure("empty_message")
            return _V2Response(picks=[], summary=summary, counts={"delivered": 0})
        except responder.ResponderFailure as exc:
            logger.warning("v2 responder no-candidates fallback: %s", exc)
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
        payload = await responder.respond(
            user_message,
            plan.flags,
            constraints.grounding,
            pool,
            k_deliver,
            focus_artist=gates.focus_artist,
            shortage=shortage,
        )
        raw_picks = payload.get("picks")
        summary = _payload_message(payload)
    except responder.ResponderFailure as exc:
        logger.warning("v2 responder fallback: %s", exc)
        raw_picks = []
        summary = None
        counts["responder_fallback"] = 1

    repair = repair_picks(raw_picks, pool, gates, limit)
    counts.update(repair.counts)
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

    counts.update(_warning_counts(repair.picks, constraints))
    return _V2Response(picks=repair.picks, summary=summary, counts=counts)


def _payload_message(payload: dict) -> str | None:
    message = payload.get("message")
    if isinstance(message, str) and message.strip():
        return message.strip()
    return None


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


def _focus_cause(focus: ResolvedArtist, funnel: dict[str, int]) -> str:
    """§12 more_by dead-end discriminator — three distinct causes, each its
    own English fact line for the prompt (or the fallback template)."""
    proposed = funnel.get("proposed", 0)
    if not focus.resolved:
        return f'The artist "{focus.query}" could not be found in our music database.'
    if proposed == 0:
        return f"We found no recordings by {focus.name} in our music database."
    if funnel.get("strict_resolved", 0) == 0:
        return (
            f"None of {focus.name}'s {proposed} sampled recordings could be "
            "verified as playable in the music catalogs."
        )
    if funnel.get("post_seen_filter", 0) == 0:
        return (
            f"You have already heard most of {focus.name}'s tracks that we "
            "can find; nothing new was left to recommend."
        )
    return f"Every verifiable track by {focus.name} was removed by the request's filters."


def _pipeline_cause(funnel: dict[str, int]) -> str:
    """Which stage emptied the pool, as an English fact line."""
    proposed = funnel.get("proposed", 0)
    verified = funnel.get("strict_resolved", 0)
    if verified == 0:
        return (
            f"None of the {proposed} suggested tracks could be verified as "
            "playable in the music catalogs."
        )
    if funnel.get("post_seen_filter", 0) == 0:
        return f"All {verified} verified track(s) had already been recommended or heard."
    return f"All {verified} verified track(s) were removed by the request's filters."


def _no_candidate_facts(constraints: ConstraintSet, funnel: dict[str, int]) -> list[str]:
    """ranked=0 facts (OWNER-8): constraints + cause + degraded seeds."""
    focus = constraints.gates.focus_artist
    if focus is not None:
        facts = [_focus_cause(focus, funnel)]
    else:
        facts = [*_constraint_facts(constraints), _pipeline_cause(funnel)]
    for entry in constraints.degraded:
        if entry.startswith("seed_unresolved:"):
            name = entry.split(":", 1)[1]
            facts.append(f'The reference "{name}" could not be found in our data.')
    return facts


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
    picks: list[RepairedPick], constraints: ConstraintSet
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
    Returns (filtered_candidates, dropped_count)."""
    if not blocklist:
        return candidates, 0

    kept: list[CandidateTrack] = []
    dropped = 0
    for cand in candidates:
        if track_key(cand.artist, cand.title) in blocklist:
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
