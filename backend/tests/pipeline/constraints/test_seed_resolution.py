"""Bio gap-fill cascade: Discogs races Last.fm's prose bio, so a slow or failing
Discogs call cannot starve it. Discogs's profile wins `.bio` when present while
its `members` applies independently, and either side failing falls through.
"""
import asyncio

import pytest

from app.catalog import mb_lookup
from app.catalog.lastfm_lookup import LastfmUnavailable
from app.catalog.mb_lookup import MusicBrainzUnavailable
from app.services.constraints import seed_resolution
from app.services.constraints.model import ResolvedArtist

# Stand-in for builder._HANG_GUARD_S where the test is not about the guard:
# wide enough that no fake lookup here can reach it.
_GUARD_S = 5.0


@pytest.fixture(autouse=True)
def lastfm_configured(monkeypatch):
    """Pin Last.fm as configured, since its presence gates the song rescue and
    the track-tag fill and an ambient .env would otherwise pick the path."""
    monkeypatch.setattr(seed_resolution, "lastfm_enabled", lambda: True)


def _artist(name: str = "Radiohead") -> ResolvedArtist:
    return ResolvedArtist(query=name, resolved=True, canonical_name=name)


async def test_discogs_hit_wins_over_lastfm(monkeypatch):
    async def fake_artist_info(name):
        return {"profile": "English rock band.", "members": ["Thom Yorke"]}

    async def fake_artist_bio(name):
        return "a last.fm bio that loses to discogs"

    monkeypatch.setattr(seed_resolution, "artist_info", fake_artist_info)
    monkeypatch.setattr(seed_resolution, "artist_bio", fake_artist_bio)

    artist = _artist()
    await seed_resolution._fill_bio(artist)

    assert artist.bio == "English rock band."
    assert artist.members == ["Thom Yorke"]


async def test_discogs_members_only_does_not_block_lastfm_bio(monkeypatch):
    """A members-only Discogs hit, the normal shape for band entries, must not
    null out or block a Last.fm bio whichever side finishes first."""
    async def fake_artist_info(name):
        return {"profile": None, "members": ["Member A"]}

    async def fake_artist_bio(name):
        return "a last.fm bio that used to be lost to discogs"

    monkeypatch.setattr(seed_resolution, "artist_info", fake_artist_info)
    monkeypatch.setattr(seed_resolution, "artist_bio", fake_artist_bio)

    artist = _artist()
    await seed_resolution._fill_bio(artist)

    assert artist.bio == "a last.fm bio that used to be lost to discogs"
    assert artist.members == ["Member A"]


async def test_fill_bio_falls_back_to_lastfm_on_discogs_failure(monkeypatch):
    async def fake_artist_info(name):
        raise RuntimeError("discogs down")

    async def fake_artist_bio(name):
        return "fallback bio"

    monkeypatch.setattr(seed_resolution, "artist_info", fake_artist_info)
    monkeypatch.setattr(seed_resolution, "artist_bio", fake_artist_bio)

    artist = _artist()
    await seed_resolution._fill_bio(artist)

    assert artist.bio == "fallback bio"
    assert artist.members == []


async def test_both_miss_leaves_bio_and_members_empty(monkeypatch):
    async def fake_artist_info(name):
        return None

    async def fake_artist_bio(name):
        return None

    monkeypatch.setattr(seed_resolution, "artist_info", fake_artist_info)
    monkeypatch.setattr(seed_resolution, "artist_bio", fake_artist_bio)

    artist = _artist()
    await seed_resolution._fill_bio(artist)

    assert artist.bio is None
    assert artist.members == []


async def test_lastfm_empty_bio_retries_with_romanized_query(monkeypatch):
    """Last.fm treats native and romanized names as distinct pages, so an empty
    bio under the canonical name retries once against the planner's string."""
    async def fake_artist_info(name):
        return None

    calls = []

    async def fake_artist_bio(name):
        calls.append(name)
        if name == "TOKYOてふてふ":
            return None
        if name == "TOKYO TEFUTEFU":
            return "A real 504-char bio about the band."
        raise AssertionError(f"unexpected artist_bio call: {name!r}")

    monkeypatch.setattr(seed_resolution, "artist_info", fake_artist_info)
    monkeypatch.setattr(seed_resolution, "artist_bio", fake_artist_bio)

    artist = ResolvedArtist(
        query="TOKYO TEFUTEFU", resolved=True, canonical_name="TOKYOてふてふ",
    )
    await seed_resolution._fill_bio(artist)

    assert artist.bio == "A real 504-char bio about the band."
    assert calls == ["TOKYOてふてふ", "TOKYO TEFUTEFU"]


