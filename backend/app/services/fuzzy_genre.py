"""Token-overlap Jaccard similarity for genre matching (spec §5.5).

Single overlap function for every genre comparison in the v2 flow (§11).
Stem matching (prefix substring >= 5 chars) resolves 'japanese metal' vs
'japanese metalcore' without letting 'hard rock' match 'japanese rock' on the
shared 'rock' token alone.
"""
from __future__ import annotations

import re

DEFAULT_THRESHOLD = 0.5
STEM_MIN_LENGTH = 5

_TOKEN_SPLIT = re.compile(r"[\s\-/]+")


def tokens_of(genre: str) -> set[str]:
    """Lowercase, split on whitespace/hyphen/slash."""
    if not genre:
        return set()
    parts = _TOKEN_SPLIT.split(genre.strip().lower())
    return {p for p in parts if p}


def _token_equivalent(a: str, b: str) -> bool:
    """Equal, or one is a prefix of the other with at least STEM_MIN_LENGTH chars."""
    if a == b:
        return True
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    return len(shorter) >= STEM_MIN_LENGTH and longer.startswith(shorter)


def stem_jaccard(a: set[str], b: set[str]) -> float:
    """Jaccard over stem-equivalent tokens: 'metal' counts as 'metalcore'."""
    if not a or not b:
        return 0.0
    matched_b: set[str] = set()
    match_count = 0
    for ta in a:
        for tb in b:
            if tb in matched_b:
                continue
            if _token_equivalent(ta, tb):
                matched_b.add(tb)
                match_count += 1
                break
    union = len(a) + len(b) - match_count
    return match_count / union if union else 0.0


def genres_overlap(g1: str, g2: str, threshold: float = DEFAULT_THRESHOLD) -> bool:
    """Two genres are close enough when stem-Jaccard of their tokens >= threshold."""
    t1 = tokens_of(g1)
    t2 = tokens_of(g2)
    if t1 == t2:
        return True
    return stem_jaccard(t1, t2) >= threshold


def any_overlap(
    track_genres: set[str],
    allowed_genres: set[str],
    threshold: float = DEFAULT_THRESHOLD,
) -> bool:
    """True when any (track, allowed) pair overlaps."""
    if not track_genres or not allowed_genres:
        return False
    return any(
        genres_overlap(tg, ag, threshold)
        for tg in track_genres
        for ag in allowed_genres
    )
