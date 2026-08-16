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
from app.services.proposer import ProposedTrack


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

    async def fake_propose(_plan, _constraints):
        return [ProposedTrack(artist="Radiohead", title="Idioteque")]

    async def fake_verify(_proposals, _provider_order, *, per_name_limit):
        return VerificationBatch(
            candidates=[], counts=VerificationCounts(search_error=1)
        )

    pools_seen: list[list] = []

    async def fake_respond_v2(_message, _plan, _constraints, pool, _funnel, _limit):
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
        "ambiguous": 0,
        "hallucinated": 0,
        "dropped_no_preview": 0,
        "dropped_invalid_source_id": 0,
        "search_error": 1,
        "post_seen_filter": 0,
        "post_gates": 0,
        "ranked": 0,
        "delivered": 0,
    }
