from app.config import Settings
from app.models.profile import UserProfile
from app.models.user import User
from app.services import conversation_service
from app.services.memory_service import MemoryService
from app.services.persistence_handler import persist_response_job
from app.services.persistence_outbox import PersistenceOutbox
from app.services.request_telemetry import RequestRecord, emit_persistence_job


def _valid_v2_payload(
    request_id: str, profile_id: int, conversation_id: int, message_id: int
) -> dict:
    emission_id = f"emission-{request_id}"
    return {
        "schema_version": 2,
        "kind": "assistant_response",
        "request_id": request_id,
        "profile_id": profile_id,
        "emission_id": emission_id,
        "conversation_id": conversation_id,
        "message_id": message_id,
        "recommendations": [],
        "enrichment_cache": [],
        "response_delivery": {
            "status": "delivered",
            "delivered_tracks": [],
            "delivered_count": 0,
        },
        "evidence": {"tracks": [], "candidate_pool": []},
        "telemetry": RequestRecord(request_id, emission_id).payload(),
    }


async def test_start_recovers_interrupted_running_and_processes_queued(
    session_factory,
):
    async with session_factory() as session:
        session.add(User(id="session", email="session@test", password_hash="x"))
        await session.flush()
        profile = UserProfile(
            user_id="session", profile_text="", display_text="",
            taste_features="{}", profile_version=1,
        )
        session.add(profile)
        await session.flush()
        conversation = await conversation_service.create_or_reuse_draft(
            session, profile.id
        )
        first = await MemoryService(session).save_assistant_message(
            conversation.id, "here you go"
        )
        second = await MemoryService(session).save_assistant_message(
            conversation.id, "here you go"
        )
        await session.commit()
        profile_id = profile.id
        chat_id = conversation.id
        message_ids = (first.id, second.id)

    """Exercises raw start()/claim_next() sequencing, so this needs its own
    outbox rather than the `db`/`outbox` fixture's already-started worker,
    which would race the manual claim_next() below."""
    local_outbox = PersistenceOutbox(
        session_factory,
        persist_response_job,
        emit_persistence_job,
        settings=Settings(
            PERSISTENCE_MAX_ATTEMPTS=2,
            PERSISTENCE_RETRY_DELAYS_SECONDS=(0.0, 0.0),
            PERSISTENCE_POLL_SECONDS=0.001,
            PERSISTENCE_DRAIN_TIMEOUT_SECONDS=0.5,
        ),
    )
    async with session_factory() as session:
        await local_outbox.enqueue_and_commit(
            session,
            "recover",
            profile_id,
            _valid_v2_payload("recover", profile_id, chat_id, message_ids[0]),
        )
    claimed = await local_outbox.claim_next()
    assert claimed is not None and claimed.state == "running"
    async with session_factory() as session:
        await local_outbox.enqueue_and_commit(
            session,
            "queued",
            profile_id,
            _valid_v2_payload("queued", profile_id, chat_id, message_ids[1]),
        )

    await local_outbox.start()
    try:
        recovered = await local_outbox.wait_for_job("recover", timeout=0.5)
        queued = await local_outbox.wait_for_job("queued", timeout=0.5)
    finally:
        result = await local_outbox.stop(timeout=0.5)

    assert result.timed_out is False
    assert result.failed == 0
    assert recovered is not None and recovered.state == "succeeded"
    assert queued is not None and queued.state == "succeeded"
