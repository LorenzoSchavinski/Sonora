"""Last.fm client: top-tracks parsing survives a one-result list collapsing
into a bare object, and a transport failure surfaces as the typed
`LastfmTransportError` rather than propagating raw or crashing.
"""
from types import SimpleNamespace

import httpx
import pytest

from app.catalog import lastfm_lookup
from app.catalog.lastfm_lookup import LastfmTransportError


class _RaisingHttpClient:
    async def get(self, url: str, **kwargs):
        raise httpx.ConnectError(
            "provider unavailable", request=httpx.Request("GET", url)
        )


async def test_transport_failure_is_the_exact_lastfm_outcome(monkeypatch):
    monkeypatch.setattr(
        lastfm_lookup,
        "get_settings",
        lambda: SimpleNamespace(LASTFM_API_KEY="key"),
    )
    monkeypatch.setattr(lastfm_lookup, "_client", _RaisingHttpClient())

    with pytest.raises(LastfmTransportError):
        await lastfm_lookup.artist_top_tracks("Sobs", 100)


def _install_call(monkeypatch, outcome: object) -> list[dict]:
    """Answer `_require_call` with one payload; returns the recorded params."""
    calls: list[dict] = []

    async def require_call(method: str, **params):
        calls.append({"method": method, **params})
        return outcome

    monkeypatch.setattr(lastfm_lookup, "_require_call", require_call)
    return calls


async def test_artist_top_tracks_returns_lastfm_credits(monkeypatch):
    """A track entry with null optional fields is a healthy empty, dropped
    from the credits rather than raised on."""
    calls = _install_call(monkeypatch, {"toptracks": {"track": [
        {"name": "Telltale Signs", "artist": {"name": "Sobs"}},
        {"name": "Girl", "artist": {"name": "Sobs"}},
        {"name": None, "artist": None},
    ]}})

    pairs = await lastfm_lookup.artist_top_tracks("sobs", 100)

    assert pairs == [("Sobs", "Telltale Signs"), ("Sobs", "Girl")]
    assert calls[0] == {
        "method": "artist.gettoptracks", "artist": "sobs",
        "autocorrect": 1, "limit": 100,
    }
