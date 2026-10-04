"""Deezer artist resolution: `/search/artist` is neither ordered by popularity
nor limited to results bearing the name, so the head is routinely a decoy and
the follower count plus a name check pick the artist. A track lookup searches
free text and takes the first row credited to the track's artist under its
title. A transport failure must arrive as a typed `DeezerTransportError`
rather than propagate raw.
"""
import httpx
import pytest

from app.catalog import deezer_lookup
from app.catalog.deezer_lookup import DeezerTransportError


def _artist(name: str, artist_id: int, nb_fan: int) -> dict:
    return {"id": artist_id, "name": name, "nb_fan": nb_fan}


def _install(monkeypatch, responses: dict[str, object]) -> list[tuple[str, dict]]:
    """Answer `_get_json` from a path → payload map; returns the call log."""
    calls: list[tuple[str, dict]] = []

    async def get_json(path: str, *, params: dict | None = None):
        calls.append((path, dict(params or {})))
        return responses.get(path)

    monkeypatch.setattr(deezer_lookup, "_get_json", get_json)
    return calls


async def test_the_most_followed_search_result_wins_over_the_first(monkeypatch):
    calls = _install(monkeypatch, {
        "/search/artist": {"data": [
            _artist("Drake Tribute Band", 11, 3),
            _artist("Drake", 22, 9_000_000),
            _artist("Drake Karaoke", 33, 0),
        ]},
        "/artist/22/top": {"data": [
            {"title": "Passionfruit", "artist": {"name": "Drake"}},
            {"title": "Hotline Bling", "artist": {"name": "Drake"}},
        ]},
    })

    pairs = await deezer_lookup.artist_top_tracks("Drake", 100)

    assert pairs == [("Drake", "Passionfruit"), ("Drake", "Hotline Bling")]
    # The decoy's id is never asked for, and the search reaches past its head.
    assert calls[0] == ("/search/artist", {"q": "Drake", "limit": 5})
    assert calls[1][0] == "/artist/22/top"


async def test_track_search_rows_are_verified_before_one_is_taken(monkeypatch):
    calls = _install(monkeypatch, {
        "/search/track": {"data": [
            {"id": 1, "title": "Cadeira Cativa", "artist": {"name": "Cover Band"}},
            {"id": 2, "title": "Cadeira Cativa (Ao Vivo)", "artist": {"name": "Natanzinho Lima"}},
        ]},
        "/track/2": {"id": 2, "bpm": 96, "preview": "https://cdn/2.mp3", "album": {"id": 7}},
        "/album/7": {"genres": {"data": [{"name": "Forró"}]}},
    })

    result = await deezer_lookup.lookup_track(
        "Cadeira Cativa - Ao Vivo", "Natanzinho Lima,\xa0Mc Tato"
    )

    assert result == {"genres": ["Forró"], "bpm": 96, "preview_url": "https://cdn/2.mp3"}
    assert calls[0] == (
        "/search/track", {"q": "Natanzinho Lima, Mc Tato Cadeira Cativa", "limit": 5}
    )
    assert calls[1][0] == "/track/2"


async def test_transport_failure_is_the_exact_deezer_outcome(monkeypatch):
    monkeypatch.setattr(deezer_lookup, "_THROTTLE_SECONDS", 0)

    class _UnavailableClient:
        async def get(self, url: str, **kwargs):
            raise httpx.ConnectError(
                "provider unavailable", request=httpx.Request("GET", url)
            )

    monkeypatch.setattr(deezer_lookup, "_client", _UnavailableClient())

    with pytest.raises(DeezerTransportError):
        await deezer_lookup.artist_top_tracks("Sobs", 100)
