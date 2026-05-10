"""MusicBrainz local Postgres lookup.

Looks up (title, artist) pair against `app_search` schema in
the self-hosted MB database. Returns curated genres, folksonomy tags, country,
and credited instruments for the recording.

Self-disables on init failure: playlist import still works without enrichment.
"""
from __future__ import annotations

import logging
import re
from typing import Any

import asyncpg

from app.catalog.text_normalize import normalize_loose
from app.config import get_settings

# Strip "feat. X", "(feat. X)", "ft. X" type suffixes from titles
_FEAT_RE = re.compile(
    r"\s*[\(\[\-–—]?\s*(feat\.?|featuring|ft\.?|with)\s+[^\)\]]*[\)\]]?",
    re.IGNORECASE,
)


def _clean_title(title: str) -> str:
    """Strip feat/featuring suffix before MB lookup."""
    return _FEAT_RE.sub("", title).strip(" -–—")


def _primary_artist(artist: str) -> str:
    """Take first artist when multi-credited (comma or feat)."""
    artist = _FEAT_RE.sub("", artist).strip()
    for sep in [",", " & ", " feat. ", " ft. ", " x "]:
        if sep in artist:
            return artist.split(sep)[0].strip()
    return artist


# Catalog providers join multi-artist credits with various separators
_ARTIST_SPLIT_RE = re.compile(
    r"\s*(?:,|;| & | feat\.? | ft\.? | featuring | with )\s*",
    re.IGNORECASE,
)


def _split_artists(artist: str) -> list[str]:
    if not artist:
        return []
    parts = [p.strip() for p in _ARTIST_SPLIT_RE.split(artist)]
    return [p for p in parts if p]


logger = logging.getLogger(__name__)

_pool: asyncpg.Pool | None = None
_disabled = False

# genres come from `musicbrainz.genre` (controlled vocab);
# tags are the folksonomy from `recording_tag`
# country + instruments come from `app_search` helper tables.
_LOOKUP_QUERY = """
SELECT
    rn.mbid::text AS mbid,
    rn.name AS title,
    an.name AS artist,
    array_agg(DISTINCT g.name) FILTER (WHERE g.name IS NOT NULL) AS genres,
    array_agg(DISTINCT t.name) FILTER (
        WHERE t.name IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM musicbrainz.genre WHERE name = t.name)
    ) AS tags,
    ac.country_name AS country,
    array_agg(DISTINCT ri.instrument_name) FILTER (
        WHERE ri.instrument_name IS NOT NULL
    ) AS instruments
FROM app_search.recording_norm rn
JOIN app_search.artist_norm an ON an.artist_id = rn.artist_id
LEFT JOIN musicbrainz.recording_tag rtag
       ON rtag.recording = rn.recording_id AND rtag.count > 0
LEFT JOIN musicbrainz.tag t ON rtag.tag = t.id
LEFT JOIN musicbrainz.genre g ON g.name = t.name
LEFT JOIN app_search.artist_country ac ON ac.artist_id = rn.artist_id
LEFT JOIN app_search.recording_instruments ri ON ri.recording_id = rn.recording_id
WHERE rn.normalized_loose = $1
  AND (
    an.normalized_loose = $2
    OR EXISTS (
        SELECT 1 FROM app_search.artist_alias_norm aa
        WHERE aa.artist_id = rn.artist_id
          AND aa.normalized_loose = $2
    )
  )
GROUP BY rn.mbid, rn.name, an.name, ac.country_name
LIMIT 1
"""


async def _get_pool() -> asyncpg.Pool | None:
    """Lazy-init the asyncpg pool. Returns None if MB is disabled or unreachable."""
    global _pool, _disabled
    if _disabled:
        return None
    if _pool is not None:
        return _pool
    settings = get_settings()
    if not settings.MUSICBRAINZ_ENABLED:
        _disabled = True
        return None
    try:
        _pool = await asyncpg.create_pool(
            dsn=settings.MUSICBRAINZ_DB_URL,
            min_size=1,
            max_size=5,
            command_timeout=10.0,
        )
        return _pool
    except Exception as exc:
        logger.warning("MusicBrainz pool init failed, disabling MB lookup: %s", exc)
        _disabled = True
        return None


async def _try(pool: asyncpg.Pool, query: str, p1: str, p2: str) -> asyncpg.Record | None:
    """Run a single parameterised query; swallows errors so the caller can continue."""
    try:
        async with pool.acquire() as conn:
            return await conn.fetchrow(query, p1, p2)
    except Exception as exc:
        logger.warning("MB query failed: %s", exc)
        return None


def _row_to_dict(row: asyncpg.Record) -> dict[str, Any]:
    return {
        "title": row["title"],
        "artist": row["artist"],
        "mbid": row["mbid"],
        "genres": list(row["genres"] or []),
        "tags": list(row["tags"] or []),
        "country": row["country"],
        "instruments": list(row["instruments"] or []),
    }


async def lookup_track(title: str, artist: str) -> dict[str, Any] | None:
    """Lookup (title, artist) in MB via loose-normalized exact match.

    Returns {title, artist, mbid, genres, tags, country, instruments} or None.
    Lists may be empty; country may be None.
    """
    if not title or not artist:
        return None
    pool = await _get_pool()
    if pool is None:
        return None

    title_loose = normalize_loose(_clean_title(title))
    if not title_loose:
        return None

    candidates = _split_artists(artist) or [artist]
    for candidate in candidates:
        artist_loose = normalize_loose(_primary_artist(candidate))
        if not artist_loose:
            continue
        row = await _try(pool, _LOOKUP_QUERY, title_loose, artist_loose)
        if row:
            return _row_to_dict(row)
    return None
