"""Deterministic repair of responder picks: repair, never re-ask. Ids are the
1-based position in the ranked pool. Template text follows the profile language,
parameterized from candidate metadata, never genre- or market-specific.
"""
from __future__ import annotations

import logging
from collections.abc import Collection, Sequence
from dataclasses import dataclass

from app.catalog.alias_index import ArtistAliasIndex
from app.catalog.search.candidate import CandidateTrack
from app.catalog.text_normalize import normalize_dedup_key
from app.services.candidate_roles import (
    EXPLICIT_GENRE_MATCH,
    MORE_BY_ARTIST,
    NOVELTY_CANDIDATE,
    UNVERIFIED_COUNTRY,
    UNVERIFIED_GENRE,
    VALIDATION_BACKFILL,
    parse_country_match,
    parse_seed_neighbor,
)
from app.services.constraints.model import Gates, RankerContext, ResolvedArtist
from app.services.fuzzy_genre import any_overlap, stem_jaccard, tokens_of
from app.services.gates import genre_vector
from app.services.reply_text import text

# Delivery target. [TUNE]
K_DELIVER = 5
# Ceiling on profile-core artists among the delivered picks. [TUNE]
CORE_CAP = 2

logger = logging.getLogger(__name__)


@dataclass
class RepairedPick:
    candidate: CandidateTrack
    justification: str


@dataclass
class RepairResult:
    picks: list[RepairedPick]
    # Funnel contributions — int counters only.
    counts: dict[str, int]


def k_deliver_for(limit: int) -> int:
    """The delivery target is min(K_DELIVER, route limit)."""
    return min(K_DELIVER, limit)


def repair_picks(
    raw_picks: object,
    pool: list[CandidateTrack],
    gates: Gates,
    limit: int,
    *,
    gate_batch: Sequence[CandidateTrack],
    language: str,
    core_context: RankerContext | None = None,
    novelty: bool = False,
    genre_targets: Sequence[str] = (),
    resolved_seed_labels: Collection[str] = (),
) -> RepairResult:
    """Run the repair loop over the responder's raw picks list. `pool` is what
    gets delivered; `gate_batch` is the population the gates were applied to.
    `core_context` caps core artists at `CORE_CAP` in default mode."""
    gates = gates.for_batch(gate_batch)
    # Same population rule: the focus test judges the whole batch, so build its
    # index once here rather than per candidate.
    focus_aliases = _focus_index(gates.focus_artist, gate_batch)
    # Focus mode delivers one artist by design and novelty already drops core
    # artists at the gates, so the cap only binds in default mode.
    core = (
        core_context.for_batch(gate_batch)
        if core_context is not None and gates.focus_artist is None and not novelty
        else None
    )
    k_deliver = k_deliver_for(limit)
    picked_indices: set[int] = set()
    picks: list[RepairedPick] = []
    # Justifications of responder picks the cap skipped, by candidate identity.
    cap_skipped: dict[int, str] = {}
    core_picks = 0
    for entry in raw_picks if isinstance(raw_picks, list) else []:
        if len(picks) >= k_deliver:
            break
        if not isinstance(entry, dict):
            continue
        pick_id = _coerce_id(entry.get("id"))
        if pick_id is None:
            continue
        justification = entry.get("justification")
        justification = justification.strip() if isinstance(justification, str) else ""
        if not justification:
            # Dropped, not patched: the backfill template covers the slot with
            # honest provenance.
            continue
        if pick_id in picked_indices:
            continue  # dedup, keep first
        if not 1 <= pick_id <= len(pool):
            continue  # out of pool
        candidate = pool[pick_id - 1]
        if _violates_invariants(candidate, gates, focus_aliases):
            continue
        if core is not None and core.is_core_artist(candidate.artist):
            if core_picks >= CORE_CAP:
                # Held, not lost: if the cap yields below, the pick ships with
                # its own text rather than a backfill template.
                cap_skipped[id(candidate)] = justification
                continue
            core_picks += 1
        picked_indices.add(pick_id)
        picks.append(RepairedPick(candidate=candidate, justification=justification))

    # Backfill from ranking order, re-applying the invariants on this pass too.
    target = min(k_deliver, len(pool))
    chosen = {id(pick.candidate) for pick in picks}
    backfill: list[CandidateTrack] = []
    capped: list[CandidateTrack] = []
    for candidate in pool:
        if len(picks) + len(backfill) >= target:
            break
        if id(candidate) in chosen or _violates_invariants(candidate, gates, focus_aliases):
            continue
        if core is not None and core.is_core_artist(candidate.artist):
            if core_picks >= CORE_CAP:
                capped.append(candidate)
                continue
            core_picks += 1
        backfill.append(candidate)
    # A narrow list beats a short one: the cap yields when nothing else is left.
    backfill += capped[: target - len(picks) - len(backfill)]
    backfilled = 0
    for candidate in backfill:
        justification = cap_skipped.get(id(candidate))
        if justification is None:
            if VALIDATION_BACKFILL not in candidate.roles:
                candidate.roles.append(VALIDATION_BACKFILL)
            justification = _template_justification(
                candidate,
                gates,
                language,
                genre_targets,
                resolved_seed_labels,
            )
            backfilled += 1
        picks.append(RepairedPick(candidate=candidate, justification=justification))

    counts = {"validation_backfill": backfilled, "delivered": len(picks)}
    logger.info("[output-validation] repair counts=%s", counts)
    return RepairResult(picks=picks, counts=counts)


