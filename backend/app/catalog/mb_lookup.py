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
import time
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


class MusicBrainzUnavailable(Exception):
    """MB never answered: the pool is down/disabled, or the query itself errored.

    Strictly distinct from a lookup that ran and matched nothing (None / an
    empty list). Only the canonicalization primitives — `resolve_artist`,
    `resolve_recording`, `list_artist_recordings` — raise it, because their
    callers turn a miss into a user-facing "we have no such artist/song" claim
    and must not make that claim about a query that never ran. The enrichment
    (`lookup_track`) and hint (`artist_tag_neighbors`, `artist_relationships`)
    paths stay best-effort and keep degrading to None / [].
    """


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
# each candidate stays its own row, then ORDER BY applies the §9 canonical-row
# rule before LIMIT 1: the most annotated row wins on the COMBINED genre + tag
# count, recording_id breaks ties. A lexicographic (genres, tags) pair would
# let one genre-named tag outrank ten plain tags, which inverts the rule.
# Genres here are the subset of tags present in `musicbrainz.genre`, so a
# genre-named tag counts on both sides — deliberate: it carries both signals,
# and at equal tag totals the genre-bearing row should win. `annotation_count`
# is a bare output alias (Postgres resolves those in ORDER BY) and so rides
# along in `picked.*`; `_row_to_dict` reads by key, so it is inert downstream.
#
# Release year: computed in the outer SELECT, over the already-picked row.
# Spec §9 pins canonical-row selection to metadata richness and never to the
# earliest year, so the year must not reach the inner ORDER BY — running it
# after LIMIT 1 makes that structurally impossible (and costs one lookup
# instead of one per candidate row). Dates live in release_country plus
# release_unknown_country; a release missing from both has no known date.
_LOOKUP_QUERY = """
WITH picked AS (
    SELECT
        rn.recording_id,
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
        ) AS instruments,
        count(DISTINCT g.name) + count(DISTINCT t.name) AS annotation_count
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
    """Snapshot of the module-level pool state for /health — read-only, does
    not itself trigger a connection attempt."""
    if _disabled:
        return {"status": "disabled"}
    if _pool is not None:
        return {"status": "up", "size": _pool.get_size()}
    if _init_failed_at is not None:
        return {"status": "init_failed"}
    return {"status": "not_started"}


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
                "MusicBrainz pool init failed, disabling MB lookup for %ds: %s",
                int(_POOL_INIT_RETRY_COOLDOWN_S), exc,
            )
            return None


async def _try(pool: asyncpg.Pool, query: str, *params: Any) -> asyncpg.Record | None:
    """Run a single parameterised query; swallows errors so the caller can continue."""
    try:
        async with pool.acquire() as conn:
            return await conn.fetchrow(query, *params)
    except Exception as exc:
        logger.warning("MB query failed: %s", exc)
        return None


async def _try_all(pool: asyncpg.Pool, query: str, *params: Any) -> list[asyncpg.Record]:
    """Multi-row variant of `_try`."""
    try:
        async with pool.acquire() as conn:
            return await conn.fetch(query, *params)
    except Exception as exc:
        logger.debug("MB query failed: %s", exc)
        return []


# Raising counterparts of `_get_pool`/`_try`/`_try_all`, used only by the
# canonicalization primitives. `_get_pool()` returning None covers every state
# in which MB cannot answer — config opt-out, failed init, init cooldown — and
# none of them says anything about the entity being looked up.


async def _require_pool() -> asyncpg.Pool:
    pool = await _get_pool()
    if pool is None:
        raise MusicBrainzUnavailable("musicbrainz pool unavailable")
    return pool


async def _fetch_row(pool: asyncpg.Pool, query: str, *params: Any) -> asyncpg.Record | None:
    try:
        async with pool.acquire() as conn:
            return await conn.fetchrow(query, *params)
    except Exception as exc:
        raise MusicBrainzUnavailable(f"musicbrainz query failed: {exc}") from exc


async def _fetch_rows(pool: asyncpg.Pool, query: str, *params: Any) -> list[asyncpg.Record]:
    try:
        async with pool.acquire() as conn:
            return await conn.fetch(query, *params)
    except Exception as exc:
        raise MusicBrainzUnavailable(f"musicbrainz query failed: {exc}") from exc


def _row_to_dict(row: asyncpg.Record) -> dict[str, Any]:
    return {
        "title": row["title"],
        "artist": row["artist"],
        "mbid": row["mbid"],
        "genres": list(row["genres"] or []),
        "tags": list(row["tags"] or []),
        "country": row["country"],
        "instruments": list(row["instruments"] or []),
        "release_year": row["release_year"],
    }


async def lookup_track(title: str, artist: str) -> dict[str, Any] | None:
    """Lookup (title, artist) in MB via loose-normalized exact match.

    Returns {title, artist, mbid, genres, tags, country, instruments,
    release_year} or None. Lists may be empty; country (a NAME, not a code)
    and release_year may be None.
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


