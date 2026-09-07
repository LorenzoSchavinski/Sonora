"""Intent-sensitive closed-form scoring of gated candidates: genre, recency,
locale, core and feedback terms minus exposure and penalties, under absolute
weights that are never renormalized.
"""
from __future__ import annotations

import logging
from collections import Counter

from app.catalog.alias_index import ArtistAliasIndex
from app.catalog.search.candidate import CandidateTrack
from app.catalog.text_normalize import normalize_dedup_key, track_key
from app.services.candidate_roles import TOPUP_LANE, UNVERIFIED_COUNTRY, UNVERIFIED_GENRE
from app.services.constraints.model import RankerContext, RankerDirectives, ResolvedArtist
from app.services.fuzzy_genre import stem_jaccard, tokens_of
from app.services.gates import genre_vector

# [all TUNE]
W_GENRE = 0.55
W_RECENCY = 0.10
W_LOCALE = 0.10
W_CORE = 0.10
W_EXPOSURE = 0.15
W_SENTIMENT = 0.15
# Ranked slice handed to the responder. [TUNE]
K_POOL = 15

# Recency ramp: full up to _RECENT_YEARS, zero from _OLD_YEARS on. [TUNE]
_RECENT_YEARS = 5
_OLD_YEARS = 30
# Recommendation counts within the exposure window that saturate the term.
# [TUNE]
_ARTIST_EXPOSURE_SCALE = 10
_GENRE_EXPOSURE_SCALE = 25
# Net likes minus dislikes on one artist that saturates the sentiment term.
# [TUNE]
_SENTIMENT_SCALE = 3
_FRESH_BONUS = 0.10
_UNKNOWN_EXCLUSIVE_PENALTY = 0.30
_UNKNOWN_GENRE_PENALTY = 0.05
_BAND_HIGH = 0.50
_BAND_MID = 0.25
_DIVERSITY_CAP = 2

logger = logging.getLogger(__name__)


def rank(
    candidates: list[CandidateTrack],
    directives: RankerDirectives,
    context: RankerContext,
    focus_artist: ResolvedArtist | None,
    current_year: int,
) -> list[CandidateTrack]:
    """Score, order and diversity-cap. Scores and bands are stamped on the
    candidates; the caller slices K_POOL off the returned list."""
    # Bind the history snapshot to this batch so profile lookups use the same
    # artist-identity rule as the diversity index below.
    context = context.for_batch(candidates)
    # One batch-wide index folds every artist spelling onto one key, registering
    # the whole population first so look-alike natives still contest a widening.
    focus_key: str | None = (
        None if focus_artist is None else normalize_dedup_key(focus_artist.name)
    )
    candidate_keys = [normalize_dedup_key(candidate.artist) for candidate in candidates]
    artist_keys = ArtistAliasIndex(
        candidate_keys if focus_key is None else [*candidate_keys, focus_key]
    )
    scored = []
    for candidate in candidates:
        score, exposure = _score(candidate, directives, context, current_year)
        candidate.rank_score = score
        candidate.score_band = _band(score)
        scored.append((
            # Total order: score desc, exposure asc, strict before top-up,
            # dedup key asc — reproducible for identical inputs.
            -score,
            exposure,
            TOPUP_LANE in candidate.roles,
            track_key(candidate.artist, candidate.title),
            candidate,
        ))
    scored.sort(key=lambda row: row[:4])

    head: list[CandidateTrack] = []
    tail: list[CandidateTrack] = []
    per_artist: Counter[str] = Counter()
    for *_, candidate in scored:
        key = normalize_dedup_key(candidate.artist)
        # `canonical` would hand back the key itself, so ask for the other-script
        # spelling and join it only when this pass already committed to it.
        peer = artist_keys.peer(key)
        artist_key = (
            peer if peer is not None and (peer == focus_key or peer in per_artist) else key
        )
        # Diversity overflow moves to the tail, never dropped; the
        # more_by_artist focus is exempt.
        if artist_key != focus_key and per_artist[artist_key] >= _DIVERSITY_CAP:
            tail.append(candidate)
            continue
        per_artist[artist_key] += 1
        head.append(candidate)
    result = head + tail
    top_score = result[0].rank_score if result else None
    logger.info(
        "[ranker-v2] ranked %d in, %d out, top_score=%s",
        len(candidates), len(result), top_score,
    )
    return result


def _score(
    candidate: CandidateTrack,
    directives: RankerDirectives,
    context: RankerContext,
    current_year: int,
) -> tuple[float, float]:
    """Final score plus the exposure term, which the tie-break also reads."""
    vector = genre_vector(candidate)
    exposure = _exposure(candidate, vector, context)
    core = 1.0 if context.is_core_artist(candidate.artist) else 0.0
    locale = 1.0 if (candidate.country or "").upper() in directives.target_countries else 0.0
    # Fresh doubles the exposure weight and rewards untouched corners of the
    # profile; the builder already checked that exposure data exists.
    exposure_weight = W_EXPOSURE * 2 if directives.fresh else W_EXPOSURE

    score = (
        W_GENRE * _genre_term(candidate, vector, directives, context)
        + W_RECENCY * _recency(candidate.release_year, current_year)
        + W_LOCALE * locale
        + (-W_CORE if directives.novelty else W_CORE) * core
        - exposure_weight * exposure
        + W_SENTIMENT * _sentiment(candidate.artist, directives, context)
    )
    if directives.fresh and _unexposed_profile_match(vector, context):
        score += _FRESH_BONUS
    score -= _penalties(candidate, vector, directives)
    # Collapses float noise (~1e-16) only, so a score mathematically equal to a
    # band threshold bands correctly.
    return max(-1.0, min(1.0, round(score, 12))), exposure


