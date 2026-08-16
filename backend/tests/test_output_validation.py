"""§13 repair loop: id coercion, dedup, out-of-pool, hard invariants, k_deliver
truncation, role-templated backfill with re-applied invariants, counters, and
the fallback-only shortage sentence (OWNER-7/8 — English, parameterized)."""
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


def _artists(result) -> list[str]:
    return [pick.candidate.artist for pick in result.picks]


# --- step 0: coercion + empty justification ----------------------------------

def test_numeric_string_ids_coerce_and_garbage_drops():
    pool = _pool(3)
    result = repair_picks([_pick("2"), _pick("junk"), _pick(2.5), _pick(None)], pool, _gates(), 1)
    assert _artists(result) == ["Artist 2"]


def test_bool_ids_are_not_ids():
    result = repair_picks([_pick(True)], _pool(2), _gates(), 1)
    # True must not coerce to id 1; backfill covers the slot instead.
    assert result.counts["validation_backfill"] == 1
    assert _artists(result) == ["Artist 1"]


def test_empty_or_whitespace_justification_drops_the_pick():
    pool = _pool(2)
    result = repair_picks([_pick(2, "   "), {"id": 1}], pool, _gates(), 2)
    # Both picks dropped; backfill restores ranking order with templates.
    assert result.counts["validation_backfill"] == 2
    assert _artists(result) == ["Artist 1", "Artist 2"]
    assert all(pick.justification for pick in result.picks)


# --- steps 1-2: dedup + out-of-pool ------------------------------------------

def test_duplicate_ids_keep_the_first():
    result = repair_picks([_pick(1, "first"), _pick(1, "second"), _pick(2)], _pool(2), _gates(), 2)
    assert [p.justification for p in result.picks] == ["first", "fine"]


def test_out_of_pool_ids_drop():
    result = repair_picks([_pick(0), _pick(-3), _pick(99), _pick(3)], _pool(3), _gates(), 1)
    assert _artists(result) == ["Artist 3"]


# --- step 3: hard invariants (defense-in-depth) -------------------------------

def test_focus_mode_drops_picks_by_other_artists():
    focus = ResolvedArtist(query="Artist 2", resolved=True, canonical_name="Artist 2")
    result = repair_picks(
        [_pick(1), _pick(2)], _pool(2), _gates(focus_artist=focus), 1
    )
    assert _artists(result) == ["Artist 2"]


def test_seed_absence_invariants_drop_blocked_artist_and_track():
    from app.catalog.text_normalize import normalize_dedup_key, track_key

    pool = _pool(3)
    gates = _gates(
        artist_blocks={normalize_dedup_key("Artist 1")},
        track_blocks={track_key("Artist 2", "Song 2")},
    )
    result = repair_picks([_pick(1), _pick(2), _pick(3)], pool, gates, 3)
    assert _artists(result) == ["Artist 3"]
    assert result.counts["delivered"] == 1  # backfill also skips the violators


def test_exclusive_genre_gate_drops_proven_violators():
    pool = [
        _candidate("Artist 1", "Song 1", genres=["Britpop"]),
        _candidate("Artist 2", "Song 2", genres=["Death Metal"]),
    ]
    result = repair_picks(
        [_pick(1), _pick(2)], pool, _gates(genre_gate=["metal"]), 2
    )
    assert _artists(result) == ["Artist 2"]
    assert result.counts["delivered"] == 1  # backfill also skips the violator


def test_exclusive_country_gate_drops_proven_violators():
    pool = [
        _candidate("Artist 1", "Song 1", country="US"),
        _candidate("Artist 2", "Song 2", country="BR"),
    ]
    result = repair_picks(
        [_pick(1), _pick(2)], pool, _gates(country_gate=["BR"]), 2
    )
    assert _artists(result) == ["Artist 2"]
    assert result.counts["delivered"] == 1


def test_unverified_gate_fields_are_not_violations():
    # OWNER-3: no genre/country evidence means unverifiable, not violating.
    pool = [
        _candidate("Artist 1", "Song 1", roles=[UNVERIFIED_GENRE]),
        _candidate("Artist 2", "Song 2", genres=["Metal"], roles=[UNVERIFIED_COUNTRY]),
    ]
    gates = _gates(genre_gate=["metal"], country_gate=["BR"])
    result = repair_picks([_pick(1), _pick(2)], pool, gates, 2)
    assert _artists(result) == ["Artist 1", "Artist 2"]


# --- step 4: truncation -------------------------------------------------------

def test_k_deliver_is_min_of_five_and_limit():
    assert k_deliver_for(10) == 5
    assert k_deliver_for(3) == 3


def test_truncates_to_k_deliver():
    result = repair_picks([_pick(i) for i in range(1, 8)], _pool(8), _gates(), 10)
    assert _artists(result) == [f"Artist {i}" for i in range(1, 6)]
    result = repair_picks([_pick(i) for i in range(1, 8)], _pool(8), _gates(), 2)
    assert result.counts["delivered"] == 2


# --- step 5: backfill ----------------------------------------------------------

def test_backfill_follows_ranking_order_and_tags_the_role():
    pool = _pool(5)
    result = repair_picks([_pick(4)], pool, _gates(), 5)
    assert _artists(result) == ["Artist 4", "Artist 1", "Artist 2", "Artist 3", "Artist 5"]
    assert result.counts == {"validation_backfill": 4, "delivered": 5}
    assert VALIDATION_BACKFILL not in pool[3].roles  # the LLM's own pick is untagged
    assert all(VALIDATION_BACKFILL in pool[i].roles for i in (0, 1, 2, 4))


def test_backfill_reapplies_the_invariants():
    from app.catalog.text_normalize import normalize_dedup_key

    pool = _pool(3)
    gates = _gates(artist_blocks={normalize_dedup_key("Artist 2")})
    result = repair_picks([], pool, gates, 5)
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
        result = repair_picks([], [candidate], _gates(), 1)
        assert expected in result.picks[0].justification, roles


def test_genre_template_is_parameterized_from_candidate_metadata():
    candidate = _candidate(
        "Artist 1", "Song 1", genres=["Forró"], roles=[EXPLICIT_GENRE_MATCH]
    )
    result = repair_picks([], [candidate], _gates(), 1)
    assert "forró" in result.picks[0].justification


def test_unverified_templates_never_claim_the_field():
    candidate = _candidate("Artist 1", "Song 1", roles=[UNVERIFIED_GENRE])
    result = repair_picks([], [candidate], _gates(), 1)
    justification = result.picks[0].justification
    assert "could not verify" in justification
    assert len(justification) <= 180


def test_counters_are_ints():
    result = repair_picks([_pick(1)], _pool(2), _gates(), 5)
    assert set(result.counts) == {"validation_backfill", "delivered"}
    assert all(type(value) is int for value in result.counts.values())


# --- step 6: shortage sentence (fallback paths only) ---------------------------

def test_shortage_sentence_requires_both_conditions():
    assert shortage_sentence(delivered=2, ranked=2, k_deliver=5) is not None
    # ranked >= k_deliver: a short delivery alone (e.g. route limit > 5 or
    # invariant drops) must NOT claim scarcity — r1 blocker 5.
    assert shortage_sentence(delivered=3, ranked=12, k_deliver=5) is None
    assert shortage_sentence(delivered=5, ranked=12, k_deliver=5) is None
    assert shortage_sentence(delivered=4, ranked=4, k_deliver=4) is None


def test_shortage_sentence_is_english_and_parameterized():
    sentence = shortage_sentence(delivered=2, ranked=2, k_deliver=5)
    assert "Only 2 track(s)" in sentence
