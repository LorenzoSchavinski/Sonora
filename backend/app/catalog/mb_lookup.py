"""MusicBrainz local Postgres lookup.

Looks up (title, artist) pair against `app_search` schema in
the self-hosted MB database. Returns curated genres, folksonomy tags, country,
and credited instruments for the recording.

Self-disables on init failure: playlist import still works without enrichment.
"""
from __future__ import annotations

import asyncio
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
_pool_lock: asyncio.Lock | None = None
_disabled = False


def _get_pool_lock() -> asyncio.Lock:
    global _pool_lock
    if _pool_lock is None:
        _pool_lock = asyncio.Lock()
    return _pool_lock

# genres come from `musicbrainz.genre` (controlled vocab);
# tags are the folksonomy from `recording_tag` / `artist_tag`.
# country + instruments come from `app_search` helper tables.
#
# Tag sourcing: many recordings (especially Japanese / niche metal) carry no
# recording-level tags while the artist is richly tagged. `tag_src` unions
# recording_tag and artist_tag association rows so a recording inherits its
# artist's tags when its own row set is empty. array_agg(DISTINCT ...) collapses
# overlap between the two sources. Country and instruments stay recording-bound.
#
# Determinism: a single (title, artist) pair can match many recordings
# (live takes, comps, regional releases). GROUP BY includes rn.recording_id so
# each candidate stays its own row, then ORDER BY picks the one with the most
# distinct genres (then tags, then recording_id) before LIMIT 1.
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
LEFT JOIN (
    SELECT rt.recording AS recording_id, NULL::int AS artist_id, rt.tag
    FROM musicbrainz.recording_tag rt
    WHERE rt.count > 0
    UNION ALL
    SELECT NULL::int AS recording_id, at.artist AS artist_id, at.tag
    FROM musicbrainz.artist_tag at
    WHERE at.count > 0
) tag_src
       ON tag_src.recording_id = rn.recording_id
       OR tag_src.artist_id = rn.artist_id
LEFT JOIN musicbrainz.tag t ON tag_src.tag = t.id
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
GROUP BY rn.recording_id, rn.mbid, rn.name, an.name, ac.country_name
ORDER BY
    count(DISTINCT g.name) DESC NULLS LAST,
    count(DISTINCT t.name) DESC NULLS LAST,
    rn.recording_id
LIMIT 1
"""


async def _get_pool() -> asyncpg.Pool | None:
    global _pool, _disabled
    if _disabled:
        return None
    if _pool is not None:
        return _pool
    async with _get_pool_lock():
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
                min_size=settings.MUSICBRAINZ_POOL_MIN,
                max_size=settings.MUSICBRAINZ_POOL_MAX,
                command_timeout=settings.MUSICBRAINZ_QUERY_TIMEOUT,
                server_settings={"application_name": settings.MUSICBRAINZ_USER_AGENT},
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
    label_artist = artist or "?"
    label_title = title or "?"
    if not title or not artist:
        print(f"[mb-lookup] miss: {label_artist} — {label_title}", flush=True)
        return None
    pool = await _get_pool()
    if pool is None:
        print(f"[mb-lookup] miss: {label_artist} — {label_title}", flush=True)
        return None

    title_loose = normalize_loose(_clean_title(title))
    if not title_loose:
        print(f"[mb-lookup] miss: {label_artist} — {label_title}", flush=True)
        return None

    candidates = _split_artists(artist) or [artist]
    for candidate in candidates:
        artist_loose = normalize_loose(_primary_artist(candidate))
        if not artist_loose:
            continue
        row = await _try(pool, _LOOKUP_QUERY, title_loose, artist_loose)
        if row:
            result = _row_to_dict(row)
            n_genres = len(result.get("genres") or [])
            n_tags = len(result.get("tags") or [])
            if n_genres == 0 and n_tags == 0:
                print(f"[mb-lookup] miss: {label_artist} — {label_title}", flush=True)
            else:
                print(
                    f"[mb-lookup] hit: {label_artist} — {label_title} (genres={n_genres}, tags={n_tags})",
                    flush=True,
                )
            return result
    print(f"[mb-lookup] miss: {label_artist} — {label_title}", flush=True)
    return None
