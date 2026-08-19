"""§13 repair loop: id coercion, dedup, out-of-pool, hard invariants, k_deliver
truncation, role-templated backfill with re-applied invariants, counters, and
the fallback-only shortage sentence (OWNER-7/8 — English, parameterized)."""
import pytest

from app.catalog.alias_index import ArtistAliasIndex
from app.catalog.search.candidate import CandidateTrack
from app.catalog.text_normalize import normalize_dedup_key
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
from app.services.constraints import model
from app.services.constraints.model import Gates, ResolvedArtist
from app.services import output_validation
from app.services.output_validation import (
    k_deliver_for,
    repair_picks,
    shortage_sentence,
)


# Three spellings on one romanization, forced through the `_alias` seam for the
# reason given in tests/test_alias_index.py: which strings collide is
# pykakasi/pypinyin dictionary data, not behaviour of ours. Every other key
# keeps its own alias, so unrelated candidates in the same pool stay apart.
_COLLIDING_ARTISTS = {
    normalize_dedup_key(name): "natsume" for name in ("Natsume", "夏目", "奈津目")
}


class _CollidingArtistIndex(ArtistAliasIndex):
    _alias = staticmethod(lambda key: _COLLIDING_ARTISTS.get(key, key))


@pytest.fixture
def colliding_romanization(monkeypatch):
    """The focus index is built in output_validation, so that is the seam."""
    monkeypatch.setattr(output_validation, "ArtistAliasIndex", _CollidingArtistIndex)


@pytest.fixture
def colliding_block_romanization(monkeypatch):
    """The block indexes are built in constraints.model — the other seam."""
    monkeypatch.setattr(model, "ArtistAliasIndex", _CollidingArtistIndex)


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


def _repair(raw_picks, pool, gates, limit, batch=None):
    """`repair_picks` with the gated population defaulting to the pool itself.

    That is the shape of every case below except the ones about the two being
    different — in production the pool is the top-K slice of a wider batch, and
    the identity judgements have to stay bound to the wider one."""
    return repair_picks(
        raw_picks, pool, gates, limit, gate_batch=pool if batch is None else batch
    )


def _artists(result) -> list[str]:
    return [pick.candidate.artist for pick in result.picks]


# --- step 0: coercion + empty justification ----------------------------------

def test_numeric_string_ids_coerce_and_garbage_drops():
    pool = _pool(3)
    result = _repair([_pick("2"), _pick("junk"), _pick(2.5), _pick(None)], pool, _gates(), 1)
    assert _artists(result) == ["Artist 2"]


def test_bool_ids_are_not_ids():
    result = _repair([_pick(True)], _pool(2), _gates(), 1)
    # True must not coerce to id 1; backfill covers the slot instead.
    assert result.counts["validation_backfill"] == 1
    assert _artists(result) == ["Artist 1"]


def test_empty_or_whitespace_justification_drops_the_pick():
    pool = _pool(2)
    result = _repair([_pick(2, "   "), {"id": 1}], pool, _gates(), 2)
    # Both picks dropped; backfill restores ranking order with templates.
    assert result.counts["validation_backfill"] == 2
    assert _artists(result) == ["Artist 1", "Artist 2"]
    assert all(pick.justification for pick in result.picks)


# --- steps 1-2: dedup + out-of-pool ------------------------------------------

def test_duplicate_ids_keep_the_first():
    result = _repair([_pick(1, "first"), _pick(1, "second"), _pick(2)], _pool(2), _gates(), 2)
    assert [p.justification for p in result.picks] == ["first", "fine"]


def test_out_of_pool_ids_drop():
    result = _repair([_pick(0), _pick(-3), _pick(99), _pick(3)], _pool(3), _gates(), 1)
    assert _artists(result) == ["Artist 3"]


# --- step 3: hard invariants (defense-in-depth) -------------------------------

def test_focus_mode_drops_picks_by_other_artists():
    focus = ResolvedArtist(query="Artist 2", resolved=True, canonical_name="Artist 2")
    result = _repair(
        [_pick(1), _pick(2)], _pool(2), _gates(focus_artist=focus), 1
    )
    assert _artists(result) == ["Artist 2"]


def test_focus_mode_cross_script_match_is_kept():
    # Real bug case: MB's canonical name is native-script, the catalog's own
    # credit (already primary-credit-projected by catalog_verifier) is
    # romanized. Same artist, different script — must not be dropped.
    focus = ResolvedArtist(
        query="Tokyo Tefutefu", resolved=True, canonical_name="TOKYOてふてふ"
    )
    pool = [_candidate("Tokyo Tefutefu", "Misery")]
    result = _repair([_pick(1)], pool, _gates(focus_artist=focus), 1)
    assert _artists(result) == ["Tokyo Tefutefu"]


def test_focus_mode_distinct_cjk_artist_still_drops():
    # A genuinely different artist in a different script must not be waved
    # through by the loose fallback.
    focus = ResolvedArtist(query="夏目", resolved=True, canonical_name="夏目")
    pool = [_candidate("Yonezu Kenshi", "Lemon")]
    result = _repair([_pick(1)], pool, _gates(focus_artist=focus), 1)
    assert result.counts["delivered"] == 0


