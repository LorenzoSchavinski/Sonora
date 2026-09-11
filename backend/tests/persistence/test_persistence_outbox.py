import asyncio

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import Settings
from app.database import Base, _install_sqlite_pragmas
from app.services.persistence_outbox import (
    PermanentPersistenceError,
    PersistenceOutbox,
    TransientDatabaseError,
)


@pytest.fixture
async def session_factory(tmp_path):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'persistence_outbox.db'}",
        poolclass=NullPool,
    )
    _install_sqlite_pragmas(engine)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        yield async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    finally:
        await engine.dispose()


def _settings(**overrides) -> Settings:
    values = {
        "PERSISTENCE_RETRY_DELAYS_SECONDS": (0.0, 0.0, 0.0, 0.0),
        "PERSISTENCE_POLL_SECONDS": 0.01,
        "PERSISTENCE_DRAIN_TIMEOUT_SECONDS": 0.5,
    }
    values.update(overrides)
    return Settings(**values)


async def _enqueue(
    outbox: PersistenceOutbox,
    session_factory,
    request_id: str,
    session_id: str = "session-1",
    payload=None,
    **kwargs,
):
    """Enqueue through the one production entry point, on a fresh session."""
    async with session_factory() as session:
        return await outbox.enqueue_and_commit(
            session, request_id, session_id, payload if payload is not None else {}, **kwargs
        )


async def test_enqueue_duplicate_is_idempotent(session_factory):
    """The same request_id enqueued twice commits once: the second call
    returns the first job instead of writing a duplicate."""
    outbox = PersistenceOutbox(
        session_factory,
        lambda _session, _job: asyncio.sleep(0),
        lambda _job: asyncio.sleep(0),
        settings=_settings(),
    )

    first = await _enqueue(outbox, session_factory, "request-1", "session-1", {"value": 1})
    second = await _enqueue(outbox, session_factory, "request-1", "session-1", {"value": 1})

    assert first.created is True
    assert second.created is False
    assert second.id == first.id
    assert second.job.session_id == "session-1"
    assert second.job.payload == {"value": 1}


async def test_claim_is_conditional_and_duplicate_claim_is_empty(session_factory):
    """One worker claiming a queued job flips it to running; a second claim
    attempt on the same row finds nothing left to take."""
    outbox = PersistenceOutbox(
        session_factory,
        lambda _session, _job: asyncio.sleep(0),
        lambda _job: asyncio.sleep(0),
        settings=_settings(),
    )
    await _enqueue(outbox, session_factory, "request-1")

    claimed = await outbox.claim_next()
    duplicate = await outbox.claim_next()

    assert claimed is not None
    assert claimed.state == "running"
    assert claimed.attempt_count == 1
    assert duplicate is None


async def test_permanent_failure_does_not_retry(session_factory):
    """A PermanentPersistenceError fails the job on the first attempt with no
    retry, unlike a transient error which would requeue."""
    calls = 0

    async def fail(_session, _job):
        nonlocal calls
        calls += 1
        raise PermanentPersistenceError("invalid persistence work")

    outbox = PersistenceOutbox(
        session_factory,
        fail,
        lambda _job: asyncio.sleep(0),
        settings=_settings(),
    )
    await _enqueue(outbox, session_factory, "request-1")

    job = await outbox.process_next()

    assert job is not None and job.state == "failed"
    assert calls == 1


async def test_worker_survives_iteration_exception_and_keeps_processing(session_factory):
    """One iteration's unexpected exception is swallowed by the loop, not
    fatal to it: the next job still gets processed on a later iteration."""
    outbox = PersistenceOutbox(
        session_factory,
        lambda _session, _job: asyncio.sleep(0),
        lambda _job: asyncio.sleep(0),
        settings=_settings(),
    )
    real_claim_next = outbox.claim_next
    calls = 0

    async def flaky_claim_next():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("boom")
        return await real_claim_next()

    outbox.claim_next = flaky_claim_next

    await outbox.start()
    try:
        await _enqueue(outbox, session_factory, "request-1")
        job = await outbox.wait_for_job("request-1", timeout=2.0)
    finally:
        await outbox.stop()

    assert calls >= 2
    assert job.state == "succeeded"


async def test_retry_exhaustion_fails_the_job(session_factory):
    """A transient failure retries up to PERSISTENCE_MAX_ATTEMPTS times; once
    exhausted, the job is recorded as failed instead of requeued forever."""
    calls = 0

    async def always_transient(_session, _job):
        nonlocal calls
        calls += 1
        raise TransientDatabaseError("db hiccup")

    outbox = PersistenceOutbox(
        session_factory,
        always_transient,
        lambda _job: asyncio.sleep(0),
        settings=_settings(PERSISTENCE_MAX_ATTEMPTS=2),
    )
    await _enqueue(outbox, session_factory, "request-1")

    first = await outbox.process_next()
    assert first is not None and first.state == "queued"

    second = await outbox.process_next()

    assert second is not None and second.state == "failed"
    assert calls == 2


async def test_last_job_unsettled_true_when_newest_job_failed(session_factory):
    """A newest job that reached a terminal failure still counts as unsettled:
    its writes never landed, so a reader must keep withholding the pool."""

    async def fail(_session, _job):
        raise PermanentPersistenceError("bad payload")

    outbox = PersistenceOutbox(
        session_factory, fail, lambda _job: asyncio.sleep(0), settings=_settings()
    )
    await _enqueue(outbox, session_factory, "request-1", "session-1")

    job = await outbox.process_next()

    assert job is not None and job.state == "failed"
    assert await outbox.last_job_unsettled("session-1") is True


async def test_last_job_unsettled_false_when_newest_job_succeeded_despite_older_failure(
    session_factory,
):
    """An older failed job for the session no longer withholds the pool once a
    newer job for the same session has succeeded."""

    async def persist(_session, job):
        if job.request_id == "request-1":
            raise PermanentPersistenceError("bad payload")

    outbox = PersistenceOutbox(
        session_factory, persist, lambda _job: asyncio.sleep(0), settings=_settings()
    )
    await _enqueue(outbox, session_factory, "request-1", "session-1")
    first = await outbox.process_next()
    assert first is not None and first.state == "failed"

    await _enqueue(outbox, session_factory, "request-2", "session-1")
    second = await outbox.process_next()
    assert second is not None and second.state == "succeeded"

    assert await outbox.last_job_unsettled("session-1") is False


async def test_shutdown_is_bounded_and_retains_failed_jobs(session_factory):
    """The shutdown deadline fails what is left, and each failed job still gets
    its telemetry row."""
    emitted = []

    async def slow(_session, _job):
        await asyncio.sleep(1)

    async def emit(job):
        emitted.append((job.request_id, job.state, job.last_error))

    outbox = PersistenceOutbox(
        session_factory,
        slow,
        emit,
        settings=_settings(PERSISTENCE_DRAIN_TIMEOUT_SECONDS=0.01),
    )
    await outbox.start()
    await _enqueue(outbox, session_factory, "request-1")
    await _enqueue(outbox, session_factory, "request-2")

    result = await outbox.stop(timeout=0.01)
    first = await outbox.get_job("request-1")
    second = await outbox.get_job("request-2")

    assert result.timed_out is True
    assert result.failed == 2
    assert first is not None and first.state == "failed"
    assert second is not None and second.state == "failed"
    assert first.telemetry_emitted_at is not None
    assert second.telemetry_emitted_at is not None
    assert [(request_id, state) for request_id, state, _error in emitted] == [
        ("request-1", "failed"),
        ("request-2", "failed"),
    ]
    assert all(error for _request_id, _state, error in emitted)
