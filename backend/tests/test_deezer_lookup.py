"""Deezer artist resolution: `/search/artist` is neither ordered by popularity
nor limited to results that bear the name.

The discography-fallback pilot found the head of that endpoint is routinely a
near-zero-follower tribute or decoy account for common names, with the real
artist a few slots down. Everything keyed on an artist id — related artists,
the top-tracks window the more_by fallback samples — resolves through
`_resolve_artist_id`, so picking index 0 would quietly attribute a whole turn
to the wrong artist. The follower count sorts those out; the name check is what
keeps it from sorting when NO result is the artist, which is the obscure-artist
case where the search answers entirely in famous near-matches.

Typed outcomes: that resolution and the top-tracks window feed the more_by
discography fallback, which reads emptiness as a fact about the artist's
catalog, so a Deezer that never answered — and a Deezer that answered about
people who are not our artist — each have to arrive differently from one that
answered with nothing. `related_artists` is hint context and keeps degrading.
"""
import logging

import pytest

from app.catalog import deezer_lookup
from app.catalog.deezer_lookup import DeezerIdentityUnconfirmed, DeezerUnavailable


def _artist(name: str, artist_id: int, nb_fan: int) -> dict:
    return {"id": artist_id, "name": name, "nb_fan": nb_fan}


def _install(monkeypatch, responses: dict[str, dict]) -> list[tuple[str, dict]]:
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


async def test_related_artists_resolves_through_the_same_disambiguation(monkeypatch):
    calls = _install(monkeypatch, {
        "/search/artist": {"data": [
            _artist("Sobs Cover", 1, 12),
            _artist("Sobs", 2, 40_000),
        ]},
        "/artist/2/related": {"data": [{"name": "Cavetown"}, {"name": "Beabadoobee"}]},
    })

    assert await deezer_lookup.related_artists("Sobs") == ["Cavetown", "Beabadoobee"]
    assert calls[1][0] == "/artist/2/related"


async def test_a_search_that_returned_nobody_is_an_artist_deezer_does_not_hold(
    monkeypatch,
):
    """An empty result set is Deezer looking and having no such artist — the one
    resolution outcome the discography fallback may read as a fact."""
    _install(monkeypatch, {"/search/artist": {"data": []}})

    assert await deezer_lookup.artist_top_tracks("Nobody At All", 100) == []


async def test_two_artists_of_the_same_name_fall_to_the_follower_count(
    monkeypatch, caplog
):
    """Both pass the name check, so nothing but `nb_fan` separates them — the
    only signal the endpoint offers for a genuine namesake. Logged, because this
    is the last place a wrong attribution can happen silently: unlike the decoy
    case, no other test would notice the tiebreak going away."""
    calls = _install(monkeypatch, {
        "/search/artist": {"data": [
            _artist("Nova", 11, 400),
            _artist("Nova", 22, 90_000),
        ]},
        "/artist/22/top": {"data": [{"title": "Aurora", "artist": {"name": "Nova"}}]},
    })

    with caplog.at_level(logging.INFO, logger="app.catalog.deezer_lookup"):
        pairs = await deezer_lookup.artist_top_tracks("Nova", 100)

    assert pairs == [("Nova", "Aurora")]
    assert calls[1][0] == "/artist/22/top"
    assert "2 artists named 'Nova'" in caplog.text


async def test_a_famous_near_match_never_stands_in_for_an_obscure_artist(
    monkeypatch, caplog
):
    """The search is fuzzy, so an artist Deezer does not hold answers entirely
    in other people's names — and every one of them outranks the real artist on
    followers. Without the name check the top-tracks window, and the whole
    "more by X" turn behind it, would be another artist's.

    (Deliberate change: this used to assert []. The discography fallback turns
    an empty window into "Deezer holds nothing for that artist", and a search
    that only failed to identify anyone establishes no such thing — so the miss
    now arrives typed, and the chain drops the source rather than quoting it.)
    """
    calls = _install(monkeypatch, {
        "/search/artist": {"data": [
            _artist("Sobs Cover Band", 11, 3),
            _artist("Sob Rock", 22, 900_000),
        ]},
    })

    with caplog.at_level(logging.INFO, logger="app.catalog.deezer_lookup"):
        with pytest.raises(DeezerIdentityUnconfirmed):
            await deezer_lookup.artist_top_tracks("Sobs", 100)

    # No id was ever resolved, so no top-tracks call follows the search.
    assert [path for path, _params in calls] == ["/search/artist"]
    # The names we turned down are in the log: without them a wrong rejection
    # leaves nothing to diagnose.
    assert "Sobs Cover Band, Sob Rock" in caplog.text


async def test_related_artists_absorbs_an_unconfirmed_identity(monkeypatch):
    """Hints never become a claim, so the outcome the fallback has to see is
    absorbed here exactly as the outage is."""
    _install(monkeypatch, {
        "/search/artist": {"data": [_artist("Sob Rock", 22, 900_000)]},
    })

    assert await deezer_lookup.related_artists("Sobs") == []


async def test_the_name_check_crosses_scripts(monkeypatch):
    """Deezer credits an artist in one script while the planner names them in
    the other, so an exact key comparison alone would reject the real artist.
    The loose key applies under the same script gate the rest of the codebase
    uses (opposite_scripts), never between two native spellings."""
    _install(monkeypatch, {
        "/search/artist": {"data": [_artist("ヨルシカ", 5, 200_000)]},
        "/artist/5/top": {"data": [
            {"title": "Say It Ain't So", "artist": {"name": "ヨルシカ"}}
        ]},
    })

    assert await deezer_lookup.artist_top_tracks("Yorushika", 100) == [
        ("ヨルシカ", "Say It Ain't So")
    ]


async def test_an_unreachable_deezer_is_not_an_unknown_artist(monkeypatch):
    """Deliberate change: this used to assert []. `_get_json` folds transport
    errors, API errors and the quota into the same None as an empty search, and
    the discography fallback turns [] into "Deezer holds nothing for this
    artist" — so the two have to arrive differently here."""
    _install(monkeypatch, {})  # every path answers None

    with pytest.raises(DeezerUnavailable):
        await deezer_lookup.artist_top_tracks("Sobs", 100)


async def test_an_unreachable_top_tracks_call_still_fails_the_lookup(monkeypatch):
    """The artist resolved; the window itself is what never answered."""
    _install(monkeypatch, {
        "/search/artist": {"data": [_artist("Sobs", 2, 40_000)]},
    })

    with pytest.raises(DeezerUnavailable):
        await deezer_lookup.artist_top_tracks("Sobs", 100)


async def test_related_artists_absorbs_the_same_outage(monkeypatch):
    """Hints are low-trust context that never becomes a claim, so the outage
    the fallback has to see stays absorbed on this path."""
    _install(monkeypatch, {})  # every path answers None

    assert await deezer_lookup.related_artists("Sobs") == []


async def test_top_tracks_drops_entries_missing_a_title_or_credit(monkeypatch):
    _install(monkeypatch, {
        "/search/artist": {"data": [_artist("Sobs", 2, 40_000)]},
        "/artist/2/top": {"data": [
            {"title": "Telltale Signs", "artist": {"name": "Sobs"}},
            {"title": "", "artist": {"name": "Sobs"}},
            {"title": "Orange Juice"},
        ]},
    })

    assert await deezer_lookup.artist_top_tracks("Sobs", 100) == [
        ("Sobs", "Telltale Signs")
    ]
