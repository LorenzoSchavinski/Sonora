"""Bio gap-fill cascade (§5.1/§5.3): Discogs (profile + members) races
Last.fm's prose bio concurrently, so a slow/failing Discogs call can't
starve Last.fm of its share of the bio budget. Discogs's profile always wins
`.bio` when present; its `members` applies independently, so a members-only
Discogs hit does not erase (or block) a Last.fm bio. A failure on either
side falls through to the other rather than aborting the fill.
"""
import asyncio
import logging

import pytest

from app.catalog import mb_lookup
from app.catalog.lastfm_lookup import LastfmUnavailable
from app.catalog.mb_lookup import MusicBrainzUnavailable
from app.services.constraints import seed_resolution
from app.services.constraints.model import ResolvedArtist


@pytest.fixture(autouse=True)
def lastfm_configured(monkeypatch):
    """Pin Last.fm as configured for every test here.

    Its presence is read from config now (lastfm_lookup.is_enabled) and it gates
    both the §5.2 song rescue and the phase-2 track-tag fill, so an ambient .env
    would otherwise decide which paths these tests take. The tests that need it
    off say so themselves.
    """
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
    """BUG 2 fix: a members-only Discogs hit (no profile text — the normal
    shape for group/band entries) must not null out or block a Last.fm bio,
    regardless of which side finishes first."""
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


async def test_discogs_miss_falls_back_to_lastfm(monkeypatch):
    async def fake_artist_info(name):
        return None

    async def fake_artist_bio(name):
        return "A Last.fm bio."

    monkeypatch.setattr(seed_resolution, "artist_info", fake_artist_info)
    monkeypatch.setattr(seed_resolution, "artist_bio", fake_artist_bio)

    artist = _artist()
    await seed_resolution._fill_bio(artist)

    assert artist.bio == "A Last.fm bio."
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


async def test_discogs_failure_falls_back_to_lastfm(monkeypatch):
    async def broken(name):
        raise RuntimeError("discogs down")

    async def fake_artist_bio(name):
        return "fallback bio"

    monkeypatch.setattr(seed_resolution, "artist_info", broken)
    monkeypatch.setattr(seed_resolution, "artist_bio", fake_artist_bio)

    artist = _artist()
    await seed_resolution._fill_bio(artist)

    assert artist.bio == "fallback bio"
    assert artist.members == []


async def test_lastfm_empty_bio_retries_with_romanized_query(monkeypatch):
    """Last.fm treats native-script and romanized artist names as distinct
    wiki pages. If the MB-resolved `canonical_name` comes back with no bio,
    retry once against `artist.query` (the planner's original, often-romanized
    string)."""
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


async def test_discogs_empty_result_retries_with_romanized_query(monkeypatch):
    """Discogs indexes the two spellings as distinct artists just like Last.fm
    does, so its half of the race gets the same one-shot retry."""
    calls = []

    async def fake_artist_info(name):
        calls.append(name)
        if name == "TOKYOてふてふ":
            return None
        return {"profile": "Found under the romanized name.", "members": []}

    async def fake_artist_bio(name):
        return None

    monkeypatch.setattr(seed_resolution, "artist_info", fake_artist_info)
    monkeypatch.setattr(seed_resolution, "artist_bio", fake_artist_bio)

    artist = ResolvedArtist(
        query="TOKYO TEFUTEFU", resolved=True, canonical_name="TOKYOてふてふ",
    )
    await seed_resolution._fill_bio(artist)

    assert artist.bio == "Found under the romanized name."
    assert calls == ["TOKYOてふてふ", "TOKYO TEFUTEFU"]