def shortage_sentence(
    *, delivered: int, ranked: int, k_deliver: int, language: str
) -> str | None:
    """Shortage line for fallback paths only; fires when the pool itself was
    short, not when the route limit merely exceeds what we deliver."""
    if delivered < k_deliver and ranked < k_deliver:
        return text("shortage", language).format(delivered=delivered)
    return None


def _coerce_id(raw: object) -> int | None:
    """Integers pass, numeric strings coerce, anything else drops.
    bool is excluded explicitly — True is an int in Python, not an id."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str):
        try:
            return int(raw.strip())
        except ValueError:
            return None
    return None


def _focus_index(
    focus: ResolvedArtist | None, batch: Sequence[CandidateTrack]
) -> ArtistAliasIndex | None:
    """The focus artist as a one-key pool, probed by the gated batch: identity
    widens across scripts, and the batch contests a shared romanization."""
    if focus is None:
        return None
    return ArtistAliasIndex(
        {normalize_dedup_key(focus.name)},
        probes=(candidate.artist for candidate in batch),
    )


def _violates_invariants(
    candidate: CandidateTrack,
    gates: Gates,
    focus_aliases: ArtistAliasIndex | None,
) -> bool:
    """Hard invariants: focus-artist equality, seed absence, exclusive gates.
    Block and gate hits re-assert `apply_gates`, so one means a regression."""
    if focus_aliases is not None and candidate.artist not in focus_aliases:
        return True
    if gates.blocks_artist(candidate.artist):
        return True
    if gates.blocks_track(candidate.artist, candidate.title):
        return True
    # Mirrors `gates._drop_reason`: only a non-empty vector with no overlap is a
    # proven violation, an empty one keeps its unverified_* role and stays.
    vector = genre_vector(candidate)
    if gates.genre_gate is not None and vector and not any_overlap(
        set(vector), set(gates.genre_gate)
    ):
        return True
    country = (candidate.country or "").upper()
    return (
        gates.country_gate is not None
        and bool(country)
        and country not in gates.country_gate
    )


def _template_justification(
    candidate: CandidateTrack,
    gates: Gates,
    language: str,
    genre_targets: Sequence[str] = (),
    resolved_seed_labels: Collection[str] = (),
) -> str:
    """Backfill justification from the candidate's own role and metadata, by the
    precedence the branches below spell out. Never the dropped pick's text."""
    roles = candidate.roles
    if MORE_BY_ARTIST in roles:
        return text("backfill_more_by_artist", language).format(artist=candidate.artist)
    # A stale or malformed role must not turn an unresolved reference into a
    # similarity claim. The builder supplies only resolved labels here.
    for role in roles:
        seed = parse_seed_neighbor(role)
        if seed is not None and seed in resolved_seed_labels:
            return text("backfill_seed_neighbor", language).format(seed=seed)
    if EXPLICIT_GENRE_MATCH in roles:
        genre = _matched_genre(candidate, gates, genre_targets)
        if genre:
            return text("backfill_genre_match", language).format(genre=genre)
        return text("backfill_genre_direction", language)
    for role in roles:
        code = parse_country_match(role)
        if code is not None:
            return text("backfill_country_match", language).format(country=code)
    if NOVELTY_CANDIDATE in roles:
        return text("backfill_novelty", language)
    # Hedged: never claims the unverified field.
    if UNVERIFIED_GENRE in roles:
        return text("backfill_unverified_genre", language)
    if UNVERIFIED_COUNTRY in roles:
        return text("backfill_unverified_country", language)
    return text("backfill_top_ranked", language)


def _matched_genre(
    candidate: CandidateTrack,
    gates: Gates,
    genre_targets: Sequence[str] = (),
) -> str | None:
    """The candidate genre/tag that actually overlapped the request side, not
    genres[0]; recomputed because the role carries no parameter."""
    best_term: str | None = None
    best_score = 0.0
    targets = genre_targets or gates.genre_gate or ()
    for term in genre_vector(candidate):
        term_tokens = tokens_of(term)
        for target in targets:
            score = stem_jaccard(term_tokens, tokens_of(target))
            if score > best_score:
                best_term, best_score = term, score
    if best_term is not None:
        return best_term
    if not targets:
        return next(
            (g.strip().lower() for g in (*candidate.genres, *candidate.tags) if g.strip()),
            None,
        )
    return None
