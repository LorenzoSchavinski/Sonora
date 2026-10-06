"""Enrichment cascade for the v2 recommendation path: MusicBrainz → Last.fm →
Deezer → Discogs → iTunes, first source to fill a field wins it, cached per key.
"""
from __future__ import annotations

import asyncio
import logging
import math
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import partial
from typing import Any, Literal

from sqlalchemy import or_, select, tuple_, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import deezer_lookup, discogs_lookup, lastfm_lookup, mb_lookup
from app.catalog.alias_index import TrackAliasIndex
from app.catalog.search.candidate import CandidateTrack
from app.catalog.text_normalize import loose_key, track_key
from app.config import get_settings
from app.database import SessionLocal
from app.models.enrichment_cache import (
    CACHE_PAYLOAD_VERSION,
    CACHE_PROVENANCE_SOURCES,
    EnrichmentCache,
)
from app.services.constraints.countries import to_alpha2
from app.services.request_telemetry import RequestRecord, substage

logger = logging.getLogger(__name__)

Lookup = Callable[[str, str], Awaitable[dict[str, Any] | None]]

# How one source's attempt ended, reported per source by `_cascade`. "absent"
# is the skip: nothing left for the source to fill, or its batch limit is spent.
_Outcome = Literal["ok", "timeout", "error", "unavailable", "absent"]
_FAILED_OUTCOMES = frozenset({"timeout", "error", "unavailable"})

_LIST_FIELDS = ("genres", "tags", "artist_genres", "artist_tags", "instruments")
_IDENTITY_FIELD = "artist_id"
# The record contract — provenance is reported for exactly these.
_RECORD_FIELDS = (
    "genres", "tags", "artist_genres", "artist_tags", "country", "release_year", "instruments",
)
# Carried in the record and first-wins the same way, but outside that contract.
_EXTRA_FIELDS = ("bpm",)

_CONCURRENCY = 10
# Discogs lookups one batch may spend: up to three calls each at 1 req/s, so an
# unbounded fan-out queues past ENRICH_TIMEOUT_DISCOGS.
_DISCOGS_BATCH_LIMIT = 5


@dataclass(frozen=True)
class _Source:
    name: str
    # The record fields this source may claim. Drives both the merge and the
    # skip: a field absent here is never taken, and never a reason to call it.
    fields: tuple[str, ...]
    timeout_setting: str
    fetch: Lookup
    # Fields whose emptiness justifies the call, defaulting to everything the
    # source may claim; a narrower gate makes it a gap filler, not a completer.
    gate: tuple[str, ...] = ()
    # Calls this source may make per batch, None for unbounded.
    batch_limit: int | None = None


async def _lookup_musicbrainz(title: str, artist: str) -> dict[str, Any] | None:
    """Turn an unavailable best-effort MB pool into a source failure."""
    result = await mb_lookup.lookup_track(title, artist)
    if result is None and mb_lookup.pool_status().get("status") in {
        "disabled",
        "init_failed",
    }:
        raise mb_lookup.MusicBrainzUnavailable("musicbrainz pool unavailable")
    return result


# iTunes is absent by design: it costs no call, so it runs at the candidate
# level once the chain is done.
_SOURCES: tuple[_Source, ...] = (
    _Source(
        "musicbrainz",
        _RECORD_FIELDS,
        "ENRICH_TIMEOUT_MB",
        _lookup_musicbrainz,
    ),
    _Source("lastfm", ("tags",), "ENRICH_TIMEOUT_LASTFM", lastfm_lookup.lookup_track),
    # Genres only: Deezer dates the album edition its search landed on, routinely
    # a remaster, where the record field means the song's own year.
    _Source(
        "deezer",
        ("genres",),
        "ENRICH_TIMEOUT_DEEZER",
        deezer_lookup.lookup_track,
    ),
    # The slowest link by far, so it is spent on missing genres alone; when it
    # does run it still fills whatever else it carries.
    _Source(
        "discogs",
        ("genres", "tags", "release_year", "instruments"),
        "ENRICH_TIMEOUT_DISCOGS",
        discogs_lookup.lookup_track,
        gate=("genres",),
        batch_limit=_DISCOGS_BATCH_LIMIT,
    ),
)