def _best_match(
    vector: list[str], targets: list[str]
) -> tuple[str | None, str | None, float]:
    """Strongest (genre, target) pair by stem-Jaccard, pairwise rather than over
    the flattened vector, which would dilute an exact hit toward 1/n."""
    vector_tokens = [tokens_of(genre) for genre in vector]
    best_genre: str | None = None
    best_target: str | None = None
    best_score = 0.0
    for target in targets:
        target_tokens = tokens_of(target)
        for genre, genre_tokens in zip(vector, vector_tokens):
            score = stem_jaccard(genre_tokens, target_tokens)
            if score > best_score:
                best_genre, best_target, best_score = genre, target, score
    return best_genre, best_target, best_score


def _genre_term(
    candidate: CandidateTrack,
    vector: list[str],
    directives: RankerDirectives,
    context: RankerContext,
) -> float:
    if not vector:
        # Unknown-genre default, ahead of the novelty modifiers: profile
        # overlap is 0 either way, so there is nothing to invert.
        if not context.genres_wanted_active:
            return 0.5
        if UNVERIFIED_GENRE not in candidate.roles:
            candidate.roles.append(UNVERIFIED_GENRE)
        return 0.0

    _, _, profile_overlap = _best_match(vector, context.profile_genres)
    _, _, target_score = _best_match(vector, directives.target_genres)
    if not context.genres_wanted_active:
        # Without explicit genre intent, novelty inverts the profile overlap
        # outright; seed-derived targets do not survive it.
        if directives.novelty:
            return -profile_overlap
        # Seed-derived targets score plainly; no targets at all falls back to
        # the profile, which an unmatched target set must NOT do.
        return target_score if directives.target_genres else profile_overlap

    if directives.exclusive_genres:
        # Exclusive: targets only, so novelty shows up in core/proposer.
        return target_score
    # Non-exclusive blend, profile component negated by novelty.
    return 0.7 * target_score + (-0.3 if directives.novelty else 0.3) * profile_overlap


def _recency(release_year: int | None, current_year: int) -> float:
    if release_year is None:
        return 0.5
    age = current_year - release_year
    if age <= _RECENT_YEARS:
        return 1.0
    if age >= _OLD_YEARS:
        return 0.0
    return (_OLD_YEARS - age) / (_OLD_YEARS - _RECENT_YEARS)


def _exposure(
    candidate: CandidateTrack, vector: list[str], context: RankerContext
) -> float:
    artist_recs = context.exposure_of(candidate.artist)
    # Exact match on both sides being lowercased: no fuzzy widening of history.
    genre_recs = max((context.genre_exposure.get(genre, 0) for genre in vector), default=0)
    return min(
        max(artist_recs / _ARTIST_EXPOSURE_SCALE, genre_recs / _GENRE_EXPOSURE_SCALE), 1.0
    )


def _sentiment(artist: str, directives: RankerDirectives, context: RankerContext) -> float:
    """Net feedback on the artist, saturating at ±_SENTIMENT_SCALE. Novelty drops
    the positive side: liked artists are what the request departs from."""
    net = context.sentiment_of(artist)
    if directives.novelty and net > 0:
        return 0.0
    return max(-_SENTIMENT_SCALE, min(_SENTIMENT_SCALE, net)) / _SENTIMENT_SCALE


def _unexposed_profile_match(vector: list[str], context: RankerContext) -> bool:
    """Fresh bonus: the candidate's best profile-genre match has no exposure
    in the window."""
    best_genre, _, score = _best_match(vector, context.profile_genres)
    # genre_exposure is keyed by what candidates were persisted as, not by the
    # profile's vocabulary, so probe with the candidate-side genre.
    return score > 0.0 and context.genre_exposure.get(best_genre, 0) == 0


def _penalties(
    candidate: CandidateTrack, vector: list[str], directives: RankerDirectives
) -> float:
    """Negatives applied after weighting: one per exclusive gate the candidate
    could not be verified against, plus the unknown-genre nudge."""
    total = 0.0
    if directives.exclusive_genres and UNVERIFIED_GENRE in candidate.roles:
        total += _UNKNOWN_EXCLUSIVE_PENALTY
    if directives.exclusive_countries and UNVERIFIED_COUNTRY in candidate.roles:
        total += _UNKNOWN_EXCLUSIVE_PENALTY
    if directives.exclude_genres_active and not vector:
        total += _UNKNOWN_GENRE_PENALTY
    return total


def _band(score: float) -> str:
    if score >= _BAND_HIGH:
        return "high"
    return "mid" if score >= _BAND_MID else "low"
