"""§5.3 more_by sampling: rotation through the discography across turns, and
the non-MB fallback for an artist MusicBrainz does not hold.

The sample is drawn from what the listener has NOT heard, so the same session
asking "more by X" twice moves through the artist's catalog instead of
re-drawing the tracks the first turn already spent. Exhaustion therefore stops
being a property of one sample and becomes a real statement about the artist's
whole catalog — which is what the §12 cause line is allowed to say.

The fallback (Last.fm, then Deezer) runs for a focus MB confirmed it has no
entry for, whether or not the Last.fm tag rescue managed to ground it, and for
one that rescue grounded during an MB outage — never for a focus that is neither
answered about nor grounded. Both sources rank by plays/fans, so
the tests below also hold the PR-4 line: what reaches the listener is a uniform
draw over a deep window, never that ranking's head.

Four chain outcomes have to stay apart, because §12 says something different
about each: a source served tracks, every source answered and held nothing (the
emptiness is then the artist's, and `listed_by` is the only evidence of it),
part of the chain answered and part did not (the emptiness stays
unestablished), or nothing answered at all. Two kinds of source belong to none
of them and simply leave the chain: one nobody configured, and one that was
reached but could not confirm it was answering about our artist.

A source that stalls instead of failing is a fifth: the branch-wide hang guard
turns it into the same unestablished emptiness an outage produces.
"""
import asyncio
from dataclasses import dataclass, field

import pytest

from app.catalog.deezer_lookup import DeezerIdentityUnconfirmed, DeezerUnavailable
from app.catalog.lastfm_lookup import LastfmUnavailable
from app.catalog.text_normalize import track_key
from app.services import artist_discography, recommendation_service
from app.services.artist_discography import more_by_artist_proposals
from app.services.constraints.model import ResolvedArtist


def _focus(name: str = "Björk") -> ResolvedArtist:
    return ResolvedArtist(
        query=name, resolved=True, canonical_name=name, artist_id=7, mbid="mbid-7"
    )


def _unindexed_focus(name: str = "Sobs") -> ResolvedArtist:
    """The Last.fm-rescued focus: grounded by tags, confirmed absent from MB, so
    no row id to list a discography from."""
    return ResolvedArtist(
        query=name, resolved=True, canonical_name=name, mb_absent=True
    )


def _unresolved_focus(name: str = "Sobs") -> ResolvedArtist:
    """The same confirmed MB absence, with the tag rescue coming up empty too.
    Tags and recordings are different questions, so this artist is still owed a
    listing."""
    return ResolvedArtist(query=name, resolved=False, mb_absent=True)


def _unanswered_focus(name: str = "Sobs") -> ResolvedArtist:
    """MB never answered and the tag rescue came up empty too, so nothing about
    this artist is established."""
    return ResolvedArtist(query=name, resolved=False, lookup_failed=True)


def _rescued_focus(name: str = "Sobs") -> ResolvedArtist:
    """MB never answered, but Last.fm tags grounded the reference: the artist
    exists, MB's answer about them stays unknown (seed_resolution's tag rescue
    after a MusicBrainzUnavailable)."""
    return ResolvedArtist(
        query=name, resolved=True, canonical_name=name, lookup_failed=True
    )


def _rows(count: int, artist: str = "Björk") -> list[dict]:
    return [
        {
            "recording_id": index,
            "mbid": f"rec-{index}",
            "title": f"Track {index}",
            "artist_name": artist,
        }
        for index in range(count)
    ]


def _window(count: int, artist: str = "Sobs") -> list[tuple[str, str]]:
    """A top-tracks window as the endpoints return it: most played first.

    Zero-padded titles so the module's own sort (by dedup key) reproduces this
    order — which is what lets a test say "the first 30" and mean the 30 most
    played.
    """
    return [(artist, f"Track {index:02d}") for index in range(count)]


@pytest.fixture
def discography(monkeypatch):
    """Install a fake MB discography; returns a setter so a test can change it."""

    def install(rows: list[dict]) -> None:
        async def list_artist_recordings(_artist_id: int) -> list[dict]:
            return rows

        monkeypatch.setattr(
            artist_discography, "list_artist_recordings", list_artist_recordings
        )

    return install


