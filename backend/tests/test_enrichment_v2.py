"""Enrichment cascade, spec §9: source order, per-field first-source-wins,
provenance, per-provider timeouts, ISO2 country normalization (§5.7), release
year, and the cache's miss-write / hit / stale-serve-and-refresh lifecycle.
"""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.catalog import enrichment_v2, mb_lookup
from app.catalog.alias_index import TrackAliasIndex
from app.catalog.search.candidate import CandidateTrack
from app.catalog.text_normalize import track_key
from app.config import get_settings
from app.database import Base
from app.models.enrichment_cache import EnrichmentCache
from app.services.request_telemetry import RequestRecord

ARTIST = "Radiohead"
TITLE = "Idioteque"
KEY = track_key(ARTIST, TITLE)


class _CollidingTrackIndex(TrackAliasIndex):
    """Every key romanizes onto one alias — worst case for the batch key."""

    _alias = staticmethod(lambda key: ("natsume", "shi"))


class _Chain:
    """The four network sources, faked: fixed payloads plus a shared call log.

    Swaps only the fetchers, so the real §9 order, per-source fields and
    timeout settings stay under test.
    """

    def __init__(
        self,
        monkeypatch,
        payloads: dict,
        delays: dict | None = None,
        errors: dict | None = None,
    ):
        self.calls: list[str] = []
        self._payloads = payloads
        self._delays = delays or {}
        self._errors = errors or {}
        monkeypatch.setattr(
            enrichment_v2,
            "_SOURCES",
            tuple(
                replace(source, fetch=self._fetcher(source.name))
                for source in enrichment_v2._SOURCES
            ),
        )

    def _fetcher(self, name: str):
        async def fetch(title: str, artist: str) -> dict | None:
            self.calls.append(name)
            if delay := self._delays.get(name):
                await asyncio.sleep(delay)
            if error := self._errors.get(name):
                raise error
            return self._payloads.get(name)

        return fetch


def _candidate(**extra) -> CandidateTrack:
    return CandidateTrack(
        source="deezer", source_id="1", title=TITLE, artist=ARTIST, **extra
    )


def _stale_row() -> EnrichmentCache:
    """A cached record past ENRICH_CACHE_TTL_DAYS, its genres distinguishable
    from anything a live cascade would produce."""
    return EnrichmentCache(
        artist_key=KEY[0],
        title_key=KEY[1],
        payload={
            "record": {**enrichment_v2._empty_record(), "genres": ["Cached"]},
            "provenance": {"genres": "musicbrainz"},
        },
        updated_at=datetime.now(timezone.utc) - timedelta(days=60),
    )


def _drifted_row(payload: dict) -> EnrichmentCache:
    """A fresh cache row whose payload does not match the current record shape.

    Fresh on purpose: only the payload may explain the re-cascade.
    """
    return EnrichmentCache(
        artist_key=KEY[0],
        title_key=KEY[1],
        payload=payload,
        updated_at=datetime.now(timezone.utc),
    )


@asynccontextmanager
async def _refresh_db(monkeypatch, row: EnrichmentCache):
    """The database the detached refresh writes through, seeded with `row`.

    `_refresh` opens its own session, so the seam is patched here and the same
    factory is yielded for reading back what it wrote.
    """
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(enrichment_v2, "SessionLocal", factory)
    async with factory() as seed:
        seed.add(row)
        await seed.commit()
    try:
        yield factory
    finally:
        await engine.dispose()


async def _backdate(db, age: timedelta) -> None:
    """Age the cached row so a TTL boundary is crossed.

    Explicit assignment wins over the column's onupdate, which only fills
    columns the UPDATE does not already set.
    """
    row = await db.get(EnrichmentCache, KEY)
    row.updated_at = datetime.now(timezone.utc) - age
    await db.flush()


def _empty_ttl() -> timedelta:
    return timedelta(hours=get_settings().ENRICH_EMPTY_CACHE_TTL_HOURS)


async def test_sources_run_in_spec_order(db, monkeypatch):
    chain = _Chain(monkeypatch, {})
    await enrichment_v2.enrich_candidates([_candidate()], db)
    assert chain.calls == ["musicbrainz", "lastfm", "deezer", "discogs"]


