"""Deterministic repair of responder picks: repair, never re-ask. Ids are the
1-based position in the ranked pool. Template text is English, parameterized
from candidate metadata, never genre- or market-specific.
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
from app.services.constraints.model import Gates, ResolvedArtist
from app.services.fuzzy_genre import any_overlap, stem_jaccard, tokens_of
from app.services.gates import genre_vector

# Delivery target. [TUNE]
K_DELIVER = 5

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
    genre_targets: Sequence[str] = (),
    resolved_seed_labels: Collection[str] = (),
) -> RepairResult:
    """Run the repair loop over the responder's raw picks list. `pool` is what
    gets delivered; `gate_batch` is the population the gates were applied to."""
    gates = gates.for_batch(gate_batch)
    # Same population rule: the focus test judges the whole batch, so build its
    # index once here rather than per candidate.
    focus_aliases = _focus_index(gates.focus_artist, gate_batch)
    k_deliver = k_deliver_for(limit)
    picked_indices: set[int] = set()
    picks: list[RepairedPick] = []
    for entry in raw_picks if isinstance(raw_picks, list) else []:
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
        picked_indices.add(pick_id)
        picks.append(RepairedPick(candidate=candidate, justification=justification))
    picks = picks[:k_deliver]

    # Backfill from ranking order, re-applying the invariants on this pass too.
    backfilled = 0
    target = min(k_deliver, len(pool))
    chosen = {id(pick.candidate) for pick in picks}
    for candidate in pool:
        if len(picks) >= target:
            break
        if id(candidate) in chosen or _violates_invariants(candidate, gates, focus_aliases):
            continue
        if VALIDATION_BACKFILL not in candidate.roles:
            candidate.roles.append(VALIDATION_BACKFILL)
        picks.append(
            RepairedPick(
                candidate=candidate,
                justification=_template_justification(
                    candidate,
                    gates,
                    genre_targets,
                    resolved_seed_labels,
                ),
            )
        )
        backfilled += 1

    counts = {"validation_backfill": backfilled, "delivered": len(picks)}
    logger.info("[output-validation] repair counts=%s", counts)
    return RepairResult(picks=picks, counts=counts)


def shortage_sentence(*, delivered: int, ranked: int, k_deliver: int) -> str | None:
    """Shortage line for fallback paths only; fires when the pool itself was
    short, not when the route limit merely exceeds what we deliver."""
    if delivered < k_deliver and ranked < k_deliver:
        return (
            f"Only {delivered} track(s) matched your request after verification; "
            "a broader request may find more."
        )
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
    genre_targets: Sequence[str] = (),
    resolved_seed_labels: Collection[str] = (),
) -> str:
    """Backfill justification from the candidate's own role and metadata, by the
    precedence the branches below spell out. Never the dropped pick's text."""
    roles = candidate.roles
    if MORE_BY_ARTIST in roles:
        return f"One more from {candidate.artist}'s catalog that you might enjoy."
    # A stale or malformed role must not turn an unresolved reference into a
    # similarity claim. The builder supplies only resolved labels here.
    for role in roles:
        seed = parse_seed_neighbor(role)
        if seed is not None and seed in resolved_seed_labels:
            return f"Close in style to {seed}, so you might enjoy it."
    if EXPLICIT_GENRE_MATCH in roles:
        genre = _matched_genre(candidate, gates, genre_targets)
        if genre:
            return f"Matches the {genre} direction of your request, so you might enjoy it."
        return "Matches the genre direction of your request, so you might enjoy it."
    for role in roles:
        code = parse_country_match(role)
        if code is not None:
            return f"By an artist from {code}, matching the country you asked for."
    if NOVELTY_CANDIDATE in roles:
        return "A step outside your usual listening, picked so you can explore something new."
    # Hedged: never claims the unverified field.
    if UNVERIFIED_GENRE in roles:
        return (
            "Ranked high for your request; we could not verify its genre, "
            "so it may not be an exact match."
        )
    if UNVERIFIED_COUNTRY in roles:
        return (
            "Ranked high for your request; we could not verify its country, "
            "so it may not be an exact match."
        )
    return "Among the top-ranked tracks for your request — you might enjoy it."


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
