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
path never waits on a refetch, staleness spawns one detached refresh per key
(drained at shutdown so a restart does not land between one's work and commit).
A record that filled nothing is cached too, but only for a few hours
(ENRICH_EMPTY_CACHE_TTL_HOURS) — one run with every source down must not gate
those tracks out for the full TTL.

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
from app.catalog.alias_index import TrackAliasIndex
from app.catalog.search.candidate import CandidateTrack
from app.catalog.text_normalize import track_key
from app.config import get_settings
from app.database import SessionLocal
from app.models.enrichment_cache import EnrichmentCache
from app.services.constraints.countries import to_alpha2
from app.services.request_telemetry import RequestRecord, persisting, substage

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


def _is_empty(record: dict[str, Any]) -> bool:
    """Whether the cascade filled nothing the record contract cares about.

    The extra fields are ignored on purpose: a bpm alone leaves the candidate
    ungated, so such a record is still the negative-cache case.

    Read with `.get` so the answer is defined for any dict: cached records are
    unversioned JSON (see `_record_of`), and a missing field is simply unfilled.
    """
    return not any(record.get(field) for field in _RECORD_FIELDS)


def _record_of(payload: Any) -> dict[str, Any] | None:
    """The record of a cached payload, or None when the row cannot be read.

    The JSON cache has no migration story: a row written before `_RECORD_FIELDS`
    changed still sits there for up to ENRICH_CACHE_TTL_DAYS, and everything
    downstream (`_apply`) indexes the record by field. Such a row — and any
    payload missing its "record" — is reported unreadable so the caller treats
    the key as a plain miss and re-cascades it, rather than raising KeyError on
    the hot path.
    """
    record = payload.get("record") if isinstance(payload, dict) else None
    if not isinstance(record, dict):
        return None
    if any(field not in record for field in (*_RECORD_FIELDS, *_EXTRA_FIELDS)):
        return None
    return record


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


async def _fetch(
    source: _Source, artist: str, title: str, record: RequestRecord | None
) -> dict[str, Any] | None:
    timeout = getattr(get_settings(), source.timeout_setting)
    try:
        # every lookup client takes (title, artist). Timed per source: the chain
        # is sequential per track, so the stage total says nothing about which
        # link a per-source timeout would have to fit.
        with substage(record, "enrichment", source.name):
            return await asyncio.wait_for(source.fetch(title, artist), timeout)
    except TimeoutError:
        logger.warning(
            "enrichment %s timed out after %.1fs for %s — %s",
            source.name, timeout, artist, title,
        )
        return None
    except Exception:
        # A malformed provider payload breaking a lookup's parsing is that
        # source missing, not the request failing — §9's degraded state is
        # partial enrichment. asyncio.CancelledError derives from BaseException,
        # so cancellation and shutdown still propagate through here.
        logger.warning(
            "enrichment %s failed for %s — %s", source.name, artist, title,
            exc_info=True,
        )
        return None


async def _cascade(
    artist: str, title: str, telemetry: RequestRecord | None = None
) -> tuple[dict[str, Any], dict[str, str]]:
    """Run the source chain for one track key.

    Never raises: `_fetch` turns a timeout or a broken lookup into a miss, so a
    failing source only skips its own fields — partial enrichment is the
    degraded state (§9), and `_cascade_all` gathers these without a guard.
    """
    record = _empty_record()
    provenance: dict[str, str] = {}
    for source in _SOURCES:
        if all(record[field] for field in source.fields):
            continue
        if raw := await _fetch(source, artist, title, telemetry):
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
    settings = get_settings()
    now = _utcnow()
    cutoff = now - timedelta(days=settings.ENRICH_CACHE_TTL_DAYS)
    empty_cutoff = now - timedelta(hours=settings.ENRICH_EMPTY_CACHE_TTL_HOURS)
    # Staleness is decided in SQL: SQLite returns naive datetimes, which cannot
    # be compared against an aware cutoff in Python. Which of the two cutoffs
    # applies depends on the payload, so both come back and Python picks.
    rows = await db.execute(
        select(
            EnrichmentCache.artist_key,
            EnrichmentCache.title_key,
            EnrichmentCache.payload,
            EnrichmentCache.updated_at < cutoff,
            EnrichmentCache.updated_at < empty_cutoff,
        ).where(tuple_(EnrichmentCache.artist_key, EnrichmentCache.title_key).in_(keys))
    )
    entries: dict[tuple[str, str], _Entry] = {}
    for artist_key, title_key, payload, stale, empty_expired in rows.all():
        record = _record_of(payload)
        if record is None:
            continue
        if _is_empty(record):
            # Negative cache: an empty record answers repeat lookups of a track
            # no source knows, but only for ENRICH_EMPTY_CACHE_TTL_HOURS. Past
            # that it is dropped here, so the key is a plain miss and cascades
            # again on the hot path — serving it stale would keep gating off.
            if empty_expired:
                continue
            # The short TTL is the whole mechanism; no off-path refresh on top.
            stale = False
        entries[(artist_key, title_key)] = _Entry(
            record, payload.get("provenance") or {}, bool(stale)
        )
    return entries


async def _store(db: AsyncSession, entries: dict[tuple[str, str], _Entry]) -> None:
    if not entries:
        return
    for (artist_key, title_key), entry in entries.items():
        # merge, not add: an expired negative-cache row is re-cascaded as a
        # miss, so the key may already exist. updated_at is set explicitly
        # because a track that comes back empty again leaves the payload
        # untouched, and an unmodified row never fires the column's onupdate —
        # its negative TTL would then never restart.
        await db.merge(
            EnrichmentCache(
                artist_key=artist_key,
                title_key=title_key,
                payload={"record": entry.record, "provenance": entry.provenance},
                updated_at=_utcnow(),
            )
        )
    await db.flush()


# Detached refreshes: the loop only weakly references running tasks, and a batch
# sharing a stale key must refresh it once.
_refresh_tasks: set[asyncio.Task] = set()
_refreshing: set[tuple[str, str]] = set()
# How long shutdown waits for those refreshes to reach their commit. Covers the
# write itself and any source still answering; a refresh whose cascade is still
# running past it is left, which costs only a row that stays stale and refreshes
# again next request — the state it was in before the task was spawned.
_DRAIN_TIMEOUT_S = 5.0


async def _refresh(key: tuple[str, str], artist: str, title: str) -> None:
    """Re-run the cascade off the hot path and overwrite the cached record.

    Opens its own session: the request session is inside another transaction
    and is closed with the response.

    An empty refetch is discarded when the row already holds a real record.
    `_cascade` never raises, so every source being transiently down produces
    exactly the same all-empty record as a track no source knows: writing it
    would strip the track's genres and country, and the short negative TTL would
    then pin that regression for its whole window. Only `updated_at` moves in
    that case, which keeps the row fresh so the refresh is not re-spawned by
    every following request.
    """
    record, provenance = await _cascade(artist, title)
    where = (
        EnrichmentCache.artist_key == key[0],
        EnrichmentCache.title_key == key[1],
    )
    async with SessionLocal() as session:
        values: dict[str, Any] = {
            "payload": {"record": record, "provenance": provenance},
            "updated_at": _utcnow(),
        }
        if _is_empty(record):
            cached = _record_of(
                await session.scalar(select(EnrichmentCache.payload).where(*where))
            )
            if cached is not None and not _is_empty(cached):
                values = {"updated_at": _utcnow()}
                logger.info(
                    "enrichment refresh discarded for %s: every source came back "
                    "empty over a cached record that has data",
                    key,
                )
        await session.execute(update(EnrichmentCache).where(*where).values(**values))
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


async def drain_refreshes() -> None:
    """Let the outstanding refreshes commit, at lifespan shutdown.

    They are detached and write through their own session, so without this a
    shutdown landing between a refresh's cascade and its commit loses the work.
    Bounded, and the leftovers are logged rather than cancelled: past the wait
    the loop is closing anyway, and cancelling is the very kill this drain
    exists to avoid.
    """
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
) -> dict[tuple[str, str], _Entry]:
    sem = asyncio.Semaphore(_CONCURRENCY)

    async def one(
        key: tuple[str, str], artist: str, title: str
    ) -> tuple[tuple[str, str], _Entry]:
        async with sem:
            record, provenance = await _cascade(artist, title, telemetry)
        return key, _Entry(record, provenance)

    done = await asyncio.gather(*[one(key, *names) for key, names in pending.items()])
    return dict(done)