async def test_first_source_wins_every_field(db, monkeypatch):
    chain = _Chain(
        monkeypatch,
        {
            "musicbrainz": {
                "genres": ["Rock"],
                "country": "Brazil",
                "instruments": ["guitar"],
            },
            "lastfm": {"tags": ["shoegaze"]},
            "deezer": {
                "genres": ["Pop"],
                "release_date": "1997-05-21",
                "bpm": 120,
                "isrc": "USABC1234567",
            },
            "discogs": {"genres": ["Electronic"], "instruments": ["drums"]},
        },
    )
    candidate = _candidate()

    await enrichment_v2.enrich_candidates([candidate], db)

    assert candidate.genres == ["Rock"]
    assert candidate.tags == ["shoegaze"]
    assert candidate.instruments == ["guitar"]
    assert candidate.country == "BR"
    assert candidate.release_year == 1997
    assert candidate.bpm == 120
    # Discogs had nothing left to fill, so it was never called.
    assert chain.calls == ["musicbrainz", "lastfm", "deezer"]
    # bpm is carried but is not a §9 record field: no provenance entry.
    assert candidate.provenance == {
        "genres": "musicbrainz",
        "tags": "lastfm",
        "country": "musicbrainz",
        "instruments": "musicbrainz",
        "release_year": "deezer",
    }


async def test_complete_first_source_skips_the_rest(db, monkeypatch):
    chain = _Chain(
        monkeypatch,
        {
            "musicbrainz": {
                "genres": ["Rock"],
                "tags": ["indie"],
                "country": "Brazil",
                "instruments": ["guitar"],
                "release_year": 1997,
            }
        },
    )
    await enrichment_v2.enrich_candidates([_candidate()], db)
    assert chain.calls == ["musicbrainz"]


async def test_mb_genres_do_not_block_deezer_release_year(db, monkeypatch):
    chain = _Chain(
        monkeypatch,
        {
            "musicbrainz": {
                "genres": ["Rock"],
                "tags": ["indie"],
                "country": "Brazil",
                "instruments": ["guitar"],
            },
            "deezer": {"release_date": "1997-05-21"},
        },
    )
    candidate = _candidate()

    await enrichment_v2.enrich_candidates([candidate], db)

    # Last.fm has only tags to give and they are filled; Deezer is still needed
    # for the one missing field.
    assert chain.calls == ["musicbrainz", "deezer"]
    assert candidate.release_year == 1997
    assert candidate.provenance["release_year"] == "deezer"


async def test_provider_timeout_skips_only_that_source(db, monkeypatch):
    monkeypatch.setattr(get_settings(), "ENRICH_TIMEOUT_MB", 0.01)
    chain = _Chain(
        monkeypatch,
        {"musicbrainz": {"genres": ["Rock"]}, "lastfm": {"tags": ["idm"]}},
        delays={"musicbrainz": 0.5},
    )
    candidate = _candidate()

    await enrichment_v2.enrich_candidates([candidate], db)

    assert chain.calls == ["musicbrainz", "lastfm", "deezer", "discogs"]
    assert candidate.genres == []
    assert candidate.provenance == {"tags": "lastfm"}


async def test_mb_country_name_becomes_iso2(db, monkeypatch):
    _Chain(monkeypatch, {"musicbrainz": {"country": "New Zealand"}})
    candidate = _candidate()

    await enrichment_v2.enrich_candidates([candidate], db)

    assert candidate.country == "NZ"
    assert candidate.provenance["country"] == "musicbrainz"


async def test_isrc_never_feeds_country(db, monkeypatch):
    # §5.7: country is MB artist country only. An ISRC prefix names the
    # registrant's country, so a MB-less candidate stays country-unknown.
    _Chain(monkeypatch, {"deezer": {"isrc": "BRXYZ1234567"}})
    candidate = _candidate()

    await enrichment_v2.enrich_candidates([candidate], db)

    assert candidate.country is None
    assert "country" not in candidate.provenance


async def test_release_year_parses_a_year_only_date(db, monkeypatch):
    _Chain(monkeypatch, {"discogs": {"release_date": "1997"}})
    candidate = _candidate()

    await enrichment_v2.enrich_candidates([candidate], db)

    assert candidate.release_year == 1997
    assert candidate.provenance["release_year"] == "discogs"


