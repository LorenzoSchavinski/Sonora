"""Hard gates: track and artist blocks, genre exclusions, evidence-based
exclusive genre/country gates, novelty, and (folded in from the former
verification/test_fuzzy_genre.py) stem_jaccard order-independence."""
import itertools
import random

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
from app.services.fuzzy_genre import genres_overlap, stem_jaccard, tokens_of
from app.services.gates import apply_gates, genre_vector


# Three artist spellings on one romanization, forced through the `_alias` seam:
# which strings collide is romanizer dictionary data, not behaviour of ours.
_COLLIDING_ARTISTS = {
    normalize_dedup_key(name): "natsume" for name in ("Natsume", "夏目", "奈津目")
}


class _CollidingArtistIndex(ArtistAliasIndex):
    _alias = staticmethod(lambda key: _COLLIDING_ARTISTS.get(key, key))


class _CollidingTrackIndex(TrackAliasIndex):
    """Artist halves collide, titles keep their own alias."""

    _alias = staticmethod(
        lambda key: (_COLLIDING_ARTISTS.get(key[0], key[0]), key[1])
    )


@pytest.fixture
def colliding_romanization(monkeypatch):
    """constraints.model builds every index here, so that is where the seam sits."""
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
    avoid=(),
    genre_gate=None,
    country_gate=None,
) -> Gates:
    return Gates(
        artist_blocks=set(artist_blocks),
        track_blocks=set(track_blocks),
        focus_artist=focus_artist,
        exclude_genres=list(exclude_genres),
        avoid=list(avoid),
        genre_gate=genre_gate,
        country_gate=country_gate,
    )


def _directives(*, target_genres=(), target_countries=(), novelty=False) -> RankerDirectives:
    """Only the fields the gates read; exclusivity arrives via Gates.*_gate."""
    return RankerDirectives(
        target_genres=list(target_genres),
        target_countries=list(target_countries),
        novelty=novelty,
        fresh=False,
        exclusive_genres=False,
        exclusive_countries=False,
        exclude_genres_active=False,
    )


def test_genre_vector_merges_track_and_artist_evidence_lowercased():
    """Matching still sees the artist-level lists the display keeps apart."""
    candidate = _candidate(genres=["Shoegaze", " "], tags=["Dream Pop"])
    candidate.artist_genres = ["Noise Pop"]
    candidate.artist_tags = ["british"]
    assert genre_vector(candidate) == ["shoegaze", "dream pop", "noise pop", "british"]


# -- artist blocks / track blocks ------------------------------------------

def test_artist_block_matches_on_the_normalized_key():
    kept, drops = apply_gates(
        [_candidate(artist="Sigur Rós!"), _candidate(artist="Ride")],
        _gates(artist_blocks={"sigur ros"}),
        _directives(),
        RankerContext(),
    )
    assert [c.artist for c in kept] == ["Ride"]
    assert drops == {"artist_block": 1}


@pytest.mark.parametrize(
    "block_key,candidate_artist",
    [
        pytest.param(
            "TOKYOてふてふ", "Tokyo Tefutefu",
            # The exclusion resolved through MB to a native-script name while
            # the catalog credits the romanized one.
            id="romanized_credit",
        ),
        pytest.param(
            "Tokyo Tefutefu", "TOKYOてふてふ",
            # Mirror case: the block was persisted under the romanized
            # spelling and the catalog now credits the artist natively.
            id="native_credit",
        ),
    ],
)
def test_artist_block_cross_script_fallback_catches_the_other_credit(
    block_key, candidate_artist
):
    gates = _gates(artist_blocks={normalize_dedup_key(block_key)})
    kept, drops = apply_gates(
        [_candidate(artist=candidate_artist), _candidate(artist="Ride")],
        gates,
        _directives(),
        RankerContext(),
    )
    assert [c.artist for c in kept] == ["Ride"]
    assert drops == {"artist_block": 1}


@pytest.mark.parametrize(
    "artist_blocks,candidates,expected_artists",
    [
        pytest.param(
            {normalize_dedup_key("夏目")},
            [_candidate(artist="Yonezu Kenshi"), _candidate(artist="Ride")],
            ["Yonezu Kenshi", "Ride"],
            id="loose_fallback_never_over_matches_distinct_artists",
        ),
        pytest.param(
            # No non-Latin script anywhere: the alias fallback must not fire,
            # so pure-Latin spelling variants it was never meant to cover
            # stay distinct.
            {"the beatles"},
            [_candidate(artist="Th Beatles")],
            ["Th Beatles"],
            id="loose_fallback_skipped_when_all_latin",
        ),
    ],
)
def test_artist_block_loose_fallback_negative_cases(
    artist_blocks, candidates, expected_artists
):
    kept, drops = apply_gates(
        candidates, _gates(artist_blocks=artist_blocks), _directives(), RankerContext()
    )
    assert [c.artist for c in kept] == expected_artists
    assert drops == {}


def test_a_blocked_latin_artist_under_a_colliding_romanization(colliding_romanization):
    """One block key per romanization: a candidate-blind index would drop every
    native reading alike, so the batch is the population that decides. Exact
    keys stay authoritative under ambiguity, but the block still catches the
    one native spelling it actually names when no other candidate contests it."""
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
    assert [c.artist for c in kept] == ["夏目", "奈津目"]
    assert drops == {"artist_block": 1}

    kept, drops = apply_gates(
        [_candidate(artist="夏目"), _candidate(artist="Ride")],
        _gates(artist_blocks={normalize_dedup_key("Natsume")}),
        _directives(),
        RankerContext(),
    )
    assert [c.artist for c in kept] == ["Ride"]
    assert drops == {"artist_block": 1}


