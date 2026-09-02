"""Catalog search adapter contract: one adapter per external search source
(iTunes, Deezer, YouTube, Spotify), parsing a live payload into
`CandidateTrack`s, and a transport failure surfacing as the exact provider
exception rather than being swallowed.

iTunes additionally carries its storefront-merge contract: a foreign-market
hint widens the search rather than replacing the default storefront, and the
two result sets are deduplicated on merge.
"""
from types import SimpleNamespace

import httpx
import pytest

from app.catalog.search import deezer_search, itunes_search, spotify_search, youtube_search


def _response(method: str, url: str, payload: object, status: int = 200) -> httpx.Response:
    return httpx.Response(
        status,
        json=payload,
        request=httpx.Request(method, url),
    )


class _RaisingHttpClient:
    async def get(self, url: str, **kwargs):
        raise httpx.ConnectError(
            "provider unavailable",
            request=httpx.Request("GET", url),
        )


class _RaisingYTMusic:
    def search(self, *args, **kwargs):
        raise RuntimeError("provider unavailable")


def _spotify_settings(client_id: str, client_secret: str):
    return SimpleNamespace(
        SPOTIFY_CLIENT_ID=client_id,
        SPOTIFY_CLIENT_SECRET=client_secret,
    )


class _RecordingItunesClient:
    """Answers per storefront (`None` = the default one) and records every
    request's params, so the storefront tests can assert the exact wire shape."""

    def __init__(self, payloads_by_country: dict):
        self.payloads_by_country = payloads_by_country
        self.calls: list[dict] = []

    async def get(self, url: str, **kwargs):
        params = dict(kwargs["params"])
        self.calls.append(params)
        return _response("GET", url, self.payloads_by_country[params.get("country")])


def _itunes_song(track_id: int, title: str = "Song") -> dict:
    return {
        "kind": "song",
        "trackId": track_id,
        "artistName": "Artist",
        "trackName": title,
    }


async def test_itunes_without_hint_sends_exactly_the_historical_params(monkeypatch):
    client = _RecordingItunesClient({None: {"results": [_itunes_song(1)]}})
    monkeypatch.setattr(itunes_search, "_client", client)

    results = await itunes_search.search_itunes("artist song", 5)

    assert [candidate.source_id for candidate in results] == ["1"]
    assert client.calls == [
        {"term": "artist song", "media": "music", "entity": "song", "limit": 5}
    ]


async def test_itunes_foreign_hint_queries_both_storefronts_and_merges(monkeypatch):
    client = _RecordingItunesClient(
        {
            None: {"results": [_itunes_song(1, "Shared"), _itunes_song(2, "US Only")]},
            "JP": {"results": [_itunes_song(1, "Shared"), _itunes_song(3, "JP Only")]},
        }
    )
    monkeypatch.setattr(itunes_search, "_client", client)
    failures: list[None] = []

    results = await itunes_search.search_itunes(
        "artist song", 5, country="jp", on_hint_failure=lambda: failures.append(None)
    )

    assert {call.get("country") for call in client.calls} == {None, "JP"}
    assert all(call["term"] == "artist song" for call in client.calls)
    # Default-storefront rows first, the hinted storefront's extras appended,
    # the row both storefronts hold delivered once.
    assert [candidate.source_id for candidate in results] == ["1", "2", "3"]
    # A healthy hint reports no failure.
    assert failures == []


def _itunes_transport_setup(monkeypatch):
    monkeypatch.setattr(itunes_search, "_client", _RaisingHttpClient())
    return lambda: itunes_search.search_itunes("unknown song")


def _deezer_transport_setup(monkeypatch):
    monkeypatch.setattr(deezer_search, "_client", _RaisingHttpClient())
    return lambda: deezer_search.search_deezer("unknown song")


def _youtube_transport_setup(monkeypatch):
    monkeypatch.setattr(youtube_search, "_ytmusic", _RaisingYTMusic())
    return lambda: youtube_search.search_youtube("unknown song")


def _spotify_transport_setup(monkeypatch):
    monkeypatch.setattr(
        spotify_search,
        "get_settings",
        lambda: _spotify_settings("client-id", "client-secret"),
    )
    monkeypatch.setattr(spotify_search, "_access_token", "token")
    monkeypatch.setattr(spotify_search, "_client", _RaisingHttpClient())
    return lambda: spotify_search.search_spotify("unknown song")


