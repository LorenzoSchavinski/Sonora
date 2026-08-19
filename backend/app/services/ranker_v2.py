"""Intent-sensitive ranker (spec §11): closed-form scoring of gated candidates.

score = W_GENRE·genre + W_RECENCY·recency + W_LOCALE·locale + W_CORE·core
        − W_EXPOSURE·exposure + penalties

Weights are absolute and never renormalized. Legacy `ranker.py` still serves
the pre-v2 path; nothing is shared between them.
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

# §11 weights. [all TUNE]
W_GENRE = 0.55
W_RECENCY = 0.10
W_LOCALE = 0.10
W_CORE = 0.10
W_EXPOSURE = 0.15
# Ranked slice handed to the responder (§11, §12). [TUNE]
K_POOL = 15

# Recency ramp: full up to _RECENT_YEARS, zero from _OLD_YEARS on. [TUNE]
_RECENT_YEARS = 5
_OLD_YEARS = 30
# Exposure normalizers: 10 recommendations of an artist, 25 of a genre, both
# within the 90-day window, saturate the term. [TUNE]
_ARTIST_EXPOSURE_SCALE = 10
_GENRE_EXPOSURE_SCALE = 25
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
    # The profile lookups ride on the same population rule as the diversity
    # index below, so the history snapshot is bound to this batch first: a
    # romanization two credits share names neither of them, and neither takes
    # the core bonus or the exposure penalty (see constraints/model.py).
    context = context.for_batch(candidates)
    # One index for the whole batch: it folds every spelling of an artist onto
    # the first key seen, which both exempts the §5.3 focus artist when the
    # catalog credits it romanized and keeps two spellings of the same artist
    # on a single diversity counter instead of two.
    #
    # The whole artist population is registered before the first fold, exactly
    # as the batch dedup does (see app/services/dedup.py): the index widens
    # identity only when a romanization names one other key, so it has to see
    # every spelling to know that. Registering as we counted would hide the
    # crowd from it — a Latin spelling seen first would be the only key on file,
    # and two unrelated native artists that merely read alike would each fold
    # onto it, corrupting both the diversity counts and the focus exemption.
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
            # §11 total order: score desc, exposure asc, strict before top-up,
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
        # Every key is indexed, so `canonical` would only hand back the key
        # itself; the fold has to ask for the other-script spelling directly and
        # join it when that spelling is one this pass already committed to — the
        # focus artist, or an artist already on a counter. `peer` is None as soon
        # as the romanization is shared by more than one other key, which is what
        # keeps two natives reading alike on two counters.
        peer = artist_keys.peer(key)
        artist_key = (
            peer if peer is not None and (peer == focus_key or peer in per_artist) else key
        )
        # §11 diversity: overflow moves to the tail, never dropped; the
        # more_by_artist focus is exempt (§5.3).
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
    # §5.9: fresh doubles the exposure weight and rewards untouched corners of
    # the profile; the builder already checked that exposure data exists.
    exposure_weight = W_EXPOSURE * 2 if directives.fresh else W_EXPOSURE

    score = (
        W_GENRE * _genre_term(candidate, vector, directives, context)
        + W_RECENCY * _recency(candidate.release_year, current_year)
        + W_LOCALE * locale
        + (-W_CORE if directives.novelty else W_CORE) * core
        - exposure_weight * exposure
    )
    if directives.fresh and _unexposed_profile_match(vector, context):
        score += _FRESH_BONUS
    score -= _penalties(candidate, vector, directives)
    # Collapses float-representation noise (~1e-16) only, so a mathematically-
    # exact band threshold value bands correctly; genuine sub-nanoscale score
    # differences are preserved for §11's exact thresholds.
    return max(-1.0, min(1.0, round(score, 12))), exposure


def _best_match(vector: list[str], targets: list[str]) -> tuple[str | None, float]:
    """Strongest (genre, target) pair by stem-Jaccard — §11's pairwise max.

    Pairwise rather than over the flattened vector: flattening dilutes an exact
    hit toward 1/n, which would punish precisely the candidates the gates
    marked `explicit_genre_match`.
    """
    vector_tokens = [tokens_of(genre) for genre in vector]
    best_target: str | None = None
    best_score = 0.0
    for target in targets:
        target_tokens = tokens_of(target)
        for genre_tokens in vector_tokens:
            score = stem_jaccard(genre_tokens, target_tokens)
            if score > best_score:
                best_target, best_score = target, score
    return best_target, best_score


def _genre_term(
    candidate: CandidateTrack,
    vector: list[str],
    directives: RankerDirectives,
    context: RankerContext,
) -> float:
    if not vector:
        # §11 unknown-genre default, ahead of the novelty modifiers: an
        # unverifiable track is no evidence of profile membership, so there is
        # nothing for the inversion to invert (profile overlap is 0 regardless).
        if not context.genres_wanted_active:
            return 0.5
        if UNVERIFIED_GENRE not in candidate.roles:
            candidate.roles.append(UNVERIFIED_GENRE)
        return 0.0

    _, profile_overlap = _best_match(vector, context.profile_genres)
    _, target_score = _best_match(vector, directives.target_genres)
    if not context.genres_wanted_active:
        # §11: without explicit genre intent, novelty inverts the profile
        # overlap outright — seed-derived targets do not survive the inversion.
        if directives.novelty:
            return -profile_overlap
        # Seed-derived targets score plainly; no targets at all falls back to
        # the profile, which an unmatched target set must NOT do.
        return target_score if directives.target_genres else profile_overlap

    if directives.exclusive_genres:
        # §5.6 exclusive: targets only, so novelty shows up in core/proposer.
        return target_score
    # §5.6 non-exclusive blend, with the profile component negated by novelty.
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
    # Exposure keys are persisted lowercased genre strings and the vector is
    # lowercased, so this is an exact match — no fuzzy widening of history.
    genre_recs = max((context.genre_exposure.get(genre, 0) for genre in vector), default=0)
    return min(
        max(artist_recs / _ARTIST_EXPOSURE_SCALE, genre_recs / _GENRE_EXPOSURE_SCALE), 1.0
    )


def _unexposed_profile_match(vector: list[str], context: RankerContext) -> bool:
    """§11 fresh bonus: the candidate's best profile-genre match has no
    exposure in the window."""
    best_genre, score = _best_match(vector, context.profile_genres)
    return score > 0.0 and context.genre_exposure.get(best_genre, 0) == 0


def _penalties(
    candidate: CandidateTrack, vector: list[str], directives: RankerDirectives
) -> float:
    """§11 negatives, applied after weighting: one per exclusive gate the
    candidate could not be verified against, plus the unknown-genre nudge."""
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