@dataclass(frozen=True)
class _Entry:
    record: dict[str, Any]
    provenance: dict[str, str]
    stale: bool = False
    cache_key: tuple[str, str] | None = None
    artist_id: str | None = None


def _empty_record() -> dict[str, Any]:
    return {
        field: [] if field in _LIST_FIELDS else None
        for field in (*_RECORD_FIELDS, *_EXTRA_FIELDS)
    }


def _filled(record: dict[str, Any], field: str) -> bool:
    # Artist-level lists back the track field, so gap fillers skip what MB knew at either level.
    backing = mb_lookup.ARTIST_LEVEL.get(field)
    return bool(record[field]) or (backing is not None and bool(record[backing]))


def _record_fields_empty(record: dict[str, Any]) -> bool:
    """Whether the cascade filled none of the metadata record fields."""
    return not any(record.get(field) for field in _RECORD_FIELDS)


def _is_empty(record: dict[str, Any], artist_id: str | None = None) -> bool:
    """Whether the cascade filled nothing the record contract cares about; a bpm
    alone still counts as empty, a resolved MusicBrainz identity does not."""
    return _record_fields_empty(record) and not artist_id


def _record_of(payload: Any) -> dict[str, Any] | None:
    """The record of a cached payload, or None when the row cannot be read, so the
    caller re-cascades the key instead of raising on the hot path."""
    if (
        not isinstance(payload, dict)
        or not isinstance(payload.get("version"), int)
        or isinstance(payload.get("version"), bool)
        or payload["version"] != CACHE_PAYLOAD_VERSION
    ):
        return None
    record = payload.get("record")
    if not isinstance(record, dict):
        return None
    expected = set((*_RECORD_FIELDS, *_EXTRA_FIELDS))
    if set(record) != expected:
        return None

    normalized: dict[str, Any] = {}
    for field in _LIST_FIELDS:
        value = record[field]
        if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
            return None
        normalized[field] = _clean(value)

    country = record["country"]
    if country is None:
        normalized["country"] = None
    elif isinstance(country, str) and (code := to_alpha2(country.strip())):
        normalized["country"] = code
    else:
        return None

    year = record["release_year"]
    if year is None:
        normalized["release_year"] = None
    elif isinstance(year, bool):
        return None
    elif isinstance(year, int) and 1 <= year <= 9999:
        normalized["release_year"] = year
    elif isinstance(year, str) and year.strip().isdigit():
        parsed_year = int(year.strip())
        if not 1 <= parsed_year <= 9999:
            return None
        normalized["release_year"] = parsed_year
    else:
        return None

    bpm = record["bpm"]
    if bpm is None:
        normalized["bpm"] = None
    elif (
        isinstance(bpm, bool)
        or not isinstance(bpm, (int, float))
        or not math.isfinite(bpm)
        or bpm < 0
    ):
        return None
    else:
        normalized["bpm"] = bpm

    return normalized


def _cached_artist_id(payload: Any) -> str | None:
    if not isinstance(payload, dict):
        return None
    value = payload.get(_IDENTITY_FIELD)
    if value is None:
        return None
    if type(value) is not str:
        return None
    value = value.strip()
    return value or None


def _cache_payload(
    record: dict[str, Any], provenance: dict[str, str], artist_id: str | None = None
) -> dict[str, Any]:
    """Build only cache payloads that satisfy the complete field contract."""
    payload = {
        "version": CACHE_PAYLOAD_VERSION,
        "record": record,
        "provenance": provenance,
    }
    if artist_id:
        payload[_IDENTITY_FIELD] = artist_id
    normalized = _record_of(payload)
    normalized_provenance = _provenance_of(payload, normalized)
    if normalized is None or normalized_provenance is None:
        raise ValueError("enrichment cache payload is outside its versioned contract")
    payload["record"] = normalized
    payload["provenance"] = normalized_provenance
    return payload


def _provenance_of(
    payload: Any, record: dict[str, Any] | None = None
) -> dict[str, str] | None:
    provenance = payload.get("provenance") if isinstance(payload, dict) else None
    if not isinstance(provenance, dict):
        return None
    if record is not None:
        populated = {
            field
            for field in _RECORD_FIELDS
            if record[field] is not None and record[field] != []
        }
        if set(provenance) != populated:
            return None
    normalized: dict[str, str] = {}
    for field, source in provenance.items():
        if (
            field not in _RECORD_FIELDS
            or not isinstance(source, str)
            or source.strip() not in CACHE_PROVENANCE_SOURCES
        ):
            return None
        if record is not None and (record[field] is None or record[field] == []):
            return None
        normalized[field] = source.strip()
    return normalized