async def test_artist_tag_gap_fill_retries_with_romanized_query(monkeypatch):
    """An MB row with no genres or tags falls back to Last.fm, which may hold
    the artist only under the spelling the listener typed."""
    calls = []

    async def fake_resolve_artist(name):
        return {
            "artist_id": 1, "mbid": "abc", "name": "TOKYOてふてふ",
            "genres": [], "tags": [], "country_code": "JP",
        }

    async def fake_artist_top_tags(name):
        calls.append(name)
        return ["shoegaze"] if name == "TOKYO TEFUTEFU" else []

    monkeypatch.setattr(seed_resolution, "resolve_artist", fake_resolve_artist)
    monkeypatch.setattr(seed_resolution, "artist_top_tags", fake_artist_top_tags)

    degraded: list[str] = []
    artist = await seed_resolution.resolve_one_artist("TOKYO TEFUTEFU", degraded)

    assert artist.tags == ["shoegaze"]
    assert calls == ["TOKYOてふてふ", "TOKYO TEFUTEFU"]


async def test_gap_fill_only_tops_up_the_empty_field(monkeypatch):
    # MB builds genres and tags from disjoint sources, so a row can carry
    # curated genres and no tags; Last.fm tops up only the empty field.
    async def fake_resolve_artist(name):
        return {
            "artist_id": 1, "mbid": "abc", "name": "Artist",
            "genres": ["rock"], "tags": [], "country_code": "GB",
        }

    async def fake_artist_top_tags(name):
        return ["alternative rock"]

    monkeypatch.setattr(seed_resolution, "resolve_artist", fake_resolve_artist)
    monkeypatch.setattr(seed_resolution, "artist_top_tags", fake_artist_top_tags)

    degraded: list[str] = []
    artist = await seed_resolution.resolve_one_artist("Artist", degraded)

    assert artist.genres == ["rock"]
    assert artist.tags == ["alternative rock"]


async def test_mb_artist_failure_marks_the_lookup_not_the_artist(monkeypatch):
    """An MB error and an MB miss both end unresolved, but only the miss means
    the artist is unknown, and the responder reads `lookup_failed` to tell them
    apart. The resolver's catch stays broad, which the typed sibling test
    cannot pin. Also pins that an outage is never a confirmed absence."""
    async def broken_resolve(name):
        raise RuntimeError("mb pool down")

    async def no_tags(name):
        return []

    monkeypatch.setattr(seed_resolution, "resolve_artist", broken_resolve)
    monkeypatch.setattr(seed_resolution, "artist_top_tags", no_tags)

    degraded: list[str] = []
    artist = await seed_resolution.resolve_one_artist("Björk", degraded)

    assert artist.resolved is False
    assert artist.lookup_failed is True
    assert artist.mb_absent is False
    assert "mb_unavailable" in degraded


async def test_a_down_pool_raises_instead_of_reading_as_a_miss(monkeypatch):
    """Every state where `_get_pool()` yields None is an unanswered lookup,
    never a statement about the entity."""
    async def no_pool():
        return None

    monkeypatch.setattr(mb_lookup, "_get_pool", no_pool)

    with pytest.raises(MusicBrainzUnavailable):
        await mb_lookup.resolve_artist("Björk")
    with pytest.raises(MusicBrainzUnavailable):
        await mb_lookup.resolve_recording("Hyperballad", "Björk")
    with pytest.raises(MusicBrainzUnavailable):
        await mb_lookup.list_artist_recordings(1)


async def test_mb_artist_miss_leaves_the_lookup_flag_clear(monkeypatch):
    async def no_mb_row(name):
        return None

    async def no_tags(name):
        return []

    monkeypatch.setattr(seed_resolution, "resolve_artist", no_mb_row)
    monkeypatch.setattr(seed_resolution, "artist_top_tags", no_tags)

    degraded: list[str] = []
    artist = await seed_resolution.resolve_one_artist("Ghost Band", degraded)

    assert artist.resolved is False
    assert artist.lookup_failed is False
    # The confirmed absence itself, which the more_by branch needs to know it
    # may go ask a non-MB catalog for this artist's recordings.
    assert artist.mb_absent is True
    assert degraded == []


async def test_a_tag_rescued_artist_still_reports_the_mb_absence_or_outage(monkeypatch):
    """The rescue grounds the reference from Last.fm tags while MB's own
    answer, the one the discography listing depends on, is unchanged: a
    confirmed miss stays `mb_absent`, and an outage stays `lookup_failed`
    without becoming a confirmed absence."""
    async def no_mb_row(name):
        return None

    async def tags(name):
        return ["bedroom pop"]

    monkeypatch.setattr(seed_resolution, "resolve_artist", no_mb_row)
    monkeypatch.setattr(seed_resolution, "artist_top_tags", tags)

    artist = await seed_resolution.resolve_one_artist("Sobs", [])
    assert (artist.resolved, artist.mb_absent) == (True, True)

    # A Last.fm tag hit grounds the seed from tags and says nothing about MB.
    # `lookup_failed` stays set: without it the more_by branch, reading
    # neither a row id nor a confirmed absence, would report "no recordings"
    # for a database that never answered.
    async def broken_resolve(name):
        raise RuntimeError("mb pool down")

    monkeypatch.setattr(seed_resolution, "resolve_artist", broken_resolve)
    monkeypatch.setattr(seed_resolution, "artist_top_tags", tags)

    degraded: list[str] = []
    outage_artist = await seed_resolution.resolve_one_artist("Björk", degraded)
    assert outage_artist.resolved is True
    assert outage_artist.lookup_failed is True
    assert outage_artist.mb_absent is False


