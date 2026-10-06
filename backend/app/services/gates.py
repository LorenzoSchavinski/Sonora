"""Hard gates over enriched candidates: the deterministic stage between
enrichment and the ranker. Every drop is evidence of a violation, counted per
reason; every survivor carries the roles the ranker and responder read.
"""
from __future__ import annotations

import logging
from collections import Counter

from app.catalog.search.candidate import CandidateTrack
from app.services.candidate_roles import (
    EXPLICIT_GENRE_MATCH,
    NOVELTY_CANDIDATE,
    UNVERIFIED_COUNTRY,
    UNVERIFIED_GENRE,
    country_match,
)
from app.services.constraints.model import Gates, RankerContext, RankerDirectives
from app.services.fuzzy_genre import any_overlap

logger = logging.getLogger(__name__)


def genre_vector(candidate: CandidateTrack) -> list[str]:
    """Track genres and tags, then the artist's, lowercased; not deduplicated since consumers take a max."""
    return [
        g.strip().lower()
        for g in (
            *candidate.genres, *candidate.tags,
            *candidate.artist_genres, *candidate.artist_tags,
        )
        if g.strip()
    ]


def apply_gates(
    candidates: list[CandidateTrack],
    gates: Gates,
    directives: RankerDirectives,
    context: RankerContext,
) -> tuple[list[CandidateTrack], dict[str, int]]:
    """Return the survivors plus per-reason drop counts."""
    # Bind both key pools to the batch as it arrived: whether a romanization
    # names one artist is a property of the population.
    gates = gates.for_batch(candidates)
    context = context.for_batch(candidates)
    drops: Counter[str] = Counter()
    kept: list[CandidateTrack] = []
    for candidate in candidates:
        reason = _drop_reason(candidate, gates, directives, context)
        if reason is None:
            kept.append(candidate)
        else:
            drops[reason] += 1
    drop_counts = dict(drops)
    logger.info("[gates] kept %d, drops=%s", len(kept), drop_counts)
    return kept, drop_counts


def _role(candidate: CandidateTrack, role: str) -> None:
    if role not in candidate.roles:
        candidate.roles.append(role)


def _drop_reason(
    candidate: CandidateTrack,
    gates: Gates,
    directives: RankerDirectives,
    context: RankerContext,
) -> str | None:
    """The first gate this candidate violates, or None. Roles are stamped as
    each gate clears — a candidate dropped later never reaches a consumer."""
    # The primary credit is projected onto `artist` upstream, so a featured
    # guest of a blocked artist survives.
    if gates.blocks_artist(candidate.artist):
        return "artist_block"
    if gates.blocks_track(candidate.artist, candidate.title):
        return "track_block"

    vector = genre_vector(candidate)
    # Exclusion demands evidence of violation, so a candidate without genre
    # metadata survives here and is penalized by the ranker instead.
    if any_overlap(set(vector), set(gates.exclude_genres)):
        return "exclude_genres"
    # Durable rejections bind like per-turn exclusions.
    if gates.avoids_artist(candidate.artist) or any_overlap(set(vector), set(gates.avoid)):
        return "avoid"

    if gates.genre_gate is not None:
        # Evidence-based exclusive: proven overlap is marked, a non-empty vector
        # matching no target is a violation, an empty one is kept and flagged.
        if any_overlap(set(vector), set(gates.genre_gate)):
            _role(candidate, EXPLICIT_GENRE_MATCH)
        elif vector:
            return "genre_gate"
        else:
            _role(candidate, UNVERIFIED_GENRE)
    elif context.genres_wanted_active and any_overlap(set(vector), set(directives.target_genres)):
        # No gate, but the responder still needs to know which picks match.
        _role(candidate, EXPLICIT_GENRE_MATCH)

    country = (candidate.country or "").upper()
    if gates.country_gate is not None:
        # Same trichotomy as the genre gate, on the country axis.
        if country in gates.country_gate:
            _role(candidate, country_match(country))
        elif country:
            return "country_gate"
        else:
            _role(candidate, UNVERIFIED_COUNTRY)
    elif country and country in directives.target_countries:
        _role(candidate, country_match(country))

    if directives.novelty:
        # Core artists are the profile, so leaving it means dropping them.
        if context.is_core_artist(candidate.artist):
            return "novelty_core"
        _role(candidate, NOVELTY_CANDIDATE)
    return None