def test_focus_mode_contested_romanization_identifies_neither_candidate(
    colliding_romanization,
):
    # Two distinct native artists both romanize onto the focus's Latin name.
    # Pairwise, each looks like the focus's other-script spelling; judged
    # against the pool, the romanization names neither, so only the exact
    # spelling survives the focus invariant.
    focus = ResolvedArtist(query="Natsume", resolved=True, canonical_name="Natsume")
    pool = [
        _candidate("Natsume", "Song 1"),
        _candidate("夏目", "Song 2"),
        _candidate("奈津目", "Song 3"),
    ]
    result = _repair(
        [_pick(1), _pick(2), _pick(3)], pool, _gates(focus_artist=focus), 3
    )
    assert _artists(result) == ["Natsume"]
    assert result.counts["delivered"] == 1  # backfill also skips the contested rows


def test_focus_mode_uncontested_romanization_still_identifies_the_focus(
    colliding_romanization,
):
    # Same seam, one native only: nothing contests the romanization, so the
    # cross-script credit is still the focus artist.
    focus = ResolvedArtist(query="Natsume", resolved=True, canonical_name="Natsume")
    pool = [_candidate("Natsume", "Song 1"), _candidate("夏目", "Song 2")]
    result = _repair([_pick(1), _pick(2)], pool, _gates(focus_artist=focus), 2)
    assert _artists(result) == ["Natsume", "夏目"]


def test_focus_mode_latin_only_mismatch_still_drops():
    focus = ResolvedArtist(query="Artist 2", resolved=True, canonical_name="Artist 2")
    pool = [_candidate("Artist 1", "Song 1")]
    result = _repair([_pick(1)], pool, _gates(focus_artist=focus), 1)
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


def test_seed_absence_invariant_is_cross_script():
    """Same defense-in-depth, one script apart: the seed song was blocked under
    MB's native-script credit and the responder picked the romanized row."""
    from app.catalog.text_normalize import track_key

    pool = [
        _candidate("Tokyo Tefutefu", "Misery"),
        _candidate("Artist 2", "Song 2"),
    ]
    gates = _gates(track_blocks={track_key("TOKYOてふてふ", "Misery")})
    result = _repair([_pick(1), _pick(2)], pool, gates, 2)
    assert _artists(result) == ["Artist 2"]
    assert result.counts["delivered"] == 1  # backfill also skips the violator


def test_invariants_are_judged_against_the_gated_batch_not_the_pool(
    colliding_block_romanization,
):
    """The pool is only the top-K slice of the batch the gates judged, and
    narrowing a population can UN-contest a romanization: alone, 夏目 looks like
    the blocked Latin key's other-script spelling, while against the whole batch
    a second native contests it and the block confers no identity. The gates
    deliberately passed this candidate, so repair must not drop it."""
    survivor = _candidate("夏目", "Song 1")
    batch = [survivor, _candidate("奈津目", "Song 2")]
    gates = _gates(artist_blocks={normalize_dedup_key("Natsume")})

    # Not vacuous: the two populations really do disagree about this candidate.
    assert _repair([_pick(1)], [survivor], gates, 1).counts["delivered"] == 0

    result = _repair([_pick(1)], [survivor], gates, 1, batch=batch)
    assert _artists(result) == ["夏目"]


def test_exclusive_genre_gate_drops_proven_violators():
    pool = [
        _candidate("Artist 1", "Song 1", genres=["Britpop"]),
        _candidate("Artist 2", "Song 2", genres=["Death Metal"]),
    ]
    result = _repair(
        [_pick(1), _pick(2)], pool, _gates(genre_gate=["metal"]), 2
    )
    assert _artists(result) == ["Artist 2"]
    assert result.counts["delivered"] == 1  # backfill also skips the violator


def test_exclusive_country_gate_drops_proven_violators():
    pool = [
        _candidate("Artist 1", "Song 1", country="US"),
        _candidate("Artist 2", "Song 2", country="BR"),
    ]
    result = _repair(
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
    result = _repair([_pick(1), _pick(2)], pool, gates, 2)
    assert _artists(result) == ["Artist 1", "Artist 2"]


# --- step 4: truncation -------------------------------------------------------

def test_k_deliver_is_min_of_five_and_limit():
    assert k_deliver_for(10) == 5
    assert k_deliver_for(3) == 3


def test_truncates_to_k_deliver():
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
        result = _repair([], [candidate], _gates(), 1)
        assert expected in result.picks[0].justification, roles


def test_genre_template_is_parameterized_from_candidate_metadata():
    candidate = _candidate(
        "Artist 1", "Song 1", genres=["Forró"], roles=[EXPLICIT_GENRE_MATCH]
    )
    result = _repair([], [candidate], _gates(), 1)
    assert "forró" in result.picks[0].justification


def test_unverified_templates_never_claim_the_field():
    candidate = _candidate("Artist 1", "Song 1", roles=[UNVERIFIED_GENRE])
    result = _repair([], [candidate], _gates(), 1)
    justification = result.picks[0].justification
    assert "could not verify" in justification
    assert len(justification) <= 180


def test_counters_are_ints():
    result = _repair([_pick(1)], _pool(2), _gates(), 5)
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