# Artist-level primitives for the constraint builder (spec §5.1/§5.2/§6.2).
# Canonical-row rule (spec §5.1/§5.2): the most annotated row wins on the
# combined genre + tag count, id breaks ties, so repeated lookups of an
# ambiguous name stay stable.
#
# Genres have two independent sources and both are needed: the curated
# `l_*_genre` relationships, plus folksonomy tags whose name exists in
# `musicbrainz.genre` (the split `_LOOKUP_QUERY` uses). Neither subsumes the
# other — an entity can carry a curated genre with no matching tag row.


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


# Aliases participate in the match so "Beatles" resolves to "The Beatles".
#
# Ranking (spec §5.1/§9): the most-annotated row wins on the COMBINED
# genre + tag count, artist_id breaks ties. One number, not a lexicographic
# (genres, tags) pair — under a pair a row with one curated genre and no tags
# would outrank a row with ten tags, which is the opposite of "most annotated".
#
# `annotation_count` is computed in the `scored` CTE and ordered in the outer
# SELECT, not inline: Postgres only resolves a bare SELECT-list alias in
# ORDER BY (the "output column name" rule), and an aggregate over the
# candidate set cannot be reused by name inside its own SELECT list. Wrapping
# the scoring in a CTE makes `annotation_count` a genuine output column of
# `scored`, hence a real input column to the outer query, which resolves
# correctly.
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
LIMIT 1
"""


async def resolve_artist(name: str) -> dict[str, Any] | None:
    """Canonicalize an artist name against MB.

    Returns {artist_id, mbid, name, genres, tags, country_code, comment}, or
    None when MB simply has no such artist. `country_code` is ISO 3166-1
    alpha-2 or None. Raises MusicBrainzUnavailable when the lookup never ran.
    """
    if not name:
        return None
    pool = await _require_pool()
    loose = normalize_loose(name)
    if not loose:
        return None
    row = await _fetch_row(pool, _ARTIST_QUERY, loose)
    if row is None:
        logger.debug("MB artist unresolved: %s", name)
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
    ORDER BY at.count DESC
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
    """Artists sharing at least `min_shared` of the seed's top tags.

    Pure stylistic similarity from the MB folksonomy — no co-listening signal.
    Returns [{name, artist_id, overlap}], empty when MB is unavailable.
    """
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


_ARTIST_RECORDINGS_QUERY = """
SELECT
    rn.recording_id,
    rn.mbid::text AS mbid,
    rn.name AS title,
    an.name AS artist_name
FROM app_search.recording_norm rn
JOIN app_search.artist_norm an ON an.artist_id = rn.artist_id
WHERE rn.artist_id = $1
ORDER BY rn.recording_id ASC
"""


async def list_artist_recordings(artist_id: int) -> list[dict]:
    """List canonical recordings for an artist in stable recording id order.

    An empty list means the artist has no recordings in MB; a lookup that never
    ran raises MusicBrainzUnavailable, because the §12 more_by dead-end cause
    reports the empty list as "we found no recordings by this artist".
    """
    pool = await _require_pool()
    rows = await _fetch_rows(pool, _ARTIST_RECORDINGS_QUERY, artist_id)
    return [
        {
            "recording_id": int(row["recording_id"]),
            "mbid": row["mbid"],
            "title": row["title"],
            "artist_name": row["artist_name"],
        }
        for row in rows
    ]


# Artist is optional (title-only seeds); when given it matches the credited
# artist name or any of its aliases, same pattern as `_LOOKUP_QUERY`.
# Tags stay recording-bound here — artist tags would blur the song's own style.
# Same CTE-wrapped combined-count ranking as `_ARTIST_QUERY`, same reasons:
# most-annotated row wins on genres + tags together, recording_id breaks ties,
# and the alias only resolves in ORDER BY once it is a real output column.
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
        OR EXISTS (
            SELECT 1 FROM app_search.artist_alias_norm aa
            WHERE aa.artist_id = rn.artist_id
              AND aa.normalized_loose = $2
        )
      )
    GROUP BY rn.recording_id, rn.mbid, rn.name, an.name, rn.artist_id
)
SELECT recording_id, mbid, title, artist_name, artist_id, curated_genres, tag_genres, tags
FROM scored
ORDER BY annotation_count DESC, recording_id
LIMIT 1
"""


async def resolve_recording(title: str, artist: str | None = None) -> dict[str, Any] | None:
    """Canonicalize a song seed against MB.

    Returns {recording_id, mbid, title, artist_name, artist_id, genres, tags},
    or None when MB simply has no such recording. Raises
    MusicBrainzUnavailable when the lookup never ran.
    """
    if not title:
        return None
    pool = await _require_pool()
    title_loose = normalize_loose(_clean_title(title))
    if not title_loose:
        return None
    artist_loose = normalize_loose(_primary_artist(artist)) if artist else None
    row = await _fetch_row(pool, _RECORDING_QUERY, title_loose, artist_loose or None)
    if row is None:
        logger.debug("MB recording unresolved: %s — %s", artist or "?", title)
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