def _clean(values: Any) -> list[str]:
    """Stripped, case-insensitively unique strings, first spelling wins."""
    out: dict[str, str] = {}
    for value in values or []:
        if isinstance(value, str) and (name := value.strip()):
            out.setdefault(name.casefold(), name)
    return list(out.values())


def _source_list(raw: dict[str, Any], field: str) -> list[str]:
    value = raw.get(field)
    if value is None:
        return []
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ValueError(f"enrichment field {field} is not a string list")
    return _clean(value)


def _source_text(raw: dict[str, Any], field: str) -> str | None:
    value = raw.get(field)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"enrichment field {field} is not a string")
    return value.strip() or None


def _source_year(raw: dict[str, Any]) -> int | None:
    value = raw.get("release_year")
    if value is not None:
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or not 1 <= value <= 9999
        ):
            raise ValueError("enrichment field release_year is not an integer")
        return value
    release_date = raw.get("release_date")
    if release_date is not None and not isinstance(release_date, str):
        raise ValueError("enrichment field release_date is not a string")
    return _year(release_date)


def _source_bpm(raw: dict[str, Any]) -> int | float | None:
    value = raw.get("bpm")
    if value is None:
        return None
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
    ):
        raise ValueError("enrichment field bpm is not a finite nonnegative number")
    return value


def _source_artist_id(raw: dict[str, Any], source: str | None) -> str | None:
    """Accept canonical artist identity from the MusicBrainz track lookup only."""
    if source != "musicbrainz":
        return None
    value = raw.get(_IDENTITY_FIELD)
    if value is None:
        return None
    if type(value) is not str:
        raise ValueError("enrichment field artist_id is not a string")
    return value.strip() or None


def _year(value: Any) -> int | None:
    """Leading year of a source date ("1999", "1999-05", "1999-05-01")."""
    text = str(value or "")[:4]
    if not text.isdigit():
        return None
    year = int(text)
    return year if 1 <= year <= 9999 else None


def _values(raw: dict[str, Any], source: _Source | None = None) -> dict[str, Any]:
    """Project one source payload onto the record shape, scoped to the fields the
    source may claim, so a malformed unowned value cannot discard the owned ones."""
    fields = source.fields if source is not None else _RECORD_FIELDS
    values: dict[str, Any] = {}
    for field in fields:
        if field in _LIST_FIELDS:
            values[field] = _source_list(raw, field)
        elif field == "country":
            # MB is the only source with a country and it reports a NAME;
            # everything downstream compares ISO codes.
            country = _source_text(raw, "country")
            values[field] = to_alpha2(country) if country else None
        elif field == "release_year":
            # MB resolves the year itself; the HTTP sources carry a date string.
            values[field] = _source_year(raw)
    # bpm and identity ride outside the ownership table and are parsed whatever
    # the source declares, though _source_artist_id accepts MusicBrainz alone.
    values["bpm"] = _source_bpm(raw)
    values[_IDENTITY_FIELD] = _source_artist_id(
        raw, source.name if source is not None else None
    )
    return values


def _merge(
    record: dict[str, Any],
    provenance: dict[str, str],
    source: _Source,
    values: dict[str, Any],
    artist_id: str | None = None,
) -> str | None:
    # Declared fields only: a field a provider happens to carry is not a field it
    # may claim. Ownership is decided once, in the table above. Fill state is read
    # before merging, so this source's own artist lists never block its track ones.
    filled = {field for field in source.fields if _filled(record, field)}
    for field in source.fields:
        if values[field] and field not in filled:
            record[field] = values[field]
            provenance[field] = source.name
    # The extras sit outside that declaration: bpm has one producer.
    for field in _EXTRA_FIELDS:
        if values[field] and not record[field]:
            record[field] = values[field]
    if artist_id is None and values[_IDENTITY_FIELD]:
        artist_id = values[_IDENTITY_FIELD]
    return artist_id