async def test_a_hit_on_the_canonical_name_never_retries(monkeypatch):
    """The retry is for empty answers only — a canonical-name hit must not
    spend a second call on either side."""
    discogs_calls, lastfm_calls = [], []

    async def fake_artist_info(name):
        discogs_calls.append(name)
        return {"profile": "Discogs knows the native name.", "members": []}

    async def fake_artist_bio(name):
        lastfm_calls.append(name)
        return "Last.fm knows it too."

    monkeypatch.setattr(seed_resolution, "artist_info", fake_artist_info)
    monkeypatch.setattr(seed_resolution, "artist_bio", fake_artist_bio)

    artist = ResolvedArtist(
        query="TOKYO TEFUTEFU", resolved=True, canonical_name="TOKYOてふてふ",
    )
    await seed_resolution._fill_bio(artist)

    assert discogs_calls == ["TOKYOてふてふ"]
    assert lastfm_calls == ["TOKYOてふてふ"]


async def test_artist_tag_gap_fill_retries_with_romanized_query(monkeypatch):
    """§5.1 tag gap-fill: an MB row with no genres/tags falls back to Last.fm,
    which only has the artist under the spelling the user typed."""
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


async def test_unresolved_artist_tag_gap_fill_makes_one_call(monkeypatch):
    """No MB row means no second spelling to fall back to."""
    calls = []

    async def no_mb_row(name):
        return None

    async def fake_artist_top_tags(name):
        calls.append(name)
        return []

    monkeypatch.setattr(seed_resolution, "resolve_artist", no_mb_row)
    monkeypatch.setattr(seed_resolution, "artist_top_tags", fake_artist_top_tags)

    degraded: list[str] = []
    artist = await seed_resolution.resolve_one_artist("TOKYO TEFUTEFU", degraded)

    assert artist.resolved is False
    assert calls == ["TOKYO TEFUTEFU"]


async def test_mb_artist_failure_marks_the_lookup_not_the_artist(monkeypatch):
    """An MB error and an MB miss both end unresolved, but only the miss means
    the artist is unknown — the responder decides what to tell the listener
    from `lookup_failed`, so it must survive the degrade.

    Pins that the resolver's catch is a broad `except Exception`, not only the
    typed `MusicBrainzUnavailable`; the typed sibling cannot catch a narrowing
    of that catch."""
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
    assert "mb_unavailable" in degraded


async def test_typed_mb_outage_marks_the_artist_lookup_as_failed(monkeypatch):
    """The real outage shape: mb_lookup raises MusicBrainzUnavailable rather
    than returning None, so `lookup_failed` can fire at all. Before the typed
    outcome the pool-down case was swallowed into None inside mb_lookup and
    arrived here indistinguishable from an artist MB has never heard of."""
    async def unavailable(name):
        raise MusicBrainzUnavailable("musicbrainz pool unavailable")

    async def no_tags(name):
        return []

    monkeypatch.setattr(seed_resolution, "resolve_artist", unavailable)
    monkeypatch.setattr(seed_resolution, "artist_top_tags", no_tags)

    degraded: list[str] = []
    artist = await seed_resolution.resolve_one_artist("Björk", degraded)

    assert artist.resolved is False
    assert artist.lookup_failed is True
    assert "mb_unavailable" in degraded


async def test_typed_mb_outage_marks_the_song_lookup_as_failed(monkeypatch):
    async def unavailable(title, artist):
        raise MusicBrainzUnavailable("musicbrainz query failed: connection reset")

    monkeypatch.setattr(seed_resolution, "resolve_recording", unavailable)

    degraded: list[str] = []
    song = await seed_resolution.resolve_one_song({"title": "Hyperballad"}, degraded)

    assert song.resolved is False
    assert song.lookup_failed is True
    assert "mb_unavailable" in degraded


async def test_a_down_pool_raises_instead_of_reading_as_a_miss(monkeypatch):
    """Root of the same bug, at the primitive: every state in which
    `_get_pool()` yields None (config opt-out, failed init, init cooldown) is
    an unanswered lookup, never a statement about the entity."""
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


