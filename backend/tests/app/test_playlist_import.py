"""Playlist import over faked network: one happy path per source family, the
job's failure mapping, and the SSRF guard on the URLs a user supplies."""
import json

import httpx
import pytest
from sqlalchemy import select

from app.models.profile import UserProfile
from app.models.seen_track import SeenTrack
from app.services import generation_jobs
from app.services import playlist_import_service as pis
from tests._profile_helpers import commit_user

SESSION = "playlist-import"


@pytest.fixture
def no_enrichment(monkeypatch):
    """The enrichment cascade is catalog-network by definition; the import
    tests exercise extraction only."""

    async def passthrough(tracks, progress=None):
        return tracks

    monkeypatch.setattr(pis, "_enrich_tracks", passthrough)


async def _three_youtube_tracks(_url, progress=None):
    return [{"title": f"T{i}", "artist": "A"} for i in range(3)], False, "youtube"


async def _import_playlist(jobs, user_id: str):
    """One playlist job run to its outcome, as the route plus a poll would."""
    job_id = await jobs.submit(
        user_id,
        "playlist",
        {"url": "https://music.youtube.com/playlist?list=PL1", "language": "en"},
    )
    await jobs.run_inline(job_id)
    return await jobs.get_owned(user_id, job_id)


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


async def test_the_playlist_source_becomes_the_preferred_catalog(
    session_factory, jobs, monkeypatch
):
    """The import overrides whatever catalog the profile held before."""
    monkeypatch.setattr(
        generation_jobs, "extract_tracks_from_playlist", _three_youtube_tracks
    )
    user_id = await commit_user(session_factory, SESSION)
    async with session_factory() as session:
        session.add(
            UserProfile(
                user_id=user_id, profile_text="likes rock", preferred_catalog="spotify"
            )
        )
        await session.commit()

    job = await _import_playlist(jobs, user_id)

    assert job.status == "succeeded"
    assert job.result["preferred_catalog"] == "youtube"
    assert job.result["profile_version"] == 2


async def test_onboarding_with_no_existing_profile_seeds_seen_tracks(
    session_factory, jobs, monkeypatch
):
    """First playlist import for a brand-new user: the profile must be flushed
    before its id seeds seen_tracks, or the NOT NULL fk rolls back onboarding."""
    monkeypatch.setattr(
        generation_jobs, "extract_tracks_from_playlist", _three_youtube_tracks
    )
    user_id = await commit_user(session_factory, SESSION)

    job = await _import_playlist(jobs, user_id)

    async with session_factory() as session:
        profile = await session.scalar(
            select(UserProfile).where(UserProfile.user_id == user_id)
        )
        seen = (
            await session.execute(
                select(SeenTrack).where(SeenTrack.profile_id == profile.id)
            )
        ).scalars().all()

    assert job.result["preferred_catalog"] == "youtube"
    assert len(seen) == 3
    assert {track.artist for track in seen} == {"A"}


async def test_playlist_not_found_maps_to_a_sanitized_job_error(
    session_factory, jobs, monkeypatch
):
    async def fail(_url, progress=None):
        raise pis.PlaylistNotFound("ConnectError: http://internal-host:8080 refused")

    monkeypatch.setattr(generation_jobs, "extract_tracks_from_playlist", fail)
    user_id = await commit_user(session_factory, SESSION)

    job = await _import_playlist(jobs, user_id)

    assert job.status == "failed"
    assert job.error == {
        "code": "playlist_invalid",
        "message": (
            "Playlist not found. Check that the link points to an existing public playlist."
        ),
    }
