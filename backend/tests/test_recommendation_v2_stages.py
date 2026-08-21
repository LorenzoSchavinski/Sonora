"""v2 branch wiring, spec §2 stage order: verify → seen filter (§10, from the
builder's blocklist, no second DB read) → enrich → gates → rank → K_POOL slice,
plus the §15 funnel counters and the legacy branch staying on its own stages.
"""
import pytest

from app.catalog.alias_index import TrackAliasIndex
from app.catalog.search.candidate import CandidateTrack
from app.catalog.text_normalize import normalize_dedup_key, track_key
from app.models.profile import UserProfile
from app.services import recommendation_service
from app.services.catalog_verifier import VerificationBatch, VerificationCounts
from app.services.candidate_roles import MORE_BY_ARTIST, seed_neighbor
from app.services.constraints.model import (
    ConstraintSet,
    Gates,
    GroundingContext,
    ProposerDirectives,
    RankerContext,
    RankerDirectives,
    ResolvedArtist,
    ResolvedSong,
)
from app.services.memory_service import MemoryService
from app.services.planner import PlanDecision
from app.services.proposer import ProposalBatch, ProposedTrack

SESSION = "v2-stages"
BLOCKED = ("Seen Artist", "Seen Song")
GATED = "Gated Artist"


def _candidate(artist: str, title: str) -> CandidateTrack:
    return CandidateTrack(
        source="deezer", source_id=f"{artist}:{title}", title=title, artist=artist
    )


def _constraints(blocklist: set[tuple[str, str]]) -> ConstraintSet:
    return ConstraintSet(
        grounding=GroundingContext(seed_artists=[], seed_songs=[], hints=[]),
        gates=Gates(
            artist_blocks=set(),
            track_blocks=set(),
            focus_artist=None,
            exclude_genres=[],
            genre_gate=None,
            country_gate=None,
        ),
        ranker=RankerDirectives(
            target_genres=[],
            target_countries=[],
            novelty=False,
            fresh=False,
            exclusive_genres=False,
            exclusive_countries=False,
            exclude_genres_active=False,
            profile_neutral=True,
        ),
        ranker_context=RankerContext(),
        proposer=ProposerDirectives(
            active_blocklist=blocklist,
            profile_grounded_only=False,
            novelty_instruction=False,
            fresh_instruction=False,
        ),
    )


class _FakeRankerV2:
    """Stands in for the ranker_v2 module: K_POOL=2 so the slice is exercised
    with a small candidate set; rank returns its input unreordered."""

    K_POOL = 2

    def __init__(self, calls: list[str]):
        self._calls = calls
        self.received: tuple | None = None

    def rank(self, candidates, directives, context, focus_artist, current_year):
        self._calls.append("rank")
        self.received = (list(candidates), directives, context, focus_artist, current_year)
        return list(candidates)


