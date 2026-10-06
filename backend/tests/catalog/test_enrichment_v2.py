"""Enrichment cascade: source order (MusicBrainz first, then Last.fm, Deezer,
Discogs as gap-fill) with per-field first-source-wins and provenance; a
MusicBrainz outage that still leaves the candidate enriched from whatever
answered; and the cache's miss-write / hit-serve round trip.
"""
from dataclasses import replace

from app.catalog import enrichment_v2, mb_lookup
from app.catalog.search.candidate import CandidateTrack
from app.catalog.text_normalize import track_key
from app.models.enrichment_cache import EnrichmentCache
from app.services.request_telemetry import RequestRecord

ARTIST = "Radiohead"
TITLE = "Idioteque"
KEY = track_key(ARTIST, TITLE)


class _Chain:
    """The four network sources, faked: fixed payloads plus a shared call log.

    Only the fetchers are swapped, so the real order, per-source fields and
    timeout settings stay under test.
    """

    def __init__(
        self,
        monkeypatch,
        payloads: dict,
        preserve_musicbrainz: bool = False,
    ):
        self.calls: list[str] = []
        self._payloads = payloads
        sources = tuple(
            replace(source, fetch=self._fetcher(source.name))
            for source in enrichment_v2._SOURCES
        )
        if preserve_musicbrainz:
            sources = (
                replace(
                    enrichment_v2._SOURCES[0],
                    fetch=enrichment_v2._lookup_musicbrainz,
                ),
                *sources[1:],
            )
        monkeypatch.setattr(enrichment_v2, "_SOURCES", sources)

    def _fetcher(self, name: str):
        async def fetch(title: str, artist: str) -> dict | None:
            self.calls.append(name)
            return self._payloads.get(name)

        return fetch


def _candidate(**extra) -> CandidateTrack:
    return CandidateTrack(
        source="deezer", source_id="1", title=TITLE, artist=ARTIST, **extra
    )


async def test_first_source_wins_every_field(db, monkeypatch):
    chain = _Chain(
        monkeypatch,
        {
            "musicbrainz": {
                "genres": ["Rock"],
                "country": "Brazil",
                "instruments": ["guitar"],
                "release_date": "1997-05-21",
            },
            "lastfm": {"tags": ["shoegaze"]},
            "deezer": {"genres": ["Pop"], "bpm": 120},
            "discogs": {
                "genres": ["Electronic"],
                "instruments": ["drums"],
                "release_date": "1997-05-21",
            },
        },
    )
    candidate = _candidate()

    await enrichment_v2.enrich_candidates([candidate], db)

    assert candidate.genres == ["Rock"]
    assert candidate.tags == ["shoegaze"]
    assert candidate.instruments == ["guitar"]
    assert candidate.country == "BR"
    assert candidate.release_year == 1997
    # Deezer's one declared field and Discogs' gate are both genres, filled by
    # MusicBrainz, so neither was called and Deezer's bpm never came.
    assert chain.calls == ["musicbrainz", "lastfm"]
    assert candidate.bpm is None
    assert candidate.provenance == {
        "genres": "musicbrainz",
        "tags": "lastfm",
        "country": "musicbrainz",
        "instruments": "musicbrainz",
        "release_year": "musicbrainz",
    }


async def test_discogs_is_skipped_once_genres_are_filled(db, monkeypatch):
    """Genres alone gate Discogs: the fields it could still complete do not buy
    two throttled calls."""
    chain = _Chain(
        monkeypatch,
        {
            "musicbrainz": {"genres": ["Rock"]},
            "lastfm": {"tags": ["shoegaze"]},
            "discogs": {"instruments": ["drums"], "release_date": "1997-05-21"},
        },
    )
    candidate = _candidate()

    await enrichment_v2.enrich_candidates([candidate], db)

    assert chain.calls == ["musicbrainz", "lastfm"]
    assert candidate.instruments == []
    assert candidate.release_year is None


async def test_discogs_runs_when_genres_are_still_empty(db, monkeypatch):
    chain = _Chain(
        monkeypatch,
        {
            "musicbrainz": {"country": "Brazil"},
            "discogs": {"genres": ["Electronic"], "instruments": ["drums"]},
        },
    )
    candidate = _candidate()

    await enrichment_v2.enrich_candidates([candidate], db)

    assert chain.calls == ["musicbrainz", "lastfm", "deezer", "discogs"]
    assert candidate.genres == ["Electronic"]
    assert candidate.instruments == ["drums"]
    assert candidate.provenance["genres"] == "discogs"


async def test_artist_level_lists_stay_apart_and_still_count_as_coverage(db, monkeypatch):
    """MB's artist lists stay apart from the track's, but they still fill the gap a
    later source would: no Last.fm, Deezer or Discogs call, no iTunes genre."""
    chain = _Chain(
        monkeypatch,
        {
            "musicbrainz": {
                "artist_genres": ["alternative rock", "art rock"],
                "artist_tags": ["british"],
            },
            "lastfm": {"tags": ["seen live"]},
            "deezer": {"genres": ["Pop"]},
        },
    )
    candidate = _candidate(itunes_broad_genre="Alternative")

    await enrichment_v2.enrich_candidates([candidate], db)

    assert candidate.genres == []
    assert "genres" not in candidate.provenance
    assert candidate.tags == []
    assert candidate.artist_genres == ["alternative rock", "art rock"]
    assert candidate.artist_tags == ["british"]
    assert chain.calls == ["musicbrainz"]
    row = await db.get(EnrichmentCache, KEY)
    assert row.payload["record"]["artist_genres"] == ["alternative rock", "art rock"]


async def test_discogs_spends_at_most_its_batch_limit(db, monkeypatch):
    """Past the limit the batch skips Discogs rather than queueing every leftover
    track behind the throttle until each one times out."""
    limit = enrichment_v2._DISCOGS_BATCH_LIMIT
    chain = _Chain(monkeypatch, {"discogs": {"genres": ["Electronic"]}})
    candidates = [
        CandidateTrack(
            source="deezer", source_id=str(i), title=f"{TITLE} {i}", artist=ARTIST
        )
        for i in range(limit + 2)
    ]

    await enrichment_v2.enrich_candidates(candidates, db)

    assert chain.calls.count("discogs") == limit
    assert sum(1 for candidate in candidates if candidate.genres) == limit


async def test_musicbrainz_unavailable_is_typed_and_candidate_survives(db, monkeypatch):
    async def failed_lookup(title, artist):
        raise mb_lookup.MusicBrainzUnavailable("pool unavailable")

    monkeypatch.setattr(mb_lookup, "lookup_track", failed_lookup)
    _Chain(monkeypatch, {}, preserve_musicbrainz=True)
    candidate = _candidate(itunes_broad_genre="Alternative")
    record = RequestRecord()

    await enrichment_v2.enrich_candidates([candidate], db, record)

    assert candidate.genres == ["Alternative"]
    assert record.funnel == {
        "enrich_cache_miss": 1,
        "enrich_musicbrainz_failed": 1,
    }
    assert await db.get(EnrichmentCache, KEY) is None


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