async def _fetch(
    source: _Source, artist: str, title: str, record: RequestRecord | None
) -> tuple[_Outcome, dict[str, Any] | None]:
    """One source's payload plus how the attempt ended; a clean no-match is "ok",
    which separates a track no source knows from a source that never answered."""
    timeout = getattr(get_settings(), source.timeout_setting)
    try:
        # Timed per source: the chain is sequential per track, so the stage
        # total says nothing about which link a per-source timeout must fit.
        with substage(record, "enrichment", source.name):
            raw = await asyncio.wait_for(source.fetch(title, artist), timeout)
            if raw is not None and not isinstance(raw, dict):
                raise ValueError("provider payload is not an object")
            return "ok", raw
    except TimeoutError:
        logger.warning(
            "enrichment %s timed out after %.1fs for %s — %s",
            source.name, timeout, artist, title,
        )
        return "timeout", None
    except (
        mb_lookup.MusicBrainzUnavailable,
        deezer_lookup.DeezerUnavailable,
        lastfm_lookup.LastfmUnavailable,
        discogs_lookup.DiscogsUnavailable,
    ) as exc:
        logger.warning(
            "enrichment %s was unavailable for %s — %s: %s",
            source.name, artist, title, exc,
        )
        return "unavailable", None
    except Exception:
        # A malformed payload is that source missing, not the request failing.
        # CancelledError is a BaseException and still propagates.
        logger.warning(
            "enrichment %s failed for %s — %s", source.name, artist, title,
            exc_info=True,
        )
        return "error", None


async def _cascade(
    artist: str,
    title: str,
    telemetry: RequestRecord | None = None,
    budget: dict[str, int] | None = None,
) -> tuple[dict[str, Any], dict[str, str], dict[str, _Outcome], str | None]:
    """Run the source chain for one track key; never raises. Only an all-healthy,
    all-empty chain may form a negative cache."""
    record = _empty_record()
    provenance: dict[str, str] = {}
    outcomes: dict[str, _Outcome] = {}
    artist_id: str | None = None
    for source in _SOURCES:
        if all(_filled(record, field) for field in source.gate or source.fields):
            outcomes[source.name] = "absent"
            continue
        # Claimed before the await, so concurrent tracks cannot overspend it.
        if budget is not None and source.name in budget:
            if not budget[source.name]:
                outcomes[source.name] = "absent"
                continue
            budget[source.name] -= 1
        outcome, raw = await _fetch(source, artist, title, telemetry)
        outcomes[source.name] = outcome
        if raw:
            try:
                values = _values(raw, source)
            except (TypeError, ValueError) as exc:
                outcomes[source.name] = "error"
                logger.warning(
                    "enrichment %s returned a malformed payload for %s — %s: %s",
                    source.name,
                    artist,
                    title,
                    exc,
                )
                continue
            artist_id = _merge(record, provenance, source, values, artist_id)
    return record, provenance, outcomes, artist_id


def _itunes_genres(candidate: CandidateTrack) -> list[str]:
    return _clean([candidate.itunes_broad_genre, *candidate.itunes_genres])


