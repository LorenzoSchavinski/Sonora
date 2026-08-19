"""Hard gates (spec §5.2 track blocks, §5.4 artist blocks, §5.5 exclusions,
§5.6/§5.7 evidence-based exclusive gates, §5.8 novelty). Pure functions over
hand-built candidates — no catalog, no DB."""
import pytest

from app.catalog.alias_index import ArtistAliasIndex, TrackAliasIndex
from app.catalog.search.candidate import CandidateTrack
from app.catalog.text_normalize import normalize_dedup_key, track_key
from app.services.constraints import model
from app.services.constraints.model import (
    Gates,
    RankerContext,
    RankerDirectives,
    ResolvedArtist,
)
from app.services.gates import apply_gates, genre_vector


# Three artist spellings on one romanization, forced through the `_alias` seam
# for the reason given in tests/test_alias_index.py: which strings collide is
# pykakasi/pypinyin dictionary data, not behaviour of ours. Every other key
# keeps its own alias, so unrelated candidates in the same batch stay apart.
_COLLIDING_ARTISTS = {
    normalize_dedup_key(name): "natsume" for name in ("Natsume", "夏目", "奈津目")
}


class _CollidingArtistIndex(ArtistAliasIndex):
    _alias = staticmethod(lambda key: _COLLIDING_ARTISTS.get(key, key))


class _CollidingTrackIndex(TrackAliasIndex):
    """Artist halves collide, titles keep their own alias — a pair is contested
    only when both halves are."""

    _alias = staticmethod(
        lambda key: (_COLLIDING_ARTISTS.get(key[0], key[0]), key[1])
    )


@pytest.fixture
def colliding_romanization(monkeypatch):
    """Both block indexes and the profile-core index are built in
    constraints.model, so that is where the seam sits."""
    monkeypatch.setattr(model, "ArtistAliasIndex", _CollidingArtistIndex)
    monkeypatch.setattr(model, "TrackAliasIndex", _CollidingTrackIndex)


def _candidate(
    artist: str = "Slowdive",
    title: str = "Alison",
    *,
    genres=(),
    tags=(),
    country: str | None = None,
) -> CandidateTrack:
    return CandidateTrack(
        source="deezer",
        source_id=f"{artist}-{title}",
        title=title,
        artist=artist,
        genres=list(genres),
        tags=list(tags),
        country=country,
    )


def _gates(
    *,
    artist_blocks=(),
    track_blocks=(),
    focus_artist=None,
    exclude_genres=(),
    genre_gate=None,
    country_gate=None,
) -> Gates:
    return Gates(
        artist_blocks=set(artist_blocks),
        track_blocks=set(track_blocks),
        focus_artist=focus_artist,
        exclude_genres=list(exclude_genres),
        genre_gate=genre_gate,
        country_gate=country_gate,
    )


def _directives(*, target_genres=(), target_countries=(), novelty=False) -> RankerDirectives:
    """Only the fields the gates read; exclusivity reaches them through
    Gates.genre_gate / Gates.country_gate."""
    return RankerDirectives(
        target_genres=list(target_genres),
        target_countries=list(target_countries),
        novelty=novelty,
        fresh=False,
        exclusive_genres=False,
        exclusive_countries=False,
        exclude_genres_active=False,
        profile_neutral=False,
    )


def test_genre_vector_merges_genres_and_tags_lowercased():
    candidate = _candidate(genres=["Shoegaze", " "], tags=["Dream Pop"])
    assert genre_vector(candidate) == ["shoegaze", "dream pop"]


# -- §5.4 artist blocks / §5.2 track blocks --------------------------------

def test_artist_block_matches_on_the_normalized_key():
    kept, drops = apply_gates(
        [_candidate(artist="Sigur Rós!"), _candidate(artist="Ride")],
        _gates(artist_blocks={"sigur ros"}),
        _directives(),
        RankerContext(),
    )
    assert [c.artist for c in kept] == ["Ride"]
    assert drops == {"artist_block": 1}