@dataclass
class _Fallback:
    """The two non-MB sources: set the windows (or the failures, or an
    unconfigured Last.fm), read back who was called.

    (Deliberate change: the `*_down` booleans became `*_failure` exceptions. The
    chain now catches broadly, so which exception a source dies of is part of
    what these tests fix — a typed outage and a client that broke on a malformed
    payload must both leave the chain able to try the next source.)
    """
    lastfm: list[tuple[str, str]] = field(default_factory=list)
    deezer: list[tuple[str, str]] = field(default_factory=list)
    lastfm_failure: Exception | None = None
    deezer_failure: Exception | None = None
    lastfm_configured: bool = True
    calls: list[tuple[str, str, int]] = field(default_factory=list)  # source, name, limit


@pytest.fixture(autouse=True)
def fallback(monkeypatch) -> _Fallback:
    """Autouse so every test states the fallback's answer, including the MB
    ones — a source that is never called is only meaningful when it was there
    to be called.

    `lastfm_configured` is pinned here for the same reason the windows are: with
    Last.fm's presence in the chain now read from config, an ambient .env would
    otherwise decide which source these tests exercise.
    """
    state = _Fallback()

    async def lastfm_top_tracks(name: str, limit: int) -> list[tuple[str, str]]:
        state.calls.append(("lastfm", name, limit))
        if state.lastfm_failure is not None:
            raise state.lastfm_failure
        return state.lastfm[:limit]

    async def deezer_top_tracks(name: str, limit: int) -> list[tuple[str, str]]:
        state.calls.append(("deezer", name, limit))
        if state.deezer_failure is not None:
            raise state.deezer_failure
        return state.deezer[:limit]

    monkeypatch.setattr(artist_discography, "lastfm_top_tracks", lastfm_top_tracks)
    monkeypatch.setattr(artist_discography, "deezer_top_tracks", deezer_top_tracks)
    monkeypatch.setattr(
        artist_discography, "lastfm_enabled", lambda: state.lastfm_configured
    )
    return state


def _keys(batch) -> set[tuple[str, str]]:
    return {track_key(track.artist, track.title) for track in batch.tracks}


async def test_second_turn_rotates_past_the_first_turn_picks(discography):
    """The whole point of filtering before the draw: turn two owes the listener
    tracks they have not had, and the seed alone cannot deliver that — same
    session and same artist would redraw the same 30."""
    discography(_rows(60))
    focus = _focus()

    first = await more_by_artist_proposals(
        focus, "session-1", 30, blocklist=set(), degraded=[]
    )
    assert len(first.tracks) == 30

    second = await more_by_artist_proposals(
        focus, "session-1", 30, blocklist=_keys(first), degraded=[]
    )
    assert len(second.tracks) == 30
    assert not _keys(first) & _keys(second)
    assert second.raw_count == 60
    assert second.blocklisted == 30


async def test_same_session_and_heard_state_draw_the_same_sample(discography):
    """Determinism is scoped to the heard-state now: fixing it fixes the draw,
    so a retried turn is reproducible even though turns advance."""
    discography(_rows(60))
    focus = _focus()
    heard = {track_key("Björk", "Track 3"), track_key("Björk", "Track 11")}

    first = await more_by_artist_proposals(
        focus, "session-1", 30, blocklist=heard, degraded=[]
    )
    second = await more_by_artist_proposals(
        focus, "session-1", 30, blocklist=heard, degraded=[]
    )
    assert [(t.artist, t.title) for t in first.tracks] == [
        (t.artist, t.title) for t in second.tracks
    ]
    assert not _keys(first) & heard


async def test_sample_is_the_whole_remainder_when_it_is_smaller_than_the_cap(
    discography,
):
    discography(_rows(8))
    heard = {track_key("Björk", f"Track {index}") for index in range(5)}

    batch = await more_by_artist_proposals(
        _focus(), "session-1", 30, blocklist=heard, degraded=[]
    )
    assert len(batch.tracks) == 3
    assert (batch.raw_count, batch.blocklisted) == (8, 5)


async def test_exhaustion_only_when_the_full_discography_is_consumed(discography):
    """Empty `tracks` with a non-zero `raw_count` is the exhausted case, and it
    takes every recording MB holds to reach it — one unheard track keeps the
    turn alive."""
    discography(_rows(6))
    focus = _focus()
    almost = {track_key("Björk", f"Track {index}") for index in range(5)}

    alive = await more_by_artist_proposals(
        focus, "session-1", 30, blocklist=almost, degraded=[]
    )
    assert [(t.artist, t.title) for t in alive.tracks] == [("Björk", "Track 5")]

    spent = await more_by_artist_proposals(
        focus, "session-1", 30,
        blocklist=almost | {track_key("Björk", "Track 5")}, degraded=[],
    )
    assert spent.tracks == []
    assert (spent.raw_count, spent.blocklisted) == (6, 6)