def _apply(candidate: CandidateTrack, entry: _Entry) -> None:
    """Write the record onto the candidate, then the two zero-cost last resorts.
    Plain assignment: catalog search fills none of these fields."""
    record = entry.record
    candidate.genres = list(record["genres"])
    candidate.tags = list(record["tags"])
    candidate.artist_genres = list(record["artist_genres"])
    candidate.artist_tags = list(record["artist_tags"])
    candidate.instruments = list(record["instruments"])
    candidate.country = record["country"]
    candidate.release_year = record["release_year"]
    candidate.bpm = record["bpm"]
    candidate.artist_id = entry.artist_id
    candidate.provenance = dict(entry.provenance)

    if not _filled(record, "genres") and (genres := _itunes_genres(candidate)):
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
    settings = get_settings()
    now = _utcnow()
    cutoff = now - timedelta(days=settings.ENRICH_CACHE_TTL_DAYS)
    empty_cutoff = now - timedelta(hours=settings.ENRICH_EMPTY_CACHE_TTL_HOURS)
    # Staleness is decided in SQL, since SQLite returns naive datetimes. Which
    # cutoff applies depends on the payload, so both come back and Python picks.
    aliases = {(loose_key(artist), loose_key(title)) for artist, title in keys}
    rows = await db.execute(
        select(
            EnrichmentCache.artist_key,
            EnrichmentCache.title_key,
            EnrichmentCache.artist_alias_key,
            EnrichmentCache.title_alias_key,
            EnrichmentCache.payload,
            EnrichmentCache.updated_at < cutoff,
            EnrichmentCache.updated_at < empty_cutoff,
        ).where(
            or_(
                tuple_(EnrichmentCache.artist_key, EnrichmentCache.title_key).in_(keys),
                tuple_(
                    EnrichmentCache.artist_alias_key,
                    EnrichmentCache.title_alias_key,
                ).in_(list(aliases)),
            )
        )
    )
    exact_rows: dict[tuple[str, str], tuple[Any, ...]] = {}
    alias_rows: dict[tuple[str, str], list[tuple[Any, ...]]] = {}
    for row in rows.all():
        cache_key = (row.artist_key, row.title_key)
        if cache_key in keys:
            exact_rows[cache_key] = row
        elif (row.artist_alias_key, row.title_alias_key) in aliases:
            expected_alias = (loose_key(row.artist_key), loose_key(row.title_key))
            if (row.artist_alias_key, row.title_alias_key) == expected_alias:
                alias_rows.setdefault(expected_alias, []).append(row)

    def entry(row: tuple[Any, ...], cache_key: tuple[str, str]) -> _Entry | None:
        _artist, _title, _artist_alias, _title_alias, payload, stale, empty_expired = row
        record = _record_of(payload)
        provenance = _provenance_of(payload, record)
        if record is None or provenance is None:
            return None
        artist_id = _cached_artist_id(payload)
        if _is_empty(record, artist_id):
            # Negative cache: an empty record answers repeat lookups until its
            # short TTL, then re-cascades — serving it stale keeps gating off.
            if empty_expired:
                return None
            stale = False
        return _Entry(
            record,
            provenance,
            bool(stale),
            cache_key,
            artist_id,
        )

    entries: dict[tuple[str, str], _Entry] = {}
    exact_seen = set(exact_rows)
    for key in keys:
        if key in exact_rows:
            cached = entry(exact_rows[key], key)
            if cached is not None:
                entries[key] = cached
            continue

        alias = (loose_key(key[0]), loose_key(key[1]))
        candidates = alias_rows.get(alias, [])
        if not candidates:
            continue
        cache_keys = [(row.artist_key, row.title_key) for row in candidates]
        index = TrackAliasIndex(cache_keys, probes=[key])
        canonical = index.canonical(key)
        if canonical not in cache_keys:
            continue
        row = next(row for row in candidates if (row.artist_key, row.title_key) == canonical)
        cached = entry(row, canonical)
        if cached is not None and key not in exact_seen:
            entries[key] = cached
    return entries


async def _store(db: AsyncSession, entries: dict[tuple[str, str], _Entry]) -> None:
    """Upsert fetched records when cache deferral was not requested. updated_at is
    explicit: an unchanged payload never fires onupdate, stalling its TTL."""
    if not entries:
        return
    for (artist_key, title_key), entry in entries.items():
        stmt = sqlite_insert(EnrichmentCache).values(
            artist_key=artist_key,
            title_key=title_key,
            artist_alias_key=loose_key(artist_key),
            title_alias_key=loose_key(title_key),
            payload=_cache_payload(entry.record, entry.provenance, entry.artist_id),
            updated_at=_utcnow(),
        )
        await db.execute(
            stmt.on_conflict_do_update(
                index_elements=[EnrichmentCache.artist_key, EnrichmentCache.title_key],
                set_={
                    "payload": stmt.excluded.payload,
                    "artist_alias_key": stmt.excluded.artist_alias_key,
                    "title_alias_key": stmt.excluded.title_alias_key,
                    "updated_at": stmt.excluded.updated_at,
                },
            )
        )
    await db.commit()


# Detached refreshes: the loop only weakly references running tasks, and a batch
# sharing a stale key must refresh it once.
_refresh_tasks: set[asyncio.Task] = set()
_refreshing: set[tuple[str, str]] = set()
# Each refresh is a SQLite writer and an asyncpg client on the pool live requests
# share, so one bound across every batch keeps a wide fan-out from starving both.
_REFRESH_CONCURRENCY = 3
_refresh_sem = asyncio.Semaphore(_REFRESH_CONCURRENCY)
# How long shutdown waits for those refreshes to commit. A slower one is left,
# costing only a row that stays stale — the state it was in before the spawn.
_DRAIN_TIMEOUT_S = 5.0