async def test_catalog_release_date_is_the_last_resort(db, monkeypatch):
    _Chain(monkeypatch, {"deezer": {"release_date": "1997-05-21"}})
    sourced = _candidate(release_date="2015-01-01")
    unsourced = CandidateTrack(
        source="itunes",
        source_id="2",
        title="Everything In Its Right Place",
        artist=ARTIST,
        release_date="2015-01-01",
    )

    await enrichment_v2.enrich_candidates([sourced], db)
    _Chain(monkeypatch, {})
    await enrichment_v2.enrich_candidates([unsourced], db)

    assert sourced.release_year == 1997
    assert sourced.provenance["release_year"] == "deezer"
    assert unsourced.release_year == 2015
    assert unsourced.provenance["release_year"] == "catalog"


async def test_itunes_genres_fill_only_an_empty_vector(db, monkeypatch):
    chain = _Chain(monkeypatch, {})
    candidate = _candidate(
        itunes_broad_genre="Alternative", itunes_genres=["alternative", "Rock"]
    )

    await enrichment_v2.enrich_candidates([candidate], db)

    # Last in the order: the free candidate-side labels never short-circuit the
    # network sources.
    assert chain.calls == ["musicbrainz", "lastfm", "deezer", "discogs"]
    assert candidate.genres == ["Alternative", "Rock"]
    assert candidate.provenance["genres"] == "itunes"


async def test_itunes_genres_never_override_a_source(db, monkeypatch):
    _Chain(monkeypatch, {"musicbrainz": {"genres": ["Rock"]}})
    candidate = _candidate(itunes_broad_genre="Alternative")

    await enrichment_v2.enrich_candidates([candidate], db)

    assert candidate.genres == ["Rock"]
    assert candidate.provenance["genres"] == "musicbrainz"


async def test_cache_miss_writes_the_record_and_the_hit_serves_it(db, monkeypatch):
    chain = _Chain(monkeypatch, {"musicbrainz": {"genres": ["Rock"], "country": "Brazil"}})

    await enrichment_v2.enrich_candidates([_candidate()], db)
    row = await db.get(EnrichmentCache, KEY)
    assert row.payload["record"]["genres"] == ["Rock"]
    assert row.payload["record"]["country"] == "BR"
    assert row.payload["provenance"] == {"genres": "musicbrainz", "country": "musicbrainz"}

    chain.calls.clear()
    served = _candidate()
    await enrichment_v2.enrich_candidates([served], db)

    assert chain.calls == []
    assert served.genres == ["Rock"]
    assert served.provenance["genres"] == "musicbrainz"


async def test_an_empty_record_is_cached_only_for_the_short_ttl(db, monkeypatch):
    """A run where every source missed (or was down) must not gate the track out
    for the full ENRICH_CACHE_TTL_DAYS, yet must still absorb repeat lookups of
    a genuinely unknown track."""
    chain = _Chain(monkeypatch, {})

    await enrichment_v2.enrich_candidates([_candidate()], db)
    row = await db.get(EnrichmentCache, KEY)
    assert enrichment_v2._is_empty(row.payload["record"])

    # Inside the short TTL the empty row answers on its own.
    chain.calls.clear()
    await enrichment_v2.enrich_candidates([_candidate()], db)
    assert chain.calls == []

    # Past it the key is a miss again — served stale, it would keep genre and
    # country gating off for a month after one bad run.
    await _backdate(db, _empty_ttl() + timedelta(hours=1))
    recovered = _Chain(monkeypatch, {"musicbrainz": {"genres": ["Rock"]}})
    candidate = _candidate()

    await enrichment_v2.enrich_candidates([candidate], db)

    assert recovered.calls[0] == "musicbrainz"
    assert candidate.genres == ["Rock"]
    row = await db.get(EnrichmentCache, KEY)
    assert row.payload["record"]["genres"] == ["Rock"]


async def test_a_partial_record_keeps_the_full_ttl(db, monkeypatch):
    """Only an all-empty record takes the short TTL. One filled field is a real
    answer, so the row stays a fresh hit well past ENRICH_EMPTY_CACHE_TTL_HOURS."""
    chain = _Chain(monkeypatch, {"lastfm": {"tags": ["idm"]}})
    await enrichment_v2.enrich_candidates([_candidate()], db)
    await _backdate(db, _empty_ttl() + timedelta(hours=1))
    spawned: list[tuple] = []
    monkeypatch.setattr(
        enrichment_v2, "_spawn_refresh", lambda *args: spawned.append(args)
    )

    chain.calls.clear()
    candidate = _candidate()
    await enrichment_v2.enrich_candidates([candidate], db)

    assert chain.calls == []
    assert spawned == []
    assert candidate.tags == ["idm"]


