"""more_by sampling: rotation through the discography across turns, and the
non-MB fallback (Last.fm, then Deezer) for an artist MusicBrainz does not hold.
Chain outcomes stay apart: served, answered-empty, half-answered, silent.
"""
import asyncio
from dataclasses import dataclass, field

import pytest

from app.catalog.deezer_lookup import DeezerIdentityUnconfirmed, DeezerUnavailable
from app.catalog.lastfm_lookup import LastfmUnavailable
from app.catalog.text_normalize import track_key
from app.services import artist_discography, shortage_causes
from app.services.artist_discography import _MAX_SAMPLE, more_by_artist_proposals
from app.services.constraints.model import ResolvedArtist

Cause = shortage_causes.ShortageCause


def _focus(name: str = "Björk") -> ResolvedArtist:
    return ResolvedArtist(
        query=name, resolved=True, canonical_name=name, artist_id=7, mbid="mbid-7"
    )


def _unindexed_focus(name: str = "Sobs") -> ResolvedArtist:
    """Grounded by tags, confirmed absent from MB: no row id to list from."""
    return ResolvedArtist(
        query=name, resolved=True, canonical_name=name, mb_absent=True
    )


def _unresolved_focus(name: str = "Sobs") -> ResolvedArtist:
    """Confirmed MB absence with the tag rescue empty too; still owed a listing."""
    return ResolvedArtist(query=name, resolved=False, mb_absent=True)


def _unanswered_focus(name: str = "Sobs") -> ResolvedArtist:
    """MB never answered and the tag rescue was empty: nothing is established."""
    return ResolvedArtist(query=name, resolved=False, lookup_failed=True)


def _rescued_focus(name: str = "Sobs") -> ResolvedArtist:
    """MB never answered but Last.fm tags grounded the name: the artist exists."""
    return ResolvedArtist(
        query=name, resolved=True, canonical_name=name, lookup_failed=True
    )


def _rows(count: int, artist: str = "Björk") -> list[dict]:
    return [
        {
            "recording_id": index + 1,
            "mbid": f"rec-{index}",
            "title": f"Track {index}",
            "artist_name": artist,
        }
        for index in range(count)
    ]


def _window(count: int, artist: str = "Sobs") -> list[tuple[str, str]]:
    """A top-tracks window as the endpoints return it, most played first;
    zero-padded so the module's sort by dedup key reproduces that order."""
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
    """The two non-MB sources: set the windows, the failures, or an unconfigured
    Last.fm, then read back who was called. Failures are exceptions because a
    typed outage and a broken parse must both leave the next source reachable.
    """
    lastfm: list[tuple[str, str]] = field(default_factory=list)
    deezer: list[tuple[str, str]] = field(default_factory=list)
    lastfm_failure: Exception | None = None
    deezer_failure: Exception | None = None
    lastfm_configured: bool = True
    calls: list[tuple[str, str, int]] = field(default_factory=list)  # source, name, limit