async def _refresh(key: tuple[str, str], artist: str, title: str) -> None:
    """Re-run the cascade off the hot path, in its own session, and overwrite the
    cached record. A rich row is never replaced with incomplete evidence."""
    record, provenance, outcomes, artist_id = await _cascade(artist, title)
    where = (
        EnrichmentCache.artist_key == key[0],
        EnrichmentCache.title_key == key[1],
    )
    async with SessionLocal() as session:
        values: dict[str, Any] = {
            "artist_alias_key": loose_key(key[0]),
            "title_alias_key": loose_key(key[1]),
            "payload": _cache_payload(record, provenance, artist_id),
            "updated_at": _utcnow(),
        }
        cached_payload = await session.scalar(select(EnrichmentCache.payload).where(*where))
        cached = _record_of(cached_payload)
        source_failed = any(state in _FAILED_OUTCOMES for state in outcomes.values())
        if source_failed or (
            _record_fields_empty(record)
            and cached is not None
            and not _record_fields_empty(cached)
        ):
            values = {"updated_at": _utcnow()}
            logger.info(
                "enrichment refresh kept cached data for %s: source failure or "
                "empty refetch over a rich record",
                key,
            )
        await session.execute(update(EnrichmentCache).where(*where).values(**values))
        await session.commit()


def _finish_refresh(key: tuple[str, str], task: asyncio.Task) -> None:
    _refresh_tasks.discard(task)
    _refreshing.discard(key)
    if not task.cancelled() and (exc := task.exception()) is not None:
        logger.warning(
            "enrichment refresh failed for %s: %s: %s", key, type(exc).__name__, exc
        )


def _spawn_refresh(key: tuple[str, str], artist: str, title: str) -> None:
    """Detach one refresh per key. Patched in tests to run it deterministically."""
    if key in _refreshing:
        return
    _refreshing.add(key)

    async def run() -> None:
        async with _refresh_sem:
            await _refresh(key, artist, title)

    task = asyncio.create_task(run())
    _refresh_tasks.add(task)
    task.add_done_callback(partial(_finish_refresh, key))


async def drain_refreshes() -> None:
    """Let the outstanding refreshes commit, at lifespan shutdown. Leftovers are
    logged rather than cancelled: cancelling is the kill this drain avoids."""
    if not _refresh_tasks:
        return
    _, pending = await asyncio.wait(set(_refresh_tasks), timeout=_DRAIN_TIMEOUT_S)
    if pending:
        logger.warning(
            "shutdown: %d enrichment refresh(es) still running after %.1fs",
            len(pending), _DRAIN_TIMEOUT_S,
        )


async def _cascade_all(
    pending: dict[tuple[str, str], tuple[str, str]],
    telemetry: RequestRecord | None,
) -> tuple[dict[tuple[str, str], _Entry], set[tuple[str, str]]]:
    """Cascade every pending key concurrently. The returned set names keys whose
    cascade failed: their candidates take the partial record, the cache does not."""
    sem = asyncio.Semaphore(_CONCURRENCY)
    budget = {
        source.name: source.batch_limit
        for source in _SOURCES
        if source.batch_limit is not None
    }

    async def one(
        key: tuple[str, str], artist: str, title: str
    ) -> tuple[tuple[str, str], _Entry, dict[str, _Outcome]]:
        async with sem:
            record, provenance, outcomes, artist_id = await _cascade(
                artist, title, telemetry, budget
            )
        return key, _Entry(record, provenance, artist_id=artist_id), outcomes

    done = await asyncio.gather(*[one(key, *names) for key, names in pending.items()])
    entries: dict[tuple[str, str], _Entry] = {}
    uncacheable: set[tuple[str, str]] = set()
    for key, entry, outcomes in done:
        entries[key] = entry
        if any(state in _FAILED_OUTCOMES for state in outcomes.values()):
            uncacheable.add(key)
    _count_cascade_failures(telemetry, [outcomes for _, _, outcomes in done])
    return entries, uncacheable


