"""Candidate role vocabulary (spec §13): the single owner of every role string.

The gates (§5.4–§5.8), the ranker (§11), the responder prompt and the output
validation (§13) all import from here — no other module spells a role literal.
Values are frozen: existing tests assert them verbatim.
"""
from __future__ import annotations

EXPLICIT_GENRE_MATCH = "explicit_genre_match"
UNVERIFIED_GENRE = "unverified_genre"
UNVERIFIED_COUNTRY = "unverified_country"
NOVELTY_CANDIDATE = "novelty_candidate"
MORE_BY_ARTIST = "more_by_artist"
TOPUP_LANE = "topup_lane"
VALIDATION_BACKFILL = "validation_backfill"

_COUNTRY_PREFIX = "country_match("
_SEED_PREFIX = "seed_neighbor(seed="


def country_match(code: str) -> str:
    """§5.7 parameterized role, e.g. country_match(BR)."""
    return f"{_COUNTRY_PREFIX}{code})"


def seed_neighbor(seed: str) -> str:
    """§5.1/§5.2 parameterized role, e.g. seed_neighbor(seed=Daft Punk)."""
    return f"{_SEED_PREFIX}{seed})"


def parse_country_match(role: str) -> str | None:
    """The ISO code inside a country_match role, or None for any other role."""
    if role.startswith(_COUNTRY_PREFIX) and role.endswith(")"):
        return role[len(_COUNTRY_PREFIX):-1]
    return None


def parse_seed_neighbor(role: str) -> str | None:
    """The seed name inside a seed_neighbor role, or None for any other role."""
    if role.startswith(_SEED_PREFIX) and role.endswith(")"):
        return role[len(_SEED_PREFIX):-1]
    return None
