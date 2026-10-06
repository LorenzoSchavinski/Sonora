"""v2 pipeline wiring and stage order: verify → seen filter (from the builder's
blocklist, no second DB read) → enrich → gates → rank → K_POOL slice, plus the
funnel counters, responder role stamping, storefront wiring, and the two
zero-verified early-exit paths (folded in from test_recommendation_verification.py).
"""
from sqlalchemy.exc import OperationalError

from app.catalog.search.candidate import CandidateTrack
from app.catalog.text_normalize import track_key
from app.models.profile import UserProfile
from app.services import conversation_service, recommendation_service, shortage_causes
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
from app.services.request_telemetry import RequestRecord
from tests._profile_helpers import ensure_user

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
        ),
        ranker_context=RankerContext(),
        proposer=ProposerDirectives(
            active_blocklist=blocklist,
            profile_grounded_only=False,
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
    """One faked v2 request: every stage appends to `calls` and captures what it
    received, so order and data flow are both assertable. 5 proposals verify;
    1 is blocklisted, 1 gate-dropped, 3 ranked, 2 slip under K_POOL."""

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

        async def verify(
            _proposals, _providers, *, per_name_limit, record=None,
            storefront_country=None, preferred=None,
        ):
            self.calls.append("verify")
            return VerificationBatch(
                candidates=verified,
                counts=VerificationCounts(strict_resolved=len(verified)),
            )

        async def enrich(candidates, _db, _record=None):
            self.calls.append("enrich")
            self.enrich_saw.extend(candidates)

        def gates(
            candidates, _gates, _directives, _context, *, record: RequestRecord | None = None
        ):
            self.calls.append("gates")
            kept = [c for c in candidates if c.artist != GATED]
            return kept, {"artist_block": len(candidates) - len(kept)}

        async def respond_v2(
            _message, _plan, _constraints, pool, _limit, *, gate_batch, record,
            language="en",
        ):
            self.calls.append("respond")
            self.responder_saw.extend(pool)
            self.responder_gate_batch = list(gate_batch)
            self.responder_funnel = dict(record.funnel)
            return recommendation_service._V2Response(
                picks=[], summary="resumo", counts={"delivered": 0}
            )

        async def blocklist_read(_self, profile_id):
            self.blocklist_reads.append(profile_id)
            return set()

        monkeypatch.setattr(recommendation_service, "propose_tracks", propose)
        monkeypatch.setattr(recommendation_service, "verify_proposals", verify)
        monkeypatch.setattr(recommendation_service, "enrich_candidates", enrich)
        monkeypatch.setattr(recommendation_service, "apply_gates", gates)
        monkeypatch.setattr(recommendation_service, "ranker_v2", self.ranker)
        # The responder seam: tests patch the module-level _respond_v2.
        monkeypatch.setattr(recommendation_service, "_respond_v2", respond_v2)
        monkeypatch.setattr(MemoryService, "active_blocklist", blocklist_read)

    async def execute(
        self,
        db,
        *,
        record: RequestRecord | None = None,
    ) -> dict:
        await ensure_user(db, SESSION)
        profile = UserProfile(user_id=SESSION, profile_text="likes rock")
        db.add(profile)
        await db.flush()
        return await recommendation_service.generate_recommendations(
            "recommend something",
            5,
            profile.id,
            db,
            await conversation_service.create_or_reuse_draft(db, profile.id),
            plan=PlanDecision(),
            constraints=_constraints({track_key(*BLOCKED)}),
            record=record,
        )


def test_seen_filter_drops_a_track_credited_in_the_other_script():
    """Seen keys carry the delivering provider's spelling, so an exact-only
    comparison would let the same track through under another script."""
    kept, dropped = recommendation_service._filter_blocked(
        [_candidate("TOKYOてふてふ", "Misery"), _candidate("TOKYOてふてふ", "Another Song")],
        {track_key("Tokyo Tefutefu", "Misery")},
    )
    assert [c.title for c in kept] == ["Another Song"]
    assert dropped == 1


async def test_v2_stages_run_in_spec_order_with_funnel_counters(db, monkeypatch):
    """One `_V2Run` fixture exercised once: stage order, the seen filter using
    the builder's blocklist before enrichment (no second DB read), gated
    survivors reaching the ranker and K_POOL slice, and the resulting funnel
    counters all read off the same run."""
    run = _V2Run(monkeypatch)
    result = await run.execute(db)

    assert run.calls == ["verify", "enrich", "gates", "rank", "respond"]

    assert BLOCKED[0] not in {c.artist for c in run.enrich_saw}
    assert len(run.enrich_saw) == 4
    assert run.blocklist_reads == []

    ranked_input = run.ranker.received[0]
    assert [c.artist for c in ranked_input] == ["Kept A", "Kept B", "Kept C"]
    assert run.ranker.received[3] is None  # focus_artist from constraints.gates
    assert run.ranker.received[4] >= 2026  # current_year computed at call time
    assert [c.artist for c in run.responder_saw] == ["Kept A", "Kept B"]
    # The responder re-asserts the gates, so it travels with the population they
    # judged: the pre-gate batch, gate drop included, not the delivered slice.
    assert [c.artist for c in run.responder_gate_batch] == [
        GATED, "Kept A", "Kept B", "Kept C"
    ]

    counts = result["verification_counts"]
    assert counts["proposed"] == 5
    assert counts["strict_resolved"] == 5
    assert counts["post_seen_filter"] == 4
    assert counts["gate_artist_block"] == 1
    assert counts["post_gates"] == 3
    assert counts["ranked"] == 3  # full ranked list, before the K_POOL slice
    assert counts["delivered"] == 0  # responder-stage counters folded in


async def test_persistence_failure_is_reported(db, outbox, monkeypatch):
    run = _V2Run(monkeypatch)

    async def fail(_session, _job):
        raise OperationalError("commit", {}, RuntimeError("disk full"))

    outbox._persistence_callback = fail
    record = RequestRecord()
    result = await run.execute(db, record=record)
    # Wait for the job so its terminal state is asserted, not a queued one.
    job = await outbox.wait_for_job(record.request_id, timeout=1.0)

    assert result["items"] == []
    assert job is not None
    assert job.state == "failed"
    assert "OperationalError" in job.last_error
    # Delivery evidence survives on the record and on the job payload; the
    # durable job row is where the failure is reported.
    assert record.response_delivery["status"] == "delivered"
    assert record.persistence_state == "pending"
    assert job.payload["response_delivery"]["status"] == "delivered"


# --- responder role stamping: seed_neighbor / more_by_artist -----------------


def _seeded_constraints(seed_artists=(), seed_songs=(), focus=None) -> ConstraintSet:
    constraints = _constraints(set())
    constraints.grounding.seed_artists = list(seed_artists)
    constraints.grounding.seed_songs = list(seed_songs)
    constraints.gates.focus_artist = focus
    return constraints


def test_stamp_responder_roles():
    # Focus branch: every candidate is marked more_by_artist.
    focus = ResolvedArtist(query="Björk", resolved=True, canonical_name="Björk")
    focus_candidates = [_candidate("Björk", "Jóga"), _candidate("Björk", "Hyperballad")]
    recommendation_service._stamp_responder_roles(
        focus_candidates, _seeded_constraints(focus=focus)
    )
    assert all(MORE_BY_ARTIST in c.roles for c in focus_candidates)

    # Seed neighbor: each candidate is stamped with the seed whose genre it
    # actually overlaps.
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

    # Union fallback: a candidate with no seed evidence carries no seed role
    # or claim, even with seed artists and seed songs both in play.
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
    assert seed_neighbor("Daft Punk, Idioteque by Radiohead") not in stray.roles
    assert stray.roles == []

    # Unresolved seeds are framing lines in the prompt, never roles.
    unresolved = ResolvedArtist(query="Nonexistent Band", resolved=False)
    unresolved_candidate = _candidate("Someone", "Something")
    recommendation_service._stamp_responder_roles(
        [unresolved_candidate], _seeded_constraints(seed_artists=[unresolved])
    )
    assert unresolved_candidate.roles == []


# --- zero-verified early exits and storefront wiring ---


def _proposal_batch(*tracks: ProposedTrack) -> ProposalBatch:
    """A clean proposer answer: nothing was dropped on the way out."""
    return ProposalBatch(
        tracks=list(tracks), raw_count=len(tracks), blocklisted=0, malformed=0
    )


async def test_v2_empty_verification_propagates_a_total_lookup_failure_without_network(
    db, monkeypatch
):
    await ensure_user(db, "v2-outage")
    profile = UserProfile(user_id="v2-outage", profile_text="likes rock")
    db.add(profile)
    await db.flush()

    async def fake_propose(_plan, _constraints, record=None):
        return _proposal_batch(ProposedTrack(artist="Radiohead", title="Idioteque"))

    async def fake_verify(
        _proposals, _provider_order, *, per_name_limit, record=None,
        storefront_country=None, preferred=None,
    ):
        return VerificationBatch(
            candidates=[], counts=VerificationCounts(search_error=1, total_failure=1)
        )

    pools_seen: list[list] = []

    async def fake_respond_v2(
        _message, _plan, _constraints, pool, _limit, *, gate_batch, record,
        language="en",
    ):
        pools_seen.append(list(pool))
        return recommendation_service._V2Response(
            picks=[], summary="nothing found", counts={"delivered": 0}
        )

    monkeypatch.setattr(recommendation_service, "propose_tracks", fake_propose)
    monkeypatch.setattr(recommendation_service, "verify_proposals", fake_verify)
    monkeypatch.setattr(recommendation_service, "_respond_v2", fake_respond_v2)

    result = await recommendation_service.generate_recommendations(
        "recommend something",
        5,
        profile.id,
        db,
        await conversation_service.create_or_reuse_draft(db, profile.id),
        plan=PlanDecision(),
        constraints=_constraints(set()),
    )

    # Zero-verified path: the reply comes from the responder seam with an empty
    # pool, and the funnel reports every downstream stage as zero.
    assert result["items"] == []
    assert result["summary"] == "nothing found"
    assert result["source_counts"] == {}
    assert pools_seen == [[]]
    assert result["verification_counts"] == {
        "proposed": 1,
        "strict_resolved": 0,
        "verified_unique": 0,
        "ambiguous": 0,
        "hallucinated": 0,
        "dropped_no_preview": 0,
        "dropped_invalid_source_id": 0,
        "search_error": 1,
        "total_failure": 1,
        "post_seen_filter": 0,
        "post_gates": 0,
        "ranked": 0,
        "delivered": 0,
        "weak_provenance_count": 0,
    }


async def test_empty_proposer_batch_skips_verification(db, monkeypatch):
    """A valid proposer answer with zero tracks: verification never ran, so no
    track failed it and the model answering is not a technical failure."""
    await ensure_user(db, "v2-empty-proposals")
    profile = UserProfile(user_id="v2-empty-proposals", profile_text="likes rock")
    db.add(profile)
    await db.flush()

    async def fake_propose(_plan, _constraints, record=None):
        return _proposal_batch()

    async def verifier_must_not_run(*_args, **_kwargs):
        raise AssertionError("empty proposer batches must not reach verification")

    calls: list[dict] = []

    async def fake_respond_no_candidates(
        _message, facts, *, technical_failure=False, record=None, language="en"
    ):
        calls.append({"facts": list(facts), "technical_failure": technical_failure})
        return "não achei nada dessa vez"

    monkeypatch.setattr(recommendation_service, "propose_tracks", fake_propose)
    monkeypatch.setattr(recommendation_service, "verify_proposals", verifier_must_not_run)
    monkeypatch.setattr(
        recommendation_service.responder,
        "respond_no_candidates",
        fake_respond_no_candidates,
    )

    result = await recommendation_service.generate_recommendations(
        "recommend something",
        5,
        profile.id,
        db,
        await conversation_service.create_or_reuse_draft(db, profile.id),
        plan=PlanDecision(),
        constraints=_constraints(set()),
    )

    assert result["items"] == []
    assert result["summary"] == "não achei nada dessa vez"
    counts = result["verification_counts"]
    assert counts["proposed"] == 0
    assert "proposer_failed" not in counts  # a real answer, not a failure
    assert (counts["ranked"], counts["delivered"]) == (0, 0)
    assert calls[0]["technical_failure"] is False
    # The cause names the proposer's empty answer and nothing downstream of it.
    (fact,) = calls[0]["facts"]
    assert fact == str(shortage_causes.ShortageCause.NOTHING_FOUND)
    assert "verif" not in fact
    assert "technical" not in fact


async def test_storefront_hint_follows_the_focus_artist_or_defaults_to_none(
    db, monkeypatch
):
    """iTunes storefront wiring: the more_by branch forwards the focus artist's
    MB country to the verifier as its storefront hint, while an LLM-proposed
    batch has no single artist to take one from and keeps the default."""
    focus = ResolvedArtist(
        query="Sobs", resolved=True, canonical_name="Sobs", country="SG"
    )
    focus_constraints = _constraints(set())
    focus_constraints.gates.focus_artist = focus
    storefronts: list[str | None] = []

    async def sample(_focus, _profile_id, *, blocklist, degraded):
        return _proposal_batch(ProposedTrack(artist="Sobs", title="Telltale Signs"))

    async def fake_propose(_plan, _constraints, record=None):
        return _proposal_batch(ProposedTrack(artist="Radiohead", title="Idioteque"))

    async def fake_verify(
        _proposals, _provider_order, *, per_name_limit, record=None,
        storefront_country=None, preferred=None,
    ):
        storefronts.append(storefront_country)
        return VerificationBatch(
            candidates=[], counts=VerificationCounts(hallucinated=1)
        )

    async def fake_respond_v2(
        _message, _plan, _constraints, pool, _limit, *, gate_batch, record,
        language="en",
    ):
        return recommendation_service._V2Response(
            picks=[], summary="ok", counts={"delivered": 0}
        )

    monkeypatch.setattr(recommendation_service, "more_by_artist_proposals", sample)
    monkeypatch.setattr(recommendation_service, "propose_tracks", fake_propose)
    monkeypatch.setattr(recommendation_service, "verify_proposals", fake_verify)
    monkeypatch.setattr(recommendation_service, "_respond_v2", fake_respond_v2)

    await ensure_user(db, "v2-storefront-more-by")
    profile = UserProfile(user_id="v2-storefront-more-by", profile_text="likes rock")
    db.add(profile)
    await db.flush()
    await recommendation_service.generate_recommendations(
        "more by Sobs", 5, profile.id, db,
        await conversation_service.create_or_reuse_draft(db, profile.id),
        plan=PlanDecision(), constraints=focus_constraints,
    )

    await ensure_user(db, "v2-storefront-proposer")
    other_profile = UserProfile(
        user_id="v2-storefront-proposer", profile_text="likes rock"
    )
    db.add(other_profile)
    await db.flush()
    await recommendation_service.generate_recommendations(
        "recommend something", 5, other_profile.id, db,
        await conversation_service.create_or_reuse_draft(db, other_profile.id),
        plan=PlanDecision(), constraints=_constraints(set()),
    )

    assert storefronts == ["SG", None]