@pytest.fixture(autouse=True)
def fallback(monkeypatch) -> _Fallback:
    """Autouse: a source that is never called is only meaningful when it was
    there to be called, and pinning `lastfm_configured` keeps an ambient .env
    from deciding which source the chain exercises.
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
    """Filtering before the draw is what gives turn two tracks the first spent."""
    discography(_rows(2 * _MAX_SAMPLE))
    focus = _focus()

    first = await more_by_artist_proposals(
        focus, "session-1", blocklist=set(), degraded=[]
    )
    assert len(first.tracks) == _MAX_SAMPLE

    second = await more_by_artist_proposals(
        focus, "session-1", blocklist=_keys(first), degraded=[]
    )
    assert len(second.tracks) == _MAX_SAMPLE
    assert not _keys(first) & _keys(second)
    assert second.raw_count == 2 * _MAX_SAMPLE
    assert second.blocklisted == _MAX_SAMPLE


async def test_same_session_and_heard_state_draw_the_same_sample(discography):
    """Determinism is scoped to the heard-state, so a retried turn reproduces."""
    discography(_rows(60))
    focus = _focus()
    heard = {track_key("Björk", "Track 3"), track_key("Björk", "Track 11")}

    first = await more_by_artist_proposals(
        focus, "session-1", blocklist=heard, degraded=[]
    )
    second = await more_by_artist_proposals(
        focus, "session-1", blocklist=heard, degraded=[]
    )
    assert [(t.artist, t.title) for t in first.tracks] == [
        (t.artist, t.title) for t in second.tracks
    ]
    assert not _keys(first) & heard


async def test_exhaustion_only_when_the_full_discography_is_consumed(discography):
    """Reaching empty `tracks` with a non-zero `raw_count` takes every recording
    (unlike an artist with no recordings at all, where nothing is blocklisted
    either); the alive branch also covers a remainder smaller than the cap."""
    discography(_rows(6))
    focus = _focus()
    almost = {track_key("Björk", f"Track {index}") for index in range(5)}

    alive = await more_by_artist_proposals(
        focus, "session-1", blocklist=almost, degraded=[]
    )
    assert [(t.artist, t.title) for t in alive.tracks] == [("Björk", "Track 5")]

    spent = await more_by_artist_proposals(
        focus, "session-1",
        blocklist=almost | {track_key("Björk", "Track 5")}, degraded=[],
    )
    assert spent.tracks == []
    assert (spent.raw_count, spent.blocklisted) == (6, 6)


async def test_an_artist_without_recordings_is_not_an_exhausted_one(discography):
    """Empty with nothing blocklisted: the other way `tracks` comes back empty."""
    discography([])
    batch = await more_by_artist_proposals(
        _focus(), "session-1", blocklist=set(), degraded=[]
    )
    assert (batch.tracks, batch.raw_count, batch.blocklisted) == ([], 0, 0)


async def test_heard_matching_crosses_scripts(discography):
    """MB canonicalizes natively while blocklist keys carry catalog spellings."""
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
        focus, "session-1",
        blocklist={track_key("Yorushika", "Say It Ain't So")}, degraded=[],
    )
    assert [(t.artist, t.title) for t in batch.tracks] == [
        ("ヨルシカ", "Ghost in a Flower")
    ]
    assert batch.blocklisted == 1


# --- the cause line the exhausted case earns ----------------------------------


async def test_a_focus_without_an_mb_id_lists_nothing_when_no_source_holds_it(
    discography,
):
    """No row id and both fallback sources empty: `listed_by` naming the two
    that answered is what makes `raw_count` 0 a fact about the artist."""
    discography(_rows(20))

    batch = await more_by_artist_proposals(
        _unindexed_focus(), "session-1", blocklist=set(), degraded=[]
    )

    assert batch.tracks == []
    assert (batch.raw_count, batch.blocklisted) == (0, 0)
    assert batch.fallback_source is None
    assert batch.listed_by == ["lastfm", "deezer"]
    assert batch.fallback_unavailable is False


# --- the non-MB fallback ------------------------------------------------------


async def test_an_mb_resolved_focus_never_reaches_the_fallback(discography, fallback):
    """An artist MB can list is never sampled from the shallower fallback
    window, however thin the MB listing turns out to be."""
    discography(_rows(2))
    fallback.lastfm = _window(100, artist="Björk")

    batch = await more_by_artist_proposals(
        _focus(), "session-1", blocklist=set(), degraded=[]
    )

    assert fallback.calls == []
    assert (batch.raw_count, batch.fallback_source) == (2, None)


async def test_lastfm_lists_a_focus_musicbrainz_does_not_hold(fallback):
    fallback.lastfm = _window(100)
    fallback.deezer = _window(40)

    batch = await more_by_artist_proposals(
        _unindexed_focus(), "session-1", blocklist=set(), degraded=[]
    )

    assert len(batch.tracks) == _MAX_SAMPLE
    assert (batch.raw_count, batch.blocklisted) == (100, 0)
    assert batch.fallback_source == "lastfm"
    # Last.fm answered, so Deezer is never asked — and the window is deep.
    assert batch.listed_by == ["lastfm"]
    assert fallback.calls == [("lastfm", "Sobs", 100)]


async def test_a_focus_the_tag_rescue_missed_is_still_listed(fallback):
    """Holding no TAGS for an artist says nothing about holding their TRACKS,
    so the gate is the confirmed MB absence, not the resolution flag."""
    fallback.lastfm = _window(100)

    batch = await more_by_artist_proposals(
        _unresolved_focus(), "session-1", blocklist=set(), degraded=[]
    )

    assert len(batch.tracks) == _MAX_SAMPLE
    assert (batch.raw_count, batch.fallback_source) == (100, "lastfm")


async def test_a_focus_musicbrainz_never_answered_about_is_not_listed(fallback):
    """Nothing established the reference exists, so no listing is spent on it."""
    fallback.lastfm = _window(100)

    batch = await more_by_artist_proposals(
        _unanswered_focus(), "session-1", blocklist=set(), degraded=[]
    )

    assert (batch.tracks, batch.raw_count) == ([], 0)
    assert batch.fallback_source is None
    assert fallback.calls == []


# --- an MB outage the tag rescue grounded --------------------------------------


async def test_a_focus_rescued_after_an_mb_outage_is_still_listed(fallback):
    """The fallback sources are asked by name, so MB's unknown answer about an
    artist the rescue proved exists does not stop them."""
    fallback.lastfm = _window(100)

    batch = await more_by_artist_proposals(
        _rescued_focus(), "session-1", blocklist=set(), degraded=[]
    )

    assert len(batch.tracks) == _MAX_SAMPLE
    assert (batch.raw_count, batch.fallback_source) == (100, "lastfm")
    assert fallback.calls == [("lastfm", "Sobs", 100)]


@pytest.mark.parametrize(
    "focus,funnel,expected_cause",
    [
        pytest.param(
            _rescued_focus(), {"proposed": 0, "discography_listed": 2},
            Cause.PARTLY_SEARCHED,  # MB failed; the other catalogs answered
            id="no_source_holds_reports_what_was_asked",
        ),
        pytest.param(
            _unindexed_focus(),
            {"proposed": 0, "discography_listed": 1, "discography_unavailable": 1},
            Cause.PARTLY_SEARCHED,
            # MB's side is settled but the non-MB side is half-known.
            id="a_half_answered_chain_under_a_confirmed_absence_says_the_same",
        ),
        pytest.param(
            _rescued_focus(),
            {
                "proposed": 0, "proposer_raw": 40, "proposer_blocklisted": 40,
                "discography_fallback_lastfm": 1,
            },
            Cause.ALL_REMOVED,
            # A served fallback heard out: no line may claim an entry MB was
            # never asked for.
            id="exhaustion_speaks_only_for_the_catalogs_asked",
        ),
    ],
)
def test_rescued_focus_cause_table(focus, funnel, expected_cause):
    assert shortage_causes.focus_cause(focus, funnel) is expected_cause


async def test_a_focus_rescued_after_an_mb_outage_with_no_source_holds_lists_nothing(
    fallback,
):
    """The catalogs that answered carry the emptiness; MB's silence stays out
    of the picks themselves."""
    batch = await more_by_artist_proposals(
        _rescued_focus(), "session-1", blocklist=set(), degraded=[]
    )
    assert (batch.tracks, batch.raw_count) == ([], 0)
    assert batch.listed_by == ["lastfm", "deezer"]


async def test_deezer_serves_when_lastfm_holds_nothing(fallback):
    fallback.deezer = _window(40)

    batch = await more_by_artist_proposals(
        _unindexed_focus(), "session-1", blocklist=set(), degraded=[]
    )

    assert len(batch.tracks) == _MAX_SAMPLE
    assert (batch.raw_count, batch.fallback_source) == (40, "deezer")
    assert [source for source, _name, _limit in fallback.calls] == ["lastfm", "deezer"]


async def test_the_fallback_sample_is_not_the_head_of_the_window(fallback):
    """A uniform draw over the whole window keeps the sources' popularity
    ranking from choosing what gets recommended."""
    fallback.lastfm = _window(100)

    batch = await more_by_artist_proposals(
        _unindexed_focus(), "session-1", blocklist=set(), degraded=[]
    )

    picked = {track.title for track in batch.tracks}
    assert picked != {title for _artist, title in _window(_MAX_SAMPLE)}
    assert picked <= {title for _artist, title in _window(100)}
    assert any(title >= "Track 50" for title in picked)  # the deep half is in play


async def test_fallback_draw_is_order_independent_over_track_identity(fallback):
    """The draw runs over track identities, not window position, and version
    qualifiers collapse to one canonical key before it runs — checked both
    ways by reversing the window."""
    forward = _window(100)
    heard = {track_key("Sobs", "Track 07"), track_key("Sobs", "Track 41")}
    focus = _unindexed_focus()

    fallback.lastfm = forward
    first = await more_by_artist_proposals(
        focus, "session-1", blocklist=heard, degraded=[]
    )
    fallback.lastfm = forward[::-1]
    reshuffled = await more_by_artist_proposals(
        focus, "session-1", blocklist=heard, degraded=[]
    )
    assert [(t.artist, t.title) for t in first.tracks] == [
        (t.artist, t.title) for t in reshuffled.tracks
    ]
    assert not _keys(first) & heard

    window = [
        ("Sobs", "Track 03"),
        ("Sobs", "Track 01"),
        ("Sobs", "Track 01 (Remastered 2011)"),
        ("Sobs", "Track 02"),
    ]
    fallback.lastfm = window
    qualified = await more_by_artist_proposals(
        focus, "session-1", blocklist=set(), degraded=[]
    )
    fallback.lastfm = window[::-1]
    qualified_reversed = await more_by_artist_proposals(
        focus, "session-1", blocklist=set(), degraded=[]
    )
    titles = [(t.artist, t.title) for t in qualified.tracks]
    assert len(titles) == 3
    assert ("Sobs", "Track 01") in titles
    assert ("Sobs", "Track 01 (Remastered 2011)") not in titles
    assert (qualified.raw_count, qualified.blocklisted) == (3, 0)
    assert titles == [(t.artist, t.title) for t in qualified_reversed.tracks]


async def test_an_exhausted_fallback_window_is_not_an_unlisted_artist(fallback):
    """`fallback_source` survives an empty sample: the listing did run."""
    fallback.lastfm = _window(3)
    heard = {track_key("Sobs", f"Track {index:02d}") for index in range(3)}

    batch = await more_by_artist_proposals(
        _unindexed_focus(), "session-1", blocklist=heard, degraded=[]
    )

    assert batch.tracks == []
    assert (batch.raw_count, batch.blocklisted) == (3, 3)
    assert batch.fallback_source == "lastfm"


# --- fallback credits are reduced to the lead artist ---------------------------


async def test_collaboration_credits_are_reduced_to_the_lead_artist(fallback):
    """The verifier matches the primary artist alone, so a "X feat. Y" proposal
    could never match a track that really exists, and the same reduction
    applies before blocklist keys (held under the lead artist) are checked."""
    fallback.lastfm = [
        ("Sobs feat. Cavetown", "Telltale Signs"),
        ("Sobs ft. Beabadoobee", "Girl"),
        ("Sobs", "Orange Juice"),
    ]

    batch = await more_by_artist_proposals(
        _unindexed_focus(), "session-1", blocklist=set(), degraded=[]
    )

    assert {track.artist for track in batch.tracks} == {"Sobs"}

    fallback.lastfm = [("Sobs feat. Cavetown", "Telltale Signs"), ("Sobs", "Girl")]
    blocklisted = await more_by_artist_proposals(
        _unindexed_focus(), "session-1",
        blocklist={track_key("Sobs", "Telltale Signs")}, degraded=[],
    )

    assert [(t.artist, t.title) for t in blocklisted.tracks] == [("Sobs", "Girl")]
    assert blocklisted.blocklisted == 1


async def test_first_listed_version_of_a_song_survives_the_fold(discography):
    """MB lists the studio original first; list order, not recording id, picks the survivor."""
    discography(
        [
            {"recording_id": 9, "title": "Song", "artist_name": "Björk"},
            {"recording_id": 2, "title": "Song (Remastered 2011)", "artist_name": "Björk"},
        ]
    )

    batch = await more_by_artist_proposals(
        _focus(), "session-1", blocklist=set(), degraded=[]
    )

    assert [track.title for track in batch.tracks] == ["Song"]


async def test_discography_rows_validate_credit_and_shape(
    discography,
):
    discography(
        [
            None,
            {"recording_id": "bad", "title": "Bad id", "artist_name": "Earth, Wind & Fire"},
            {"recording_id": 2, "title": 7, "artist_name": "Earth, Wind & Fire"},
            {"recording_id": 3, "title": "Bad artist", "artist_name": []},
            {
                "recording_id": 4,
                "title": "Song (Live)",
                "artist_name": "Earth, Wind & Fire feat. Guest",
            },
            {
                "recording_id": 4,
                "title": "Duplicate recording",
                "artist_name": "Earth, Wind & Fire",
            },
            {"recording_id": 5, "title": "Song", "artist_name": "Earth, Wind & Fire"},
            {"recording_id": 6, "title": "Other", "artist_name": "Earth, Wind & Fire"},
        ]
    )

    batch = await more_by_artist_proposals(
        _focus("Earth, Wind & Fire"),
        "session-1",
        blocklist=set(),
        degraded=[],
    )

    assert batch.malformed == 5
    assert {(track.artist, track.title) for track in batch.tracks} == {
        ("Earth, Wind & Fire", "Song (Live)"),
        ("Earth, Wind & Fire", "Other"),
    }


# --- an unreachable source is not an artist nobody holds -----------------------


async def test_an_unreachable_source_is_recorded_not_read_as_a_miss(fallback):
    """Both sources down: the empty window is a technical cause, not the artist's."""
    fallback.lastfm_failure = LastfmUnavailable("lastfm artist.gettoptracks did not answer")
    fallback.deezer_failure = DeezerUnavailable("deezer /search/artist did not answer")
    degraded: list[str] = []

    batch = await more_by_artist_proposals(
        _unindexed_focus(), "session-1", blocklist=set(), degraded=degraded
    )

    assert (batch.tracks, batch.raw_count) == ([], 0)
    assert batch.fallback_source is None
    assert batch.listed_by == []  # nothing answered, so nothing may be claimed
    assert batch.fallback_unavailable is True
    assert degraded == ["lastfm_unavailable", "deezer_unavailable"]


