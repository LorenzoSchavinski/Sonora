from app.models.profile import UserProfile
from app.services import recommendation_service
from app.services.catalog_verifier import VerificationBatch, VerificationCounts
from app.services.constraints.model import (
    ConstraintSet,
    Gates,
    GroundingContext,
    ProposerDirectives,
    RankerDirectives,
)
from app.services.planner import PlanDecision
from app.services.proposer import ProposedTrack


def _constraints() -> ConstraintSet:
    return ConstraintSet(
        grounding=GroundingContext(seed_artists=[], seed_songs=[], hints=[]),
        gates=Gates(
            artist_blocks=set(),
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

    monkeypatch.setattr(recommendation_service, "propose_tracks", fake_propose)
    monkeypatch.setattr(recommendation_service, "verify_proposals", fake_verify)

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
    assert result["source_counts"] == {}
    assert result["verification_counts"] == {
        "proposed": 1,
        "strict_resolved": 0,
        "ambiguous": 0,
        "hallucinated": 0,
        "dropped_no_preview": 0,
        "dropped_invalid_source_id": 0,
        "search_error": 1,
    }