async def test_an_mb_outage_is_never_a_confirmed_absence(monkeypatch):
    """`mb_absent` and `lookup_failed` are opposites, and only the first
    licenses the discography fallback: after an outage there is no miss to act
    on."""
    async def unavailable(name):
        raise MusicBrainzUnavailable("musicbrainz pool unavailable")

    async def no_tags(name):
        return []

    monkeypatch.setattr(seed_resolution, "resolve_artist", unavailable)
    monkeypatch.setattr(seed_resolution, "artist_top_tags", no_tags)

    artist = await seed_resolution.resolve_one_artist("Björk", [])

    assert artist.lookup_failed is True
    assert artist.mb_absent is False


async def test_an_mb_hit_is_never_a_confirmed_absence(monkeypatch):
    async def fake_resolve_artist(name):
        return {
            "artist_id": 1, "mbid": "abc", "name": "Radiohead",
            "genres": ["rock"], "tags": [], "country_code": "GB",
        }

    monkeypatch.setattr(seed_resolution, "resolve_artist", fake_resolve_artist)

    artist = await seed_resolution.resolve_one_artist("Radiohead", [])

    assert artist.mb_absent is False


async def test_a_tag_rescued_artist_still_reports_the_mb_absence(monkeypatch):
    """The rescue grounds the reference from Last.fm tags; MB's answer about it
    is unchanged, and it is MB's answer the discography listing depends on."""
    async def no_mb_row(name):
        return None

    async def tags(name):
        return ["bedroom pop"]

    monkeypatch.setattr(seed_resolution, "resolve_artist", no_mb_row)
    monkeypatch.setattr(seed_resolution, "artist_top_tags", tags)

    artist = await seed_resolution.resolve_one_artist("Sobs", [])

    assert (artist.resolved, artist.mb_absent) == (True, True)


async def test_a_cancelled_artist_rescue_keeps_the_confirmed_absence(monkeypatch):
    """The builder cancels phase-1 tasks on its deadline and stamps
    `lookup_failed` on every task it got no result from. MB already answered
    "no such artist" here, so the rescue's cancellation must hand that answer
    back rather than let it be relabelled a technical failure."""
    async def no_mb_row(name):
        return None

    async def never_answers(name):
        await asyncio.sleep(10)
        return ["never arrives"]

    monkeypatch.setattr(seed_resolution, "resolve_artist", no_mb_row)
    monkeypatch.setattr(seed_resolution, "artist_top_tags", never_answers)

    task = asyncio.create_task(seed_resolution.resolve_one_artist("Ghost Band", []))
    await asyncio.sleep(0)  # let it reach the rescue
    task.cancel()
    artist = await task

    assert task.cancelled() is False  # the task completed, with MB's answer
    assert (artist.resolved, artist.lookup_failed, artist.mb_absent) == (
        False, False, True,
    )


async def test_a_cancelled_gap_fill_keeps_the_mb_canonicalization(monkeypatch):
    """Same deadline, the other rescue: an MB row with no genres or tags asks
    Last.fm for them, and losing the whole canonicalization to that call would
    report a resolved artist as one we never looked up."""
    async def fake_resolve_artist(name):
        return {
            "artist_id": 7, "mbid": "mb-7", "name": "Sobs",
            "genres": [], "tags": [], "country_code": "SG",
        }

    async def never_answers(name):
        await asyncio.sleep(10)
        return ["never arrives"]

    monkeypatch.setattr(seed_resolution, "resolve_artist", fake_resolve_artist)
    monkeypatch.setattr(seed_resolution, "artist_top_tags", never_answers)

    task = asyncio.create_task(seed_resolution.resolve_one_artist("Sobs", []))
    await asyncio.sleep(0)
    task.cancel()
    artist = await task

    assert (artist.resolved, artist.lookup_failed) == (True, False)
    assert (artist.artist_id, artist.country) == (7, "SG")


