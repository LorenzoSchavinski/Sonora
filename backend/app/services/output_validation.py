"""Output validation (spec §13): deterministic repair of responder picks.

Repair, never re-ask: (0) coerce ids and drop empty justifications, (1) dedup
keep-first, (2) drop out-of-pool ids, (3) hard invariants, (4) truncate to
k_deliver, (5) backfill from ranking order with role-templated justifications,
(6) shortage sentence for fallback paths. Ids are the 1-based position in the
ranked pool — the convention the responder prompt renders. All template text
is English and parameterized from candidate metadata; nothing genre-, market-
or language-specific is hardcoded (OWNER-7).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

from app.catalog.search.candidate import CandidateTrack
from app.catalog.text_normalize import normalize_dedup_key, track_key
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
from app.services.constraints.model import Gates
from app.services.fuzzy_genre import any_overlap
from app.services.gates import genre_vector

# §13 delivery target. [TUNE]
K_DELIVER = 5

logger = logging.getLogger(__name__)


@dataclass
class RepairedPick:
    candidate: CandidateTrack
    justification: str


@dataclass
class RepairResult:
    picks: list[RepairedPick]
    # §15 funnel contributions — int counters only.
    counts: dict[str, int]


def k_deliver_for(limit: int) -> int:
    """§13 step 4: the delivery target is min(5, route limit)."""
    return min(K_DELIVER, limit)


def repair_picks(
    raw_picks: object,
    pool: list[CandidateTrack],
    gates: Gates,
    limit: int,
) -> RepairResult:
    """Run the §13 repair loop over the responder's raw picks list."""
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
            # Step 0: a pick without a justification is dropped, not patched —
            # the backfill's template covers the slot with honest provenance.
            continue
        if pick_id in picked_indices:
            continue  # step 1: dedup, keep first
        if not 1 <= pick_id <= len(pool):
            continue  # step 2: out-of-pool
        candidate = pool[pick_id - 1]
        if _violates_invariants(candidate, gates):
            continue  # step 3
        picked_indices.add(pick_id)
        picks.append(RepairedPick(candidate=candidate, justification=justification))
    picks = picks[:k_deliver]  # step 4

    # Step 5: backfill from ranking order, re-applying the step-3 invariants —
    # defense-in-depth on both passes.
    backfilled = 0
    target = min(k_deliver, len(pool))
    chosen = {id(pick.candidate) for pick in picks}
    for candidate in pool:
        if len(picks) >= target:
            break
        if id(candidate) in chosen or _violates_invariants(candidate, gates):
            continue
        if VALIDATION_BACKFILL not in candidate.roles:
            candidate.roles.append(VALIDATION_BACKFILL)
        picks.append(
            RepairedPick(candidate=candidate, justification=_template_justification(candidate))
        )
        backfilled += 1

    counts = {"validation_backfill": backfilled, "delivered": len(picks)}
    logger.info("[output-validation] repair counts=%s", counts)
    return RepairResult(picks=picks, counts=counts)


def shortage_sentence(*, delivered: int, ranked: int, k_deliver: int) -> str | None:
    """§13 step 6, fallback paths ONLY (OWNER-8: the LLM path carries the
    shortage as a mandatory prompt instruction instead). Fires only when the
    pool itself was short — never merely because the route limit exceeds what
    we deliver."""
    if delivered < k_deliver and ranked < k_deliver:
        return (
            f"Only {delivered} track(s) matched your request after verification; "
            "a broader request may find more."
        )
    return None


def _coerce_id(raw: object) -> int | None:
    """Step 0: integers pass, numeric strings coerce, anything else drops.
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


def _violates_invariants(candidate: CandidateTrack, gates: Gates) -> bool:
    """Step 3 hard invariants: focus-artist equality (§5.3), seed absence
    (§5.1/§5.2) and the exclusive gates (§5.6/§5.7). The gates make violations
    unreachable — a hit here means an upstream regression, which is exactly why
    they are re-asserted."""
    artist_key = normalize_dedup_key(candidate.artist)
    if gates.focus_artist is not None and artist_key != normalize_dedup_key(
        gates.focus_artist.name
    ):
        return True
    if artist_key in gates.artist_blocks:
        return True
    if track_key(candidate.artist, candidate.title) in gates.track_blocks:
        return True
    # Mirrors `gates._drop_reason`'s evidence-based predicate (OWNER-3): only a
    # non-empty vector with no overlap is a proven violation. An empty vector is
    # unverifiable, so it stays and carries its unverified_* role instead.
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


def _template_justification(candidate: CandidateTrack) -> str:
    """Backfill justification from the candidate's own role + metadata (§13),
    chosen by the ordered precedence table: more_by_artist > seed_neighbor >
    explicit_genre_match > country_match > novelty_candidate > unverified_* >
    plain rank framing. English, parameterized — never the dropped pick's text."""
    roles = candidate.roles
    if MORE_BY_ARTIST in roles:
        return f"One more from {candidate.artist}'s catalog that you might enjoy."
    for role in roles:
        seed = parse_seed_neighbor(role)
        if seed is not None:
            return f"Close in style to {seed}, so you might enjoy it."
    if EXPLICIT_GENRE_MATCH in roles:
        genre = next(
            (g.strip().lower() for g in (*candidate.genres, *candidate.tags) if g.strip()),
            None,
        )
        if genre:
            return f"Matches the {genre} direction of your request, so you might enjoy it."
        return "Matches the genre direction of your request, so you might enjoy it."
    for role in roles:
        code = parse_country_match(role)
        if code is not None:
            return f"By an artist from {code}, matching the country you asked for."
    if NOVELTY_CANDIDATE in roles:
        return "A step outside your usual listening, picked so you can explore something new."
    # Hedged: never claims the unverified field (§5.6/§5.7, OWNER-3).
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
