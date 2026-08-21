from app.models.profile import UserProfile
from app.services import recommendation_service
from app.services.catalog_verifier import VerificationBatch, VerificationCounts
from app.services.constraints.model import (
    ConstraintSet,
    Gates,
    GroundingContext,
    ProposerDirectives,
    RankerContext,
    RankerDirectives,
)
from app.services.planner import PlanDecision
from app.services.proposer import ProposalBatch, ProposedTrack


def _batch(*tracks: ProposedTrack) -> ProposalBatch:
    """A clean proposer answer: nothing was dropped on the way out."""
    return ProposalBatch(
        tracks=list(tracks), raw_count=len(tracks), blocklisted=0, malformed=0
    )


def _constraints() -> ConstraintSet:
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
            active_blocklist=set(),
            profile_grounded_only=False,
            novelty_instruction=False,
            fresh_instruction=False,
        ),
    )


async def test_v2_empty_verification_propagates_search_error_without_network(
    db, monkeypatch
):
    profile = UserProfile(session_id="v2-outage", profile_text="likes rock")
    db.add(profile)
    await db.flush()

    async def fake_propose(_plan, _constraints, record=None):
        return _batch(ProposedTrack(artist="Radiohead", title="Idioteque"))

    async def fake_verify(_proposals, _provider_order, *, per_name_limit, record=None):
        return VerificationBatch(
            candidates=[], counts=VerificationCounts(search_error=1)
        )

    pools_seen: list[list] = []

    async def fake_respond_v2(
        _message, _plan, _constraints, pool, _limit, *, gate_batch, record
    ):
        pools_seen.append(list(pool))
        return recommendation_service._V2Response(
            picks=[], summary="nothing found", counts={"delivered": 0}
        )

    monkeypatch.setattr(recommendation_service, "propose_tracks", fake_propose)
    monkeypatch.setattr(recommendation_service, "verify_proposals", fake_verify)
    monkeypatch.setattr(recommendation_service, "_respond_v2", fake_respond_v2)

    result = await recommendation_service.generate_recommendations(
        profile,
        "recommend something",
        5,
        profile.session_id,
        db,
        plan=PlanDecision(),
        constraints=_constraints(),
    )

    # §12 zero-verified path: the reply comes from the responder seam with an
    # empty pool, and the funnel reports every downstream stage as zero.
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
        "post_seen_filter": 0,
        "post_gates": 0,
        "ranked": 0,
        "delivered": 0,
        "weak_provenance_count": 0,
    }


async def test_v2_empty_proposal_list_is_reported_as_an_honest_dead_end(db, monkeypatch):
    """A VALID proposer answer with zero tracks: verification never ran, so the
    reply must not claim any track failed it — and it is not a technical
    failure either, since the model did answer."""
    profile = UserProfile(session_id="v2-empty-proposals", profile_text="likes rock")
    db.add(profile)
    await db.flush()

    async def fake_propose(_plan, _constraints, record=None):
        return _batch()

    calls: list[dict] = []

    async def fake_respond_no_candidates(
        _message, facts, *, technical_failure=False, record=None
    ):
        calls.append({"facts": list(facts), "technical_failure": technical_failure})
        return "não achei nada dessa vez"

    monkeypatch.setattr(recommendation_service, "propose_tracks", fake_propose)
    monkeypatch.setattr(
        recommendation_service.responder,
        "respond_no_candidates",
        fake_respond_no_candidates,
    )

    result = await recommendation_service.generate_recommendations(
        profile,
        "recommend something",
        5,
        profile.session_id,
        db,
        plan=PlanDecision(),
        constraints=_constraints(),
    )

    assert result["items"] == []
    assert result["summary"] == "não achei nada dessa vez"
    counts = result["verification_counts"]
    assert counts["proposed"] == 0
    assert "proposer_failed" not in counts  # a real answer, not a failure
    assert (counts["ranked"], counts["delivered"]) == (0, 0)
    assert calls[0]["technical_failure"] is False
    assert calls[0]["facts"] == [
        "No track suggestions at all were produced for this request."
    ]
