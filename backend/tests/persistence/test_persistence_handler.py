"""What a drained job writes: the recommendation rows hanging off a reply the
route already committed, and the payload shapes the handler refuses.
"""
import pytest
from sqlalchemy import func, select

from app.models.conversation import Message
from app.models.persistence_job import PersistenceJob
from app.models.recommendation import Recommendation
from app.services import conversation_service
from app.services.memory_service import MemoryService
from app.services.persistence_handler import persist_response_job
from app.services.persistence_outbox import MalformedPayloadError
from app.services.request_telemetry import RequestRecord

REQUEST_ID = "handler-request"


def _track(**overrides) -> dict:
    return {
        "source": "deezer",
        "source_id": "d1",
        "title": "Jóga",
        "artist": "Björk",
        "album": "Homogenic",
        "cover_url": None,
        "preview_url": "https://preview/joga",
        "external_url": "https://example.test/joga",
        "explanation": "a good fit",
        "genres": ["art pop"],
        **overrides,
    }


def _job(profile_id: int, **payload_overrides) -> PersistenceJob:
    emission_id = f"emission-{REQUEST_ID}"
    payload = {
        "schema_version": 2,
        "kind": "assistant_recommendation_response",
        "request_id": REQUEST_ID,
        "profile_id": profile_id,
        "emission_id": emission_id,
        "conversation_id": 1,
        "message_id": 1,
        "recommendations": [],
        "enrichment_cache": [],
        "response_delivery": {
            "status": "delivered",
            "delivered_tracks": [],
            "delivered_count": 0,
        },
        "evidence": {"tracks": [], "candidate_pool": []},
        "telemetry": RequestRecord(REQUEST_ID, emission_id).payload(),
        **payload_overrides,
    }
    return PersistenceJob(
        request_id=REQUEST_ID,
        profile_id=profile_id,
        payload_schema_version=2,
        payload=payload,
    )


async def _reply(db, profile_id: int) -> Message:
    conversation = await conversation_service.create_or_reuse_draft(db, profile_id)
    return await MemoryService(db).save_assistant_message(conversation.id, "here you go")


async def _count(db, model) -> int:
    return await db.scalar(select(func.count()).select_from(model))


async def test_the_job_writes_recommendation_rows_against_its_reply(db, profile_id):
    """The transcript is the route's; the job only adds what hangs off the reply."""
    reply = await _reply(db, profile_id)

    await persist_response_job(
        db,
        _job(
            profile_id,
            conversation_id=reply.conversation_id,
            message_id=reply.id,
            recommendations=[_track()],
        ),
    )

    stored = (await db.execute(select(Recommendation))).scalars().all()
    assert [(r.message_id, r.artist, r.title) for r in stored] == [
        (reply.id, "Björk", "Jóga")
    ]
    assert (stored[0].artist_key, stored[0].title_key) == ("bjork", "joga")
    # One message only: the reply the route wrote.
    assert await _count(db, Message) == 1


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"message_id": 0}, id="message_id_is_not_a_row_id"),
        pytest.param(
            {"kind": "assistant_response", "recommendations": [_track()]},
            id="a_plain_reply_carries_recommendations",
        ),
        pytest.param({"kind": "user_message_only"}, id="the_kind_is_retired"),
    ],
)
async def test_an_invalid_payload_is_malformed(db, profile_id, overrides):
    with pytest.raises(MalformedPayloadError):
        await persist_response_job(db, _job(profile_id, **overrides))