async def test_an_artist_without_recordings_is_not_an_exhausted_one(discography):
    """The other way `tracks` comes back empty. Nothing was blocklisted because
    there was nothing to blocklist, which is what keeps the two causes apart."""
    discography([])
    batch = await more_by_artist_proposals(
        _focus(), "session-1", 30, blocklist=set(), degraded=[]
    )
    assert (batch.tracks, batch.raw_count, batch.blocklisted) == ([], 0, 0)


async def test_heard_matching_crosses_scripts(discography):
    """MB canonicalizes to the native script while the blocklist keys were
    persisted from catalog spellings, so exact keys alone would rotate a
    romanized track straight back to the listener."""
    discography([
        {
            "recording_id": 1,
            "mbid": "rec-1",
            "title": "Say It Ain't So",
            "artist_name": "ヨルシカ",
        },
        {
            "recording_id": 2,
            "mbid": "rec-2",
            "title": "Ghost in a Flower",
            "artist_name": "ヨルシカ",
        },
    ])
    focus = ResolvedArtist(
        query="Yorushika", resolved=True, canonical_name="ヨルシカ",
        artist_id=9, mbid="mbid-9",
    )

    batch = await more_by_artist_proposals(
        focus, "session-1", 30,
        blocklist={track_key("Yorushika", "Say It Ain't So")}, degraded=[],
    )
    assert [(t.artist, t.title) for t in batch.tracks] == [
        ("ヨルシカ", "Ghost in a Flower")
    ]
    assert batch.blocklisted == 1


# --- §12: the cause line the exhausted case earns -----------------------------


def test_exhausted_discography_cause_claims_everything_we_can_find():
    """With rotation this claim is finally true — the population the no-repeat
    rule emptied was the artist's whole MB catalog, not one turn's sample."""
    funnel = {"proposed": 0, "proposer_raw": 40, "proposer_blocklisted": 40}
    assert recommendation_service._focus_cause(_focus(), funnel) == (
        "You have already heard every Björk track we can find in our music "
        "database; there is nothing left to recommend."
    )


def test_zero_recordings_cause_is_untouched_by_the_exhaustion_line():
    assert recommendation_service._focus_cause(_focus(), {"proposed": 0}) == (
        "We found no recordings by Björk in our music database."
    )


async def test_a_focus_without_an_mb_id_lists_nothing_when_no_source_holds_it(
    discography,
):
    """The Last.fm-rescued focus, with the fallback exhausted: no row id to
    query MB with and neither other source knows the artist, so `raw_count`
    stays 0 — and `listed_by` names the two that answered, which is what turns
    that 0 into a fact about the artist rather than a listing nobody ran.

    (Deliberate change: this used to be the whole story for a focus with no MB
    id, because the branch short-circuited before any listing. The fallback is
    now that branch, so "lists nothing" costs both sources answering empty.)
    """
    discography(_rows(20))

    batch = await more_by_artist_proposals(
        _unindexed_focus(), "session-1", 30, blocklist=set(), degraded=[]
    )

    assert batch.tracks == []
    assert (batch.raw_count, batch.blocklisted) == (0, 0)
    assert batch.fallback_source is None
    assert batch.listed_by == ["lastfm", "deezer"]
    assert batch.fallback_unavailable is False


def test_an_unindexed_focus_does_not_claim_the_artist_has_no_recordings():
    """The zero-proposal endings must stay distinct: our index lacks the artist
    and nothing else established anything (here), the other catalogs were asked
    and hold nothing, the listener has heard everything, MB genuinely holds
    nothing.

    The funnel below is what a chain that recorded neither answer nor outage
    leaves — an unconfigured Last.fm plus a Deezer that could not confirm the
    identity, which is a real turn (see the skipped-source test further down),
    not a shape only this test can build.
    """
    cause = recommendation_service._focus_cause(_unindexed_focus(), {"proposed": 0})

    assert cause == (
        "We could not look up Sobs's full catalog: our music database has no "
        "entry for that artist, so their recordings were never listed."
    )
    assert "no recordings" not in cause
    assert "technical error" not in cause  # nothing failed; we simply have no entry


