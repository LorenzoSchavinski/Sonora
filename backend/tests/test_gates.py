"""Hard gates (spec §5.2 track blocks, §5.4 artist blocks, §5.5 exclusions,
§5.6/§5.7 evidence-based exclusive gates, §5.8 novelty). Pure functions over
hand-built candidates — no catalog, no DB."""
from app.catalog.search.candidate import CandidateTrack
from app.catalog.text_normalize import track_key
from app.services.constraints.model import (
    Gates,
    RankerContext,
    RankerDirectives,
    ResolvedArtist,
)
from app.services.gates import apply_gates, genre_vector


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
