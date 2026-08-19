"""Hard gates over enriched candidates (spec §5.2, §5.4–§5.8).

Deterministic stage between enrichment and the ranker: every drop is evidence
of a violation, counted per reason for the §15 funnel, and every survivor
carries the roles the ranker (§11) and the responder (§13) read.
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
    """§11's single genre representation: MB genres + Last.fm tags, lowercased.

    Not deduplicated — every consumer takes a max over pairs, never a count.
    """
    return [g.strip().lower() for g in (*candidate.genres, *candidate.tags) if g.strip()]


def apply_gates(
    candidates: list[CandidateTrack],
    gates: Gates,
    directives: RankerDirectives,
    context: RankerContext,
) -> tuple[list[CandidateTrack], dict[str, int]]:
    """Return the survivors plus per-reason drop counts."""
    # Both key pools are bound to the batch before the first test: whether a
    # romanization names one artist is a property of the population, not of the
    # candidate holding it (see constraints/model.py). The population is the
    # batch as it arrived — dropping a candidate mid-loop does not make a
    # contested romanization any less contested.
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
    # §5.4: the primary credit is projected onto `artist` upstream, so a
    # featured guest of a blocked artist survives.
    if gates.blocks_artist(candidate.artist):
        return "artist_block"
    if gates.blocks_track(candidate.artist, candidate.title):
        return "track_block"

    vector = genre_vector(candidate)
    # §5.5 asymmetry: exclusion demands evidence of violation, so a candidate
    # without genre metadata survives here (it is penalized in §11 instead).
    if any_overlap(set(vector), set(gates.exclude_genres)):
        return "exclude_genres"

    if gates.genre_gate is not None:
        # OWNER-3 evidence-based exclusive (§5.6): proven overlap is kept and
        # marked; a non-empty vector that matches no target is a proven
        # violation; an empty vector is unverifiable, so it is kept, flagged,
        # and carries §11's −0.30 rather than being dropped as P10 asked.
        if any_overlap(set(vector), set(gates.genre_gate)):
            _role(candidate, EXPLICIT_GENRE_MATCH)
        elif vector:
            return "genre_gate"
        else:
            _role(candidate, UNVERIFIED_GENRE)
    elif context.genres_wanted_active and any_overlap(set(vector), set(directives.target_genres)):
        # Non-exclusive genres_wanted: no gate, but the responder still needs
        # to know which picks actually match the request (§5.6).
        _role(candidate, EXPLICIT_GENRE_MATCH)

    country = (candidate.country or "").upper()
    if gates.country_gate is not None:
        # §5.7 repeats §5.6's trichotomy on the country axis.
        if country in gates.country_gate:
            _role(candidate, country_match(country))
        elif country:
            return "country_gate"
        else:
            _role(candidate, UNVERIFIED_COUNTRY)
    elif country and country in directives.target_countries:
        _role(candidate, country_match(country))

    if directives.novelty:
        # §5.8: core artists are the profile, so leaving it means dropping them.
        if context.is_core_artist(candidate.artist):
            return "novelty_core"
        _role(candidate, NOVELTY_CANDIDATE)
    return None