def test_catalogs_that_answered_are_not_reported_as_catalogs_nobody_read():
    """Deliberate change: the never-listed line above used to cover this case
    too, because nothing in the funnel distinguished two catalogs answering "we
    hold nothing" from two catalogs nobody asked. It is false here — both were
    asked and both answered — and the emptiness it denies is exactly what they
    established."""
    cause = recommendation_service._focus_cause(
        _unindexed_focus(), {"proposed": 0, "discography_listed": 2}
    )

    assert cause == (
        "Our music database has no entry for Sobs, and the other music catalogs "
        "we can reach hold no tracks for them either."
    )
    assert "never listed" not in cause


# --- the non-MB fallback (OWNER-13) -------------------------------------------


async def test_an_mb_resolved_focus_never_reaches_the_fallback(discography, fallback):
    """MB is the full catalog; the fallback is a deep top-tracks window and
    nothing more. An artist MB can list must never be sampled from it, however
    thin the MB listing turns out to be."""
    discography(_rows(2))
    fallback.lastfm = _window(100, artist="Björk")

    batch = await more_by_artist_proposals(
        _focus(), "session-1", 30, blocklist=set(), degraded=[]
    )

    assert fallback.calls == []
    assert (batch.raw_count, batch.fallback_source) == (2, None)


async def test_lastfm_lists_a_focus_musicbrainz_does_not_hold(fallback):
    fallback.lastfm = _window(100)
    fallback.deezer = _window(40)

    batch = await more_by_artist_proposals(
        _unindexed_focus(), "session-1", 30, blocklist=set(), degraded=[]
    )

    assert len(batch.tracks) == 30
    assert (batch.raw_count, batch.blocklisted) == (100, 0)
    assert batch.fallback_source == "lastfm"
    # Last.fm answered, so Deezer is never asked — and the window is deep.
    assert batch.listed_by == ["lastfm"]
    assert fallback.calls == [("lastfm", "Sobs", 100)]


async def test_a_focus_the_tag_rescue_missed_is_still_listed(fallback):
    """The confirmed-MB-absence gate, not the resolution flag: Last.fm holding
    no TAGS for an artist says nothing about it holding their TRACKS, and
    short-circuiting here told the listener their artist does not exist while a
    catalog was ready to list it."""
    fallback.lastfm = _window(100)

    batch = await more_by_artist_proposals(
        _unresolved_focus(), "session-1", 30, blocklist=set(), degraded=[]
    )

    assert len(batch.tracks) == 30
    assert (batch.raw_count, batch.fallback_source) == (100, "lastfm")


async def test_a_focus_musicbrainz_never_answered_about_is_not_listed(fallback):
    """No confirmed absence, no row id, and nothing grounded the name: listing
    it anyway would spend the turn on a reference we never established
    exists."""
    fallback.lastfm = _window(100)

    batch = await more_by_artist_proposals(
        _unanswered_focus(), "session-1", 30, blocklist=set(), degraded=[]
    )

    assert (batch.tracks, batch.raw_count) == ([], 0)
    assert batch.fallback_source is None
    assert fallback.calls == []


# --- an MB outage the tag rescue grounded (codex blocker) ----------------------


async def test_a_focus_rescued_after_an_mb_outage_is_still_listed(fallback):
    """The rescue proves the artist exists while MB's answer stays unknown, and
    the fallback sources do not need that answer: they are asked by name. Before
    this, the outage-rescued focus matched neither branch — no row id, no
    confirmed absence — and the turn ended empty although two catalogs were
    ready to list the artist."""
    fallback.lastfm = _window(100)

    batch = await more_by_artist_proposals(
        _rescued_focus(), "session-1", 30, blocklist=set(), degraded=[]
    )

    assert len(batch.tracks) == 30
    assert (batch.raw_count, batch.fallback_source) == (100, "lastfm")
    assert fallback.calls == [("lastfm", "Sobs", 100)]


async def test_an_outage_rescued_focus_no_source_holds_reports_what_was_asked(
    fallback,
):
    """Both fallback sources answered and hold nothing. MB is still the side
    that never answered, so its own failure stays in the line — but the
    catalogs that DID answer are what the emptiness rests on.

    (Deliberate change: this used to assert the never-checked line. Two
    catalogs had just been checked, so that line was false; the funnel simply
    had no way to say so, which is the defect `listed_by` closes.)
    """
    batch = await more_by_artist_proposals(
        _rescued_focus(), "session-1", 30, blocklist=set(), degraded=[]
    )
    assert (batch.tracks, batch.raw_count) == ([], 0)
    assert batch.listed_by == ["lastfm", "deezer"]

    cause = recommendation_service._focus_cause(
        _rescued_focus(), {"proposed": 0, "discography_listed": 2}
    )

    assert cause == (
        'Looking up "Sobs" in our music database failed with a technical error, '
        "and the other music catalogs we can reach hold no tracks for that artist."
    )
    assert "never checked" not in cause