async def test_a_broken_lookup_is_a_miss_not_a_failed_request(db, monkeypatch):
    """A malformed provider payload breaks that lookup's parsing; §9's degraded
    state is partial enrichment, so it must not surface as a failed request."""
    chain = _Chain(
        monkeypatch,
        {"lastfm": {"tags": ["idm"]}, "deezer": {"genres": ["Pop"]}},
        errors={"musicbrainz": ValueError("malformed payload")},
    )
    candidate = _candidate()

    await enrichment_v2.enrich_candidates([candidate], db)

    assert chain.calls == ["musicbrainz", "lastfm", "deezer", "discogs"]
    assert candidate.tags == ["idm"]
    assert candidate.genres == ["Pop"]
    assert candidate.provenance == {"tags": "lastfm", "genres": "deezer"}


async def test_one_track_spelled_two_ways_cascades_once(db, monkeypatch):
    """Two providers can credit the same track in different scripts. §9 caches
    per track key, so the batch must resolve both candidates onto one key
    instead of paying for (and storing) the cascade twice."""
    chain = _Chain(monkeypatch, {"musicbrainz": {"genres": ["Rock"]}})
    native = CandidateTrack(
        source="deezer", source_id="1", title="Misery", artist="TOKYOてふてふ"
    )
    romanized = CandidateTrack(
        source="itunes", source_id="2", title="Misery", artist="Tokyo Tefutefu"
    )

    await enrichment_v2.enrich_candidates([native, romanized], db)

    assert chain.calls == ["musicbrainz", "lastfm", "deezer", "discogs"]
    assert native.genres == ["Rock"]
    assert romanized.genres == ["Rock"]


async def test_a_romanized_candidate_does_not_bridge_two_natives(db, monkeypatch):
    """The other half of the batch key: three tracks whose romanizations all
    collide are three tracks. Each native/romanized pair looks legitimate on
    its own, so folding them one pair at a time would cascade — and cache — two
    unrelated natives under one key.

    Forced through the `_alias` seam for the reason given in
    tests/test_alias_index.py: which strings collide is dictionary data.
    """
    monkeypatch.setattr(enrichment_v2, "TrackAliasIndex", _CollidingTrackIndex)
    chain = _Chain(monkeypatch, {"musicbrainz": {"genres": ["Rock"]}})
    candidates = [
        CandidateTrack(source="itunes", source_id="1", title="Shi", artist="Natsume"),
        CandidateTrack(source="deezer", source_id="2", title="时", artist="夏目"),
        CandidateTrack(source="deezer", source_id="3", title="十", artist="夏目"),
    ]

    await enrichment_v2.enrich_candidates(candidates, db)

    assert chain.calls.count("musicbrainz") == 3


async def test_a_romanized_candidate_still_folds_onto_the_one_native(db, monkeypatch):
    """Same colliding romanization and same ordering, nothing else contesting
    it: still one cascade, so the romanized-first order is not the reason the
    case above stays split."""
    monkeypatch.setattr(enrichment_v2, "TrackAliasIndex", _CollidingTrackIndex)
    chain = _Chain(monkeypatch, {"musicbrainz": {"genres": ["Rock"]}})
    romanized = CandidateTrack(
        source="itunes", source_id="1", title="Shi", artist="Natsume"
    )
    native = CandidateTrack(source="deezer", source_id="2", title="时", artist="夏目")

    await enrichment_v2.enrich_candidates([romanized, native], db)

    assert chain.calls.count("musicbrainz") == 1
    assert romanized.genres == ["Rock"]
    assert native.genres == ["Rock"]


async def test_stale_cache_is_served_and_refreshed_off_path(db, monkeypatch):
    db.add(_stale_row())
    await db.flush()
    spawned: list[tuple] = []
    monkeypatch.setattr(
        enrichment_v2,
        "_spawn_refresh",
        lambda key, artist, title: spawned.append((key, artist, title)),
    )
    chain = _Chain(monkeypatch, {"musicbrainz": {"genres": ["Fresh"]}})
    candidate = _candidate()

    await enrichment_v2.enrich_candidates([candidate], db)

    assert candidate.genres == ["Cached"]
    assert chain.calls == []
    assert spawned == [(KEY, ARTIST, TITLE)]


