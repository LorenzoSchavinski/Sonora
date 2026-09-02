"""The repair loop: id coercion, dedup, out-of-pool, hard invariants, k_deliver
truncation, role-templated backfill with re-applied invariants, counters, the
fallback-only shortage sentence, and the candidate-role vocabulary round-trip."""
import pytest

from app.catalog.search.candidate import CandidateTrack
from app.services.candidate_roles import (
    EXPLICIT_GENRE_MATCH,
    MORE_BY_ARTIST,
    NOVELTY_CANDIDATE,
    UNVERIFIED_COUNTRY,
    UNVERIFIED_GENRE,
    VALIDATION_BACKFILL,
    country_match,
    seed_neighbor,
)
from app.services.constraints.model import Gates, ResolvedArtist
from app.services import output_validation
from app.services.output_validation import (
    k_deliver_for,
    repair_picks,
    shortage_sentence,
)


def _candidate(artist: str, title: str, **overrides) -> CandidateTrack:
    values = dict(source="deezer", source_id=f"{artist}:{title}", title=title, artist=artist)
    values.update(overrides)
    return CandidateTrack(**values)


def _pool(n: int) -> list[CandidateTrack]:
    return [_candidate(f"Artist {i}", f"Song {i}") for i in range(1, n + 1)]


def _gates(**overrides) -> Gates:
    values = dict(
        artist_blocks=set(),
        track_blocks=set(),
        focus_artist=None,
        exclude_genres=[],
        genre_gate=None,
        country_gate=None,
    )
    values.update(overrides)
    return Gates(**values)


def _pick(pick_id, justification="fine"):
    return {"id": pick_id, "justification": justification}


def _repair(raw_picks, pool, gates, limit, batch=None, resolved_seed_labels=()):
    """`repair_picks` with the gated population defaulting to the pool itself,
    which is the shape of every case except the ones about the two differing."""
    return repair_picks(
        raw_picks,
        pool,
        gates,
        limit,
        gate_batch=pool if batch is None else batch,
        resolved_seed_labels=resolved_seed_labels,
    )


def _artists(result) -> list[str]:
    return [pick.candidate.artist for pick in result.picks]


# --- step 0: coercion + empty justification ----------------------------------

@pytest.mark.parametrize(
    "picks,pool_size,limit,check",
    [
        pytest.param(
            [_pick("2"), _pick("junk"), _pick(2.5), _pick(None)], 3, 1,
            lambda r: _artists(r) == ["Artist 2"],
            id="numeric_string_coerces_garbage_drops",
        ),
        pytest.param(
            [_pick(True)], 2, 1,
            # True must not coerce to id 1; backfill covers the slot instead.
            lambda r: r.counts["validation_backfill"] == 1 and _artists(r) == ["Artist 1"],
            id="bool_ids_are_not_ids",
        ),
        pytest.param(
            [_pick(1, "first"), _pick(1, "second"), _pick(2)], 2, 2,
            lambda r: [p.justification for p in r.picks] == ["first", "fine"],
            id="duplicate_ids_keep_the_first",
        ),
        pytest.param(
            [_pick(0), _pick(-3), _pick(99), _pick(3)], 3, 1,
            lambda r: _artists(r) == ["Artist 3"],
            id="out_of_pool_ids_drop",
        ),
    ],
)
def test_id_coercion_dedup_and_pool_bounds(picks, pool_size, limit, check):
    result = _repair(picks, _pool(pool_size), _gates(), limit)
    assert check(result)


def test_empty_or_whitespace_justification_drops_the_pick():
    pool = _pool(2)
    result = _repair([_pick(2, "   "), {"id": 1}], pool, _gates(), 2)
    # Both picks dropped; backfill restores ranking order with templates.
    assert result.counts["validation_backfill"] == 2
    assert _artists(result) == ["Artist 1", "Artist 2"]
    assert all(pick.justification for pick in result.picks)


# --- step 3: hard invariants (defense-in-depth) -------------------------------

