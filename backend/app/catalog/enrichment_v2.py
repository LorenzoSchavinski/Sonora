"""Enrichment cascade for the v2 recommendation path (spec §9).

Order: MusicBrainz → Last.fm → Deezer → Discogs → iTunes. The first source to
provide a field wins it (no union), a source is queried only while it can still
fill one of the record fields it produces, and every filled field records its
source in `CandidateTrack.provenance`.

iTunes closes the chain for free: its broad genre already rides on the
candidate from catalog search, so it only fills a genre vector no source
produced. The catalog's own release date is the same kind of last resort for
the year — neither may pre-empt a real source.

Records are cached per §0 track key. A hit is served even when stale: the hot
path never waits on a refetch, staleness spawns one detached refresh per key.

Legacy `enrichment_cascade` is untouched and still serves the legacy branch and
playlist import; the two share lookup clients, not logic.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import partial
from typing import Any

from sqlalchemy import select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import deezer_lookup, discogs_lookup, lastfm_lookup, mb_lookup
from app.catalog.search.candidate import CandidateTrack
from app.catalog.text_normalize import track_key
from app.config import get_settings
from app.database import SessionLocal
from app.models.enrichment_cache import EnrichmentCache
from app.services.constraints.countries import to_alpha2

logger = logging.getLogger(__name__)

Lookup = Callable[[str, str], Awaitable[dict[str, Any] | None]]

_LIST_FIELDS = ("genres", "tags", "instruments")
# The §9 record contract — provenance is reported for exactly these.
_RECORD_FIELDS = ("genres", "tags", "country", "release_year", "instruments")
# Carried in the record and first-wins the same way, but outside §9's contract:
# `bpm` reaches the API response. An ISRC prefix never feeds country: it names
# the registrant's country, not the artist's — country is MB-only (§5.7).
_EXTRA_FIELDS = ("bpm", "isrc", "label")

# Candidates enriched at once; mirrors the legacy path's fan-out width.
_CONCURRENCY = 10


@dataclass(frozen=True)
class _Source:
    name: str
    fields: tuple[str, ...]  # record fields this source can fill
    timeout_setting: str
    fetch: Lookup


# Spec §9 order. iTunes is absent by design: it costs no call, so it runs at the
# candidate level once the chain is done.
_SOURCES: tuple[_Source, ...] = (
    _Source(
        "musicbrainz",
        ("genres", "tags", "country", "release_year", "instruments"),
        "ENRICH_TIMEOUT_MB",
        mb_lookup.lookup_track,
    ),
    _Source("lastfm", ("tags",), "ENRICH_TIMEOUT_LASTFM", lastfm_lookup.lookup_track),
    # Deezer's album-id fast path stays unused: it answers with genres only, and
    # a record cached per track key must not depend on which provider surfaced
    # the candidate.
    _Source(
        "deezer",
        ("genres", "release_year"),
        "ENRICH_TIMEOUT_DEEZER",
        deezer_lookup.lookup_track,
    ),
    _Source(
        "discogs",
        ("genres", "tags", "release_year", "instruments"),
        "ENRICH_TIMEOUT_DISCOGS",
        discogs_lookup.lookup_track,
    ),
)


@dataclass(frozen=True)
class _Entry:
    record: dict[str, Any]
    provenance: dict[str, str]
    stale: bool = False


def _empty_record() -> dict[str, Any]:
    return {
        field: [] if field in _LIST_FIELDS else None
        for field in (*_RECORD_FIELDS, *_EXTRA_FIELDS)
    }


def _clean(values: Any) -> list[str]:
    """Stripped, case-insensitively unique strings, first spelling wins.

    Provider payloads are loose: non-strings and casing variants both occur.
    """
    out: dict[str, str] = {}
    for value in values or []:
        if isinstance(value, str) and (name := value.strip()):
            out.setdefault(name.casefold(), name)
    return list(out.values())


def _year(value: Any) -> int | None:
    """Leading year of a source date ("1999", "1999-05", "1999-05-01")."""
    text = str(value or "")[:4]
    return int(text) if text.isdigit() else None


def _values(raw: dict[str, Any]) -> dict[str, Any]:
    """Project one source payload onto the record shape."""
    return {
        "genres": _clean(raw.get("genres")),
        "tags": _clean(raw.get("tags")),
        "instruments": _clean(raw.get("instruments")),
        # MB is the only source carrying a country, and it reports a NAME;
        # everything downstream of here compares ISO codes (§5.7).
        "country": to_alpha2(raw["country"]) if raw.get("country") else None,
        # MB resolves the year itself; the HTTP sources carry a date string.
        "release_year": raw.get("release_year") or _year(raw.get("release_date")),
        "bpm": raw.get("bpm"),
        "isrc": raw.get("isrc"),
        "label": raw.get("label"),
    }


def _merge(
    record: dict[str, Any],
    provenance: dict[str, str],
    source: str,
    values: dict[str, Any],
) -> None:
    for field in _RECORD_FIELDS:
        if values[field] and not record[field]:
            record[field] = values[field]
            provenance[field] = source
    for field in _EXTRA_FIELDS:
        if values[field] and not record[field]:
            record[field] = values[field]


async def _fetch(source: _Source, artist: str, title: str) -> dict[str, Any] | None:
    timeout = getattr(get_settings(), source.timeout_setting)
    try:
        # every lookup client takes (title, artist)
        return await asyncio.wait_for(source.fetch(title, artist), timeout)
    except TimeoutError:
        logger.warning(
            "enrichment %s timed out after %.1fs for %s — %s",
            source.name, timeout, artist, title,
        )
        return None


async def _cascade(artist: str, title: str) -> tuple[dict[str, Any], dict[str, str]]:
    """Run the source chain for one track key.

    Never raises: the lookup clients report their own failures as a miss, and a
    timeout skips its source — partial enrichment is the degraded state (§9).
    """
    record = _empty_record()
    provenance: dict[str, str] = {}
    for source in _SOURCES:
        if all(record[field] for field in source.fields):
            continue
        if raw := await _fetch(source, artist, title):
            _merge(record, provenance, source.name, _values(raw))
    return record, provenance


def _itunes_genres(candidate: CandidateTrack) -> list[str]:
    return _clean([candidate.itunes_broad_genre, *candidate.itunes_genres])


def _apply(candidate: CandidateTrack, entry: _Entry) -> None:
    """Write the record onto the candidate, then the two zero-cost last resorts.

    Plain assignment is safe: catalog search fills none of these fields, only
    the `release_date` the year falls back to.
    """
    record = entry.record
    candidate.genres = list(record["genres"])
    candidate.tags = list(record["tags"])
    candidate.instruments = list(record["instruments"])
    candidate.country = record["country"]
    candidate.release_year = record["release_year"]
    candidate.bpm = record["bpm"]
    candidate.provenance = dict(entry.provenance)

    if not candidate.genres and (genres := _itunes_genres(candidate)):
        candidate.genres = genres
        candidate.provenance["genres"] = "itunes"
    if candidate.release_year is None and (year := _year(candidate.release_date)):
        candidate.release_year = year
        candidate.provenance["release_year"] = "catalog"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


async def _load(
    db: AsyncSession, keys: list[tuple[str, str]]
) -> dict[tuple[str, str], _Entry]:
    cutoff = _utcnow() - timedelta(days=get_settings().ENRICH_CACHE_TTL_DAYS)
    # Staleness is decided in SQL: SQLite returns naive datetimes, which cannot
    # be compared against an aware cutoff in Python.
    rows = await db.execute(
        select(
            EnrichmentCache.artist_key,
            EnrichmentCache.title_key,
            EnrichmentCache.payload,
            EnrichmentCache.updated_at < cutoff,
        ).where(tuple_(EnrichmentCache.artist_key, EnrichmentCache.title_key).in_(keys))
    )
    return {
        (artist_key, title_key): _Entry(payload["record"], payload["provenance"], bool(stale))
        for artist_key, title_key, payload, stale in rows.all()
    }


async def _store(db: AsyncSession, entries: dict[tuple[str, str], _Entry]) -> None:
    if not entries:
        return
    for (artist_key, title_key), entry in entries.items():
        db.add(
            EnrichmentCache(
                artist_key=artist_key,
                title_key=title_key,
                payload={"record": entry.record, "provenance": entry.provenance},
            )
        )
    await db.flush()


# Detached refreshes: the loop only weakly references running tasks, and a batch
# sharing a stale key must refresh it once.
_refresh_tasks: set[asyncio.Task] = set()
_refreshing: set[tuple[str, str]] = set()


async def _refresh(key: tuple[str, str], artist: str, title: str) -> None:
    """Re-run the cascade off the hot path and overwrite the cached record.

    Opens its own session: the request session is inside another transaction
    and is closed with the response.
    """
    record, provenance = await _cascade(artist, title)
    async with SessionLocal() as session:
        await session.execute(
            update(EnrichmentCache)
            .where(
                EnrichmentCache.artist_key == key[0],
                EnrichmentCache.title_key == key[1],
            )
            .values(payload={"record": record, "provenance": provenance})
        )
        await session.commit()


def _finish_refresh(key: tuple[str, str], task: asyncio.Task) -> None:
    _refresh_tasks.discard(task)
    _refreshing.discard(key)
    if not task.cancelled() and (exc := task.exception()) is not None:
        logger.warning("enrichment refresh failed for %s: %s", key, exc)


def _spawn_refresh(key: tuple[str, str], artist: str, title: str) -> None:
    """Detach one refresh per key. Patched in tests to run it deterministically."""
    if key in _refreshing:
        return
    _refreshing.add(key)
    task = asyncio.create_task(_refresh(key, artist, title))
    _refresh_tasks.add(task)
    task.add_done_callback(partial(_finish_refresh, key))


async def _cascade_all(
    pending: dict[tuple[str, str], tuple[str, str]],
) -> dict[tuple[str, str], _Entry]:
    sem = asyncio.Semaphore(_CONCURRENCY)

    async def one(
        key: tuple[str, str], artist: str, title: str
    ) -> tuple[tuple[str, str], _Entry]:
        async with sem:
            record, provenance = await _cascade(artist, title)
        return key, _Entry(record, provenance)

    done = await asyncio.gather(*[one(key, *names) for key, names in pending.items()])
    return dict(done)


async def enrich_candidates(candidates: list[CandidateTrack], db: AsyncSession) -> None:
    """Fill every candidate's §9 enrichment record and provenance, cache first.

    The cache read and write bracket the fan-out rather than sitting inside it:
    one AsyncSession cannot serve concurrent tasks.
    """
    if not candidates:
        return
    keyed = [(c, track_key(c.artist, c.title)) for c in candidates]
    cached = await _load(db, [key for _, key in keyed])

    pending: dict[tuple[str, str], tuple[str, str]] = {}
    for candidate, key in keyed:
        entry = cached.get(key)
        if entry is None:
            pending.setdefault(key, (candidate.artist, candidate.title))
        elif entry.stale:
            _spawn_refresh(key, candidate.artist, candidate.title)

    fetched = await _cascade_all(pending)
    await _store(db, fetched)
    for candidate, key in keyed:
        _apply(candidate, cached.get(key) or fetched[key])