async def test_mb_recording_failure_marks_the_lookup_not_the_song(monkeypatch):
    """The resolver's catch stays a broad `except Exception`, which the typed
    sibling test cannot pin."""
    async def broken_resolve(title, artist):
        raise RuntimeError("mb pool down")

    monkeypatch.setattr(seed_resolution, "resolve_recording", broken_resolve)

    degraded: list[str] = []
    song = await seed_resolution.resolve_one_song({"title": "Hyperballad"}, degraded)

    assert song.resolved is False
    assert song.lookup_failed is True
    assert "mb_unavailable" in degraded


async def test_mb_recording_miss_is_rescued_by_lastfm_track_tags(monkeypatch):
    """MB and Last.fm do not index the same recordings, so an MB miss still
    grounds the seed when Last.fm has tags for the planner's own strings."""
    calls = []

    async def no_row(title, artist):
        return None

    async def fake_track_tags(title, artist):
        calls.append((title, artist))
        return ["shoegaze", "dream pop"]

    monkeypatch.setattr(seed_resolution, "resolve_recording", no_row)
    monkeypatch.setattr(seed_resolution, "track_top_tags", fake_track_tags)

    degraded: list[str] = []
    song = await seed_resolution.resolve_one_song(
        {"artist": "Sobs", "title": "Telltale Signs"}, degraded
    )

    assert song.resolved is True
    assert song.lastfm_grounded is True
    assert song.lookup_failed is False
    assert song.mbid is None  # no MB canonicalization happened
    assert (song.canonical_title, song.artist_name) == ("Telltale Signs", "Sobs")
    assert song.tag_vector == ["shoegaze", "dream pop"]
    # The retry sequence ran, and with nothing canonicalized it has exactly one
    # spelling to offer.
    assert calls == [("Telltale Signs", "Sobs")]
    assert degraded == []


async def test_lastfm_song_rescue_keeps_a_tagless_track_unresolved(monkeypatch):
    """Neither source knows the recording, which the rescue leaves
    unresolved; and a title-only reference (no artist) stays unresolved
    without even a Last.fm call, since its track endpoint needs both halves."""
    async def no_row(title, artist):
        return None

    async def no_tags(title, artist):
        return []

    monkeypatch.setattr(seed_resolution, "resolve_recording", no_row)
    monkeypatch.setattr(seed_resolution, "track_top_tags", no_tags)

    degraded: list[str] = []
    song = await seed_resolution.resolve_one_song(
        {"artist": "Ghost Band", "title": "Nonexistent"}, degraded
    )
    assert song.resolved is False
    assert song.lastfm_grounded is False
    assert song.lookup_failed is False
    assert song.tag_vector == []
    assert degraded == []

    calls = []

    async def fake_track_tags(title, artist):
        calls.append((title, artist))
        return ["trip hop"]

    monkeypatch.setattr(seed_resolution, "track_top_tags", fake_track_tags)
    title_only = await seed_resolution.resolve_one_song({"title": "Hyperballad"}, [])
    assert title_only.resolved is False
    assert calls == []


async def test_the_song_rescue_never_runs_after_an_mb_outage(monkeypatch):
    """The rescue is for a genuine miss only, since grounding the seed after an
    outage would erase `lookup_failed`."""
    calls = []

    async def unavailable(title, artist):
        raise MusicBrainzUnavailable("musicbrainz pool unavailable")

    async def fake_track_tags(title, artist):
        calls.append((title, artist))
        return ["trip hop"]

    monkeypatch.setattr(seed_resolution, "resolve_recording", unavailable)
    monkeypatch.setattr(seed_resolution, "track_top_tags", fake_track_tags)

    degraded: list[str] = []
    song = await seed_resolution.resolve_one_song(
        {"artist": "Björk", "title": "Hyperballad"}, degraded
    )

    assert song.resolved is False
    assert song.lookup_failed is True
    assert song.lastfm_grounded is False
    assert calls == []
    assert degraded == ["mb_unavailable"]

    # The mirror outage: MB confirmed the miss and Last.fm never answered, so
    # the song is unresolved but cannot be reported as absent.
    async def no_row(title, artist):
        return None

    async def lastfm_unavailable(title, artist):
        raise LastfmUnavailable("lastfm track.gettoptags did not answer")

    monkeypatch.setattr(seed_resolution, "resolve_recording", no_row)
    monkeypatch.setattr(seed_resolution, "track_top_tags", lastfm_unavailable)

    lastfm_degraded: list[str] = []
    lastfm_down = await seed_resolution.resolve_one_song(
        {"artist": "Sobs", "title": "Telltale Signs"}, lastfm_degraded
    )
    assert lastfm_down.resolved is False
    assert lastfm_down.lookup_failed is True
    assert lastfm_down.lastfm_grounded is False
    assert lastfm_degraded == ["lastfm_unavailable"]