async def test_mb_artist_failure_rescued_by_lastfm_tags_resolves(monkeypatch):
    """A Last.fm tag hit grounds the seed, so there is no unknown-artist claim
    to correct — but it grounds it from tags, and says nothing about MB.

    (Deliberate change: the rescued artist used to come back with
    `lookup_failed` cleared, on the reasoning that a grounded seed has no use
    for it. The more_by branch does: with neither a row id nor a confirmed
    absence to read, it took the rescued artist for one MB had nothing to add
    about and reported "no recordings" for a database that never answered. The
    outage is MB's answer being unknown, and staying unknown is what the flag
    now says.)
    """
    async def broken_resolve(name):
        raise RuntimeError("mb pool down")

    async def tags(name):
        return ["trip hop"]

    monkeypatch.setattr(seed_resolution, "resolve_artist", broken_resolve)
    monkeypatch.setattr(seed_resolution, "artist_top_tags", tags)

    degraded: list[str] = []
    artist = await seed_resolution.resolve_one_artist("Björk", degraded)

    assert artist.resolved is True
    assert artist.lookup_failed is True
    # Still not a confirmed absence: MB never said anything either way.
    assert artist.mb_absent is False


async def test_mb_recording_failure_marks_the_lookup_not_the_song(monkeypatch):
    """Pins that the resolver's catch is a broad `except Exception`, not only
    the typed `MusicBrainzUnavailable`; the typed sibling cannot catch a
    narrowing of that catch."""
    async def broken_resolve(title, artist):
        raise RuntimeError("mb pool down")

    monkeypatch.setattr(seed_resolution, "resolve_recording", broken_resolve)

    degraded: list[str] = []
    song = await seed_resolution.resolve_one_song({"title": "Hyperballad"}, degraded)

    assert song.resolved is False
    assert song.lookup_failed is True
    assert "mb_unavailable" in degraded


async def test_mb_recording_miss_leaves_the_lookup_flag_clear(monkeypatch):
    async def no_row(title, artist):
        return None

    monkeypatch.setattr(seed_resolution, "resolve_recording", no_row)

    degraded: list[str] = []
    song = await seed_resolution.resolve_one_song({"title": "Nonexistent"}, degraded)

    assert song.resolved is False
    assert song.lookup_failed is False
    assert degraded == []


async def test_mb_recording_miss_is_rescued_by_lastfm_track_tags(monkeypatch):
    """MB and Last.fm do not index the same recordings, so a genuine MB miss
    still grounds the seed when Last.fm has tags for the planner's own strings
    — the song mirror of the artist tag rescue."""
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
    # spelling to offer — same shape as resolve_one_artist's rescue.
    assert calls == [("Telltale Signs", "Sobs")]
    assert degraded == []


async def test_lastfm_song_rescue_keeps_a_tagless_track_unresolved(monkeypatch):
    """Neither source knows the recording: §5.1's "no MB/Last.fm hit" state,
    unchanged by the rescue."""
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


async def test_a_title_only_reference_is_not_track_lookupable(monkeypatch):
    """Last.fm's track endpoint needs both halves, so a seed with no artist has
    no rescue to attempt — it must stay unresolved without a call."""
    calls = []

    async def no_row(title, artist):
        return None

    async def fake_track_tags(title, artist):
        calls.append((title, artist))
        return ["trip hop"]

    monkeypatch.setattr(seed_resolution, "resolve_recording", no_row)
    monkeypatch.setattr(seed_resolution, "track_top_tags", fake_track_tags)

    song = await seed_resolution.resolve_one_song({"title": "Hyperballad"}, [])

    assert song.resolved is False
    assert calls == []


async def test_the_song_rescue_never_runs_after_an_mb_outage(monkeypatch):
    """The rescue is for a genuine miss only: after an outage we know nothing
    either way, and grounding the seed there would erase `lookup_failed`."""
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


