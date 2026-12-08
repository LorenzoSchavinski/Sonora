"""MusicBrainz local Postgres lookup against the `app_search` schema: resolves
artists and recordings, returns genres, tags, country and instruments.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any

import asyncpg

from app.catalog.alias_index import ArtistAliasIndex, TrackAliasIndex
from app.catalog.text_normalize import (
    alias_identity_enabled,
    canonical_title,
    credit_names,
    mb_query_key,
    normalize_dedup_key,
    primary_credit,
    track_key,
)
from app.config import get_settings

# Collaboration credits in titles: bracketed, or trailing without bare "with"
# ("To Be With You"). Leading whitespace required, so no marker splits mid-word.
_TITLE_CREDIT_RE = re.compile(
    r"""(?: \s*[\(\[]\s*(?:feat\.?|featuring|ft\.?|with)\s+[^\)\]]*[\)\]]
          | \s+(?:feat\.?|featuring|ft\.?)\s+.*$
        )""",
    re.IGNORECASE | re.VERBOSE,
)


def _clean_title(title: str) -> str:
    """Strip collaboration credits before MB lookup."""
    cleaned = _TITLE_CREDIT_RE.sub("", title).strip(" -–—")
    # A reducer that empties its input has failed; keep the raw title rather
    # than hand the lookup an empty key.
    return canonical_title(cleaned or title)


def _primary_artist(artist: str) -> str:
    """Take the lead artist from an explicit collaboration credit."""
    reduced = primary_credit(artist).strip()
    # Same never-empty contract as `_clean_title`.
    return reduced or artist


logger = logging.getLogger(__name__)


class MusicBrainzUnavailable(Exception):
    """MB never answered, as distinct from a lookup that matched nothing. Raised by
    the canonicalization primitives only; enrichment paths stay best-effort."""


# A pool-init failure only disables MB for this long: the backend is routinely
# started before the MB docker stack finishes booting and must recover on its own.
_POOL_INIT_RETRY_COOLDOWN_S = 60.0

_pool: asyncpg.Pool | None = None
_pool_lock: asyncio.Lock | None = None
_disabled = False  # config-level opt-out, permanent
_init_failed_at: float | None = None


def _get_pool_lock() -> asyncio.Lock:
    global _pool_lock
    if _pool_lock is None:
        _pool_lock = asyncio.Lock()
    return _pool_lock

# One (title, artist) pair matches many recordings, so the most annotated row wins
# on the COMBINED genre + tag count, recording_id breaking ties. Release year is
# computed after LIMIT 1 so it cannot reach the ORDER BY and reorder by date.
_LOOKUP_QUERY = """
WITH picked AS (
    SELECT
        rn.recording_id,
        rn.mbid::text AS mbid,
        rn.name AS title,
        an.name AS artist,
        an.mbid::text AS artist_id,
        tags.genres,
        tags.tags,
        tags.artist_genres,
        tags.artist_tags,
        ac.country_name AS country,
        array_agg(DISTINCT ri.instrument_name) FILTER (
            WHERE ri.instrument_name IS NOT NULL
        ) AS instruments,
        tags.annotation_count
    FROM app_search.recording_norm rn
    JOIN app_search.artist_norm an ON an.artist_id = rn.artist_id
    -- Recording tags and artist tags each fetched by an index lookup on their
    -- own PK column (recording_tag.recording, artist_tag.artist), correlated
    -- to this row — not a single join over the whole tag union, which forced
    -- a nested loop across every recording/artist pair. Each list keeps its own
    -- level and comes most-voted first, since every reader caps its head.
    LEFT JOIN LATERAL (
        SELECT
            array_agg(n ORDER BY votes DESC, n)
                FILTER (WHERE NOT on_artist AND g.name IS NOT NULL) AS genres,
            array_agg(n ORDER BY votes DESC, n)
                FILTER (WHERE NOT on_artist AND g.name IS NULL) AS tags,
            array_agg(n ORDER BY votes DESC, n)
                FILTER (WHERE on_artist AND g.name IS NOT NULL) AS artist_genres,
            array_agg(n ORDER BY votes DESC, n)
                FILTER (WHERE on_artist AND g.name IS NULL) AS artist_tags,
            count(DISTINCT n) FILTER (WHERE g.name IS NOT NULL) + count(DISTINCT n) AS annotation_count
        FROM (
            SELECT t.name AS n, rt.count AS votes, false AS on_artist
            FROM musicbrainz.recording_tag rt
            JOIN musicbrainz.tag t ON t.id = rt.tag
            WHERE rt.recording = rn.recording_id AND rt.count > 0
            UNION ALL
            SELECT t.name AS n, at.count AS votes, true AS on_artist
            FROM musicbrainz.artist_tag at
            JOIN musicbrainz.tag t ON t.id = at.tag
            WHERE at.artist = rn.artist_id AND at.count > 0
        ) src
        LEFT JOIN musicbrainz.genre g ON g.name = src.n
    ) tags ON true
    LEFT JOIN app_search.artist_country ac ON ac.artist_id = rn.artist_id
    LEFT JOIN app_search.recording_instruments ri ON ri.recording_id = rn.recording_id
    WHERE rn.normalized_loose = $1
      AND (
        an.normalized_loose = $2
        OR (
          $3::boolean
          AND EXISTS (
            SELECT 1 FROM app_search.artist_alias_norm aa
            WHERE aa.artist_id = rn.artist_id
              AND aa.normalized_loose = $2
          )
        )
      )
    GROUP BY rn.recording_id, rn.mbid, rn.name, an.name, an.mbid, ac.country_name,
             tags.genres, tags.tags, tags.artist_genres, tags.artist_tags,
             tags.annotation_count
    ORDER BY annotation_count DESC, rn.recording_id
    LIMIT 1
)
SELECT
    picked.*,
    (
        SELECT min(rel.date_year)
        FROM musicbrainz.track tr
        JOIN musicbrainz.medium med ON med.id = tr.medium
        JOIN (
            SELECT release, date_year FROM musicbrainz.release_country
            UNION ALL
            SELECT release, date_year FROM musicbrainz.release_unknown_country
        ) rel ON rel.release = med.release
        WHERE tr.recording = picked.recording_id
          AND rel.date_year IS NOT NULL
    ) AS release_year
