"""Discogs artist-level lookup: profile bio and members parsing plus bbcode
markup stripping, a malformed payload degrading to a typed error rather than a
raw crash, and the request pacing not serializing concurrent lookups. HTTP is
faked at `_get_json`, except in the pacing test which fakes the http client.
"""
import asyncio

import pytest

from app.catalog import discogs_lookup
from app.catalog.discogs_lookup import DiscogsMalformedPayload


class _Settings:
    def __init__(self, token: str = "tok"):
        self.DISCOGS_TOKEN = token


async def test_artist_info_returns_profile_and_members(monkeypatch):
    monkeypatch.setattr(discogs_lookup, "get_settings", lambda: _Settings())
    calls = []

    async def fake_get_json(path, token, *, params=None):
        calls.append((path, params))
        if path == "/database/search":
            return {"results": [{"id": 42}]}
        assert path == "/artists/42"
        return {
            "profile": "A band featuring [a=John Doe:1] and [a=Jane Roe:2].",
            "members": [
                {"name": "John Doe", "active": True},
                {"name": "Jane Roe", "active": False},
            ],
        }

    monkeypatch.setattr(discogs_lookup, "_get_json", fake_get_json)

    result = await discogs_lookup.artist_info("Some Band")

    assert result == {
        "profile": "A band featuring John Doe and Jane Roe.",
        "members": ["John Doe", "Jane Roe"],
    }
    assert calls[0][0] == "/database/search"
    assert calls[0][1]["type"] == "artist"
    assert calls[1][0] == "/artists/42"


def test_id_only_refs_leave_no_empty_quotes():
    profile = (
        'Their first single came in 1992\'s "[r=767600]". '
        "The debut [m123] was a hit."
    )

    assert discogs_lookup._strip_markup(profile) == (
        "Their first single came in 1992's. The debut was a hit."
    )


async def test_malformed_payloads_are_typed(monkeypatch):
    monkeypatch.setattr(discogs_lookup, "get_settings", lambda: _Settings())

    async def fake_get_json(path, token, *, params=None):
        if path == "/database/search":
            return {"results": [{"id": 1}]}
        return {"profile": []}

    monkeypatch.setattr(discogs_lookup, "_get_json", fake_get_json)

    with pytest.raises(DiscogsMalformedPayload):
        await discogs_lookup._artist_info_inner("Some Band")

    assert await discogs_lookup.artist_info("Some Band") is None


_PACING = 0.05
_REQUEST_SECONDS = 0.3


class _SlowResponse:
    def raise_for_status(self):
        return None

    def json(self):
        return {"results": []}


async def test_concurrent_lookups_are_paced_but_not_serialized(monkeypatch):
    monkeypatch.setattr(discogs_lookup, "_THROTTLE_SECONDS", _PACING)
    monkeypatch.setattr(discogs_lookup, "_next_request_at", 0.0)
    started: list[float] = []

    class _SlowClient:
        async def get(self, url, *, params=None):
            started.append(asyncio.get_running_loop().time())
            await asyncio.sleep(_REQUEST_SECONDS)
            return _SlowResponse()

    monkeypatch.setattr(discogs_lookup, "_client", _SlowClient())

    await asyncio.gather(
        discogs_lookup._get_json("/database/search", "tok"),
        discogs_lookup._get_json("/database/search", "tok"),
    )

    gap = started[1] - started[0]
    assert gap >= _PACING
    # The second request starts while the first is still in flight.
    assert gap < _REQUEST_SECONDS