@pytest.mark.parametrize(
    ("setup", "expected_exception", "match"),
    [
        (_itunes_transport_setup, httpx.ConnectError, None),
        (_deezer_transport_setup, httpx.ConnectError, None),
        (_youtube_transport_setup, RuntimeError, "provider unavailable"),
        (_spotify_transport_setup, httpx.ConnectError, None),
    ],
    ids=["itunes", "deezer", "youtube", "spotify"],
)
async def test_transport_failure_propagates(monkeypatch, setup, expected_exception, match):
    call = setup(monkeypatch)
    with pytest.raises(expected_exception, match=match):
        await call()


async def test_deezer_search_parses_live_payload_into_candidate(monkeypatch):
    payload = {
        "data": [
            {
                "id": 123,
                "title": "Song",
                "artist": {"id": 45, "name": "Artist"},
                "album": {"id": 67, "title": "Album", "cover_big": "https://image.test/cover.jpg"},
                "duration": 210,
                "preview": "https://preview.test/song.mp3",
                "link": "https://deezer.test/track/123",
            }
        ]
    }

    class _RecordingClient:
        async def get(self, url: str, **kwargs):
            return _response("GET", url, payload)

    monkeypatch.setattr(deezer_search, "_client", _RecordingClient())

    results = await deezer_search.search_deezer("artist song", 5)

    assert len(results) == 1
    candidate = results[0]
    assert candidate.source == "deezer"
    assert candidate.source_id == "123"
    assert candidate.title == "Song"
    assert candidate.artist == "Artist"
    assert candidate.album == "Album"
    assert candidate.cover_url == "https://image.test/cover.jpg"
    assert candidate.preview_url == "https://preview.test/song.mp3"
    assert candidate.external_url == "https://deezer.test/track/123"
    assert candidate.duration_ms == 210_000
    assert candidate.deezer_track_id == "123"
    assert candidate.deezer_artist_id == "45"
    assert candidate.deezer_album_id == "67"


async def test_spotify_search_parses_live_payload_into_candidate(monkeypatch):
    payload = {
        "tracks": {
            "items": [
                {
                    "id": "abc123",
                    "name": "Song",
                    "artists": [{"id": "art1", "name": "Artist"}],
                    "album": {
                        "id": "alb1",
                        "name": "Album",
                        "release_date": "2020-01-01",
                        "images": [{"url": "https://image.test/cover.jpg", "width": 640, "height": 640}],
                    },
                    "external_urls": {"spotify": "https://open.spotify.test/track/abc123"},
                    "preview_url": "https://preview.test/song.mp3",
                    "duration_ms": 210_000,
                    "popularity": 55,
                }
            ]
        }
    }

    class _RecordingClient:
        async def get(self, url: str, **kwargs):
            return _response("GET", url, payload)

    monkeypatch.setattr(
        spotify_search,
        "get_settings",
        lambda: _spotify_settings("client-id", "client-secret"),
    )
    monkeypatch.setattr(spotify_search, "_access_token", "token")
    monkeypatch.setattr(spotify_search, "_client", _RecordingClient())

    results = await spotify_search.search_spotify("artist song", 5)

    assert len(results) == 1
    candidate = results[0]
    assert candidate.source == "spotify"
    assert candidate.source_id == "abc123"
    assert candidate.title == "Song"
    assert candidate.artist == "Artist"
    assert candidate.primary_artist == "Artist"
    assert candidate.album == "Album"
    assert candidate.cover_url == "https://image.test/cover.jpg"
    assert candidate.preview_url == "https://preview.test/song.mp3"
    assert candidate.external_url == "https://open.spotify.test/track/abc123"
    assert candidate.duration_ms == 210_000
    assert candidate.spotify_track_id == "abc123"
    assert candidate.spotify_artist_ids == ["art1"]
    assert candidate.spotify_popularity == 55
    assert candidate.release_date == "2020-01-01"


def test_youtube_parser_uses_bounded_provider_fields():
    candidate = youtube_search._parse(
        {
            "videoId": 0,
            "title": " Song ",
            "artists": [{"name": " Artist ", "id": 0}],
            "album": {"name": " Album ", "id": 0},
            "thumbnails": [{"url": " https://image.test/cover "}],
            "duration_seconds": 0,
        }
    )

    assert candidate.source_id == "0"
    assert candidate.title == "Song"
    assert candidate.artist == "Artist"
    assert candidate.album == "Album"
    assert candidate.cover_url == "https://image.test/cover"
    assert candidate.duration_ms == 0
    assert candidate.external_url == "https://music.youtube.com/watch?v=0"
    assert candidate.youtube_artist_id == "0"
    assert candidate.youtube_album_id == "0"