FROM picked
"""


def pool_status() -> dict[str, Any]:
    """Pool state for /health, without triggering a connection attempt. Reads
    MUSICBRAINZ_ENABLED directly, before the first lookup sets `_disabled`."""
    if _disabled or not get_settings().MUSICBRAINZ_ENABLED:
        return {"status": "disabled"}
    if _pool is not None:
        return {"status": "up", "size": _pool.get_size()}
    if _init_failed_at is not None:
        # The failure is temporary: say when the next lookup will retry the pool.
        elapsed = time.monotonic() - _init_failed_at
        retry_in = max(0.0, _POOL_INIT_RETRY_COOLDOWN_S - elapsed)
        return {"status": "init_failed", "retry_in": round(retry_in, 1)}
    return {"status": "not_started"}


async def close_pool() -> None:
    """Close the shared MusicBrainz pool once, including repeated cleanup."""
    global _pool
    async with _get_pool_lock():
        pool = _pool
        _pool = None
        if pool is not None:
            await pool.close()


async def _get_pool() -> asyncpg.Pool | None:
    global _pool, _disabled, _init_failed_at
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
        if _init_failed_at is not None:
            elapsed = time.monotonic() - _init_failed_at
            if elapsed < _POOL_INIT_RETRY_COOLDOWN_S:
                return None
            logger.info("MusicBrainz pool init retry after %.0fs cooldown", elapsed)
        try:
            _pool = await asyncpg.create_pool(
                dsn=settings.MUSICBRAINZ_DB_URL,
                min_size=settings.MUSICBRAINZ_POOL_MIN,
                max_size=settings.MUSICBRAINZ_POOL_MAX,
                command_timeout=settings.MUSICBRAINZ_QUERY_TIMEOUT,
                server_settings={"application_name": settings.MUSICBRAINZ_USER_AGENT},
            )
            _init_failed_at = None
            return _pool
        except Exception as exc:
            _init_failed_at = time.monotonic()
            logger.warning(
                "MusicBrainz pool init failed, disabling MB lookup for %ds: %s: %s",
                int(_POOL_INIT_RETRY_COOLDOWN_S), type(exc).__name__, exc,
            )
            return None


async def _try(pool: asyncpg.Pool, query: str, *params: Any) -> asyncpg.Record | None:
    """Run a single parameterised query; swallows errors so the caller can continue."""
    try:
        async with pool.acquire() as conn:
            return await conn.fetchrow(query, *params)
    except Exception as exc:
        logger.warning("MB query failed: %s: %s", type(exc).__name__, exc)
        return None


async def _try_all(pool: asyncpg.Pool, query: str, *params: Any) -> list[asyncpg.Record]:
    """Multi-row variant of `_try`."""
    try:
        async with pool.acquire() as conn:
            return await conn.fetch(query, *params)
    except Exception as exc:
        logger.debug("MB query failed: %s: %s", type(exc).__name__, exc)
        return []


# Raising counterparts of `_get_pool`/`_try`/`_try_all`, for the canonicalization
# primitives: a None pool says nothing about the entity looked up.


async def _require_pool() -> asyncpg.Pool:
    pool = await _get_pool()
    if pool is None:
        raise MusicBrainzUnavailable("musicbrainz pool unavailable")
    return pool


async def ensure_pool() -> None:
    """Force a real connection attempt, for callers that must fail before their first lookup."""
    await _require_pool()


async def _fetch_row(pool: asyncpg.Pool, query: str, *params: Any) -> asyncpg.Record | None:
    try:
        async with pool.acquire() as conn:
            return await conn.fetchrow(query, *params)
    except Exception as exc:
        raise MusicBrainzUnavailable(f"musicbrainz query failed: {type(exc).__name__}: {exc}") from exc


async def _fetch_rows(pool: asyncpg.Pool, query: str, *params: Any) -> list[asyncpg.Record]:
    try:
        async with pool.acquire() as conn:
            return await conn.fetch(query, *params)
    except Exception as exc:
        raise MusicBrainzUnavailable(f"musicbrainz query failed: {type(exc).__name__}: {exc}") from exc


ARTIST_LEVEL = {"genres": "artist_genres", "tags": "artist_tags"}


def _row_to_dict(row: asyncpg.Record) -> dict[str, Any]:
    result = {
        "title": row["title"],
        "artist": row["artist"],
        "mbid": row["mbid"],
        "genres": list(row["genres"] or []),
        "tags": list(row["tags"] or []),
        "artist_genres": list(row["artist_genres"] or []),
        "artist_tags": list(row["artist_tags"] or []),
        "country": row["country"],
        "instruments": list(row["instruments"] or []),
        "release_year": row["release_year"],
    }
    try:
        result["artist_id"] = row["artist_id"]
    except (KeyError, IndexError):
        pass
    return result


async def lookup_track(title: str, artist: str) -> dict[str, Any] | None:
    """Lookup (title, artist) via loose-normalized exact match, or None when nothing
    matches. Country is a NAME, not a code. Raises when the pool cannot answer."""
    label_artist = artist or "?"
    label_title = title or "?"
    if not title or not artist:
        logger.debug("miss: %s — %s", label_artist, label_title)
        return None
    pool = await _get_pool()
    if pool is None:
        raise MusicBrainzUnavailable("musicbrainz pool unavailable")

    title_loose = mb_query_key(_clean_title(title))
    if not title_loose:
        logger.debug("miss: %s — %s", label_artist, label_title)
        return None

    for name in credit_names(artist):
        artist_loose = mb_query_key(name)
        if not artist_loose:
            continue
        row = await _fetch_row(
            pool, _LOOKUP_QUERY, title_loose, artist_loose, alias_identity_enabled()
        )
        if row:
            result = _row_to_dict(row)
            n_genres = len(result["genres"])
            n_tags = len(result["tags"])
            n_artist = len(result["artist_genres"]) + len(result["artist_tags"])
            if n_genres == 0 and n_tags == 0 and n_artist == 0:
                logger.debug("miss: %s — %s", label_artist, label_title)
            else:
                logger.debug(
                    "hit: %s — %s (genres=%d, tags=%d, artist=%d)",
                    label_artist, label_title, n_genres, n_tags, n_artist,
                )
            return result
    logger.debug("miss: %s — %s", label_artist, label_title)
    return None


# Artist-level primitives for the constraint builder. Genres need both sources,
# since an entity can carry a curated genre with no matching tag row.


def _merge_unique(*groups: list[str] | None) -> list[str]:
    """Concatenate name lists, first occurrence wins, case-insensitive dedup."""
    out: list[str] = []
    seen: set[str] = set()
    for group in groups:
        for name in group or []:
            key = name.lower()
            if key not in seen:
                seen.add(key)
                out.append(name)
    return out


# Most-annotated first on the COMBINED genre + tag count, artist_id breaking ties.
# No LIMIT 1: the final pick lives in `_pick_artist_row`. `annotation_count` is
# scored in a CTE because Postgres cannot ORDER BY an aggregate's own alias.
_ARTIST_QUERY = """
WITH candidates AS (
    SELECT artist_id, mbid, name, comment
    FROM app_search.artist_norm
    WHERE normalized_loose = $1
    UNION
    SELECT an.artist_id, an.mbid, an.name, an.comment
    FROM app_search.artist_alias_norm aa
    JOIN app_search.artist_norm an ON an.artist_id = aa.artist_id
    WHERE aa.normalized_loose = $1
      AND $2::boolean
),
scored AS (
    SELECT
        c.artist_id,
        c.mbid::text AS mbid,
        c.name,
        c.comment,
        ac.country_iso AS country_code,
        (SELECT array_agg(DISTINCT cg.name)
         FROM musicbrainz.l_artist_genre lag
         JOIN musicbrainz.genre cg ON cg.id = lag.entity1
         WHERE lag.entity0 = c.artist_id) AS curated_genres,
        array_agg(DISTINCT t.name) FILTER (WHERE g.name IS NOT NULL) AS tag_genres,
        array_agg(DISTINCT t.name) FILTER (WHERE t.name IS NOT NULL AND g.name IS NULL) AS tags,
        -- Combined annotation richness: curated genres + folksonomy tags.
        -- Both counts are `count(...)`, so neither can be NULL and the sum is
        -- always a real number — no NULLS LAST needed in the outer ORDER BY.
        (SELECT count(DISTINCT cg.name)
         FROM musicbrainz.l_artist_genre lag
         JOIN musicbrainz.genre cg ON cg.id = lag.entity1
         WHERE lag.entity0 = c.artist_id)
        + count(DISTINCT t.name) AS annotation_count
    FROM candidates c
    LEFT JOIN musicbrainz.artist_tag at ON at.artist = c.artist_id AND at.count > 0
    LEFT JOIN musicbrainz.tag t ON t.id = at.tag
    LEFT JOIN musicbrainz.genre g ON g.name = t.name
    LEFT JOIN app_search.artist_country ac ON ac.artist_id = c.artist_id
    GROUP BY c.artist_id, c.mbid, c.name, c.comment, ac.country_iso
)
SELECT artist_id, mbid, name, comment, country_code, curated_genres, tag_genres, tags
FROM scored
ORDER BY annotation_count DESC, artist_id
"""

_ARTIST_IDENTITY_QUERY = """
SELECT DISTINCT name
FROM (
    SELECT name
    FROM app_search.artist_norm
    WHERE normalized_loose = $1
    UNION
    SELECT an.name
    FROM app_search.artist_alias_norm aa
    JOIN app_search.artist_norm an ON an.artist_id = aa.artist_id
    WHERE aa.normalized_loose = $1
      AND $2::boolean
) candidates
"""


def _row_value(row: Any, key: str) -> Any:
    return row[key] if not isinstance(row, dict) else row.get(key)


async def _artist_identity_key(
    pool: asyncpg.Pool, name: str, loose: str
) -> str | None:
    rows = await _fetch_rows(pool, _ARTIST_IDENTITY_QUERY, loose, alias_identity_enabled())
    names = {
        normalize_dedup_key(value)
        for row in rows
        if isinstance(value := _row_value(row, "name"), str) and value.strip()
    }
    if not names:
        logger.debug("MB artist unresolved: %s", name)
        return None
    index = ArtistAliasIndex(names, probes=[name])
    key = index.canonical(name)
    if key not in index:
        logger.debug("MB artist identity contested: %s", name)
        return None
    return key


def _pick_artist_row(name: str, rows: list[Any]) -> Any | None:
    """The canonical artist row for `name` among its loose-key homographs (LiSA /
    LISA / Lisa). An exact spelling only ranks above the rest, never filters."""
    for row in rows:
        if _row_value(row, "name") == name:
            return row
    return rows[0] if rows else None


async def resolve_artist(name: str) -> dict[str, Any] | None:
    """Canonicalize an artist name against MB, or None when MB has no such artist.
    `country_code` is ISO 3166-1 alpha-2. Raises when the lookup never ran."""
    if not name:
        return None
    pool = await _require_pool()
    loose = mb_query_key(name)
    if not loose:
        return None
    identity_key: str | None = None
    if alias_identity_enabled():
        identity_key = await _artist_identity_key(pool, name, loose)
        if identity_key is None:
            return None
    rows = await _fetch_rows(pool, _ARTIST_QUERY, loose, alias_identity_enabled())
    row = _pick_artist_row(name, rows)
    if row is None:
        logger.debug("MB artist unresolved: %s", name)
        return None
    if identity_key is not None and normalize_dedup_key(row["name"]) != identity_key:
        logger.debug("MB artist canonical row lost exact identity: %s", name)
        return None
    return {
        "artist_id": int(row["artist_id"]),
        "mbid": row["mbid"],
        "name": row["name"],
        "genres": _merge_unique(row["curated_genres"], row["tag_genres"]),
        "tags": list(row["tags"] or []),
        "country_code": row["country_code"],
        "comment": row["comment"],
    }


# How many of the seed's tags define its style profile. Beyond ~8 the tail is
# noise ("seen live", label names) and dilutes the overlap count.
_SEED_TAG_LIMIT = 8

_TAG_NEIGHBORS_QUERY = """
WITH seed_tags AS (
    SELECT at.tag
    FROM musicbrainz.artist_tag at
    WHERE at.artist = $1 AND at.count > 0
    ORDER BY at.count DESC, at.tag
    LIMIT $4
)
SELECT
    a.name,
    a.id AS artist_id,
    count(DISTINCT at2.tag) AS overlap