async def test_a_cancelled_song_rescue_keeps_the_confirmed_miss(monkeypatch):
    """The rescue runs inside phase 1's budget, and the builder stamps
    `lookup_failed` on every task it got no result from. MB already answered
    "no such recording", so a cancelled rescue must hand that answer back — the
    alternative turns a known miss into a technical failure we never had."""
    async def no_row(title, artist):
        return None

    async def never_answers(title, artist):
        await asyncio.sleep(10)
        return ["never arrives"]

    monkeypatch.setattr(seed_resolution, "resolve_recording", no_row)
    monkeypatch.setattr(seed_resolution, "track_top_tags", never_answers)

    task = asyncio.create_task(
        seed_resolution.resolve_one_song(
            {"artist": "Sobs", "title": "Telltale Signs"}, []
        )
    )
    await asyncio.sleep(0)  # let it reach the rescue
    task.cancel()
    song = await task

    assert task.cancelled() is False  # the task completed, with MB's answer
    assert (song.resolved, song.lookup_failed, song.lastfm_grounded) == (
        False, False, False,
    )


async def test_an_unconfigured_rescue_leaves_the_miss_a_genuine_miss(monkeypatch):
    """No Last.fm key: there is no second opinion to get, so MB's confirmed
    absence is the whole answer. `lookup_failed` here would put a technical
    apology and a "try again in a moment" in front of the listener over an
    optional integration nobody switched on — and the key is not coming back
    next turn either."""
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


async def test_an_unconfigured_lastfm_skips_the_phase_two_tag_fill(monkeypatch):
    """Same rule in phase 2: the track-tag fill is Last.fm's alone, so with no
    key there is no call to make — and letting each song raise would bill the
    turn a `bio_unavailable` degrade per seed for a source that is simply off."""
    calls = []

    async def fake_track_tags(title, artist):
        calls.append((title, artist))
        return ["shoegaze"]

    monkeypatch.setattr(seed_resolution, "track_top_tags", fake_track_tags)
    monkeypatch.setattr(seed_resolution, "lastfm_enabled", lambda: False)

    song = seed_resolution.ResolvedSong(
        query_artist="Sobs", query_title="Telltale Signs", resolved=True,
        canonical_title="Telltale Signs", artist_name="Sobs",
    )
    degraded: list[str] = []
    await seed_resolution.gap_fill_bio([], [song], degraded)

    assert calls == []
    assert degraded == []
    assert song.tag_vector == []


async def test_an_unreachable_rescue_is_not_a_missing_song(monkeypatch):
    """MB confirmed the miss and Last.fm never answered, so half the lookup did
    not run: unresolved, but not something we may report as absent."""
    async def no_row(title, artist):
        return None

    async def unavailable(title, artist):
        raise LastfmUnavailable("lastfm track.gettoptags did not answer")

    monkeypatch.setattr(seed_resolution, "resolve_recording", no_row)
    monkeypatch.setattr(seed_resolution, "track_top_tags", unavailable)

    degraded: list[str] = []
    song = await seed_resolution.resolve_one_song(
        {"artist": "Sobs", "title": "Telltale Signs"}, degraded
    )

    assert song.resolved is False
    assert song.lookup_failed is True
    assert song.lastfm_grounded is False
    assert degraded == ["lastfm_unavailable"]


async def test_a_lastfm_grounded_song_is_not_re_asked_in_phase_two(monkeypatch):
    """Its vector already is the phase-2 answer for the only spelling it has;
    a second identical call would spend the budget on nothing."""
    calls = []

    async def fake_track_tags(title, artist):
        calls.append((title, artist))
        return ["shoegaze"]

    monkeypatch.setattr(seed_resolution, "track_top_tags", fake_track_tags)

    song = seed_resolution.ResolvedSong(
        query_artist="Sobs", query_title="Telltale Signs", resolved=True,
        canonical_title="Telltale Signs", artist_name="Sobs",
        tag_vector=["shoegaze"], lastfm_grounded=True,
    )
    await seed_resolution.gap_fill_bio([], [song], [])

    assert calls == []
    assert song.tag_vector == ["shoegaze"]


async def test_track_tag_gap_fill_retries_with_the_planner_strings(monkeypatch):
    """§5.2: MB canonicalized the recording to its native-script credit, which
    Last.fm files as a different track from the romanized one."""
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