def _count_cache_outcomes(
    record: RequestRecord | None, hits: int, stale_hits: int, misses: int
) -> None:
    """§15 funnel: per-track cache outcome for the batch, one count per track key.

    A stale hit still serves from cache on the hot path (a refresh is only
    spawned off it), so it costs like a hit and is counted apart from a miss,
    which pays for the cascade. Omitted when zero, like the surrounding keys.
    """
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
    """Fill every candidate's §9 enrichment record and provenance, cache first.

    The cache read and write bracket the fan-out rather than sitting inside it:
    one AsyncSession cannot serve concurrent tasks.
    """
    if not candidates:
        return
    # One key per track for the whole batch: two candidates whose providers
    # spelled the same track in different scripts are one track, so they must
    # not cascade (or cache) twice. In-batch only — the cache rows themselves
    # stay keyed exactly as they were written.
    #
    # Every key is registered before any folding decision, because the index
    # only widens identity when a romanization names exactly one other key and
    # it has to see the whole batch to know that. Folding as we went would hide
    # the crowd from it: a romanized spelling arriving first would be the only
    # key on file, and two native titles that merely read alike would each fold
    # onto it, one legitimate-looking pair at a time.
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

    pending: dict[tuple[str, str], tuple[str, str]] = {}
    hits = stale_hits = misses = 0
    for candidate, key in keyed:
        entry = cached.get(key)
        if entry is None:
            pending.setdefault(key, (candidate.artist, candidate.title))
            misses += 1
        elif entry.stale:
            # §15 no_persist: the refresh writes through its own session, so it
            # outlives the request's transaction — the one write here that a
            # campaign run could not undo by simply never committing.
            if persisting(record):
                _spawn_refresh(key, candidate.artist, candidate.title)
            stale_hits += 1
        else:
            hits += 1
    _count_cache_outcomes(record, hits, stale_hits, misses)

    fetched = await _cascade_all(pending, record)
    # §15 no_persist: caching what this run fetched would make the next
    # repetition a cache hit, so the enrichment timings a campaign compares
    # would measure the campaign's own warm-up. The candidates below are still
    # enriched from `fetched` — only the row is left unwritten.
    if persisting(record):
        await _store(db, fetched)
    entries = {key: cached.get(key) or fetched[key] for _, key in keyed}
    for candidate, key in keyed:
        _apply(candidate, entries[key])

    # Coverage, not candidate count: a batch that enriched everything and one
    # where every source was down are the same length, and only this line tells
    # them apart. Counted per track key, before iTunes' candidate-side fallback.
    logger.info(
        "[enrich-v2] %d tracks (%d cached, %d fetched): %d with genres, %d empty",
        len(entries),
        len(entries) - len(fetched),
        len(fetched),
        sum(1 for entry in entries.values() if entry.record["genres"]),
        sum(1 for entry in entries.values() if _is_empty(entry.record)),
    )