async def test_an_outage_rescued_focus_with_unreachable_sources_stays_technical(
    fallback,
):
    """The other empty ending: nothing answered at all. Same technical cause,
    and `discography_unavailable` must not push the reply onto the
    no-entry-in-our-database line — we have no idea whether there is one."""
    fallback.lastfm_failure = LastfmUnavailable("lastfm artist.gettoptracks did not answer")
    fallback.deezer_failure = DeezerUnavailable("deezer /search/artist did not answer")
    degraded: list[str] = []

    batch = await more_by_artist_proposals(
        _rescued_focus(), "session-1", 30, blocklist=set(), degraded=degraded
    )
    assert batch.fallback_unavailable is True
    assert batch.listed_by == []
    assert degraded == ["lastfm_unavailable", "deezer_unavailable"]

    cause = recommendation_service._focus_cause(
        _rescued_focus(), {"proposed": 0, "discography_unavailable": 1}
    )

    assert cause == (
        'Looking up "Sobs" in our music database failed with a technical error, '
        "so that artist's catalog was never checked."
    )
    assert "has no entry" not in cause


def test_one_unreachable_source_leaves_the_emptiness_unestablished():
    """A mixed chain: one catalog answered empty, one never answered. Neither
    of the two settled lines is true, so the half-answered chain gets its own.

    (Deliberate change: this used to assert the never-checked line, on the
    grounds that the answered-and-empty line would speak for a catalog that
    never spoke. Both halves of that are right and the conclusion was not — a
    catalog HAD just been read, so "never checked" was false too. The turn owes
    the listener the uncertainty itself.)
    """
    cause = recommendation_service._focus_cause(
        _rescued_focus(),
        {"proposed": 0, "discography_listed": 1, "discography_unavailable": 1},
    )

    assert cause == (
        'Looking up "Sobs" in our music database failed with a technical error, '
        "one of the other music catalogs holds no tracks for that artist and "
        "another could not be reached, so we cannot be sure."
    )
    assert "never checked" not in cause


def test_a_half_answered_chain_under_a_confirmed_absence_says_the_same():
    """The mb_absent variant of the mixed chain, which nothing pinned before.
    MB's side is settled here — it has no entry — but the non-MB side is just as
    half-known, so the never-listed line the funnel would otherwise earn denies
    the catalog that answered."""
    cause = recommendation_service._focus_cause(
        _unindexed_focus(),
        {"proposed": 0, "discography_listed": 1, "discography_unavailable": 1},
    )

    assert cause == (
        'Our music database has no entry for "Sobs", one of the other music '
        "catalogs holds no tracks for that artist and another could not be "
        "reached, so we cannot be sure."
    )
    assert "never listed" not in cause


def test_an_outage_rescued_focus_exhaustion_speaks_only_for_the_catalogs_asked():
    """A served fallback the listener has heard out. The never-checked line
    would be false here — a catalog WAS listed — and the absence wording the
    confirmed-miss path uses would state an entry we never got to look for."""
    funnel = {
        "proposed": 0,
        "proposer_raw": 40,
        "proposer_blocklisted": 40,
        "discography_fallback_lastfm": 1,
    }
    cause = recommendation_service._focus_cause(_rescued_focus(), funnel)

    assert cause == (
        "Our music database could not be reached about Sobs, and you have "
        "already heard every track the other catalogs list for them."
    )
    assert "never checked" not in cause


async def test_deezer_serves_when_lastfm_holds_nothing(fallback):
    fallback.deezer = _window(40)

    batch = await more_by_artist_proposals(
        _unindexed_focus(), "session-1", 30, blocklist=set(), degraded=[]
    )

    assert len(batch.tracks) == 30
    assert (batch.raw_count, batch.fallback_source) == (40, "deezer")
    assert [source for source, _name, _limit in fallback.calls] == ["lastfm", "deezer"]