async def test_track_tag_gap_fill_makes_one_call_for_a_latin_only_difference(
    monkeypatch,
):
    """MB canonicalized the credit within one script. Last.fm files the two
    Latin spellings as the same track, so the second call would buy nothing."""
    calls = []

    async def fake_track_tags(title, artist):
        calls.append((title, artist))
        return []

    monkeypatch.setattr(seed_resolution, "track_top_tags", fake_track_tags)

    song = seed_resolution.ResolvedSong(
        query_artist="radiohead", query_title="karma police", resolved=True,
        artist_name="Radiohead", canonical_title="Karma Police",
    )
    await seed_resolution._fill_track_tags(song)

    assert calls == [("Karma Police", "Radiohead")]


async def test_lastfm_no_retry_for_a_latin_only_spelling_difference(monkeypatch):
    """The spellings differ, but both are Latin: Last.fm and Discogs serve one
    page for "radiohead" and "Radiohead", so a second call is pure latency and
    rate limit. The retry is for the native-vs-romanized split and is gated on
    it, not on mere inequality."""
    async def fake_artist_info(name):
        return None

    calls = []

    async def fake_artist_bio(name):
        calls.append(name)
        return None

    monkeypatch.setattr(seed_resolution, "artist_info", fake_artist_info)
    monkeypatch.setattr(seed_resolution, "artist_bio", fake_artist_bio)

    artist = ResolvedArtist(
        query="radiohead", resolved=True, canonical_name="Radiohead",
    )
    await seed_resolution._fill_bio(artist)

    assert calls == ["Radiohead"]


async def test_slow_discogs_does_not_starve_fast_lastfm_within_budget(monkeypatch, caplog):
    """BUG 1 regression: the old task-based timeout signal logged `bio_timeout`
    for this artist merely because the Discogs half of its race didn't finish,
    even though Last.fm already succeeded. The signal must be outcome-based:
    since the artist ends up with a bio, no timeout is recorded."""
    monkeypatch.setattr(seed_resolution, "BIO_BUDGET_S", 0.15)

    async def slow_artist_info(name):
        await asyncio.sleep(0.3)
        return {"profile": "too slow to matter", "members": []}

    async def fast_artist_bio(name):
        await asyncio.sleep(0.05)
        return "fast last.fm bio"

    monkeypatch.setattr(seed_resolution, "artist_info", slow_artist_info)
    monkeypatch.setattr(seed_resolution, "artist_bio", fast_artist_bio)

    artist = _artist()
    degraded: list[str] = []
    with caplog.at_level(logging.WARNING, logger="app.services.constraints.seed_resolution"):
        await seed_resolution.gap_fill_bio([artist], [], degraded)

    assert artist.bio == "fast last.fm bio"
    assert "bio_timeout" not in degraded
    assert "bio gap-fill produced nothing" not in caplog.text


async def test_both_sources_empty_after_bio_budget_logs_timeout(monkeypatch, caplog):
    """Outcome-based counterpart: when nothing was obtained from either side
    by the time the bio budget elapses, that genuinely is a degraded state
    and must be logged/recorded."""
    monkeypatch.setattr(seed_resolution, "BIO_BUDGET_S", 0.1)

    async def slow_artist_info(name):
        await asyncio.sleep(0.3)
        return {"profile": "arrives too late", "members": []}

    async def empty_artist_bio(name):
        return None

    monkeypatch.setattr(seed_resolution, "artist_info", slow_artist_info)
    monkeypatch.setattr(seed_resolution, "artist_bio", empty_artist_bio)

    artist = _artist()
    degraded: list[str] = []
    with caplog.at_level(logging.WARNING, logger="app.services.constraints.seed_resolution"):
        await seed_resolution.gap_fill_bio([artist], [], degraded)

    assert artist.bio is None
    assert artist.members == []
    assert "bio_timeout" in degraded
    assert "0.1s" in caplog.text
    assert "1/1" in caplog.text