def test_focus_mode_drops_other_artists_but_keeps_the_cross_script_match():
    focus = ResolvedArtist(query="Artist 2", resolved=True, canonical_name="Artist 2")
    result = _repair(
        [_pick(1), _pick(2)], _pool(2), _gates(focus_artist=focus), 1
    )
    assert _artists(result) == ["Artist 2"]

    # MB's canonical name is native-script while the catalog credit is
    # romanized: same artist, different script, so it must not be dropped.
    cross_script_focus = ResolvedArtist(
        query="Tokyo Tefutefu", resolved=True, canonical_name="TOKYOてふてふ"
    )
    pool = [_candidate("Tokyo Tefutefu", "Misery")]
    result = _repair([_pick(1)], pool, _gates(focus_artist=cross_script_focus), 1)
    assert _artists(result) == ["Tokyo Tefutefu"]

    # A genuinely different artist in a different script must not be waved
    # through by the loose fallback.
    distinct_focus = ResolvedArtist(query="夏目", resolved=True, canonical_name="夏目")
    distinct_pool = [_candidate("Yonezu Kenshi", "Lemon")]
    result = _repair([_pick(1)], distinct_pool, _gates(focus_artist=distinct_focus), 1)
    assert result.counts["delivered"] == 0


def test_seed_absence_invariants_drop_blocked_artist_and_track():
    from app.catalog.text_normalize import normalize_dedup_key, track_key

    pool = _pool(3)
    gates = _gates(
        artist_blocks={normalize_dedup_key("Artist 1")},
        track_blocks={track_key("Artist 2", "Song 2")},
    )
    result = _repair([_pick(1), _pick(2), _pick(3)], pool, gates, 3)
    assert _artists(result) == ["Artist 3"]
    assert result.counts["delivered"] == 1  # backfill also skips the violators

    # The seed song was blocked under MB's native-script credit and the
    # responder picked the romanized row.
    cross_script_pool = [
        _candidate("Tokyo Tefutefu", "Misery"),
        _candidate("Artist 2", "Song 2"),
    ]
    cross_script_gates = _gates(track_blocks={track_key("TOKYOてふてふ", "Misery")})
    result = _repair([_pick(1), _pick(2)], cross_script_pool, cross_script_gates, 2)
    assert _artists(result) == ["Artist 2"]
    assert result.counts["delivered"] == 1  # backfill also skips the violator


@pytest.mark.parametrize(
    "pool,gates_kwargs,expected_artists,expected_delivered",
    [
        pytest.param(
            [
                _candidate("Artist 1", "Song 1", genres=["Britpop"]),
                _candidate("Artist 2", "Song 2", genres=["Death Metal"]),
            ],
            dict(genre_gate=["metal"]),
            ["Artist 2"], 1,
            id="exclusive_genre_gate_drops_violator",
        ),
        pytest.param(
            [
                _candidate("Artist 1", "Song 1", country="US"),
                _candidate("Artist 2", "Song 2", country="BR"),
            ],
            dict(country_gate=["BR"]),
            ["Artist 2"], 1,
            id="exclusive_country_gate_drops_violator",
        ),
        pytest.param(
            [
                _candidate("Artist 1", "Song 1", roles=[UNVERIFIED_GENRE]),
                _candidate(
                    "Artist 2", "Song 2", genres=["Metal"], roles=[UNVERIFIED_COUNTRY]
                ),
            ],
            dict(genre_gate=["metal"], country_gate=["BR"]),
            # No genre or country evidence means unverifiable, not violating.
            ["Artist 1", "Artist 2"], None,
            id="unverified_fields_are_not_violations",
        ),
    ],
)
def test_gate_violations_vs_unverified_fields(
    pool, gates_kwargs, expected_artists, expected_delivered
):
    picks = [_pick(i) for i in range(1, len(pool) + 1)]
    result = _repair(picks, pool, _gates(**gates_kwargs), len(pool))
    assert _artists(result) == expected_artists
    if expected_delivered is not None:
        assert result.counts["delivered"] == expected_delivered


# --- step 4: truncation -------------------------------------------------------

def test_k_deliver_bounds_and_repair_truncates_to_it():
    assert k_deliver_for(10) == 5
    assert k_deliver_for(3) == 3
    result = _repair([_pick(i) for i in range(1, 8)], _pool(8), _gates(), 10)
    assert _artists(result) == [f"Artist {i}" for i in range(1, 6)]
    result = _repair([_pick(i) for i in range(1, 8)], _pool(8), _gates(), 2)
    assert result.counts["delivered"] == 2


# --- step 5: backfill ----------------------------------------------------------

