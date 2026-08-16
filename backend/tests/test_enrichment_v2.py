"""Enrichment cascade, spec §9: source order, per-field first-source-wins,
provenance, per-provider timeouts, ISO2 country normalization (§5.7), release
year, and the cache's miss-write / hit / stale-serve-and-refresh lifecycle.
"""
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.catalog import enrichment_v2, mb_lookup
from app.catalog.search.candidate import CandidateTrack
from app.catalog.text_normalize import track_key
from app.config import get_settings
from app.database import Base
from app.models.enrichment_cache import EnrichmentCache

ARTIST = "Radiohead"
TITLE = "Idioteque"
KEY = track_key(ARTIST, TITLE)


class _Chain:
    """The four network sources, faked: fixed payloads plus a shared call log.

    Swaps only the fetchers, so the real §9 order, per-source fields and
    timeout settings stay under test.
    """

    def __init__(self, monkeypatch, payloads: dict, delays: dict | None = None):
        self.calls: list[str] = []
        self._payloads = payloads
        self._delays = delays or {}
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
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    opened: list[int] = []

    def own_session():
        opened.append(1)
        return factory()

    monkeypatch.setattr(enrichment_v2, "SessionLocal", own_session)
    async with factory() as seed:
        seed.add(_stale_row())
        await seed.commit()
    _Chain(monkeypatch, {"musicbrainz": {"genres": ["Fresh"]}})

    await enrichment_v2._refresh(KEY, ARTIST, TITLE)

    assert opened == [1]
    async with factory() as check:
        entries = await enrichment_v2._load(check, [KEY])
    assert entries[KEY].record["genres"] == ["Fresh"]
    assert entries[KEY].stale is False
    await engine.dispose()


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