def test_track_block_ignores_version_qualifiers():
    """The seed song's key is qualifier-stripped: a live take is the same track."""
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
    """The seed resolved to a native credit and the catalog returns the
    romanized one, so only the cross-script alias catches the same track."""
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


# -- exclude_genres --------------------------------------------------------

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


# -- profile avoid -----------------------------------------------------------

def test_profile_avoid_gates_out_the_rejected_genre():
    """A durable rejection in the profile's `avoid` excludes like a planner
    exclusion; nothing used to read what update_from_feedback wrote."""
    kept, drops = apply_gates(
        [
            _candidate(title="Rejected", genres=["pagode"]),
            _candidate(title="Unknown"),
            _candidate(title="Kept", genres=["samba"]),
        ],
        _gates(avoid=["pagode"]),
        _directives(),
        RankerContext(),
    )
    assert [c.title for c in kept] == ["Unknown", "Kept"]
    assert drops == {"avoid": 1}


def test_profile_avoid_gates_out_the_rejected_artist():
    """An avoid entry naming an artist drops that artist's tracks, whatever their genres."""
    kept, drops = apply_gates(
        [_candidate(artist="Sigur Rós!", genres=["post-rock"]), _candidate(artist="Ride")],
        _gates(avoid=["Sigur Ros"]),
        _directives(),
        RankerContext(),
    )
    assert [c.artist for c in kept] == ["Ride"]
    assert drops == {"avoid": 1}


# -- genres_wanted ---------------------------------------------------------

def test_exclusive_genre_gate_follows_the_evidence_trichotomy():
    """Proven overlap kept and marked, proven violation dropped, unverifiable
    kept and flagged."""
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
    """Also covers that seed-tag target_genres alone (no genres_wanted_active)
    are not explicit genre intent and mark nothing."""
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
    assert unknown.roles == []  # role assignment adds unverified_genre, not the gate
    assert drops == {}

    seed_candidate = _candidate(genres=["shoegaze"])
    seed_kept, _ = apply_gates(
        [seed_candidate], _gates(), _directives(target_genres=["shoegaze"]), RankerContext()
    )
    assert seed_kept == [seed_candidate]
    assert seed_candidate.roles == []


# -- countries -------------------------------------------------------------

@pytest.mark.parametrize(
    "genre_gate,target_countries,expected_kept_titles,expected_outside_roles,expected_drops",
    [
        pytest.param(
            ["BR"], ["BR"], ["Inside", "Unknown"], None, {"country_gate": 1},
            id="exclusive_country_gate_follows_the_evidence_trichotomy",
        ),
        pytest.param(
            None, ["BR"], ["Inside", "Outside", "Unknown"], [], {},
            id="non_exclusive_countries_only_mark_matches",
        ),
    ],
)
def test_country_gate(
    genre_gate, target_countries, expected_kept_titles, expected_outside_roles, expected_drops
):
    inside = _candidate(title="Inside", country="br" if genre_gate else "BR")
    outside = _candidate(title="Outside", country="US")
    unknown = _candidate(title="Unknown")

    kept, drops = apply_gates(
        [inside, outside, unknown],
        _gates(country_gate=genre_gate),
        _directives(target_countries=target_countries),
        RankerContext(),
    )

    assert [c.title for c in kept] == expected_kept_titles
    assert inside.roles == ["country_match(BR)"]
    if expected_outside_roles is not None:
        assert outside.roles == expected_outside_roles
    assert unknown.roles == (["unverified_country"] if genre_gate else [])
    assert drops == expected_drops


# -- novelty ---------------------------------------------------------------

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


# -- funnel + focus branch -------------------------------------------------

def test_focus_branch_still_applies_restriction_gates():
    """more_by_artist changes retrieval, not the restriction gates."""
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


# --- stem_jaccard order-independence ---
#
# Token equivalence is not transitive ('synth' stems both 'synthpop' and
# 'synthwave'), so the match count must be a true bipartite maximum and not a
# greedy pass that varies with hash order.


def _stem_jaccard_scores(a: list[str], b: list[str]) -> set[float]:
    """Every insertion order of both sets; a varying score is hash nondeterminism."""
    return {
        stem_jaccard(set(pa), set(pb))
        for pa in itertools.permutations(a)
        for pb in itertools.permutations(b)
    }


def test_non_transitive_stems_score_the_maximum_matching():
    # Both matches need 'synthpop'→'synth' and 'synth'→'synthwave'; greedy
    # could take 'synth'→'synth' first and strand 'synthpop'.
    assert stem_jaccard({"synth", "synthpop"}, {"synth", "synthwave"}) == 1.0


def test_random_small_sets_score_identically_across_insertion_orders():
    rng = random.Random(0)
    pool = (
        "synth", "synthpop", "synthwave", "metal", "metalcore", "death",
        "deathcore", "dream", "pop", "jazz", "fusion", "house", "deep",
    )
    for _ in range(200):
        a = rng.sample(pool, rng.randint(1, 3))
        b = rng.sample(pool, rng.randint(1, 3))
        assert len(_stem_jaccard_scores(a, b)) == 1


def test_fuzzy_genre_gate_examples_are_unchanged():
    # The gate's worked pairs, pinned so the matching cannot drift them.
    assert stem_jaccard(tokens_of("japanese metalcore"), tokens_of("metal")) == 0.5
    assert stem_jaccard(tokens_of("hard rock"), tokens_of("japanese rock")) == 1 / 3
    assert genres_overlap("japanese metal", "japanese metalcore")
    assert not genres_overlap("hard rock", "japanese rock")
