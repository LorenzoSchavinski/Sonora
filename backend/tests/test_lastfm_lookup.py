"""Last.fm client edges.

HTTP-failure severity (visibility pass): a transport failure must log at
WARNING, matching Discogs/Deezer's severity for the same failure class — not
DEBUG, which is silent by default.

Top-tracks parsing: the window the more_by discography fallback samples, whose
shape has to survive Last.fm collapsing a one-result list into a bare object —
and whose malformed shapes classify with the unreadable envelope, because a body
we could not parse is no evidence that Last.fm holds nothing.

Outcome discrimination: the two paths whose emptiness becomes a claim about the
music (`artist_top_tracks`, `track_top_tags`) must separate THREE outcomes, not
two — an artist/track Last.fm answered about and does not hold (HTTP 200 with
error 6), a Last.fm that never answered, and a Last.fm nobody configured.
Everything else keeps degrading to [] / None.
"""
import logging
from types import SimpleNamespace

import httpx
import pytest

from app.catalog import lastfm_lookup
from app.catalog.lastfm_lookup import LastfmUnavailable

# Live-verified shapes (2026-08): an artist or track Last.fm does not hold comes
# back on a healthy 200 with error 6; an invalid key comes back as 403 + error 10.
NOT_FOUND = {"error": 6, "message": "The artist you supplied could not be found"}
INVALID_KEY = {"error": 10, "message": "Invalid API key"}


class _RaisingHttpClient:
    async def get(self, url: str, **kwargs):
        raise httpx.ConnectError(
            "provider unavailable", request=httpx.Request("GET", url)
        )


class _ScriptedHttpClient:
    """Answers every GET with one scripted status + JSON body."""

    def __init__(self, status: int, payload: object):
        self._status = status
        self._payload = payload

    async def get(self, url: str, **kwargs):
        return httpx.Response(
            self._status, json=self._payload, request=httpx.Request("GET", url)
        )


@pytest.fixture
def lastfm_http(monkeypatch):
    """Install a configured Last.fm plus one scripted HTTP answer, so the
    classification under test is the real one rather than a stubbed seam. The
    key is pinned here on purpose: an ambient .env must not decide it."""

    def install(status: int, payload: object, *, api_key: str = "key") -> None:
        monkeypatch.setattr(
            lastfm_lookup, "get_settings", lambda: SimpleNamespace(LASTFM_API_KEY=api_key)
        )
        monkeypatch.setattr(lastfm_lookup, "_client", _ScriptedHttpClient(status, payload))

    return install


async def test_call_http_failure_logs_warning(monkeypatch, caplog):
    monkeypatch.setattr(
        lastfm_lookup, "get_settings", lambda: SimpleNamespace(LASTFM_API_KEY="key")
    )
    monkeypatch.setattr(lastfm_lookup, "_client", _RaisingHttpClient())

    with caplog.at_level(logging.WARNING, logger="app.catalog.lastfm_lookup"):
        result = await lastfm_lookup._call("artist.getsimilar", artist="Radiohead")

    assert result is None
    assert "Last.fm artist.getsimilar failed" in caplog.text


# --- what Last.fm actually answers (live-verified) -----------------------------


async def test_an_artist_lastfm_does_not_hold_is_an_answer_not_an_outage(lastfm_http):
    """Error 6 on a healthy 200: Last.fm looked and holds nothing. That is a
    fact about the artist, and it is exactly the population the discography
    fallback serves — raising here would send those turns to a "we could not
    reach the catalogs, try again" reply for an artist nobody has."""
    lastfm_http(200, NOT_FOUND)

    assert await lastfm_lookup.artist_top_tracks("Nobody At All", 100) == []


async def test_a_track_lastfm_does_not_hold_answers_the_tag_lookup_with_nothing(
    lastfm_http,
):
    """Same code on the §5.2 seed rescue's path: the song is absent, not
    unchecked."""
    lastfm_http(200, NOT_FOUND)

    assert await lastfm_lookup.track_top_tags("No Such Song", "Nobody At All") == []


async def test_a_rejected_api_key_is_an_outage(lastfm_http):
    """403 + error 10. Nothing was answered about the music, so the callers'
    emptiness would be a claim about a lookup that never ran."""
    lastfm_http(403, INVALID_KEY)

    with pytest.raises(LastfmUnavailable):
        await lastfm_lookup.artist_top_tracks("Sobs", 100)


async def test_any_other_api_error_is_an_outage(lastfm_http):
    """The rate limit answers 200 with an error body — a healthy status is not
    on its own evidence that the request was served."""
    lastfm_http(200, {"error": 29, "message": "Rate limit exceeded"})

    with pytest.raises(LastfmUnavailable):
        await lastfm_lookup.artist_top_tracks("Sobs", 100)


async def test_a_payload_that_is_not_an_object_is_an_outage(lastfm_http):
    """Nothing in it can be checked for an error code, so whether Last.fm
    answered about the music at all is unknown — and unknown is not empty."""
    lastfm_http(200, ["not", "an", "object"])

    with pytest.raises(LastfmUnavailable):
        await lastfm_lookup.artist_top_tracks("Sobs", 100)


async def test_an_unconfigured_lastfm_is_reported_by_is_enabled(lastfm_http):
    """The third state. The client still raises — it genuinely cannot answer —
    but callers whose emptiness becomes a claim are expected to ask first and
    skip the source, so a key that is never coming is never an outage
    (test_artist_discography.py, test_seed_resolution.py)."""
    lastfm_http(200, NOT_FOUND, api_key="")

    assert lastfm_lookup.is_enabled() is False
    with pytest.raises(LastfmUnavailable):
        await lastfm_lookup.artist_top_tracks("Sobs", 100)


# --- parsing -------------------------------------------------------------------


