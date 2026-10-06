"""Builders and route/pipeline stand-ins shared by test_request_telemetry.py.

Not a test file itself — pytest never collects `_`-prefixed modules.
"""
import json

from app.api import recommendations
from app.catalog.search.candidate import CandidateTrack
from app.llm.fallback_telemetry import record_fallback, record_truncation
from app.models.profile import UserProfile
from app.services import conversation_service, recommendation_service
from tests._profile_helpers import ensure_user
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
from app.services.request_telemetry import RequestRecord


def candidate(artist: str, title: str, **fields) -> CandidateTrack:
    return CandidateTrack(
        source="deezer", source_id=f"{artist}:{title}", title=title, artist=artist,
        **fields,
    )


def constraints(
    blocklist: frozenset[tuple[str, str]] = frozenset(),
    core_artists: frozenset[str] = frozenset(),
) -> ConstraintSet:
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
        ranker_context=RankerContext(core_artist_keys=set(core_artists)),
        proposer=ProposerDirectives(
            active_blocklist=set(blocklist),
            profile_grounded_only=False,
            fresh_instruction=False,
        ),
    )


def fake_v2_stages(monkeypatch) -> None:
    """Fake only the v2 tail's LLM and enrichment seams; timings and per-track
    rows come from the real pipeline."""
    verified = [
        candidate(
            "Björk", "Jóga", genres=["Art Pop"], country="IS", release_year=1997,
            preview_url="https://preview/joga", spotify_popularity=72, nb_fan=990_000,
        ),
        candidate("Portishead", "Roads"),
    ]

    async def propose(_plan, _constraints, record=None):
        return ProposalBatch(
            tracks=[ProposedTrack(artist=c.artist, title=c.title) for c in verified],
            raw_count=len(verified),
            blocklisted=0,
            malformed=0,
        )

    async def verify(
        _proposals, _providers, *, per_name_limit, record=None, storefront_country=None,
        preferred=None,
    ):
        return VerificationBatch(
            candidates=verified,
            counts=VerificationCounts(strict_resolved=len(verified)),
        )

    async def enrich(candidates_, _db, _record=None):
        for c in candidates_:
            c.provenance = {"genres": "musicbrainz"}

    async def respond(_message, _flags, _grounding, _pool, _k_deliver, **_kwargs):
        return {"message": "here you go", "picks": [{"id": 1, "justification": "enjoy"}]}

    monkeypatch.setattr(recommendation_service, "propose_tracks", propose)
    monkeypatch.setattr(recommendation_service, "verify_proposals", verify)
    monkeypatch.setattr(recommendation_service, "enrich_candidates", enrich)
    monkeypatch.setattr(recommendation_service.responder, "respond", respond)


def pipeline(monkeypatch) -> None:
    async def generate(_message, _limit, _profile_id, _db, _conversation, **_kwargs):
        return {"items": [], "summary": "ok", "source_counts": {}}

    monkeypatch.setattr(
        recommendations.recommendation_service, "generate_recommendations", generate
    )


def rows(telemetry_stream) -> list[dict]:
    return [json.loads(line) for line in telemetry_stream.getvalue().splitlines()]


async def route(
    db,
    outbox,
    monkeypatch,
    decision: PlanDecision,
    patch,
    *,
    fallback_roles: tuple[str, ...] = (),
    truncations: int = 0,
) -> dict:
    """The real route, with the planner scripted to `decision`."""
    async def plan(
        _profile_id, _conversation_id, _message, _db, record=None,
        recent_recommendations=(), pending_terms=(),
    ):
        for role in fallback_roles:
            record_fallback(role)
        for _ in range(truncations):
            record_truncation()
        record.planner_action = decision.action
        return decision

    monkeypatch.setattr(recommendations.planner, "plan", plan)
    if patch is not None:
        patch(monkeypatch)
    await ensure_user(db, "telemetry-route")
    profile = UserProfile(user_id="telemetry-route", profile_text="likes rock")
    db.add(profile)
    await db.flush()
    conversation = await conversation_service.create_or_reuse_draft(db, profile.id)
    result = await recommendations.recommend(
        recommendations.RecommendationsRequest(
            conversation_id=conversation.id, message="mais Beatles, sem Beatles"
        ),
        profile_id=profile.id,
        db=db,
    )
    # FastAPI tears down the dependency after the route returns. Release any
    # caller read transaction before the worker opens its own write session.
    await db.rollback()
    await outbox.drain(timeout=0.5)
    return result
