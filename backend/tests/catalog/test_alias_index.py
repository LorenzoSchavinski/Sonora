"""Cross-script identity gating in app/catalog/alias_index.py, and the
ALIAS_IDENTITY_ENABLED ablation switch that controls it.

Pins the negative direction, that two native keys romanizing alike stay two
identities, through the `_alias` seam so the regression does not ride on which
strings a romanizer dictionary happens to collide.

ALIAS_IDENTITY_ENABLED ships on; off must collapse identity to the exact dedup
key everywhere the alias machinery widens it: the index buckets, the pairwise
loose tier, the cross-script pairing decisions, and the MB resolution queries.
"""
from contextlib import contextmanager

from app.catalog import mb_lookup
from app.catalog.alias_index import ArtistAliasIndex, TrackAliasIndex
from app.catalog.text_normalize import (
    alias_identity_override,
    loose_equal,
    loose_key,
    normalize_dedup_key,
    opposite_scripts,
    track_key,
)
from app.config import get_settings
from app.services.constraints.lookup_retry import artist_variants, song_variants
from app.services.constraints.model import ResolvedArtist, ResolvedSong


class _CollidingArtistIndex(ArtistAliasIndex):
    """Every key romanizes onto one alias — worst case for the gate."""

    _alias = staticmethod(lambda key: "shi")


# Titles keep distinct aliases while every artist half collides, so the pair
# alias is contested for some titles and clean for others.
_TITLE_ALIASES = {"时": "shi", "十": "shi", "shi": "shi"}


class _SharedArtistTrackIndex(TrackAliasIndex):
    _alias = staticmethod(
        lambda key: ("natsume", _TITLE_ALIASES.get(key[1], key[1]))
    )


def test_two_native_artists_sharing_a_romanization_stay_distinct():
    # 时 and 十 both read "shi": alias-equal, but both native, so pairing them
    # would block or merge an unrelated artist.
    index = _CollidingArtistIndex({normalize_dedup_key("时")}, probes=["十"])

    assert index.canonical("十") == normalize_dedup_key("十")
    assert "十" not in index


def test_a_latin_artist_folds_onto_its_native_spelling_but_never_alone():
    index = _CollidingArtistIndex({normalize_dedup_key("时")}, probes=["Shi"])

    assert index.canonical("Shi") == normalize_dedup_key("时")
    assert "Shi" in index

    # A Latin-only pool has no native spelling to fold onto, so the alias
    # gate never fires and the probe keeps its own exact identity.
    latin_only = ArtistAliasIndex(
        {normalize_dedup_key("The Beatles")}, probes=["Th Beatles"]
    )
    assert latin_only.canonical("Th Beatles") == normalize_dedup_key("Th Beatles")


def test_a_latin_key_cannot_bridge_two_natives_that_romanize_alike():
    """时-vs-Shi and 十-vs-Shi are each a legal cross-script pair, so answering
    with either would let the Latin spelling fold both natives together."""
    index = _CollidingArtistIndex(
        {normalize_dedup_key("时"), normalize_dedup_key("十")}, probes=["Shi"]
    )

    assert index.canonical("Shi") == normalize_dedup_key("Shi")
    assert "Shi" not in index
    assert index.peer("Shi") is None
    # The natives keep their own exact identities; only widening is lost.
    assert index.canonical("时") == normalize_dedup_key("时")
    assert index.canonical("十") == normalize_dedup_key("十")
    assert "时" in index and "十" in index
    # The crowded bucket is silent both ways: no peer for the Latin key, and
    # none for either native either.
    assert index.peer("时") is None
    assert index.peer("十") is None


def test_track_ambiguity_is_scoped_to_the_contested_pair():
    """A track alias is the pair, so one artist romanization shared across the
    index costs only the titles that are themselves contested under it."""
    index = _SharedArtistTrackIndex(
        {
            track_key("夏目", "时"),
            track_key("夏目", "十"),
            track_key("夏目", "Misery"),
        },
        probes=[("Natsume", "Shi"), ("Natsume", "Misery")],
    )

    assert index.canonical(("Natsume", "Shi")) == track_key("Natsume", "Shi")
    assert index.canonical(("Natsume", "Misery")) == track_key("夏目", "Misery")


