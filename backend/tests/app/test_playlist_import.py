"""Playlist import: one happy path per source family (spotify, youtube), the
route's representative failure mapping (playlist not found -> sanitized 400),
and the one SSRF guard that matters because this service fetches URLs a user
supplies (a redirect off the host allowlist is rejected before it's followed).
The CJK tag stripping and prompt-injection escaping this service also does are
unit behavior of `playlist_import_service`, not app-route surface; they belong
to that module's own test file if one is added. All network here goes through
fakes.
"""
import json

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.api import profile as profile_api
from app.models.profile import UserProfile
from app.models.seen_track import SeenTrack
from app.services import playlist_import_service as pis
from tests._profile_helpers import ensure_user

SESSION = "playlist-import"


@pytest.fixture
def no_enrichment(monkeypatch):
    """The enrichment cascade is catalog-network by definition; the import
    tests exercise extraction only."""

    async def passthrough(tracks):
        return tracks

    monkeypatch.setattr(pis, "_enrich_tracks", passthrough)


def _install_http(monkeypatch, handler) -> list[httpx.Request]:
    """Answer every httpx request the service makes through `handler`; returns
    the request log."""
    calls: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return handler(request)

    transport = httpx.MockTransport(record)
    init = httpx.AsyncClient.__init__

    def patched(client, *args, **kwargs):
        kwargs["transport"] = transport
        init(client, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", patched)
    return calls


async def _post_playlist(db, url: str = "https://open.spotify.com/playlist/abc") -> HTTPException:
    with pytest.raises(HTTPException) as raised:
        await profile_api.generate_from_playlist(
            profile_api.PlaylistProfileRequest(url=url), user_id=SESSION, db=db
        )
    return raised.value


def _spotify_html(track_count: int) -> str:
    track_list = [{"title": f"T{i}", "artists": [{"name": "A"}]} for i in range(track_count)]
    payload = {"props": {"pageProps": {"state": {"data": {"entity": {"trackList": track_list}}}}}}
    return '<script id="__NEXT_DATA__" type="application/json">' + json.dumps(payload) + "</script>"


async def test_ssrf_redirect_off_the_host_allowlist_is_rejected_before_its_get(monkeypatch):
    """Host detection is an exact allowlist (a substring match elsewhere in the
    URL decides nothing), and a redirect off that allowlist is re-checked
    before the hop is followed -- the pivot host is never contacted."""
    assert pis._detect_source("https://open.spotify.com/playlist/x") == "spotify"
    assert pis._detect_source("https://evil.test/?u=open.spotify.com/playlist/x") is None
    assert pis._detect_source("https://open.spotify.com.evil.test/playlist/x") is None

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "open.spotify.com":
            return httpx.Response(
                302, headers={"Location": "https://internal-host:8080/embed/playlist/1"}
            )
        return httpx.Response(200)

    calls = _install_http(monkeypatch, handler)

    with pytest.raises(pis.UnsupportedPlaylistUrl):
        await pis._fetch_spotify_tracks("https://open.spotify.com/playlist/abc123")

    # The pivot host was never contacted: rejection happened at the hop check.
    assert {call.url.host for call in calls} == {"open.spotify.com"}


async def test_spotify_caps_a_long_playlist_at_100(monkeypatch, no_enrichment):
    _install_http(monkeypatch, lambda request: httpx.Response(200, text=_spotify_html(105)))

    tracks, truncated, source = await pis.extract_tracks_from_playlist("https://open.spotify.com/playlist/abc123")

    assert len(tracks) == 100
    assert truncated is True
    assert source == "spotify"


class _FakeYTMusic:
    def get_playlist(self, playlist_id: str, limit: int) -> dict:
        # One past the cap: how a full page stays distinguishable from a whole playlist.
        assert limit == 101
        return {"tracks": [
            {"title": f"T{i}", "artists": [{"name": "A"}], "album": None}
            for i in range(130)
        ]}


async def test_youtube_caps_a_long_playlist_at_100(monkeypatch, no_enrichment):
    monkeypatch.setattr("ytmusicapi.YTMusic", _FakeYTMusic)

    tracks, truncated, source = await pis.extract_tracks_from_playlist("https://music.youtube.com/playlist?list=PL123")

    assert len(tracks) == 100
    assert truncated is True
    assert source == "youtube"


class _ProfileLLM:
    async def generate_json(self, messages, temperature, max_tokens=None):
        return {"profile_text": "likes A", "display_text": "A"}


async def test_the_playlist_source_becomes_the_preferred_catalog(db, monkeypatch):
    """The import overrides whatever catalog the profile held before."""
    async def extract(_url):
        tracks = [{"title": f"T{i}", "artist": "A"} for i in range(3)]
        return tracks, False, "youtube"

    monkeypatch.setattr(profile_api, "extract_tracks_from_playlist", extract)
    monkeypatch.setattr(profile_api, "get_llm_for_role", lambda _role: _ProfileLLM())
    await ensure_user(db, SESSION)
    profile = UserProfile(user_id=SESSION, profile_text="likes rock", preferred_catalog="spotify")
    db.add(profile)
    await db.commit()

    result = await profile_api.generate_from_playlist(
        profile_api.PlaylistProfileRequest(url="https://music.youtube.com/playlist?list=PL1"),
        user_id=SESSION,
        db=db,
    )

    assert result["preferred_catalog"] == "youtube"
    assert result["profile_version"] == 2


async def test_onboarding_with_no_existing_profile_seeds_seen_tracks(db, monkeypatch):
    """First playlist import for a brand-new user: the profile must be flushed
    before its id seeds seen_tracks, or the NOT NULL fk rolls back onboarding."""
    async def extract(_url):
        tracks = [{"title": f"T{i}", "artist": "A"} for i in range(3)]
        return tracks, False, "youtube"

    monkeypatch.setattr(profile_api, "extract_tracks_from_playlist", extract)
    monkeypatch.setattr(profile_api, "get_llm_for_role", lambda _role: _ProfileLLM())
    await ensure_user(db, SESSION)

    result = await profile_api.generate_from_playlist(
        profile_api.PlaylistProfileRequest(url="https://music.youtube.com/playlist?list=PL1"),
        user_id=SESSION,
        db=db,
    )

    profile = await db.scalar(select(UserProfile).where(UserProfile.user_id == SESSION))
    seen = (await db.execute(
        select(SeenTrack).where(SeenTrack.profile_id == profile.id)
    )).scalars().all()

    assert result["preferred_catalog"] == "youtube"
    assert profile.id is not None
    assert len(seen) == 3
    assert {track.artist for track in seen} == {"A"}


async def test_playlist_not_found_maps_to_a_sanitized_400(db, monkeypatch):
    async def fail(_url):
        raise pis.PlaylistNotFound("ConnectError: http://internal-host:8080 refused")

    monkeypatch.setattr(profile_api, "extract_tracks_from_playlist", fail)

    raised = await _post_playlist(db)

    assert raised.status_code == 400
    assert raised.detail == (
        "Playlist not found. Check that the link points to an existing public playlist."
    )
    assert "internal-host" not in str(raised.detail)