def _install_call(monkeypatch, outcome: object) -> list[dict]:
    """Answer `_require_call` with one payload, or raise it when it is an
    exception; returns the recorded params.

    (Deliberate change: this used to install `_call`. The classification now
    lives in `_require_call` and the best-effort `_call` is derived from it, so
    this is the one seam that reaches both contracts.)
    """
    calls: list[dict] = []

    async def require_call(method: str, **params):
        calls.append({"method": method, **params})
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(lastfm_lookup, "_require_call", require_call)
    return calls


async def test_artist_top_tracks_returns_lastfm_credits(monkeypatch):
    calls = _install_call(monkeypatch, {"toptracks": {"track": [
        {"name": "Telltale Signs", "artist": {"name": "Sobs"}},
        {"name": "Girl", "artist": {"name": "Sobs"}},
    ]}})

    pairs = await lastfm_lookup.artist_top_tracks("sobs", 100)

    assert pairs == [("Sobs", "Telltale Signs"), ("Sobs", "Girl")]
    assert calls[0] == {
        "method": "artist.gettoptracks", "artist": "sobs",
        "autocorrect": 1, "limit": 100,
    }


async def test_a_single_top_track_is_not_read_as_a_bare_object(monkeypatch):
    _install_call(monkeypatch, {"toptracks": {
        "track": {"name": "Girl", "artist": {"name": "Sobs"}}
    }})

    assert await lastfm_lookup.artist_top_tracks("Sobs", 100) == [("Sobs", "Girl")]


async def test_an_unknown_artist_yields_no_tracks(monkeypatch):
    """Last.fm answered and holds nothing for the name — a fact about the
    artist, which the discography fallback may act on."""
    _install_call(monkeypatch, {"toptracks": {"track": []}})

    assert await lastfm_lookup.artist_top_tracks("Nobody At All", 100) == []


async def test_a_malformed_top_tracks_shape_is_an_outage_not_an_empty_window(
    monkeypatch, caplog
):
    """Deliberate change: this used to assert []. A container of the wrong type
    is a body we cannot read an answer out of, exactly like the envelope that is
    not an object — and [] here flowed into `listed_by` and reached the listener
    as "the other music catalogs hold no tracks for that artist". It is logged
    and classified as an unusable answer instead, which the chain absorbs by
    trying the next source."""
    _install_call(monkeypatch, {"toptracks": "not an object"})

    with caplog.at_level(logging.WARNING, logger="app.catalog.lastfm_lookup"):
        with pytest.raises(LastfmUnavailable):
            await lastfm_lookup.artist_top_tracks("Sobs", 100)

    assert "toptracks was not an object" in caplog.text


async def test_a_malformed_tag_list_is_an_outage_not_an_absence_of_tags(
    monkeypatch, caplog
):
    """Deliberate change, same reason on the §5.2 seed rescue's path: it reads
    [] as "no such recording anywhere", which an unparseable body does not
    establish."""
    _install_call(monkeypatch, {"toptags": {"tag": 7}})

    with caplog.at_level(logging.WARNING, logger="app.catalog.lastfm_lookup"):
        with pytest.raises(LastfmUnavailable):
            await lastfm_lookup.track_top_tags("Telltale Signs", "Sobs")

    assert "toptags.tag was not a list" in caplog.text


async def test_a_missing_container_is_still_an_answer_holding_nothing(monkeypatch):
    """The other half of the split: the envelope is intact and simply carries no
    entry, which is Last.fm answering that it has none."""
    _install_call(monkeypatch, {})

    assert await lastfm_lookup.artist_top_tracks("Nobody At All", 100) == []


async def test_the_best_effort_paths_absorb_a_malformed_shape_too(monkeypatch):
    """`_call_and_parse` folds the shape as well as the call: these paths ground
    nothing, so an unreadable body stays a silent miss rather than an exception
    their callers would have to absorb."""
    _install_call(monkeypatch, {"similarartists": "not an object"})
    assert await lastfm_lookup.similar_artists("Sobs") == []

    _install_call(monkeypatch, {"toptags": {"tag": 7}})
    assert await lastfm_lookup.artist_top_tags("Sobs") == []


async def test_a_track_with_no_tags_is_not_an_unreachable_lastfm(monkeypatch):
    _install_call(monkeypatch, {"toptags": {"tag": []}})

    assert await lastfm_lookup.track_top_tags("Telltale Signs", "Sobs") == []


async def test_an_unreachable_lastfm_is_not_an_unknown_artist(monkeypatch):
    """The claim paths keep the outage typed: the caller turns [] into "no
    catalog for this artist" and must never say that about a call that never
    ran."""
    _install_call(monkeypatch, LastfmUnavailable("lastfm artist.gettoptracks did not answer"))

    with pytest.raises(LastfmUnavailable):
        await lastfm_lookup.artist_top_tracks("Sobs", 100)


async def test_an_unreachable_lastfm_fails_the_track_tag_lookup(monkeypatch):
    """The §5.2 seed rescue reads [] as "no such recording anywhere"."""
    _install_call(monkeypatch, LastfmUnavailable("lastfm track.gettoptags did not answer"))

    with pytest.raises(LastfmUnavailable):
        await lastfm_lookup.track_top_tags("Telltale Signs", "Sobs")


async def test_the_best_effort_paths_keep_degrading_to_empty(monkeypatch):
    """Artist tags and bios ground nothing on their own, so an outage there
    stays a silent miss rather than an exception the callers would have to
    absorb."""
    _install_call(monkeypatch, LastfmUnavailable("lastfm did not answer"))

    assert await lastfm_lookup.artist_top_tags("Sobs") == []
    assert await lastfm_lookup.similar_artists("Sobs") == []
    assert await lastfm_lookup.artist_bio("Sobs") is None
