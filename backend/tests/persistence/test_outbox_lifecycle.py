from app.config import Settings
from app.services.persistence_handler import persist_response_job
from app.services.persistence_outbox import PersistenceOutbox
from app.services.request_telemetry import RequestRecord, emit_persistence_job


def _valid_v2_payload(request_id: str, session_id: str = "session") -> dict:
    emission_id = f"emission-{request_id}"
    return {
        "schema_version": 2,
        "kind": "assistant_response",
        "request_id": request_id,
        "session_id": session_id,
        "emission_id": emission_id,
        "assistant_message": {"content": "here you go"},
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
            session, "recover", "session", _valid_v2_payload("recover")
        )
    claimed = await local_outbox.claim_next()
    assert claimed is not None and claimed.state == "running"
    async with session_factory() as session:
        await local_outbox.enqueue_and_commit(
            session, "queued", "session", _valid_v2_payload("queued")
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