async def test_both_fast_and_discogs_has_data_wins_via_gap_fill_bio(monkeypatch):
    async def fast_artist_info(name):
        await asyncio.sleep(0.02)
        return {"profile": "Discogs profile.", "members": ["Member A"]}

    async def fast_artist_bio(name):
        await asyncio.sleep(0.02)
        return "Last.fm bio."

    monkeypatch.setattr(seed_resolution, "artist_info", fast_artist_info)
    monkeypatch.setattr(seed_resolution, "artist_bio", fast_artist_bio)

    artist = _artist()
    degraded: list[str] = []
    await seed_resolution.gap_fill_bio([artist], [], degraded)

    assert artist.bio == "Discogs profile."
    assert artist.members == ["Member A"]
    assert degraded == []


async def test_bio_fetch_uses_bio_budget_not_the_tighter_caller_budget(monkeypatch):
    """Budget split: a bio fetch slower than the caller's `budget` (passed
    for track-tag fetching) must still complete, because bio tasks are
    bounded by BIO_BUDGET_S, not `budget`."""
    monkeypatch.setattr(seed_resolution, "BIO_BUDGET_S", 0.15)

    async def no_discogs(name):
        return None

    async def slower_than_tag_budget_bio(name):
        await asyncio.sleep(0.08)
        return "arrived within the bio budget"

    monkeypatch.setattr(seed_resolution, "artist_info", no_discogs)
    monkeypatch.setattr(seed_resolution, "artist_bio", slower_than_tag_budget_bio)

    artist = _artist()
    degraded: list[str] = []
    await seed_resolution.gap_fill_bio([artist], [], degraded, budget=0.02)

    assert artist.bio == "arrived within the bio budget"
    assert degraded == []


async def test_resolve_one_artist_logs_mb_resolution_at_debug(monkeypatch, caplog):
    async def fake_resolve_artist(name):
        return {
            "artist_id": 1, "mbid": "abc", "name": "Radiohead",
            "genres": ["rock"], "tags": [], "country_code": "GB",
        }

    monkeypatch.setattr(seed_resolution, "resolve_artist", fake_resolve_artist)

    degraded: list[str] = []
    with caplog.at_level(logging.DEBUG, logger="app.services.constraints.seed_resolution"):
        artist = await seed_resolution.resolve_one_artist("Radiohead", degraded)

    assert artist.resolved
    assert "resolved artist 'Radiohead' via mb" in caplog.text


async def test_fill_bio_logs_resolved_source_at_debug(monkeypatch, caplog):
    async def fake_artist_info(name):
        return {"profile": "English rock band.", "members": ["Thom Yorke"]}

    async def fake_artist_bio(name):
        return "a last.fm bio that loses to discogs"

    monkeypatch.setattr(seed_resolution, "artist_info", fake_artist_info)
    monkeypatch.setattr(seed_resolution, "artist_bio", fake_artist_bio)

    artist = _artist()
    with caplog.at_level(logging.DEBUG, logger="app.services.constraints.seed_resolution"):
        await seed_resolution._fill_bio(artist)

    assert "bio gap-fill resolved for 'Radiohead'" in caplog.text
    assert "source=discogs" in caplog.text


async def test_tag_fetch_still_bounded_by_caller_budget(monkeypatch, caplog):
    """Budget split, other direction: track-tag fetching must not be slowed
    down by the wider BIO_BUDGET_S — it still respects the caller's tighter
    `budget`."""
    async def slow_track_tags(title, artist):
        await asyncio.sleep(0.2)
        return ["should not arrive in time"]

    monkeypatch.setattr(seed_resolution, "track_top_tags", slow_track_tags)

    song = seed_resolution.ResolvedSong(
        query_artist="Radiohead", query_title="Karma Police", resolved=True,
        artist_name="Radiohead", canonical_title="Karma Police",
    )
    degraded: list[str] = []
    with caplog.at_level(logging.WARNING, logger="app.services.constraints.seed_resolution"):
        await seed_resolution.gap_fill_bio([], [song], degraded, budget=0.05)

    assert song.tag_vector == []
    assert "bio_timeout" in degraded
    assert "track-tag gap-fill timed out" in caplog.text