def test_artist_block_cross_script_fallback_catches_the_romanized_credit():
    # The exclusion was resolved via MB to a native-script canonical name;
    # the catalog's own credit for the same artist is romanized. The exact
    # key alone would miss it — the alias fallback must still catch it.
    gates = _gates(artist_blocks={normalize_dedup_key("TOKYOてふてふ")})
    kept, drops = apply_gates(
        [_candidate(artist="Tokyo Tefutefu"), _candidate(artist="Ride")],
        gates,
        _directives(),
        RankerContext(),
    )
    assert [c.artist for c in kept] == ["Ride"]
    assert drops == {"artist_block": 1}


def test_artist_block_cross_script_fallback_catches_the_native_credit():
    # Mirror case: the block was persisted under the romanized spelling and
    # the catalog now credits the same artist natively.
    gates = _gates(artist_blocks={normalize_dedup_key("Tokyo Tefutefu")})
    kept, drops = apply_gates(
        [_candidate(artist="TOKYOてふてふ"), _candidate(artist="Ride")],
        gates,
        _directives(),
        RankerContext(),
    )
    assert [c.artist for c in kept] == ["Ride"]
    assert drops == {"artist_block": 1}


def test_artist_block_loose_fallback_never_over_matches_distinct_artists():
    gates = _gates(artist_blocks={normalize_dedup_key("夏目")})
    kept, drops = apply_gates(
        [_candidate(artist="Yonezu Kenshi"), _candidate(artist="Ride")],
        gates,
        _directives(),
        RankerContext(),
    )
    assert [c.artist for c in kept] == ["Yonezu Kenshi", "Ride"]
    assert drops == {}


def test_artist_block_loose_fallback_skipped_when_all_latin():
    # No non-Latin script anywhere: the alias fallback must not fire, so
    # pure-Latin spelling variants it was never meant to cover stay distinct.
    gates = _gates(artist_blocks={"the beatles"})
    kept, drops = apply_gates(
        [_candidate(artist="Th Beatles")],
        gates,
        _directives(),
        RankerContext(),
    )
    assert [c.artist for c in kept] == ["Th Beatles"]
    assert drops == {}


def test_a_blocked_latin_artist_does_not_block_two_natives_that_read_alike(
    colliding_romanization,
):
    """The block set holds one key per romanization however many candidates
    arrive, so a candidate-blind index gave each native a one-member bucket and
    dropped both on one exclusion. The batch is the population that decides."""
    kept, drops = apply_gates(
        [
            _candidate(artist="Natsume"),
            _candidate(artist="夏目"),
            _candidate(artist="奈津目"),
        ],
        _gates(artist_blocks={normalize_dedup_key("Natsume")}),
        _directives(),
        RankerContext(),
    )
    # Only the exact spelling: exact keys stay authoritative under ambiguity.
    assert [c.artist for c in kept] == ["夏目", "奈津目"]
    assert drops == {"artist_block": 1}


def test_a_blocked_latin_artist_still_blocks_the_one_native_it_names(
    colliding_romanization,
):
    kept, drops = apply_gates(
        [_candidate(artist="夏目"), _candidate(artist="Ride")],
        _gates(artist_blocks={normalize_dedup_key("Natsume")}),
        _directives(),
        RankerContext(),
    )
    assert [c.artist for c in kept] == ["Ride"]
    assert drops == {"artist_block": 1}


def test_track_block_ignores_version_qualifiers():
    """§0: the seed song's key is qualifier-stripped, so the live take of the
    seed is the same track."""
    kept, drops = apply_gates(
        [
            _candidate(artist="Radiohead", title="Creep (Live)"),
            _candidate(artist="Radiohead", title="Bones"),
        ],
        _gates(track_blocks={track_key("Radiohead", "Creep")}),
        _directives(),
        RankerContext(),
    )
    assert [c.title for c in kept] == ["Bones"]
    assert drops == {"track_block": 1}


def test_track_block_catches_the_romanized_credit_of_the_seed_song():
    """The seed song resolved through MB to its native-script artist credit;
    the catalog returns the same track under the romanized one. The exact
    key misses, so only the cross-script alias catches it."""
    kept, drops = apply_gates(
        [
            _candidate(artist="Tokyo Tefutefu", title="Misery"),
            _candidate(artist="Tokyo Tefutefu", title="Another Song"),
        ],
        _gates(track_blocks={track_key("TOKYOてふてふ", "Misery")}),
        _directives(),
        RankerContext(),
    )
    assert [c.title for c in kept] == ["Another Song"]
    assert drops == {"track_block": 1}