def _count_cascade_failures(
    record: RequestRecord | None, outcomes: list[dict[str, _Outcome]]
) -> None:
    """Funnel counters: per-source failures plus the total-failure marker, without
    which an all-empty record looks like a track nobody knows."""
    if record is None:
        return
    failed: Counter[str] = Counter()
    all_failed = 0
    for outcome in outcomes:
        failed.update(
            name for name, state in outcome.items() if state in _FAILED_OUTCOMES
        )
        if all(state not in {"ok", "absent"} for state in outcome.values()):
            all_failed += 1
    for name, count in failed.items():
        key = f"enrich_{name}_failed"
        record.funnel[key] = record.funnel.get(key, 0) + count
    if all_failed:
        record.funnel["enrich_all_failed"] = all_failed


def _count_cache_outcomes(
    record: RequestRecord | None, hits: int, stale_hits: int, misses: int
) -> None:
    """Funnel counters: cache outcome for the batch, one count per track key. A
    stale hit costs like a hit, so it is counted apart from a cascading miss."""
    if record is None:
        return
    if hits:
        record.funnel["enrich_cache_hit"] = hits
    if stale_hits:
        record.funnel["enrich_cache_stale"] = stale_hits
    if misses:
        record.funnel["enrich_cache_miss"] = misses


async def enrich_candidates(
    candidates: list[CandidateTrack],
    db: AsyncSession,
    record: RequestRecord | None = None,
) -> None:
    """Fill every candidate's enrichment record and provenance, cache first. Read and
    write bracket the fan-out: one AsyncSession cannot serve concurrent tasks."""
    if not candidates:
        return
    # One key per track for the whole batch, so two spellings of one track cascade
    # once. Every key is registered before any folding decision hides the crowd.
    keys = [track_key(c.artist, c.title) for c in candidates]
    batch = TrackAliasIndex(keys)
    keyed: list[tuple[CandidateTrack, tuple[str, str]]] = []
    # The first spelling seen owns the key, so the later one folds onto it.
    assigned: set[tuple[str, str]] = set()
    for candidate, key in zip(candidates, keys):
        peer = batch.peer(key)
        key = peer if peer in assigned else key
        assigned.add(key)
        keyed.append((candidate, key))
    cached = await _load(db, [key for _, key in keyed])

    # One outcome per key, not per candidate: the folding above can map several
    # candidates onto one track key, and the counters measure tracks.
    pending: dict[tuple[str, str], tuple[str, str]] = {}
    stale: dict[tuple[str, str], tuple[tuple[str, str], str, str]] = {}
    hits: set[tuple[str, str]] = set()
    for candidate, key in keyed:
        if key in pending or key in stale or key in hits:
            continue
        entry = cached.get(key)
        if entry is None:
            pending[key] = (candidate.artist, candidate.title)
        elif entry.stale:
            stale[key] = (
                entry.cache_key or key,
                candidate.artist,
                candidate.title,
            )
        else:
            hits.add(key)
    # Direct callers write immediately. The v2 response path defers so its
    # outbox carries the cache write with the response.
    cache_deferred = record is not None and record.defer_enrichment_cache
    if not cache_deferred:
        for _requested_key, (cache_key, artist, title) in stale.items():
            _spawn_refresh(cache_key, artist, title)
    _count_cache_outcomes(record, len(hits), len(stale), len(pending))

    fetched, uncacheable = await _cascade_all(pending, record)
    # A failed cascade is not a fact about the track, so it is never cached.
    cacheable = {
        key: entry for key, entry in fetched.items() if key not in uncacheable
    }
    if not cache_deferred:
        await _store(db, cacheable)
    else:
        for key, entry in cacheable.items():
            record.collect_enrichment_cache(
                key[0],
                key[1],
                _cache_payload(entry.record, entry.provenance, entry.artist_id),
            )
    entries = {key: cached.get(key) or fetched[key] for _, key in keyed}
    for candidate, key in keyed:
        _apply(candidate, entries[key])

    # Coverage, not candidate count: a fully enriched batch and one where every
    # source was down are the same length. Per track key, before iTunes' fallback.
    logger.info(
        "[enrich-v2] %d tracks (%d cached, %d fetched): %d with genres, %d empty",
        len(entries),
        len(entries) - len(fetched),
        len(fetched),
        sum(1 for entry in entries.values() if _filled(entry.record, "genres")),
        sum(1 for entry in entries.values() if _is_empty(entry.record, entry.artist_id)),
    )