@pytest.mark.parametrize(
    "lastfm_failure",
    [
        pytest.param(
            LastfmUnavailable("lastfm artist.gettoptracks did not answer"),
            id="typed_outage",
        ),
        pytest.param(
            # A client broken by a malformed payload is a missing source, not
            # a failed turn the next source could have covered.
            AttributeError("'str' object has no attribute 'get'"),
            id="client_broke_on_payload",
        ),
    ],
)
async def test_the_chain_moves_on_from_an_unreachable_source(fallback, lastfm_failure):
    """One source down is not a dead end: the next is asked and its listing serves."""
    fallback.lastfm_failure = lastfm_failure
    fallback.deezer = _window(40)
    degraded: list[str] = []

    batch = await more_by_artist_proposals(
        _unindexed_focus(), "session-1", blocklist=set(), degraded=degraded
    )

    assert (batch.raw_count, batch.fallback_source) == (40, "deezer")
    assert batch.listed_by == ["deezer"]
    assert batch.fallback_unavailable is True  # still worth recording
    assert degraded == ["lastfm_unavailable"]


# --- a source that could not confirm the identity is not an answer -------------


async def test_a_source_that_could_not_identify_the_artist_is_skipped(fallback):
    """A fuzzy search answering in other artists' names is neither an empty
    catalog nor an outage: the source drops out of the turn entirely."""
    fallback.lastfm_configured = False
    fallback.deezer_failure = DeezerIdentityUnconfirmed(
        "deezer named no artist 'Sobs'; rejected: Sob Rock, Sobs Cover Band"
    )
    degraded: list[str] = []

    batch = await more_by_artist_proposals(
        _unindexed_focus(), "session-1", blocklist=set(), degraded=degraded
    )

    assert (batch.tracks, batch.raw_count) == ([], 0)
    assert batch.listed_by == []
    assert batch.fallback_unavailable is False
    assert degraded == []

    # The funnel carries neither discography key, so the cause claims nothing
    # about the artist's catalog.
    cause = shortage_causes.focus_cause(_unindexed_focus(), {"proposed": 0})

    assert cause is Cause.NOT_SEARCHED