def test_backfill_follows_ranking_order_and_tags_the_role():
    pool = _pool(5)
    result = _repair([_pick(4)], pool, _gates(), 5)
    assert _artists(result) == ["Artist 4", "Artist 1", "Artist 2", "Artist 3", "Artist 5"]
    assert result.counts == {"validation_backfill": 4, "delivered": 5}
    assert VALIDATION_BACKFILL not in pool[3].roles  # the LLM's own pick is untagged
    assert all(VALIDATION_BACKFILL in pool[i].roles for i in (0, 1, 2, 4))


def test_backfill_reapplies_the_invariants():
    from app.catalog.text_normalize import normalize_dedup_key

    pool = _pool(3)
    gates = _gates(artist_blocks={normalize_dedup_key("Artist 2")})
    result = _repair([], pool, gates, 5)
    assert _artists(result) == ["Artist 1", "Artist 3"]
    assert result.counts == {"validation_backfill": 2, "delivered": 2}


def test_backfill_template_precedence_table():
    cases = [
        # more_by_artist wins over everything stamped alongside it.
        ([MORE_BY_ARTIST, EXPLICIT_GENRE_MATCH], "One more from Artist 1's catalog"),
        ([seed_neighbor("Daft Punk"), EXPLICIT_GENRE_MATCH], "Close in style to Daft Punk"),
        ([EXPLICIT_GENRE_MATCH, country_match("BR")], "Matches the "),
        ([country_match("BR"), NOVELTY_CANDIDATE], "By an artist from BR"),
        ([NOVELTY_CANDIDATE, UNVERIFIED_GENRE], "outside your usual listening"),
        ([UNVERIFIED_GENRE], "could not verify its genre"),
        ([UNVERIFIED_COUNTRY], "could not verify its country"),
        ([], "Among the top-ranked tracks"),
    ]
    for roles, expected in cases:
        candidate = _candidate("Artist 1", "Song 1", genres=["Shoegaze"], roles=list(roles))
        resolved_seed_labels = ("Daft Punk",) if seed_neighbor("Daft Punk") in roles else ()
        result = _repair(
            [], [candidate], _gates(), 1, resolved_seed_labels=resolved_seed_labels
        )
        assert expected in result.picks[0].justification, roles


def test_nonexclusive_genre_backfill_names_matched_term():
    """The template uses the ranker target rather than genres[0], so a jazz
    request does not read as another genre's direction."""
    candidate = _candidate(
        "Artist 1",
        "Song 1",
        genres=["Experimental Rock", "Jazz Fusion"],
        roles=[EXPLICIT_GENRE_MATCH],
    )
    result = output_validation.repair_picks(
        [],
        [candidate],
        _gates(),
        1,
        gate_batch=[candidate],
        genre_targets=["Jazz"],
    )
    justification = result.picks[0].justification
    assert "jazz fusion" in justification
    assert "experimental rock" not in justification


# --- step 6: shortage sentence (fallback paths only) ---------------------------

def test_shortage_sentence_requires_both_conditions_and_reads_in_english():
    sentence = shortage_sentence(delivered=2, ranked=2, k_deliver=5)
    assert sentence is not None
    assert "Only 2 track(s)" in sentence
    # With ranked >= k_deliver a short delivery alone must not claim scarcity.
    assert shortage_sentence(delivered=3, ranked=12, k_deliver=5) is None
    assert shortage_sentence(delivered=5, ranked=12, k_deliver=5) is None
    assert shortage_sentence(delivered=4, ranked=4, k_deliver=4) is None


# --- candidate-role vocabulary (formerly delivery/test_candidate_roles.py) -----

def test_candidate_role_parsers_round_trip():
    from app.services import candidate_roles

    role = candidate_roles.country_match("BR")
    assert role == "country_match(BR)"
    assert candidate_roles.parse_country_match(role) == "BR"

    seed_role = candidate_roles.seed_neighbor("Sigur Rós (band)")
    assert seed_role == "seed_neighbor(seed=Sigur Rós (band))"
    assert candidate_roles.parse_seed_neighbor(seed_role) == "Sigur Rós (band)"

    assert candidate_roles.parse_country_match("explicit_genre_match") is None
    assert candidate_roles.parse_country_match(seed_role) is None
    assert candidate_roles.parse_seed_neighbor(role) is None
    assert candidate_roles.parse_seed_neighbor("novelty_candidate") is None
