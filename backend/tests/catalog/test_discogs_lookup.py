"""Discogs artist-level lookup: profile bio and members parsing plus bbcode
markup stripping, and a malformed payload degrading to a typed error rather
than a raw crash. HTTP is faked at `_get_json`.
"""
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