# --- an unconfigured source is not an outage -----------------------------------


async def test_an_unconfigured_lastfm_is_skipped_rather_than_failed(fallback):
    """No API key means no call and nothing to report: an optional integration
    nobody switched on has not failed."""
    fallback.lastfm_configured = False
    fallback.deezer = _window(40)
    degraded: list[str] = []

    batch = await more_by_artist_proposals(
        _unindexed_focus(), "session-1", blocklist=set(), degraded=degraded
    )

    assert (batch.raw_count, batch.fallback_source) == (40, "deezer")
    assert batch.fallback_unavailable is False
    assert degraded == []
    assert [source for source, _name, _limit in fallback.calls] == ["deezer"]


# --- a source that stalls is not an artist nobody holds ------------------------


async def test_a_stalled_source_breaches_the_hang_guard(monkeypatch):
    """A provider that never answers degrades like an outage instead of holding
    the turn open: nothing was listed, so the emptiness is ours."""
    monkeypatch.setattr(artist_discography, "_HANG_GUARD_S", 0.01)

    async def stalls(_name: str, _limit: int) -> list[tuple[str, str]]:
        await asyncio.sleep(60)
        return []

    monkeypatch.setattr(artist_discography, "lastfm_top_tracks", stalls)
    degraded: list[str] = []

    batch = await more_by_artist_proposals(
        _unindexed_focus(), "session-1", blocklist=set(), degraded=degraded
    )

    assert (batch.tracks, batch.raw_count) == ([], 0)
    assert batch.fallback_source is None
    assert batch.listed_by == []
    assert batch.fallback_unavailable is True
    assert degraded == ["discography_timeout"]
