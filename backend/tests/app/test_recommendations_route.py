"""The recommend route's exception boundary: a database failure is the
service's problem (503), not a client error like the blanket handler answers.
"""
import asyncio
import json
import logging
from contextlib import nullcontext

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import OperationalError

from app.api import recommendations
from app.api.recommendations import _DATABASE_FAILURE
from app.models.profile import UserProfile
from app.services.request_telemetry import RequestRecord


class _Decision:
    action = "recommend"
    followup_question = None
    feedback_summary = None
    fallback_reason = None


def _returns(value):
    async def call(*args, **kwargs):
        return value

    return call


async def _post(db) -> HTTPException:
    with pytest.raises(HTTPException) as raised:
        await recommendations.recommend(
            recommendations.RecommendationsRequest(message="more like that"),
            session_id="session",
            db=db,
        )
    return raised.value


async def test_profile_load_db_failure_maps_to_503(db, monkeypatch):
    emitted = []

    class _Record:
        def __init__(self):
            self.failure = None
            self.timings = {}

        def stage(self, name):
            self.timings[name] = self.timings.get(name, 0.0)
            return nullcontext()

        def failed(self, exc):
            self.failure = exc

        def emit(self):
            emitted.append(self)

    async def fail(_db, _session_id):
        raise OperationalError("SELECT profile", {}, Exception("database is locked"))

    monkeypatch.setattr(recommendations, "RequestRecord", _Record)
    monkeypatch.setattr(recommendations.profile_service, "get_profile", fail)

    raised = await _post(db)

    assert raised.status_code == 503
    assert raised.detail == _DATABASE_FAILURE
    assert "database is locked" not in str(raised.detail)
    assert len(emitted) == 1
    assert isinstance(emitted[0].failure, OperationalError)
    assert "profile_load" in emitted[0].timings


async def test_enqueue_failure_returns_computed_reply_and_logs(
    db, monkeypatch, caplog
):
    """A reply whose durable save could not be enqueued is still returned; the
    failure is logged, never a 503 and never in the response body."""
    record = RequestRecord()
    monkeypatch.setattr(recommendations, "RequestRecord", lambda: record)
    monkeypatch.setattr(
        recommendations.profile_service,
        "get_profile",
        _returns(UserProfile(session_id="session", profile_text="likes rock")),
    )
    monkeypatch.setattr(recommendations.planner, "plan", _returns(_Decision()))
    monkeypatch.setattr(recommendations, "build_constraints", _returns(object()))

    class _UnavailableOutbox:
        async def start(self):
            pass

        async def enqueue_and_commit(self, *_args, **_kwargs):
            raise RuntimeError("outbox is down")

    async def generate(*_args, **kwargs):
        return await recommendations._reply(
            None, db, "session", "reply", kwargs["record"], outbox=_UnavailableOutbox()
        )

    monkeypatch.setattr(
        recommendations.recommendation_service,
        "generate_recommendations",
        generate,
    )

    with caplog.at_level(logging.ERROR, logger="app.api.recommendations"):
        result = await recommendations.recommend(
            recommendations.RecommendationsRequest(message="more like that"),
            session_id="session",
            db=db,
        )

    assert result == recommendations._envelope("reply")
    assert "durable persistence enqueue failed" not in json.dumps(result)
    assert record.persistence_state == "enqueue_failed"
    assert record.response_delivery == {
        "status": "delivered",
        "delivered_tracks": [],
        "delivered_count": 0,
    }
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert errors and record.request_id in errors[0].getMessage()


async def test_normal_recommendation_returns_after_enqueue_before_worker_persistence(
    db, outbox, monkeypatch
):
    worker_started = asyncio.Event()
    persistence_finished = asyncio.Event()
    release_worker = asyncio.Event()
    enqueued_request_ids = []

    async def blocked_persistence(_session, _job):
        worker_started.set()
        await release_worker.wait()
        persistence_finished.set()

    outbox._persistence_callback = blocked_persistence
    db.add(UserProfile(session_id="durable-response", profile_text="likes rock"))
    await db.commit()

    async def plan(_session_id, _message, _db, record=None):
        record.planner_action = "recommend"
        return _Decision()

    async def generate(message, _limit, session_id, session, **kwargs):
        record = kwargs["record"]
        enqueued_request_ids.append(record.request_id)
        items = [{"artist": "Björk", "title": "Jóga"}]
        record.set_response_delivery(items)
        await record.finalize(
            session_id=session_id,
            db=session,
            persistence_payload={
                "kind": "assistant_recommendation_response",
                "user_message": {"content": message},
                "assistant_message": {"content": "here you go"},
                "recommendations": [
                    {
                        "source": "deezer",
                        "source_id": "joga",
                        "title": "Jóga",
                        "artist": "Björk",
                        "album": "Homogenic",
                        "cover_url": None,
                        "preview_url": "https://preview/joga",
                        "external_url": "https://example.test/joga",
                        "explanation": "a good fit",
                        "genres": ["art pop"],
                    }
                ],
            },
        )
        return {"items": items, "summary": "here you go", "source_counts": {}}

    monkeypatch.setattr(recommendations.planner, "plan", plan)
    monkeypatch.setattr(recommendations, "build_constraints", _returns(object()))
    monkeypatch.setattr(
        recommendations.recommendation_service,
        "generate_recommendations",
        generate,
    )

    try:
        result = await asyncio.wait_for(
            recommendations.recommend(
                recommendations.RecommendationsRequest(message="recommend something"),
                session_id="durable-response",
                db=db,
            ),
            timeout=0.5,
        )

        assert result["items"] == [{"artist": "Björk", "title": "Jóga"}]
        await asyncio.wait_for(worker_started.wait(), timeout=0.5)
        job = await outbox.get_job(enqueued_request_ids[0])
        assert job is not None
        assert job.state == "running"
        assert not persistence_finished.is_set()
    finally:
        release_worker.set()
        await outbox.drain(timeout=0.5)
