from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from fastapi.responses import JSONResponse
import pytest

from app import main
from app.services.persistence_outbox import QueueHealth


def _decode_health_body(result):
    if isinstance(result, JSONResponse):
        return json.loads(result.body)
    return result


async def test_health_reports_sanitized_outbox_state_and_queue_metrics(monkeypatch):
    frozen_now = datetime(2026, 8, 24, 12, 0, tzinfo=timezone.utc)

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return frozen_now

    outbox = SimpleNamespace(
        worker_state="stopping secret=worker-key",
        queue_health=AsyncMock(
            return_value=QueueHealth(
                queued=3,
                running=2,
                succeeded=8,
                failed=1,
                oldest_queued=frozen_now - timedelta(seconds=42, microseconds=600000),
                last_error="token=queue-secret\ntraceback detail",
            )
        ),
    )
    monkeypatch.setattr(main, "datetime", FrozenDateTime)
    monkeypatch.setattr(main, "get_configured_outbox", lambda: outbox)
    monkeypatch.setattr(
        main,
        "schema_readiness",
        AsyncMock(return_value={"ready": True, "status": "ready"}),
    )
    mb_status = {"status": "init_failed", "retry_in": 45.0}
    monkeypatch.setattr(main.mb_lookup, "pool_status", lambda: mb_status)
    monkeypatch.setattr(
        main,
        "role_assignment",
        lambda: {"planner": ("groq", "planner-model")},
    )

    result = await main.health()
    payload = _decode_health_body(result)

    # The worker not running is visible in the body, not the status code: the
    # app still serves requests (they enqueue durably) while the worker is down.
    assert result.status_code == 200
    # The MB block is passed through verbatim, retry countdown included.
    assert payload["musicbrainz"] == mb_status
    assert payload["persistence"] == {
        "worker": "stopping secret=[redacted]",
        "queue": {
            "queued": 3,
            "running": 2,
            "succeeded": 8,
            "failed": 1,
            "oldest_queued_age_seconds": 42.6,
            "last_error": "token=[redacted]",
        },
    }
    outbox.queue_health.assert_awaited_once_with()


@pytest.mark.parametrize(
    "schema_ready, exc_type, match",
    [
        (False, RuntimeError, "migration required: run migration"),
        (True, ValueError, "Incomplete LLM primary assignment"),
    ],
)
async def test_lifespan_refuses_to_start_on_unready_schema_or_empty_planner_model(
    monkeypatch, schema_ready, exc_type, match
):
    """Two independent gates before the outbox is ever constructed: the schema
    must be at head, and every role's primary provider+model must be set. Both
    run through the real `lifespan`, not a mock of its outcome."""
    schema = (
        {"ready": True, "status": "ready"}
        if schema_ready
        else {
            "ready": False,
            "status": "migration_required",
            "detail": "migration required: run migration",
        }
    )

    def validate(role):
        # Schema-unready cases must fail before validation ever runs.
        assert schema_ready
        raise ValueError(
            f"Incomplete LLM primary assignment for role {role!r}: "
            f"{role.upper()}_PROVIDER and {role.upper()}_MODEL must both be set"
        )

    schema_readiness = AsyncMock(return_value=schema)
    outbox_constructor = Mock(side_effect=AssertionError("outbox must not start"))
    engine = SimpleNamespace(dispose=AsyncMock())

    monkeypatch.setattr(main, "configure_logging", Mock())
    credentials_check = Mock()
    autostart_musicbrainz = Mock()
    monkeypatch.setattr(main, "_credentials_check", credentials_check)
    monkeypatch.setattr(main, "_autostart_musicbrainz", autostart_musicbrainz)
    monkeypatch.setattr(main, "schema_readiness", schema_readiness)
    monkeypatch.setattr(main, "role_assignment", lambda: {"planner": ("", "")})
    monkeypatch.setattr(main, "validate_primary_assignment", validate)
    monkeypatch.setattr(main, "PersistenceOutbox", outbox_constructor)
    monkeypatch.setattr(main, "engine", engine)

    application = SimpleNamespace(state=SimpleNamespace())
    with pytest.raises(exc_type, match=match):
        async with main.lifespan(application):
            raise AssertionError("lifespan must not yield")

    schema_readiness.assert_awaited_once_with()
    outbox_constructor.assert_not_called()
    engine.dispose.assert_not_awaited()
    if not schema_ready:
        credentials_check.assert_not_called()
        autostart_musicbrainz.assert_not_called()


async def test_health_is_reachable_without_a_bearer(client):
    response = await client.get("/health")

    assert response.status_code == 200
    assert "schema" in response.json()