async def test_fully_cached_batch_counts_only_hits(db, monkeypatch):
    chain = _Chain(monkeypatch, {"musicbrainz": {"genres": ["Rock"]}})
    await enrichment_v2.enrich_candidates([_candidate()], db)

    chain.calls.clear()
    record = RequestRecord()
    await enrichment_v2.enrich_candidates([_candidate()], db, record)

    assert chain.calls == []
    assert record.funnel == {"enrich_cache_hit": 1}


async def test_fully_cold_batch_counts_only_misses(db, monkeypatch):
    _Chain(monkeypatch, {"musicbrainz": {"genres": ["Rock"]}})
    record = RequestRecord()

    await enrichment_v2.enrich_candidates([_candidate()], db, record)

    assert record.funnel == {"enrich_cache_miss": 1}


async def test_mixed_batch_splits_hits_and_misses(db, monkeypatch):
    chain = _Chain(monkeypatch, {"musicbrainz": {"genres": ["Rock"]}})
    await enrichment_v2.enrich_candidates([_candidate()], db)

    chain.calls.clear()
    cold_candidate = CandidateTrack(
        source="deezer", source_id="2", title="Everything In Its Right Place",
        artist=ARTIST,
    )
    record = RequestRecord()

    await enrichment_v2.enrich_candidates([_candidate(), cold_candidate], db, record)

    assert record.funnel == {"enrich_cache_hit": 1, "enrich_cache_miss": 1}


async def test_stale_batch_counts_as_stale_and_still_serves_from_cache(db, monkeypatch):
    db.add(_stale_row())
    await db.flush()
    monkeypatch.setattr(enrichment_v2, "_spawn_refresh", lambda *args: None)
    chain = _Chain(monkeypatch, {"musicbrainz": {"genres": ["Fresh"]}})
    candidate = _candidate()
    record = RequestRecord()

    await enrichment_v2.enrich_candidates([candidate], db, record)

    assert candidate.genres == ["Cached"]
    assert chain.calls == []
    assert record.funnel == {"enrich_cache_stale": 1}


async def test_no_record_is_harmless(db, monkeypatch):
    _Chain(monkeypatch, {"musicbrainz": {"genres": ["Rock"]}})
    # No exception, no funnel to write into — same tolerance the substage
    # timing helpers in this module already have.
    await enrichment_v2.enrich_candidates([_candidate()], db, record=None)


async def test_refresh_dedups_in_flight_keys(monkeypatch):
    refreshed: list[tuple[str, str]] = []

    async def fake_refresh(key, artist, title):
        refreshed.append(key)

    monkeypatch.setattr(enrichment_v2, "_refresh", fake_refresh)
    enrichment_v2._spawn_refresh(KEY, ARTIST, TITLE)
    enrichment_v2._spawn_refresh(KEY, ARTIST, TITLE)

    await asyncio.gather(*list(enrichment_v2._refresh_tasks))

    assert refreshed == [KEY]
    assert enrichment_v2._refreshing == set()
    assert enrichment_v2._refresh_tasks == set()


async def test_refresh_writes_through_its_own_session(monkeypatch):
    async with _refresh_db(monkeypatch, _stale_row()) as factory:
        opened: list[int] = []

        def own_session():
            opened.append(1)
            return factory()

        monkeypatch.setattr(enrichment_v2, "SessionLocal", own_session)
        _Chain(monkeypatch, {"musicbrainz": {"genres": ["Fresh"]}})

        await enrichment_v2._refresh(KEY, ARTIST, TITLE)

        assert opened == [1]
        async with factory() as check:
            entries = await enrichment_v2._load(check, [KEY])
        assert entries[KEY].record["genres"] == ["Fresh"]
        assert entries[KEY].stale is False


async def test_an_empty_refresh_keeps_the_cached_record(monkeypatch):
    """Every source being down yields the same all-empty record as a track no
    source knows. Written through, it would strip the row's genres and country
    and the short negative TTL would pin that loss, so it is discarded."""
    async with _refresh_db(monkeypatch, _stale_row()) as factory:
        _Chain(monkeypatch, {})

        await enrichment_v2._refresh(KEY, ARTIST, TITLE)

        async with factory() as check:
            entries = await enrichment_v2._load(check, [KEY])
        assert entries[KEY].record["genres"] == ["Cached"]
        assert entries[KEY].provenance == {"genres": "musicbrainz"}
        # updated_at moved even though the payload did not: the row reads fresh
        # again instead of spawning a refresh on every following request.
        assert entries[KEY].stale is False