class _V2Run:
    """One faked v2 request: every stage is a hand-rolled fake appending to
    `calls` and capturing what it received, so order and data flow are both
    assertable. 5 proposals verify; 1 is blocklisted, 1 gate-dropped, 3 ranked,
    2 slip under K_POOL."""

    def __init__(self, monkeypatch):
        self.calls: list[str] = []
        self.enrich_saw: list[CandidateTrack] = []
        self.responder_saw: list[CandidateTrack] = []
        self.responder_gate_batch: list[CandidateTrack] = []
        self.responder_funnel: dict[str, int] = {}
        self.blocklist_reads: list[str] = []
        self.ranker = _FakeRankerV2(self.calls)
        verified = [
            _candidate(*BLOCKED),
            _candidate(GATED, "Gated Song"),
            _candidate("Kept A", "Song A"),
            _candidate("Kept B", "Song B"),
            _candidate("Kept C", "Song C"),
        ]
        proposals = [ProposedTrack(artist=c.artist, title=c.title) for c in verified]

        async def propose(_plan, _constraints, record=None):
            return ProposalBatch(
                tracks=proposals,
                raw_count=len(proposals),
                blocklisted=0,
                malformed=0,
            )

        async def verify(_proposals, _providers, *, per_name_limit, record=None):
            self.calls.append("verify")
            return VerificationBatch(
                candidates=verified,
                counts=VerificationCounts(strict_resolved=len(verified)),
            )

        async def enrich(candidates, _db, _record=None):
            self.calls.append("enrich")
            self.enrich_saw.extend(candidates)

        def gates(candidates, _gates, _directives, _context):
            self.calls.append("gates")
            kept = [c for c in candidates if c.artist != GATED]
            return kept, {"artist_block": len(candidates) - len(kept)}

        async def respond_v2(
            _message, _plan, _constraints, pool, _limit, *, gate_batch, record
        ):
            self.calls.append("respond")
            self.responder_saw.extend(pool)
            self.responder_gate_batch = list(gate_batch)
            self.responder_funnel = dict(record.funnel)
            return recommendation_service._V2Response(
                picks=[], summary="resumo", counts={"delivered": 0}
            )

        async def blocklist_read(_self, session_id):
            self.blocklist_reads.append(session_id)
            return set()

        monkeypatch.setattr(recommendation_service, "propose_tracks", propose)
        monkeypatch.setattr(recommendation_service, "verify_proposals", verify)
        monkeypatch.setattr(recommendation_service, "enrich_candidates", enrich)
        monkeypatch.setattr(recommendation_service, "apply_gates", gates)
        monkeypatch.setattr(recommendation_service, "ranker_v2", self.ranker)
        # The v2 responder seam (§13): tests patch the module-level _respond_v2;
        # the legacy branch keeps _ask_llm (see the legacy test below).
        monkeypatch.setattr(recommendation_service, "_respond_v2", respond_v2)
        monkeypatch.setattr(MemoryService, "active_blocklist", blocklist_read)

    async def execute(self, db) -> dict:
        profile = UserProfile(session_id=SESSION, profile_text="likes rock")
        db.add(profile)
        await db.flush()
        return await recommendation_service.generate_recommendations(
            profile,
            "recommend something",
            5,
            SESSION,
            db,
            plan=PlanDecision(),
            constraints=_constraints({track_key(*BLOCKED)}),
        )


def test_seen_filter_drops_a_track_credited_in_the_other_script():
    """§10 keys are stored exactly as the delivering provider spelled them, so
    a later provider offering the same track natively would slip through an
    exact-only comparison."""
    kept, dropped = recommendation_service._filter_blocked(
        [_candidate("TOKYOてふてふ", "Misery"), _candidate("TOKYOてふてふ", "Another Song")],
        {track_key("Tokyo Tefutefu", "Misery")},
    )
    assert [c.title for c in kept] == ["Another Song"]
    assert dropped == 1


# Three artist spellings on one romanization, forced through the `_alias` seam
# for the reason given in tests/test_alias_index.py: which strings collide is
# pykakasi/pypinyin dictionary data, not behaviour of ours. Titles keep their
# own alias, so a pair is contested only when both halves are.
_COLLIDING_ARTISTS = {
    normalize_dedup_key(name): "natsume" for name in ("Natsume", "夏目", "奈津目")
}


class _CollidingTrackIndex(TrackAliasIndex):
    _alias = staticmethod(
        lambda key: (_COLLIDING_ARTISTS.get(key[0], key[0]), key[1])
    )


@pytest.fixture
def colliding_romanization(monkeypatch):
    monkeypatch.setattr(recommendation_service, "TrackAliasIndex", _CollidingTrackIndex)


def test_one_seen_row_does_not_drop_two_candidates_that_read_alike(
    colliding_romanization,
):
    """§10's keys hold one spelling per romanization however many candidates
    arrive, so a batch-blind index gave each native a one-member bucket and
    dropped both — a track the listener has never seen, erased."""
    kept, dropped = recommendation_service._filter_blocked(
        [
            _candidate("Natsume", "Misery"),
            _candidate("夏目", "Misery"),
            _candidate("奈津目", "Misery"),
        ],
        {track_key("Natsume", "Misery")},
    )
    # Only the exact spelling: exact keys stay authoritative under ambiguity.
    assert [c.artist for c in kept] == ["夏目", "奈津目"]
    assert dropped == 1


