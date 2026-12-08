"""Token-overlap Jaccard similarity, the single genre comparison in the flow.

Stem matching (prefix >= 5 chars) resolves 'japanese metal' vs 'japanese
metalcore' without letting 'hard rock' match 'japanese rock' on 'rock' alone.
"""
from __future__ import annotations

import re

DEFAULT_THRESHOLD = 0.5
STEM_MIN_LENGTH = 5

_TOKEN_SPLIT = re.compile(r"[\s\-/]+")


def token_list(genre: str) -> list[str]:
    """Lowercase, split on whitespace/hyphen/slash, in order."""
    return [p for p in _TOKEN_SPLIT.split(genre.lower()) if p]


def tokens_of(genre: str) -> set[str]:
    return set(token_list(genre))


def _token_equivalent(a: str, b: str) -> bool:
    """Equal, or one is a prefix of the other with at least STEM_MIN_LENGTH chars."""
    if a == b:
        return True
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    return len(shorter) >= STEM_MIN_LENGTH and longer.startswith(shorter)


def stem_jaccard(a: set[str], b: set[str]) -> float:
    """Jaccard over stem-equivalent tokens: 'metal' counts as 'metalcore'.
    Maximum bipartite matching, not greedy — greedy is hash-order dependent."""
    if not a or not b:
        return 0.0
    b_tokens = list(b)
    match_of_b: dict[str, str] = {}

    def augment(ta: str, seen: set[str]) -> bool:
        for tb in b_tokens:
            if tb in seen or not _token_equivalent(ta, tb):
                continue
            seen.add(tb)
            if tb not in match_of_b or augment(match_of_b[tb], seen):
                match_of_b[tb] = ta
                return True
        return False

    match_count = 0
    for ta in a:
        if augment(ta, set()):
            match_count += 1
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