async def test_a_partial_refresh_still_overwrites(monkeypatch):
    """Only an all-empty refetch is discarded. One filled field is a real
    answer, so it replaces the cached record instead of merging into it."""
    async with _refresh_db(monkeypatch, _stale_row()) as factory:
        _Chain(monkeypatch, {"lastfm": {"tags": ["idm"]}})

        await enrichment_v2._refresh(KEY, ARTIST, TITLE)

        async with factory() as check:
            entries = await enrichment_v2._load(check, [KEY])
        assert entries[KEY].record["tags"] == ["idm"]
        assert entries[KEY].record["genres"] == []
        assert entries[KEY].provenance == {"tags": "lastfm"}


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param(
            {
                "record": {
                    field: value
                    for field, value in {
                        **enrichment_v2._empty_record(), "genres": ["Cached"]
                    }.items()
                    if field != "instruments"
                },
                "provenance": {"genres": "musicbrainz"},
            },
            id="record-missing-a-field",
        ),
        pytest.param({"provenance": {}}, id="payload-without-a-record"),
    ],
)
async def test_an_unreadable_cached_row_re_cascades(db, monkeypatch, payload):
    """The cached payload is unversioned JSON with a month-long TTL, so rows
    written before a `_RECORD_FIELDS` change outlive it. Reading one must not
    raise on the hot path: the key is a miss and cascades again."""
    db.add(_drifted_row(payload))
    await db.flush()
    chain = _Chain(monkeypatch, {"musicbrainz": {"genres": ["Rock"]}})
    candidate = _candidate()

    await enrichment_v2.enrich_candidates([candidate], db)

    assert chain.calls[0] == "musicbrainz"
    assert candidate.genres == ["Rock"]
    row = await db.get(EnrichmentCache, KEY)
    assert row.payload["record"]["genres"] == ["Rock"]


async def test_shutdown_drains_the_detached_refreshes(monkeypatch):
    """The refresh commits through its own session once its cascade is done, so
    a shutdown that does not wait for it drops the write it was spawned for."""
    committed: list[tuple[str, str]] = []

    async def slow_refresh(key, _artist, _title):
        await asyncio.sleep(0.05)
        committed.append(key)

    monkeypatch.setattr(enrichment_v2, "_refresh", slow_refresh)
    enrichment_v2._spawn_refresh(KEY, ARTIST, TITLE)

    await enrichment_v2.drain_refreshes()

    assert committed == [KEY]
    assert enrichment_v2._refresh_tasks == set()


async def test_the_drain_does_not_hold_shutdown_open(monkeypatch):
    """A refresh still cascading past the bound is left running rather than
    holding the process: its row stays stale and refreshes again next request,
    which is where it was before the task was spawned."""
    monkeypatch.setattr(enrichment_v2, "_DRAIN_TIMEOUT_S", 0.01)
    release = asyncio.Event()

    async def stuck_refresh(_key, _artist, _title):
        await release.wait()

    monkeypatch.setattr(enrichment_v2, "_refresh", stuck_refresh)
    enrichment_v2._spawn_refresh(KEY, ARTIST, TITLE)

    await asyncio.wait_for(enrichment_v2.drain_refreshes(), 1.0)

    assert enrichment_v2._refresh_tasks
    release.set()
    await asyncio.gather(*list(enrichment_v2._refresh_tasks))


def test_mb_row_exposes_the_release_year():
    row = {
        "title": TITLE,
        "artist": ARTIST,
        "mbid": "3d0a2f0a",
        "genres": ["electronic"],
        "tags": None,
        "country": "United Kingdom",
        "instruments": None,
        "release_year": 2000,
    }
    assert mb_lookup._row_to_dict(row) == {
        "title": TITLE,
        "artist": ARTIST,
        "mbid": "3d0a2f0a",
        "genres": ["electronic"],
        "tags": [],
        "country": "United Kingdom",
        "instruments": [],
        "release_year": 2000,
    }
