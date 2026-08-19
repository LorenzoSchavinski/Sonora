"""Cross-script identity gating (app/catalog/alias_index.py).

The positive direction (a native key and its romanized spelling are one
identity) is exercised end-to-end by test_gates / test_ranker_v2 / test_proposer
against the real romanizer. What is pinned here is the negative direction: two
NATIVE keys that romanize alike must stay two identities.

That case is forced through the `_alias` seam rather than through a real pair of
homographs. Which strings collide is a property of pykakasi/pypinyin dictionary
data, not of this module, so hardcoding a colliding pair would make the
regression hostage to a dependency bump — the stub makes every key collide,
which is strictly the harder case.

The same seam pins the second half of the gate: an alias reached by a crowd
confers no identity at all, so a Latin spelling cannot bridge two natives that
romanize alike even though each pair, taken alone, looks legitimate.

The crowd only exists if the index was shown it, which is what `probes` are
for: a pool of authoritative keys (a blocklist, the profile's core artists)
holds one key per alias however many candidates are about to be compared
against it. The last group pins that — registered, contested candidates widen
nothing; registered, uncontested ones still do; unregistered ones are not
judged at all.
"""
from app.catalog.alias_index import ArtistAliasIndex, TrackAliasIndex
from app.catalog.text_normalize import normalize_dedup_key, track_key


class _CollidingArtistIndex(ArtistAliasIndex):
    """Every key romanizes onto one alias — worst case for the gate."""

    _alias = staticmethod(lambda key: "shi")


class _CollidingTrackIndex(TrackAliasIndex):
    _alias = staticmethod(lambda key: ("natsume", "shi"))


# Titles keep distinct aliases while every artist half collides, so the pair
# alias is contested for some titles and clean for others. Hardcoded rather
# than romanized for the same dependency reason as the stubs above.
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


def test_a_latin_artist_still_folds_onto_its_native_spelling():
    index = _CollidingArtistIndex({normalize_dedup_key("时")}, probes=["Shi"])

    assert index.canonical("Shi") == normalize_dedup_key("时")
    assert "Shi" in index


def test_a_latin_key_cannot_bridge_two_natives_that_romanize_alike():
    """The transitive path the pairwise script gate cannot see: 时-vs-Shi and
    十-vs-Shi are each a legal cross-script pair, so a bucket that answered with
    one of its members would let the Latin spelling fold both natives together."""
    index = _CollidingArtistIndex(
        {normalize_dedup_key("时"), normalize_dedup_key("十")}, probes=["Shi"]
    )

    assert index.canonical("Shi") == normalize_dedup_key("Shi")
    assert "Shi" not in index
    # The natives keep their own exact identities; only widening is lost.
    assert index.canonical("时") == normalize_dedup_key("时")
    assert index.canonical("十") == normalize_dedup_key("十")
    assert "时" in index and "十" in index


def test_peer_answers_for_a_key_that_is_itself_indexed():
    """What in-batch grouping needs: `canonical` short-circuits on membership,
    so a pool that registers every key up front asks for the other spelling."""
    index = _CollidingArtistIndex(
        {normalize_dedup_key("时"), normalize_dedup_key("Shi")}
    )

    assert index.peer("时") == normalize_dedup_key("Shi")
    assert index.peer("Shi") == normalize_dedup_key("时")
    assert index.canonical("时") == normalize_dedup_key("时")


def test_peer_is_silent_when_the_romanization_is_crowded():
    index = _CollidingArtistIndex(
        {
            normalize_dedup_key("时"),
            normalize_dedup_key("十"),
            normalize_dedup_key("Shi"),
        }
    )

    assert index.peer("Shi") is None
    assert index.peer("时") is None
    assert index.peer("十") is None


def test_two_native_titles_sharing_a_romanization_stay_distinct():
    # Same artist, alias-equal titles, both native — one track must not
    # swallow the other.
    index = _CollidingTrackIndex({track_key("夏目", "时")}, probes=[("夏目", "十")])

    assert index.canonical(("夏目", "十")) == track_key("夏目", "十")
    assert ("夏目", "十") not in index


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


def test_latin_only_keys_never_alias_match():
    index = ArtistAliasIndex(
        {normalize_dedup_key("The Beatles")}, probes=["Th Beatles"]
    )

    assert index.canonical("Th Beatles") == normalize_dedup_key("Th Beatles")


# -- the probe population --------------------------------------------------
#
# A pool of authoritative keys is not a population: it holds one key per alias
# no matter how many candidates are about to be tested against it.

def test_a_pool_key_does_not_widen_onto_two_probing_candidates():
    """The round-5 case. Probing one at a time, each native meets a one-member
    bucket, looks like the single legitimate cross-script pair, and folds onto
    the blocked Latin key — one blocked artist, two artists blocked."""
    index = _CollidingArtistIndex({normalize_dedup_key("Shi")}, probes=["时", "十"])

    assert "时" not in index
    assert "十" not in index
    # Exact keys are authoritative whatever the romanization does: the spelling
    # that was actually blocked is still blocked.
    assert "Shi" in index


def test_a_pool_key_still_widens_onto_the_one_candidate_it_names():
    index = _CollidingArtistIndex({normalize_dedup_key("Shi")}, probes=["时"])

    assert index.canonical("时") == normalize_dedup_key("Shi")
    assert "时" in index


def test_an_unregistered_probe_is_not_widened_at_all():
    """The index cannot rule out a twin it was never shown, so it answers on
    exact keys only — the same fail-open as a contested romanization."""
    index = _CollidingArtistIndex({normalize_dedup_key("Shi")})

    assert index.canonical("时") == normalize_dedup_key("时")
    assert "时" not in index


def test_a_probe_is_never_an_answer():
    """Probes make the buckets honest; they are not part of the pool, so a
    candidate matching one is still unknown to it."""
    index = _CollidingArtistIndex(probes=["时", "Shi"])

    assert index.canonical("Shi") == normalize_dedup_key("Shi")
    assert "Shi" not in index
    # ... but the same bucket does name the pair for an in-batch grouping pass.
    assert index.peer("Shi") == normalize_dedup_key("时")