async def test_an_unconfigured_lastfm_leaves_the_miss_a_genuine_miss(monkeypatch):
    """With no Last.fm key there is no second opinion, so MB's confirmed absence
    is the whole answer and `lookup_failed` would apologise for an integration
    nobody switched on. Also covers the same guard on the artist-side phase-two
    tag fill: no key, no call, no per-seed degrade."""
    calls = []

    async def no_row(title, artist):
        return None

    async def fake_track_tags(title, artist):
        calls.append((title, artist))
        return ["shoegaze"]

    monkeypatch.setattr(seed_resolution, "resolve_recording", no_row)
    monkeypatch.setattr(seed_resolution, "track_top_tags", fake_track_tags)
    monkeypatch.setattr(seed_resolution, "lastfm_enabled", lambda: False)

    degraded: list[str] = []
    song = await seed_resolution.resolve_one_song(
        {"artist": "Sobs", "title": "Telltale Signs"}, degraded
    )

    assert song.resolved is False
    assert song.lookup_failed is False
    assert song.lastfm_grounded is False
    assert calls == []
    assert degraded == []

    resolved_song = seed_resolution.ResolvedSong(
        query_artist="Sobs", query_title="Telltale Signs", resolved=True,
        canonical_title="Telltale Signs", artist_name="Sobs",
    )
    phase_two_degraded: list[str] = []
    await seed_resolution.gap_fill_bio(
        [], [resolved_song], phase_two_degraded, hang_guard_s=_GUARD_S
    )

    assert calls == []
    assert phase_two_degraded == []
    assert resolved_song.tag_vector == []


async def test_track_tag_gap_fill_retries_with_the_planner_strings(monkeypatch):
    """MB canonicalized the recording to its native-script credit, which Last.fm
    files as a different track from the romanized one."""
    calls = []

    async def fake_track_tags(title, artist):
        calls.append((title, artist))
        return ["indie rock"] if artist == "Yorushika" else []

    monkeypatch.setattr(seed_resolution, "track_top_tags", fake_track_tags)

    song = seed_resolution.ResolvedSong(
        query_artist="Yorushika", query_title="Say It", resolved=True,
        artist_name="ヨルシカ", canonical_title="Say It",
    )
    await seed_resolution._fill_track_tags(song)

    assert song.tag_vector == ["indie rock"]
    assert calls == [("Say It", "ヨルシカ"), ("Say It", "Yorushika")]


@pytest.mark.parametrize(
    "discogs_delay,discogs_answers,lastfm_answer,hang_guard_s,expected_bio,expected_degraded",
    [
        pytest.param(
            0.3, True, "fast last.fm bio", 0.15, "fast last.fm bio", ["builder_timeout"],
            # `bio_absent` is outcome-based, not task-based: the cancelled
            # Discogs half leaves the Last.fm bio standing and only the
            # breach is noted.
            id="slow_discogs_does_not_starve_fast_lastfm",
        ),
        pytest.param(
            0, False, None, _GUARD_S, None, ["bio_absent"],
            # Both sources answered "no such page", a fact about the artist.
            id="clean_double_miss_is_bio_absent",
        ),
    ],
)
async def test_bio_race_outcomes(
    monkeypatch, discogs_delay, discogs_answers, lastfm_answer, hang_guard_s,
    expected_bio, expected_degraded,
):
    async def slow_artist_info(name):
        if discogs_delay:
            await asyncio.sleep(discogs_delay)
        return {"profile": "should not win the race", "members": []} if discogs_answers else None

    async def fast_artist_bio(name):
        return lastfm_answer

    monkeypatch.setattr(seed_resolution, "artist_info", slow_artist_info)
    monkeypatch.setattr(seed_resolution, "artist_bio", fast_artist_bio)

    artist = _artist()
    degraded: list[str] = []
    await seed_resolution.gap_fill_bio([artist], [], degraded, hang_guard_s=hang_guard_s)

    assert artist.bio == expected_bio
    assert artist.members == []
    assert degraded == expected_degraded