async def test_the_fallback_sample_is_not_the_head_of_the_window(fallback):
    """PR-4: the sources rank by plays and fans, and that ranking is not
    allowed to choose what gets recommended. A uniform draw over the whole
    window is what breaks the link — the 30 delivered are not the top 30, and
    they reach well past where a popularity-ordered slice would stop."""
    fallback.lastfm = _window(100)

    batch = await more_by_artist_proposals(
        _unindexed_focus(), "session-1", 30, blocklist=set(), degraded=[]
    )

    picked = {track.title for track in batch.tracks}
    assert picked != {title for _artist, title in _window(30)}
    assert picked <= {title for _artist, title in _window(100)}
    assert any(title >= "Track 50" for title in picked)  # the deep half is in play


async def test_the_fallback_draw_is_seed_deterministic_per_session(fallback):
    """Same seed formula as the MB path, keyed on the normalized name because
    there is no MB identifier to key on."""
    fallback.lastfm = _window(100)
    focus = _unindexed_focus()

    first = await more_by_artist_proposals(
        focus, "session-1", 30, blocklist=set(), degraded=[]
    )
    repeat = await more_by_artist_proposals(
        focus, "session-1", 30, blocklist=set(), degraded=[]
    )
    other = await more_by_artist_proposals(
        focus, "session-2", 30, blocklist=set(), degraded=[]
    )

    assert [(t.artist, t.title) for t in first.tracks] == [
        (t.artist, t.title) for t in repeat.tracks
    ]
    assert _keys(first) != _keys(other)


async def test_the_fallback_rotates_past_the_first_turn_picks(fallback):
    """The no-repeat rule applies to the window before the draw, exactly as it
    does to an MB discography."""
    fallback.lastfm = _window(100)
    focus = _unindexed_focus()

    first = await more_by_artist_proposals(
        focus, "session-1", 30, blocklist=set(), degraded=[]
    )
    second = await more_by_artist_proposals(
        focus, "session-1", 30, blocklist=_keys(first), degraded=[]
    )

    assert not _keys(first) & _keys(second)
    assert (second.raw_count, second.blocklisted) == (100, 30)


async def test_an_exhausted_fallback_window_is_not_an_unlisted_artist(fallback):
    """`fallback_source` survives an empty sample: the listing DID run, and the
    §12 cause below depends on being able to tell that from a silent one."""
    fallback.lastfm = _window(3)
    heard = {track_key("Sobs", f"Track {index:02d}") for index in range(3)}

    batch = await more_by_artist_proposals(
        _unindexed_focus(), "session-1", 30, blocklist=heard, degraded=[]
    )

    assert batch.tracks == []
    assert (batch.raw_count, batch.blocklisted) == (3, 3)
    assert batch.fallback_source == "lastfm"


def test_a_fallback_listed_focus_never_claims_its_catalog_was_unread():
    """With the funnel marker present, the "never listed" line would be false —
    and the exhaustion claim may only speak for the catalogs that did answer,
    never for the database that has no entry for the artist at all."""
    funnel = {
        "proposed": 0,
        "proposer_raw": 40,
        "proposer_blocklisted": 40,
        "discography_fallback_lastfm": 1,
    }
    cause = recommendation_service._focus_cause(_unindexed_focus(), funnel)

    assert cause == (
        "Our music database has no entry for Sobs, and you have already heard "
        "every track the other catalogs list for them."
    )
    assert "never listed" not in cause


# --- fallback credits are reduced to the lead artist ---------------------------


async def test_collaboration_credits_are_reduced_to_the_lead_artist(fallback):
    """The sources credit collaborations verbatim while the catalog verifier
    matches proposals against the primary artist alone, so "X feat. Y" went out
    as a proposal that could never strictly match a track that really exists."""
    fallback.lastfm = [
        ("Sobs feat. Cavetown", "Telltale Signs"),
        ("Sobs ft. Beabadoobee", "Girl"),
        ("Sobs", "Orange Juice"),
    ]

    batch = await more_by_artist_proposals(
        _unindexed_focus(), "session-1", 30, blocklist=set(), degraded=[]
    )

    assert {track.artist for track in batch.tracks} == {"Sobs"}


async def test_a_parsed_credit_is_blocklisted_under_the_lead_artist(fallback):
    """Same parsing, on the way in: the blocklist keys were persisted from the
    lead artist, so an unparsed credit would slip a heard track past the
    no-repeat rule."""
    fallback.lastfm = [("Sobs feat. Cavetown", "Telltale Signs"), ("Sobs", "Girl")]

    batch = await more_by_artist_proposals(
        _unindexed_focus(), "session-1", 30,
        blocklist={track_key("Sobs", "Telltale Signs")}, degraded=[],
    )

    assert [(t.artist, t.title) for t in batch.tracks] == [("Sobs", "Girl")]
    assert batch.blocklisted == 1