FROM musicbrainz.artist_tag at2
JOIN musicbrainz.artist a ON a.id = at2.artist
WHERE at2.tag IN (SELECT tag FROM seed_tags)
  AND at2.artist <> $1
  AND at2.count > 0
GROUP BY a.id, a.name
HAVING count(DISTINCT at2.tag) >= $2
ORDER BY overlap DESC, sum(at2.count) DESC, a.id
LIMIT $3
"""


async def artist_tag_neighbors(
    artist_id: int,
    min_shared: int = 2,
    limit: int = 12,
) -> list[dict[str, Any]]:
    """Artists sharing at least `min_shared` of the seed's top tags: folksonomy
    similarity, no co-listening signal. Empty when MB is unavailable."""
    pool = await _get_pool()
    if pool is None:
        return []
    rows = await _try_all(
        pool, _TAG_NEIGHBORS_QUERY, artist_id, min_shared, limit, _SEED_TAG_LIMIT
    )
    return [
        {"name": r["name"], "artist_id": int(r["artist_id"]), "overlap": int(r["overlap"])}
        for r in rows
    ]


# l_artist_artist only holds artist-artist links, so every row already qualifies
# (member of band, collaboration, sibling, ...) — no link_type filter needed.
_RELATIONSHIPS_QUERY = """
SELECT a.name, min(a.id) AS artist_id
FROM musicbrainz.l_artist_artist laa
JOIN musicbrainz.artist a
     ON a.id = CASE WHEN laa.entity0 = $1 THEN laa.entity1 ELSE laa.entity0 END
