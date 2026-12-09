"""Rebuild the `app_search` tables that `app.catalog.mb_lookup` reads, inside the
MusicBrainz database. Run from the repo root: uv run python backend/scripts/build_mb_search_index.py
"""
from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import Callable, Iterable
from pathlib import Path
from urllib.parse import urlsplit

import asyncpg

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.catalog.text_normalize import normalize_loose
from app.config import get_settings
from app.logging_config import configure_logging

logger = logging.getLogger(__name__)

# Rows fetched and copied per round trip.
_CHUNK = 20_000

_CREATE_TABLES = """
CREATE SCHEMA IF NOT EXISTS app_search;
DROP TABLE IF EXISTS app_search.artist_norm, app_search.artist_alias_norm,
    app_search.recording_norm, app_search.recording_instruments, app_search.artist_country;
CREATE TABLE app_search.artist_norm (
    artist_id integer NOT NULL, mbid uuid NOT NULL, name text NOT NULL,
    comment text NOT NULL, normalized_loose text NOT NULL);
CREATE TABLE app_search.artist_alias_norm (
    artist_id integer NOT NULL, normalized_loose text NOT NULL);
CREATE TABLE app_search.recording_norm (
    recording_id integer NOT NULL, mbid uuid NOT NULL, name text NOT NULL,
    artist_id integer NOT NULL, normalized_loose text NOT NULL);
CREATE TABLE app_search.recording_instruments (
    recording_id integer NOT NULL, instrument_name text NOT NULL);
CREATE TABLE app_search.artist_country (
    artist_id integer NOT NULL, country_name text NOT NULL, country_iso text);
"""

# Built after the load, which is faster than maintaining them row by row.
_CREATE_INDEXES = """
ALTER TABLE app_search.artist_norm ADD PRIMARY KEY (artist_id);
CREATE INDEX ON app_search.artist_norm (normalized_loose);
CREATE INDEX ON app_search.artist_alias_norm (normalized_loose);
CREATE INDEX ON app_search.artist_alias_norm (artist_id);
ALTER TABLE app_search.recording_norm ADD PRIMARY KEY (recording_id);
CREATE INDEX ON app_search.recording_norm (normalized_loose);
CREATE INDEX ON app_search.recording_norm (artist_id);
ALTER TABLE app_search.recording_instruments ADD PRIMARY KEY (recording_id, instrument_name);
ALTER TABLE app_search.artist_country ADD PRIMARY KEY (artist_id);
ANALYZE app_search.artist_norm, app_search.artist_alias_norm, app_search.recording_norm,
    app_search.recording_instruments, app_search.artist_country;
"""

# MB credits an instrument as an artist-recording link attribute whose type
# shares the instrument's gid.
_FILL_INSTRUMENTS = """
INSERT INTO app_search.recording_instruments (recording_id, instrument_name)
SELECT DISTINCT lar.entity1, i.name
FROM musicbrainz.instrument i
JOIN musicbrainz.link_attribute_type lat ON lat.gid = i.gid
JOIN musicbrainz.link_attribute la ON la.attribute_type = lat.id
JOIN musicbrainz.l_artist_recording lar ON lar.link = la.link
"""

# `artist.area` is often a city or region, so each area walks up its "part of"
# parents (entity0 = parent) to the nearest country (type 1), depth capped at 10.
_FILL_COUNTRIES = """
INSERT INTO app_search.artist_country (artist_id, country_name, country_iso)
WITH RECURSIVE up_to_country AS (
    SELECT a.id AS start_id, a.id AS current_id, a.name, a.type, 1 AS depth
    FROM musicbrainz.area a
    UNION ALL
    SELECT utc.start_id, parent.id, parent.name, parent.type, utc.depth + 1
    FROM up_to_country utc
    JOIN musicbrainz.l_area_area laa ON laa.entity1 = utc.current_id
    JOIN musicbrainz.area parent ON parent.id = laa.entity0
    WHERE utc.depth < 10 AND utc.type != 1
),
area_country AS (
    SELECT DISTINCT ON (start_id) start_id, current_id AS country_area_id, name AS country_name
    FROM up_to_country
    WHERE type = 1
    ORDER BY start_id, depth
)
SELECT DISTINCT ON (a.id) a.id, ac.country_name, iso.code
FROM musicbrainz.artist a
JOIN area_country ac ON ac.start_id = a.area
LEFT JOIN musicbrainz.iso_3166_1 iso ON iso.area = ac.country_area_id
ORDER BY a.id, iso.code
"""

Rows = Callable[[asyncpg.Record], Iterable[tuple]]


def _artist_rows(r: asyncpg.Record) -> Iterable[tuple]:
    return [(r["id"], r["gid"], r["name"], r["comment"], normalize_loose(r["name"]))]


def _alias_rows(r: asyncpg.Record) -> Iterable[tuple]:
    # An alias and its sort name often reduce to the same key.
    return [(r["artist"], key) for key in {normalize_loose(r["name"]), normalize_loose(r["sort_name"])}]


def _recording_rows(r: asyncpg.Record) -> Iterable[tuple]:
    return [(r["id"], r["gid"], r["name"], r["artist"], normalize_loose(r["name"]))]


# Python fills these because Postgres cannot run the romanizers behind `normalize_loose`.
_NORMALIZED: tuple[tuple[str, str, Rows], ...] = (
    ("artist_norm", "SELECT id, gid, name, comment FROM musicbrainz.artist", _artist_rows),
    ("artist_alias_norm", "SELECT artist, name, sort_name FROM musicbrainz.artist_alias", _alias_rows),
    (
        "recording_norm",
        """SELECT r.id, r.gid, r.name, acn.artist
        FROM musicbrainz.recording r
        JOIN musicbrainz.artist_credit_name acn
             ON acn.artist_credit = r.artist_credit AND acn.position = 0""",
        _recording_rows,
    ),
)


def _masked(dsn: str) -> str:
    url = urlsplit(dsn)
    if url.password is None:
        return dsn
    host = url.netloc.rpartition("@")[2]
    return url._replace(netloc=f"{url.username}:***@{host}").geturl()


async def _copy_normalized(conn: asyncpg.Connection, table: str, query: str, to_rows: Rows) -> None:
    cursor = await conn.cursor(query)
    total = 0
    while records := await cursor.fetch(_CHUNK):
        rows = [row for record in records for row in to_rows(record)]
        await conn.copy_records_to_table(table, records=rows, schema_name="app_search")
        total += len(rows)
    logger.info("%s: %d rows", table, total)


async def main() -> None:
    dsn = get_settings().MUSICBRAINZ_DB_URL
    logger.info("connecting to %s", _masked(dsn))
    conn = await asyncpg.connect(dsn=dsn)
    try:
        # One transaction keeps the old tables on failure; stop the backend first, its lookups time out on the held locks.
        async with conn.transaction():
            await conn.execute(_CREATE_TABLES)
            for table, query, to_rows in _NORMALIZED:
                await _copy_normalized(conn, table, query, to_rows)
            logger.info("recording_instruments: %s", await conn.execute(_FILL_INSTRUMENTS))
            logger.info("artist_country: %s", await conn.execute(_FILL_COUNTRIES))
            await conn.execute(_CREATE_INDEXES)
    finally:
        await conn.close()
    logger.info("app_search rebuilt")


if __name__ == "__main__":
    configure_logging()
    asyncio.run(main())