# --- an unreachable source is not an artist nobody holds -----------------------


async def test_an_unreachable_source_is_recorded_not_read_as_a_miss(fallback):
    """Both sources down: the window is empty because nothing answered, which
    §12 owes the listener as a technical cause rather than as an artist no
    catalog holds."""
    fallback.lastfm_failure = LastfmUnavailable("lastfm artist.gettoptracks did not answer")
    fallback.deezer_failure = DeezerUnavailable("deezer /search/artist did not answer")
    degraded: list[str] = []

    batch = await more_by_artist_proposals(
        _unindexed_focus(), "session-1", 30, blocklist=set(), degraded=degraded
    )

    assert (batch.tracks, batch.raw_count) == ([], 0)
    assert batch.fallback_source is None
    assert batch.listed_by == []  # nothing answered, so nothing may be claimed
    assert batch.fallback_unavailable is True
    assert degraded == ["lastfm_unavailable", "deezer_unavailable"]


async def test_the_chain_moves_on_from_an_unreachable_source(fallback):
    """One source down is not the turn's dead end — the next one is still asked,
    and a listing it serves is the answer."""
    fallback.lastfm_failure = LastfmUnavailable("lastfm artist.gettoptracks did not answer")
    fallback.deezer = _window(40)
    degraded: list[str] = []

    batch = await more_by_artist_proposals(
        _unindexed_focus(), "session-1", 30, blocklist=set(), degraded=degraded
    )

    assert (batch.raw_count, batch.fallback_source) == (40, "deezer")
    assert batch.listed_by == ["deezer"]
    assert batch.fallback_unavailable is True  # still worth recording
    assert degraded == ["lastfm_unavailable"]


async def test_a_client_that_broke_on_a_payload_does_not_end_the_chain(fallback):
    """A malformed provider payload can break a client's own parsing, which is
    that source missing exactly as its typed outage is. Escaping the catch would
    fail the whole turn on a shape the next source could have covered."""
    fallback.lastfm_failure = AttributeError("'str' object has no attribute 'get'")
    fallback.deezer = _window(40)
    degraded: list[str] = []

    batch = await more_by_artist_proposals(
        _unindexed_focus(), "session-1", 30, blocklist=set(), degraded=degraded
    )

    assert (batch.raw_count, batch.fallback_source) == (40, "deezer")
    assert batch.fallback_unavailable is True
    assert degraded == ["lastfm_unavailable"]


async def test_a_healthy_empty_window_is_not_an_outage(fallback):
    """The other half of the split: both sources answered and hold nothing, so
    the emptiness IS a fact about the artist — and `listed_by` is what lets §12
    say so instead of reporting a listing that never ran."""
    batch = await more_by_artist_proposals(
        _unindexed_focus(), "session-1", 30, blocklist=set(), degraded=[]
    )

    assert batch.fallback_unavailable is False
    assert batch.listed_by == ["lastfm", "deezer"]
    assert [source for source, _name, _limit in fallback.calls] == ["lastfm", "deezer"]


# --- a source that could not confirm the identity is not an answer -------------


async def test_a_source_that_could_not_identify_the_artist_is_skipped(fallback):
    """Deezer's `/search/artist` is fuzzy, so for an obscure name it answers
    entirely in other people's. That is not the artist's catalog being empty and
    it is not Deezer being down: the source drops out of the turn, appearing in
    neither `listed_by` nor `degraded`.

    Counting it in `listed_by` was how "we could not find who you meant" reached
    the listener as "the other music catalogs hold no tracks for them".
    """
    fallback.lastfm_configured = False
    fallback.deezer_failure = DeezerIdentityUnconfirmed(
        "deezer named no artist 'Sobs'; rejected: Sob Rock, Sobs Cover Band"
    )
    degraded: list[str] = []

    batch = await more_by_artist_proposals(
        _unindexed_focus(), "session-1", 30, blocklist=set(), degraded=degraded
    )

    assert (batch.tracks, batch.raw_count) == ([], 0)
    assert batch.listed_by == []
    assert batch.fallback_unavailable is False
    assert degraded == []

    # The funnel therefore carries neither discography key, and §12 falls to the
    # line that claims nothing about the artist's catalog.
    cause = recommendation_service._focus_cause(_unindexed_focus(), {"proposed": 0})

    assert cause == (
        "We could not look up Sobs's full catalog: our music database has no "
        "entry for that artist, so their recordings were never listed."
    )
    assert "hold no tracks" not in cause