def test_a_seen_row_still_drops_the_one_candidate_it_names(colliding_romanization):
    kept, dropped = recommendation_service._filter_blocked(
        [_candidate("夏目", "Misery"), _candidate("夏目", "Another Song")],
        {track_key("Natsume", "Misery")},
    )
    assert [c.title for c in kept] == ["Another Song"]
    assert dropped == 1


async def test_v2_stages_run_in_spec_order(db, monkeypatch):
    run = _V2Run(monkeypatch)
    await run.execute(db)
    assert run.calls == ["verify", "enrich", "gates", "rank", "respond"]


async def test_v2_seen_filter_uses_builder_blocklist_before_enrichment(db, monkeypatch):
    run = _V2Run(monkeypatch)
    await run.execute(db)
    # The blocked track never reached enrichment, and the v2 branch performed
    # zero MemoryService.active_blocklist reads — the builder's copy is reused.
    assert BLOCKED[0] not in {c.artist for c in run.enrich_saw}
    assert len(run.enrich_saw) == 4
    assert run.blocklist_reads == []


async def test_v2_gated_survivors_reach_ranker_and_k_pool_slices(db, monkeypatch):
    run = _V2Run(monkeypatch)
    await run.execute(db)
    ranked_input = run.ranker.received[0]
    assert [c.artist for c in ranked_input] == ["Kept A", "Kept B", "Kept C"]
    assert run.ranker.received[3] is None  # focus_artist from constraints.gates
    assert run.ranker.received[4] >= 2026  # current_year computed at call time
    assert [c.artist for c in run.responder_saw] == ["Kept A", "Kept B"]
    # §13 re-asserts the gates, so it travels with the population they judged —
    # the pre-gate batch, gate drop included, not the delivered slice.
    assert [c.artist for c in run.responder_gate_batch] == [
        GATED, "Kept A", "Kept B", "Kept C"
    ]


async def test_v2_funnel_counters(db, monkeypatch):
    run = _V2Run(monkeypatch)
    result = await run.execute(db)
    counts = result["verification_counts"]
    assert counts["proposed"] == 5
    assert counts["strict_resolved"] == 5
    assert counts["post_seen_filter"] == 4
    assert counts["gate_artist_block"] == 1
    assert counts["post_gates"] == 3
    assert counts["ranked"] == 3  # full ranked list, before the K_POOL slice
    assert counts["delivered"] == 0  # responder-stage counters folded in


async def test_v2_three_ranked_candidates_reach_responder_as_shortage_band(db, monkeypatch):
    """The 3-candidate fixture lands in the §12 1-4 band on purpose: the seam
    receives ranked=3, and the band behavior itself (mandatory shortage facts,
    never padding) is covered by test_shortage_policy.py over the real
    _respond_v2."""
    run = _V2Run(monkeypatch)
    await run.execute(db)
    assert run.responder_funnel["ranked"] == 3
    assert 1 <= run.responder_funnel["ranked"] < 5


async def test_legacy_branch_keeps_its_own_stages(db, monkeypatch):
    """No plan/constraints: the blocklist is read from memory exactly once and
    the legacy dedup + ranker run; no v2 stage is touched."""
    calls: list[str] = []
    candidates = [_candidate("Legacy Artist", "Legacy Song")]

    async def queries(_llm, _message, _profile, _features, _labels):
        return ["legacy query"]

    async def fan_out(_queries):
        return list(candidates), {"deezer": 1}

    def dedup(cands, _preferred):
        calls.append("dedup")
        return list(cands)

    async def legacy_enrich(_cands):
        calls.append("legacy_enrich")

    def legacy_rank(cands, _features):
        calls.append("legacy_rank")
        return list(cands)

    async def ask_llm(_llm, _profile, _message, top_ranked, _limit, _features):
        calls.append("respond")
        return [], "resumo"

    async def blocklist_read(_self, session_id):
        calls.append("blocklist_read")
        return set()

    async def v2_stage(*_args, **_kwargs):
        raise AssertionError("v2 stage must not run on the legacy branch")

    monkeypatch.setattr(recommendation_service, "_generate_queries", queries)
    monkeypatch.setattr(recommendation_service, "_fan_out_searches", fan_out)
    monkeypatch.setattr(recommendation_service, "dedup_and_merge", dedup)
    monkeypatch.setattr(recommendation_service, "_enrich_candidates", legacy_enrich)
    monkeypatch.setattr(recommendation_service, "rank_candidates", legacy_rank)
    monkeypatch.setattr(recommendation_service, "_ask_llm", ask_llm)
    monkeypatch.setattr(recommendation_service, "get_llm_provider", lambda: None)
    monkeypatch.setattr(recommendation_service, "enrich_candidates", v2_stage)
    monkeypatch.setattr(recommendation_service, "apply_gates", v2_stage)
    monkeypatch.setattr(MemoryService, "active_blocklist", blocklist_read)

    profile = UserProfile(session_id="legacy-stages", profile_text="likes rock")
    db.add(profile)
    await db.flush()
    result = await recommendation_service.generate_recommendations(
        profile, "recommend something", 5, "legacy-stages", db
    )

    assert calls == ["blocklist_read", "dedup", "legacy_enrich", "legacy_rank", "respond"]
    assert result["verification_counts"] is None
    assert [item["artist"] for item in result["items"]] == ["Legacy Artist"]