WHERE laa.entity0 = $1 OR laa.entity1 = $1
GROUP BY a.name
ORDER BY min(a.id)
LIMIT $2
"""


async def artist_relationships(artist_id: int, limit: int = 10) -> list[str]:
    """Names of artists directly related to `artist_id` in MB. Empty when unavailable."""
    pool = await _get_pool()
    if pool is None:
        return []
    rows = await _try_all(pool, _RELATIONSHIPS_QUERY, artist_id, limit)
    return [r["name"] for r in rows]


# Studio songs only: a recording counts through its Official Album/EP/Single release
# groups that carry none of the excluded secondary types. `version_rank` orders
# the studio original (Album, then EP, then Single, earliest group) first.
_ARTIST_RECORDINGS_QUERY = """
SELECT
    rn.recording_id,
    rn.mbid::text AS mbid,
    rn.name AS title,
    an.name AS artist_name
FROM app_search.recording_norm rn
JOIN app_search.artist_norm an ON an.artist_id = rn.artist_id
JOIN musicbrainz.recording r ON r.id = rn.recording_id AND NOT r.video
CROSS JOIN LATERAL (
    SELECT
        min(CASE pt.name WHEN 'Album' THEN 1 WHEN 'EP' THEN 2 ELSE 3 END) AS version_rank,
        min(rgm.first_release_date_year) AS first_year
    FROM musicbrainz.track tr
    JOIN musicbrainz.medium med ON med.id = tr.medium
    JOIN musicbrainz.release rel ON rel.id = med.release
    JOIN musicbrainz.release_status rs ON rs.id = rel.status AND rs.name = 'Official'
    JOIN musicbrainz.release_group rg ON rg.id = rel.release_group
    JOIN musicbrainz.release_group_primary_type pt
         ON pt.id = rg.type AND pt.name IN ('Album', 'EP', 'Single')
    LEFT JOIN musicbrainz.release_group_meta rgm ON rgm.id = rg.id
    WHERE tr.recording = rn.recording_id
      AND NOT EXISTS (
          SELECT 1
          FROM musicbrainz.release_group_secondary_type_join sj
          JOIN musicbrainz.release_group_secondary_type st ON st.id = sj.secondary_type
          WHERE sj.release_group = rg.id
            AND st.name IN ('Live', 'Demo', 'Remix', 'Compilation', 'Interview',
                            'Mixtape/Street', 'DJ-mix', 'Spokenword', 'Audiobook',
                            'Audio drama', 'Field recording')
      )
) best
WHERE rn.artist_id = $1 AND best.version_rank IS NOT NULL
ORDER BY best.version_rank, best.first_year NULLS LAST, rn.recording_id
"""


async def list_artist_recordings(artist_id: int) -> list[dict]:
    """Studio recordings for an artist, original versions first; empty means MB
    holds none. A lookup that never ran raises, since more_by reports the empty."""
    pool = await _require_pool()
    rows = await _fetch_rows(pool, _ARTIST_RECORDINGS_QUERY, artist_id)
    return [dict(row) for row in rows]


# Artist is optional (title-only seeds); when given it matches the credited name
# or any alias. Tags stay recording-bound — artist tags would blur the song's own
# style. Same CTE-wrapped combined-count ranking as `_ARTIST_QUERY`.
_RECORDING_QUERY = """
WITH scored AS (
    SELECT
        rn.recording_id,
        rn.mbid::text AS mbid,
        rn.name AS title,
        an.name AS artist_name,
        rn.artist_id,
        (SELECT array_agg(DISTINCT cg.name)
         FROM musicbrainz.l_genre_recording lgr
         JOIN musicbrainz.genre cg ON cg.id = lgr.entity0
         WHERE lgr.entity1 = rn.recording_id) AS curated_genres,
        array_agg(DISTINCT t.name) FILTER (WHERE g.name IS NOT NULL) AS tag_genres,
        array_agg(DISTINCT t.name) FILTER (WHERE t.name IS NOT NULL AND g.name IS NULL) AS tags,
        -- Combined annotation richness: curated genres + folksonomy tags.
        (SELECT count(DISTINCT cg.name)
         FROM musicbrainz.l_genre_recording lgr
         JOIN musicbrainz.genre cg ON cg.id = lgr.entity0
         WHERE lgr.entity1 = rn.recording_id)
        + count(DISTINCT t.name) AS annotation_count
    FROM app_search.recording_norm rn
    JOIN app_search.artist_norm an ON an.artist_id = rn.artist_id
    LEFT JOIN musicbrainz.recording_tag rt ON rt.recording = rn.recording_id AND rt.count > 0
    LEFT JOIN musicbrainz.tag t ON t.id = rt.tag
    LEFT JOIN musicbrainz.genre g ON g.name = t.name
    WHERE rn.normalized_loose = $1
      AND (
        $2::text IS NULL
        OR an.normalized_loose = $2
        OR (
          $3::boolean
          AND EXISTS (
            SELECT 1 FROM app_search.artist_alias_norm aa
            WHERE aa.artist_id = rn.artist_id
              AND aa.normalized_loose = $2
          )
        )
      )
    GROUP BY rn.recording_id, rn.mbid, rn.name, an.name, rn.artist_id
)
SELECT recording_id, mbid, title, artist_name, artist_id, curated_genres, tag_genres, tags
FROM scored
ORDER BY annotation_count DESC, recording_id
LIMIT 1
"""

_RECORDING_IDENTITY_QUERY = """
SELECT DISTINCT rn.name AS title, an.name AS artist_name
FROM app_search.recording_norm rn
JOIN app_search.artist_norm an ON an.artist_id = rn.artist_id
WHERE rn.normalized_loose = $1
  AND (
    $2::text IS NULL
    OR an.normalized_loose = $2
    OR (
      $3::boolean
      AND EXISTS (
        SELECT 1 FROM app_search.artist_alias_norm aa
        WHERE aa.artist_id = rn.artist_id
          AND aa.normalized_loose = $2
      )
    )
  )