async def test_a_skipped_source_leaves_the_other_one_speaking_alone(fallback):
    """Last.fm answered about the artist and holds nothing; Deezer answered
    about strangers. Only the first is evidence, so the chain reads as a
    one-source answered chain — not as two catalogs agreeing, and not as an
    outage."""
    fallback.deezer_failure = DeezerIdentityUnconfirmed("deezer named no artist 'Sobs'")
    degraded: list[str] = []

    batch = await more_by_artist_proposals(
        _unindexed_focus(), "session-1", 30, blocklist=set(), degraded=degraded
    )

    assert batch.listed_by == ["lastfm"]
    assert batch.fallback_unavailable is False
    assert degraded == []
    assert [source for source, _name, _limit in fallback.calls] == ["lastfm", "deezer"]

    # Same one-source answered chain the §12 cause line has to speak for: MB has
    # no entry, Last.fm alone answered and holds nothing, Deezer never settled
    # anything about this artist. The claim rests on "the other music catalogs
    # we can reach" — not a two-source count — precisely because only one of
    # them actually spoke.
    cause = recommendation_service._focus_cause(
        _unindexed_focus(), {"proposed": 0, "discography_listed": 1}
    )

    assert cause == (
        "Our music database has no entry for Sobs, and the other music catalogs "
        "we can reach hold no tracks for them either."
    )


# --- an unconfigured source is not an outage -----------------------------------


async def test_an_unconfigured_lastfm_is_skipped_rather_than_failed(fallback):
    """No API key means no call to make and nothing to report: the chain is
    Deezer alone, `degraded` stays clean, and nothing marks the turn
    unavailable. An optional integration nobody switched on has not failed."""
    fallback.lastfm_configured = False
    fallback.deezer = _window(40)
    degraded: list[str] = []

    batch = await more_by_artist_proposals(
        _unindexed_focus(), "session-1", 30, blocklist=set(), degraded=degraded
    )

    assert (batch.raw_count, batch.fallback_source) == (40, "deezer")
    assert batch.fallback_unavailable is False
    assert degraded == []
    assert [source for source, _name, _limit in fallback.calls] == ["deezer"]


async def test_an_unconfigured_lastfm_still_leaves_an_answered_chain(fallback):
    """With Last.fm out, Deezer answering empty is the whole chain answering
    empty — an honest dead end, never the "we could not reach the catalogs, try
    again" reply a disabled source would otherwise earn."""
    fallback.lastfm_configured = False
    degraded: list[str] = []

    batch = await more_by_artist_proposals(
        _unindexed_focus(), "session-1", 30, blocklist=set(), degraded=degraded
    )

    assert batch.listed_by == ["deezer"]
    assert batch.fallback_unavailable is False
    assert degraded == []

    cause = recommendation_service._focus_cause(
        _unindexed_focus(), {"proposed": 0, "discography_listed": 1}
    )

    assert cause == (
        "Our music database has no entry for Sobs, and the other music catalogs "
        "we can reach hold no tracks for them either."
    )
    assert "could not be reached" not in cause


# --- a source that stalls is not an artist nobody holds ------------------------


async def test_a_stalled_source_breaches_the_hang_guard(monkeypatch):
    """A provider that never answers used to hold the turn open indefinitely —
    the branch carried no ceiling at all. The breach degrades exactly like an
    outage: nothing was listed, so the emptiness is ours and §12 must not read
    it as the artist's catalog."""
    monkeypatch.setattr(artist_discography, "_HANG_GUARD_S", 0.01)

    async def stalls(_name: str, _limit: int) -> list[tuple[str, str]]:
        await asyncio.sleep(60)
        return []

    monkeypatch.setattr(artist_discography, "lastfm_top_tracks", stalls)
    degraded: list[str] = []

    batch = await more_by_artist_proposals(
        _unindexed_focus(), "session-1", 30, blocklist=set(), degraded=degraded
    )

    assert (batch.tracks, batch.raw_count) == ([], 0)
    assert batch.fallback_source is None
    assert batch.listed_by == []
    assert batch.fallback_unavailable is True
    assert degraded == ["discography_timeout"]