# --- §13 role stamping in the wiring (D5): seed_neighbor / more_by_artist ----


def _seeded_constraints(seed_artists=(), seed_songs=(), focus=None) -> ConstraintSet:
    constraints = _constraints(set())
    constraints.grounding.seed_artists = list(seed_artists)
    constraints.grounding.seed_songs = list(seed_songs)
    constraints.gates.focus_artist = focus
    return constraints


def test_stamp_focus_branch_marks_every_candidate_more_by_artist():
    focus = ResolvedArtist(query="Björk", resolved=True, canonical_name="Björk")
    candidates = [_candidate("Björk", "Jóga"), _candidate("Björk", "Hyperballad")]
    recommendation_service._stamp_responder_roles(
        candidates, _seeded_constraints(focus=focus)
    )
    assert all(MORE_BY_ARTIST in c.roles for c in candidates)


def test_stamp_seed_neighbor_per_seed_by_genre_overlap():
    seed_a = ResolvedArtist(
        query="Daft Punk", resolved=True, canonical_name="Daft Punk",
        genres=["french house"],
    )
    seed_b = ResolvedArtist(
        query="Slayer", resolved=True, canonical_name="Slayer",
        genres=["thrash metal"],
    )
    housey = _candidate("Justice", "D.A.N.C.E.")
    housey.genres = ["house"]
    metallic = _candidate("Kreator", "Pleasure to Kill")
    metallic.tags = ["thrash metal"]
    recommendation_service._stamp_responder_roles(
        [housey, metallic], _seeded_constraints(seed_artists=[seed_a, seed_b])
    )
    assert housey.roles == [seed_neighbor("Daft Punk")]
    assert metallic.roles == [seed_neighbor("Slayer")]


def test_stamp_union_fallback_when_no_seed_matches():
    """A candidate overlapping no seed still carries the seed context — the
    union form keeps it visible to the responder (S4)."""
    seed_a = ResolvedArtist(
        query="Daft Punk", resolved=True, canonical_name="Daft Punk",
        genres=["french house"],
    )
    song = ResolvedSong(
        query_artist="Radiohead", query_title="Idioteque", resolved=True,
        canonical_title="Idioteque", artist_name="Radiohead",
        tag_vector=["electronic"],
    )
    stray = _candidate("Willie Nelson", "Crazy")
    stray.genres = ["country"]
    recommendation_service._stamp_responder_roles(
        [stray], _seeded_constraints(seed_artists=[seed_a], seed_songs=[song])
    )
    assert stray.roles == [seed_neighbor("Daft Punk, Idioteque by Radiohead")]


def test_stamp_unresolved_seeds_produce_no_roles():
    """Unresolved seeds are framing lines in the prompt, never roles."""
    unresolved = ResolvedArtist(query="Nonexistent Band", resolved=False)
    candidate = _candidate("Someone", "Something")
    recommendation_service._stamp_responder_roles(
        [candidate], _seeded_constraints(seed_artists=[unresolved])
    )
    assert candidate.roles == []