"""


def _recording_identity_key(
    title: str, artist: str | None, rows: list[asyncpg.Record]
) -> tuple[str, str] | str | None:
    if artist:
        candidates = {
            track_key(row["artist_name"], row["title"])
            for row in rows
            if isinstance(row["artist_name"], str)
            and row["artist_name"].strip()
            and isinstance(row["title"], str)
            and row["title"].strip()
        }
        if not candidates:
            logger.debug("MB recording unresolved: %s — %s", artist, title)
            return None
        requested = track_key(_primary_artist(artist), title)
        index = TrackAliasIndex(candidates, probes=[requested])
        key = index.canonical(requested)
        if key not in index:
            logger.debug("MB recording identity contested: %s — %s", artist, title)
            return None
        return key

    titles = {
        normalize_dedup_key(canonical_title(row["title"]))
        for row in rows
        if isinstance(row["title"], str) and row["title"].strip()
    }
    if not titles:
        logger.debug("MB recording unresolved: ? — %s", title)
        return None
    index = ArtistAliasIndex(titles, probes=[normalize_dedup_key(canonical_title(title))])
    key = index.canonical(normalize_dedup_key(canonical_title(title)))
    if key not in index:
        logger.debug("MB recording identity contested: ? — %s", title)
        return None
    return key


async def resolve_recording(title: str, artist: str | None = None) -> dict[str, Any] | None:
    """Canonicalize a song seed against MB, or None when MB has no such recording.
    Raises MusicBrainzUnavailable when the lookup never ran."""
    if not title:
        return None
    pool = await _require_pool()
    title_loose = mb_query_key(_clean_title(title))
    if not title_loose:
        return None
    if artist:
        # A reduction that empties the artist must not reach the query as NULL:
        # _RECORDING_QUERY reads NULL as a title-only seed and drops the constraint.
        artist_loose = mb_query_key(_primary_artist(artist)) or mb_query_key(artist)
    else:
        artist_loose = None
    identity_key: tuple[str, str] | str | None = None
    if alias_identity_enabled():
        identity_rows = await _fetch_rows(
            pool,
            _RECORDING_IDENTITY_QUERY,
            title_loose,
            artist_loose,
            alias_identity_enabled(),
        )
        identity_key = _recording_identity_key(title, artist, identity_rows)
        if identity_key is None:
            return None
    row = await _fetch_row(
        pool, _RECORDING_QUERY, title_loose, artist_loose, alias_identity_enabled()
    )
    if row is None:
        logger.debug("MB recording unresolved: %s — %s", artist or "?", title)
        return None
    if isinstance(identity_key, tuple):
        selected_key = track_key(row["artist_name"], row["title"])
        if selected_key != identity_key:
            logger.debug("MB recording canonical row lost exact identity: %s", title)
            return None
    elif identity_key is not None:
        selected_title = normalize_dedup_key(canonical_title(row["title"]))
        if selected_title != identity_key:
            logger.debug("MB title-only row lost exact identity: %s", title)
            return None
    return {
        "recording_id": int(row["recording_id"]),
        "mbid": row["mbid"],
        "title": row["title"],
        "artist_name": row["artist_name"],
        "artist_id": int(row["artist_id"]),
        "genres": _merge_unique(row["curated_genres"], row["tag_genres"]),
        "tags": list(row["tags"] or []),
    }