def test_track_alias_folds_the_half_that_crossed_scripts():
    """The gate is per component: the artist halves are opposite scripts, the
    title halves are simply equal, so the two keys are one track."""
    index = TrackAliasIndex(
        {track_key("TOKYOてふてふ", "Misery")}, probes=[("Tokyo Tefutefu", "Misery")]
    )

    assert index.canonical(("Tokyo Tefutefu", "Misery")) == track_key(
        "TOKYOてふてふ", "Misery"
    )


# --- the ALIAS_IDENTITY_ENABLED ablation switch -----------------------------

_NATIVE_TRACK = track_key("TOKYOてふてふ", "Misery")
_ROMAN_TRACK = track_key("Tokyo Tefutefu", "Misery")


@contextmanager
def _alias_identity(enabled: bool):
    settings = get_settings()
    original = settings.ALIAS_IDENTITY_ENABLED
    settings.ALIAS_IDENTITY_ENABLED = enabled
    loose_key.cache_clear()
    try:
        yield
    finally:
        settings.ALIAS_IDENTITY_ENABLED = original
        loose_key.cache_clear()


async def _capture_mb_params(monkeypatch, call):
    captured: dict = {}

    async def fake_pool():
        return object()

    async def fake_fetch_row(pool, query, *params):
        captured["params"] = params
        return None

    async def fake_fetch_rows(pool, query, *params):
        if query == mb_lookup._ARTIST_IDENTITY_QUERY:
            return [{"name": "Yorushika"}]
        if query == mb_lookup._ARTIST_QUERY:
            captured["params"] = params
            return []
        return [{"title": "Misery", "artist_name": "Daft Punk"}]

    monkeypatch.setattr(mb_lookup, "_require_pool", fake_pool)
    monkeypatch.setattr(mb_lookup, "_fetch_row", fake_fetch_row)
    monkeypatch.setattr(mb_lookup, "_fetch_rows", fake_fetch_rows)
    await call()
    return captured["params"]


async def test_off_collapses_identity_everywhere(monkeypatch):
    """Off collapses identity to the exact dedup key everywhere the alias
    machinery would otherwise widen it: index buckets, the pairwise loose
    tier, cross-script pairing, and the MB resolution queries."""
    with _alias_identity(False):
        index = TrackAliasIndex({_NATIVE_TRACK}, probes=[_ROMAN_TRACK])
        assert index.canonical(_ROMAN_TRACK) == _ROMAN_TRACK
        assert _ROMAN_TRACK not in index
        assert index.peer(_ROMAN_TRACK) is None
        # The exact spelling keeps its identity: what was actually stored
        # still blocks/resolves.
        assert index.canonical(_NATIVE_TRACK) == _NATIVE_TRACK
        assert _NATIVE_TRACK in index
        # The pairwise loose tier collapses with it.
        assert loose_equal("Tokyo Tefutefu", "TOKYOてふてふ") is False

        artist_index = ArtistAliasIndex(
            {normalize_dedup_key("Yorushika")}, probes=[normalize_dedup_key("ヨルシカ")]
        )
        assert artist_index.peer(normalize_dedup_key("ヨルシカ")) is None

        # The cross-script pairing decisions behind lookup retries collapse
        # with it too.
        artist = ResolvedArtist(query="Yorushika", resolved=True, canonical_name="ヨルシカ")
        song = ResolvedSong(
            query_artist="Yorushika",
            query_title="Summer Haze",
            resolved=True,
            canonical_title="サマーヘイズ",
            artist_name="ヨルシカ",
        )
        assert artist_variants(artist) == ["ヨルシカ"]
        assert song_variants(song) == [("サマーヘイズ", "ヨルシカ")]
        assert opposite_scripts("Yorushika", "ヨルシカ") is False

        # And the MB resolution queries stop widening their identity params.
        params = await _capture_mb_params(
            monkeypatch, lambda: mb_lookup.resolve_artist("ヨルシカ")
        )
        assert params[0] == normalize_dedup_key("ヨルシカ")
        assert params[1] is False

        params = await _capture_mb_params(
            monkeypatch, lambda: mb_lookup.resolve_recording("Misery", "TOKYOてふてふ")
        )
        assert params[0] == normalize_dedup_key("Misery")
        assert params[1] == normalize_dedup_key("TOKYOてふてふ")
        assert params[2] is False