def test_a_blocked_latin_track_does_not_block_two_natives_that_read_alike(
    colliding_romanization,
):
    """§5.2's block set has the same shape as §5.4's, and the same blind spot:
    one stored pair, two candidate pairs reading alike, both dropped."""
    kept, drops = apply_gates(
        [
            _candidate(artist="Natsume", title="Misery"),
            _candidate(artist="夏目", title="Misery"),
            _candidate(artist="奈津目", title="Misery"),
        ],
        _gates(track_blocks={track_key("Natsume", "Misery")}),
        _directives(),
        RankerContext(),
    )
    assert [c.artist for c in kept] == ["夏目", "奈津目"]
    assert drops == {"track_block": 1}


def test_a_blocked_latin_track_still_blocks_the_one_native_it_names(
    colliding_romanization,
):
    kept, drops = apply_gates(
        [
            _candidate(artist="夏目", title="Misery"),
            _candidate(artist="夏目", title="Another Song"),
        ],
        _gates(track_blocks={track_key("Natsume", "Misery")}),
        _directives(),
        RankerContext(),
    )
    assert [c.title for c in kept] == ["Another Song"]
    assert drops == {"track_block": 1}


# -- §5.5 exclude_genres ---------------------------------------------------

def test_exclude_genres_drops_fuzzy_matches_and_keeps_unknown_metadata():
    kept, drops = apply_gates(
        [
            _candidate(title="Heavy", genres=["japanese metalcore"]),
            _candidate(title="Unknown"),
            _candidate(title="Soft", genres=["dream pop"]),
        ],
        _gates(exclude_genres=["metal"]),
        _directives(),
        RankerContext(),
    )
    assert [c.title for c in kept] == ["Unknown", "Soft"]
    assert drops == {"exclude_genres": 1}


# -- §5.6 genres_wanted ----------------------------------------------------

def test_exclusive_genre_gate_follows_the_evidence_trichotomy():
    """OWNER-3: proven overlap kept and marked, proven violation dropped,
    unverifiable kept and flagged."""
    proven = _candidate(title="Proven", genres=["Jazz"])
    violation = _candidate(title="Violation", genres=["death metal"])
    unknown = _candidate(title="Unknown")

    kept, drops = apply_gates(
        [proven, violation, unknown],
        _gates(genre_gate=["jazz"]),
        _directives(target_genres=["jazz"]),
        RankerContext(genres_wanted_active=True),
    )

    assert kept == [proven, unknown]
    assert proven.roles == ["explicit_genre_match"]
    assert unknown.roles == ["unverified_genre"]
    assert drops == {"genre_gate": 1}


def test_non_exclusive_genres_wanted_marks_matches_without_dropping():
    match = _candidate(title="Match", tags=["jazz fusion"])
    other = _candidate(title="Other", genres=["techno"])
    unknown = _candidate(title="Unknown")

    kept, drops = apply_gates(
        [match, other, unknown],
        _gates(),
        _directives(target_genres=["jazz"]),
        RankerContext(genres_wanted_active=True),
    )

    assert kept == [match, other, unknown]
    assert match.roles == ["explicit_genre_match"]
    assert other.roles == []
    assert unknown.roles == []  # §11 assigns unverified_genre, not the gate
    assert drops == {}


def test_seed_targets_alone_do_not_mark_a_genre_match():
    """target_genres from seed tags are not explicit genre intent (§5.6)."""
    candidate = _candidate(genres=["shoegaze"])
    kept, _ = apply_gates(
        [candidate], _gates(), _directives(target_genres=["shoegaze"]), RankerContext()
    )
    assert kept == [candidate]
    assert candidate.roles == []


# -- §5.7 countries --------------------------------------------------------

def test_exclusive_country_gate_follows_the_evidence_trichotomy():
    inside = _candidate(title="Inside", country="br")
    outside = _candidate(title="Outside", country="US")
    unknown = _candidate(title="Unknown")

    kept, drops = apply_gates(
        [inside, outside, unknown],
        _gates(country_gate=["BR"]),
        _directives(target_countries=["BR"]),
        RankerContext(),
    )

    assert kept == [inside, unknown]
    assert inside.roles == ["country_match(BR)"]
    assert unknown.roles == ["unverified_country"]
    assert drops == {"country_gate": 1}


