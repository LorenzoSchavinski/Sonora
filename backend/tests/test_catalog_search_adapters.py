import time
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


class _HttpClient:
    def __init__(self, *, get_payload: object = None):
        self.get_payload = get_payload

    async def get(self, url: str, **kwargs):
        return _response("GET", url, self.get_payload)


class _RaisingHttpClient:
    async def get(self, url: str, **kwargs):
        raise httpx.ConnectError(
            "provider unavailable",
            request=httpx.Request("GET", url),
        )


class _RaisingYTMusic:
    def search(self, *args, **kwargs):
        raise RuntimeError("provider unavailable")


class _EmptyYTMusic:
    def search(self, *args, **kwargs):
        return []


class _HangingYTMusic:
    def search(self, *args, **kwargs):
        time.sleep(0.3)
        return []


def _spotify_settings(client_id: str, client_secret: str):
    return SimpleNamespace(
        SPOTIFY_CLIENT_ID=client_id,
        SPOTIFY_CLIENT_SECRET=client_secret,
    )


async def test_itunes_propagates_transport_failure(monkeypatch):
    monkeypatch.setattr(itunes_search, "_client", _RaisingHttpClient())

    with pytest.raises(httpx.ConnectError):
        await itunes_search.search_itunes("unknown song")


async def test_itunes_valid_empty_payload_returns_empty(monkeypatch):
    monkeypatch.setattr(
        itunes_search,
        "_client",
        _HttpClient(get_payload={"resultCount": 0, "results": []}),
    )

    assert await itunes_search.search_itunes("unknown song") == []


async def test_deezer_propagates_transport_failure(monkeypatch):
    monkeypatch.setattr(deezer_search, "_client", _RaisingHttpClient())

    with pytest.raises(httpx.ConnectError):
        await deezer_search.search_deezer("unknown song")


async def test_deezer_valid_empty_payload_returns_empty(monkeypatch):
    monkeypatch.setattr(
        deezer_search,
        "_client",
        _HttpClient(get_payload={"data": []}),
    )

    assert await deezer_search.search_deezer("unknown song") == []


async def test_youtube_propagates_operational_failure(monkeypatch):
    monkeypatch.setattr(youtube_search, "_ytmusic", _RaisingYTMusic())

    with pytest.raises(RuntimeError, match="provider unavailable"):
        await youtube_search.search_youtube("unknown song")


async def test_youtube_valid_empty_payload_returns_empty(monkeypatch):
    monkeypatch.setattr(youtube_search, "_ytmusic", _EmptyYTMusic())

    assert await youtube_search.search_youtube("unknown song") == []


async def test_youtube_hung_search_raises_timeout(monkeypatch):
    monkeypatch.setattr(youtube_search, "_ytmusic", _HangingYTMusic())
    monkeypatch.setattr(youtube_search, "_TIMEOUT", 0.05)

    with pytest.raises(TimeoutError):
        await youtube_search.search_youtube("unknown song")


async def test_spotify_propagates_transport_failure(monkeypatch):
    monkeypatch.setattr(
        spotify_search,
        "get_settings",
        lambda: _spotify_settings("client-id", "client-secret"),
    )
    monkeypatch.setattr(spotify_search, "_access_token", "token")
    monkeypatch.setattr(spotify_search, "_client", _RaisingHttpClient())

    with pytest.raises(httpx.ConnectError):
        await spotify_search.search_spotify("unknown song")


async def test_spotify_missing_credentials_raise(monkeypatch):
    monkeypatch.setattr(
        spotify_search,
        "get_settings",
        lambda: _spotify_settings("", ""),
    )

    with pytest.raises(RuntimeError, match="Spotify search requires"):
        await spotify_search.search_spotify("unknown song")