def test_non_exclusive_countries_only_mark_matches():
    inside = _candidate(title="Inside", country="BR")
    outside = _candidate(title="Outside", country="US")
    unknown = _candidate(title="Unknown")

    kept, drops = apply_gates(
        [inside, outside, unknown],
        _gates(),
        _directives(target_countries=["BR"]),
        RankerContext(),
    )

    assert kept == [inside, outside, unknown]
    assert inside.roles == ["country_match(BR)"]
    assert outside.roles == []
    assert unknown.roles == []
    assert drops == {}


# -- §5.8 novelty ----------------------------------------------------------

def test_novelty_drops_core_artists_and_marks_the_survivors():
    core = _candidate(artist="Slowdive")
    survivor = _candidate(artist="Duster")

    kept, drops = apply_gates(
        [core, survivor],
        _gates(),
        _directives(novelty=True),
        RankerContext(core_artist_keys={"slowdive"}),
    )

    assert kept == [survivor]
    assert survivor.roles == ["novelty_candidate"]
    assert drops == {"novelty_core": 1}


def test_novelty_drops_a_core_artist_credited_in_the_other_script():
    """The profile stored the artist natively; the catalog credits the
    romanized form. §5.8 must still recognize it as the profile's core."""
    core = _candidate(artist="Tokyo Tefutefu")
    survivor = _candidate(artist="Duster")

    kept, drops = apply_gates(
        [core, survivor],
        _gates(),
        _directives(novelty=True),
        RankerContext(core_artist_keys={normalize_dedup_key("TOKYOてふてふ")}),
    )

    assert kept == [survivor]
    assert drops == {"novelty_core": 1}


def test_novelty_does_not_drop_two_natives_that_read_like_one_core_artist(
    colliding_romanization,
):
    """§5.8 reads the profile pool, which is candidate-blind in exactly the way
    the block sets are: a romanization two credits share names neither of
    them, so neither is the profile's core."""
    kept, drops = apply_gates(
        [
            _candidate(artist="Natsume"),
            _candidate(artist="夏目"),
            _candidate(artist="奈津目"),
        ],
        _gates(),
        _directives(novelty=True),
        RankerContext(core_artist_keys={normalize_dedup_key("Natsume")}),
    )

    assert [c.artist for c in kept] == ["夏目", "奈津目"]
    assert drops == {"novelty_core": 1}


def test_novelty_still_drops_the_one_native_the_core_key_names(
    colliding_romanization,
):
    kept, drops = apply_gates(
        [_candidate(artist="夏目"), _candidate(artist="Duster")],
        _gates(),
        _directives(novelty=True),
        RankerContext(core_artist_keys={normalize_dedup_key("Natsume")}),
    )

    assert [c.artist for c in kept] == ["Duster"]
    assert drops == {"novelty_core": 1}


# -- funnel + focus branch -------------------------------------------------

def test_drop_counts_are_keyed_per_reason():
    kept, drops = apply_gates(
        [
            _candidate(artist="Coldplay"),
            _candidate(artist="Ride", title="Vapour Trail"),
            _candidate(artist="Duster", genres=["metal"]),
            _candidate(artist="Slowdive", genres=["jazz"]),
        ],
        _gates(
            artist_blocks={"coldplay"},
            track_blocks={track_key("Ride", "Vapour Trail")},
            exclude_genres=["metal"],
        ),
        _directives(),
        RankerContext(),
    )
    assert [c.artist for c in kept] == ["Slowdive"]
    assert drops == {"artist_block": 1, "track_block": 1, "exclude_genres": 1}


def test_focus_branch_still_applies_restriction_gates():
    """§5.3: more_by_artist changes retrieval, not the restriction gates."""
    focus = ResolvedArtist(query="Slowdive", resolved=True, canonical_name="Slowdive")
    kept, drops = apply_gates(
        [
            _candidate(title="Alison", genres=["shoegaze"]),
            _candidate(title="Sing", genres=["jazz"]),
        ],
        _gates(focus_artist=focus, genre_gate=["shoegaze"]),
        _directives(target_genres=["shoegaze"]),
        RankerContext(genres_wanted_active=True),
    )
    assert [c.title for c in kept] == ["Alison"]
    assert drops == {"genre_gate": 1}
