from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Mapping

from sqlalchemy import and_, func, select, update
from sqlalchemy.exc import (
    DBAPIError,
    DisconnectionError,
    IntegrityError,
    InterfaceError,
    OperationalError,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.models.persistence_job import PERSISTENCE_PAYLOAD_VERSION, PersistenceJob

logger = logging.getLogger(__name__)


PersistenceCallback = Callable[[AsyncSession, PersistenceJob], Awaitable[None]]
TelemetryCallback = Callable[[PersistenceJob], Awaitable[None]]
SessionFactory = Callable[[], AsyncSession]
_OUTBOX_INFO_KEY = "sonora.persistence_outbox"


class PersistenceOutboxError(RuntimeError):
    pass


class PersistenceEnqueueError(PersistenceOutboxError):
    pass


class PersistenceCommitError(PersistenceEnqueueError):
    def __init__(self, error: BaseException) -> None:
        super().__init__("persistence enqueue commit failed")
        self.error = error


class MalformedPayloadError(ValueError, PersistenceOutboxError):
    pass


class PermanentPersistenceError(PersistenceOutboxError):
    pass


class PermanentTelemetryError(PersistenceOutboxError):
    pass


class TransientDatabaseError(PersistenceOutboxError):
    pass


@dataclass(frozen=True)
class EnqueueResult:
    job: PersistenceJob
    created: bool

    @property
    def id(self) -> int:
        return self.job.id

    @property
    def request_id(self) -> str:
        return self.job.request_id


@dataclass(frozen=True)
class QueueHealth:
    queued: int
    running: int
    succeeded: int
    failed: int
    oldest_queued: datetime | None
    last_error: str | None


@dataclass(frozen=True)
class DrainResult:
    processed: int
    failed: int
    timed_out: bool


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def is_transient_database_error(error: BaseException) -> bool:
    if isinstance(error, TransientDatabaseError):
        return True
    if isinstance(error, (OperationalError, InterfaceError, DisconnectionError)):
        return True
    return isinstance(error, DBAPIError) and error.connection_invalidated


def _is_transient_no_progress(error: BaseException) -> bool:
    return (
        isinstance(error, OperationalError)
        and "database is locked" in str(error).lower()
    )


def _error_text(error: BaseException) -> str:
    return f"{type(error).__name__}: {error}"


def sanitize_error_text(value: str | BaseException | None) -> str | None:
    if value is None:
        return None
    text = str(value).splitlines()[0].strip()
    if not text:
        return None
    text = re.sub(
        r"(?i)\b(password|token|secret|api[_-]?key|authorization)\b\s*[:=].*",
        r"\1=[redacted]",
        text,
    )
    return text[:253] + "..." if len(text) > 256 else text


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _json_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, Mapping):
        raise MalformedPayloadError("persistence payload must be a JSON object")
    try:
        encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False)
        decoded = json.loads(encoded)
    except (TypeError, ValueError) as error:
        raise MalformedPayloadError("persistence payload is not valid JSON") from error
    if not isinstance(decoded, dict):
        raise MalformedPayloadError("persistence payload must be a JSON object")
    return decoded


def _canonical_payload(payload: Mapping[str, Any]) -> str:
    return json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )


class PersistenceOutbox:
    """Durable job queue processed by this process's one worker task, one
    outcome per job: ``queued -> running -> succeeded | failed``."""

    def __init__(
        self,
        session_factory: SessionFactory,
        persistence_callback: PersistenceCallback,
        telemetry_callback: TelemetryCallback,
        *,
        settings: Settings | None = None,
        clock: Callable[[], datetime] = utc_now,
        sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._session_factory = session_factory
        self._persistence_callback = persistence_callback
        self._telemetry_callback = telemetry_callback
        self._settings = settings or get_settings()
        self._clock = clock
        self._sleep = sleeper
        self._max_attempts = self._settings.PERSISTENCE_MAX_ATTEMPTS
        self._retry_delays = tuple(self._settings.PERSISTENCE_RETRY_DELAYS_SECONDS)
        self._drain_timeout = self._settings.PERSISTENCE_DRAIN_TIMEOUT_SECONDS
        self._poll_seconds = self._settings.PERSISTENCE_POLL_SECONDS
        if self._max_attempts < 1:
            raise ValueError("PERSISTENCE_MAX_ATTEMPTS must be at least 1")
        if not self._retry_delays or any(delay < 0 for delay in self._retry_delays):
            raise ValueError("PERSISTENCE_RETRY_DELAYS_SECONDS must be nonempty")
        if self._drain_timeout <= 0 or self._poll_seconds <= 0:
            raise ValueError("persistence timeouts and polling must be positive")

        self._admission_lock = asyncio.Lock()
        self._accepting = True
        self._stop_event = asyncio.Event()
        self._wake_event = asyncio.Event()
        self._worker_task: asyncio.Task[None] | None = None
        self._stopping = False
        self._last_drain = DrainResult(0, 0, False)
        self._last_error: str | None = None
        # request_ids terminal in the DB but still mid-telemetry.
        self._settling: set[str] = set()

    def _now(self) -> datetime:
        return _as_utc(self._clock())

    def _retry_delay(self, attempt_count: int) -> float:
        index = min(max(attempt_count - 1, 0), len(self._retry_delays) - 1)
        return self._retry_delays[index]

    @property
    def worker_state(self) -> str:
        if self._worker_task is None or self._worker_task.done():
            return "stopped"
        if self._stopping:
            return "stopping"
        return "running"

    @property
    def accepting(self) -> bool:
        return self._accepting

    def notify(self) -> None:
        self._wake_event.set()

    async def enqueue_in_transaction(
        self,
        session: AsyncSession,
        request_id: str,
        session_id: str,
        payload: Mapping[str, Any],
        *,
        payload_schema_version: int = PERSISTENCE_PAYLOAD_VERSION,
    ) -> EnqueueResult:
        """Add a job to the caller's transaction without committing it."""
        self._ensure_accepting()
        if not isinstance(request_id, str) or not request_id or len(request_id) > 128:
            raise ValueError("request_id must be a nonempty string of at most 128 characters")
        if not isinstance(session_id, str) or not session_id or len(session_id) > 64:
            raise ValueError("session_id must be a nonempty string of at most 64 characters")
        if (
            not isinstance(payload_schema_version, int)
            or isinstance(payload_schema_version, bool)
            or payload_schema_version < 1
        ):
            raise ValueError("payload_schema_version must be at least 1")
        payload_value = _json_payload(payload)
        existing = await self._find_job(session, request_id)
        if existing is not None:
            self._assert_duplicate_matches(
                existing,
                session_id=session_id,
                payload_schema_version=payload_schema_version,
                payload=payload_value,
            )
            return EnqueueResult(existing, False)
        now = self._now()
        job = PersistenceJob(
            request_id=request_id,
            session_id=session_id,
            payload_schema_version=payload_schema_version,
            payload=payload_value,
            state="queued",
            attempt_count=0,
            next_attempt_at=now,
            created_at=now,
            updated_at=now,
        )
        # No nested savepoint: on SQLite its outermost RELEASE can commit
        # before the caller commits.
        session.add(job)
        try:
            await session.flush()
        except IntegrityError:
            await session.rollback()
            async with self._session_factory() as fresh_session:
                existing = await self._find_job(fresh_session, request_id)
            if existing is None:
                raise
            self._assert_duplicate_matches(
                existing,
                session_id=session_id,
                payload_schema_version=payload_schema_version,
                payload=payload_value,
            )
            return EnqueueResult(existing, False)
        return EnqueueResult(job, True)

    async def enqueue_and_commit(
        self,
        session: AsyncSession,
        request_id: str,
        session_id: str,
        payload: Mapping[str, Any],
        *,
        payload_schema_version: int = PERSISTENCE_PAYLOAD_VERSION,
    ) -> EnqueueResult:
        """Admit, enqueue, and commit one request as one lifecycle operation."""
        async with self._admission_lock:
            self._ensure_accepting()
            try:
                result = await self.enqueue_in_transaction(
                    session,
                    request_id,
                    session_id,
                    payload,
                    payload_schema_version=payload_schema_version,
                )
            except BaseException:
                await session.rollback()
                raise
            try:
                await session.commit()
            except BaseException as error:
                await session.rollback()
                # Ambiguous commit: the error may have fired after the INSERT
                # durably committed, so read the row back before failing.
                persisted = await self._job_if_persisted(request_id)
                if persisted is not None:
                    logger.warning(
                        "persistence enqueue commit raised after persisting "
                        "request %s (%s)", request_id, type(error).__name__,
                    )
                    self._wake_event.set()
                    return EnqueueResult(persisted, result.created)
                if isinstance(error, Exception):
                    raise PersistenceCommitError(error) from error
                raise
        self._wake_event.set()
        return result

    async def _job_if_persisted(self, request_id: str) -> PersistenceJob | None:
        """Post-failure readback of ``request_id``'s row, in a fresh session. Its
        own errors are logged and dropped, never replacing the original."""
        try:
            return await self.get_job(request_id)
        except Exception as readback_error:
            logger.warning(
                "persistence enqueue readback failed for %s: %s",
                request_id, type(readback_error).__name__,
            )
            return None

    async def get_job(self, request_id: str) -> PersistenceJob | None:
        async with self._session_factory() as session:
            job = await self._find_job(session, request_id)
            return job

    async def last_job_unsettled(self, session_id: str) -> bool:
        """Whether this session's newest job hasn't reached durable success, i.e.
        writes a reader cannot rely on yet. A retried job that later succeeds no
        longer counts, even if an older attempt for the same session failed."""
        async with self._session_factory() as session:
            newest_state = await session.scalar(
                select(PersistenceJob.state)
                .where(PersistenceJob.session_id == session_id)
                .order_by(PersistenceJob.id.desc())
                .limit(1)
            )
            return newest_state is not None and newest_state != "succeeded"

    async def claim_next(self) -> PersistenceJob | None:
        now = self._now()
        claimable = self._claimable(now)
        async with self._session_factory() as session:
            try:
                candidate = await session.execute(
                    select(PersistenceJob.id)
                    .where(claimable)
                    .order_by(PersistenceJob.next_attempt_at, PersistenceJob.id)
                    .limit(1)
                )
                job_id = candidate.scalar_one_or_none()
                if job_id is None:
                    await session.rollback()
                    return None

                result = await session.execute(
                    update(PersistenceJob)
                    .where(PersistenceJob.id == job_id)
                    .where(claimable)
                    .values(
                        state="running",
                        attempt_count=PersistenceJob.attempt_count + 1,
                        claimed_at=now,
                        updated_at=now,
                    )
                )
                if not result.rowcount:
                    await session.rollback()
                    return None
                await session.commit()
            except Exception as error:
                await session.rollback()
                if _is_transient_no_progress(error):
                    # The next poll retries without advancing attempt_count.
                    self._last_error = sanitize_error_text(error)
                    return None
                raise
            # The row is ``running`` and only this frame can hand it over, so a
            # failed read must release the claim, not strand it until restart.
            try:
                job = await session.get(PersistenceJob, job_id)
                if job is None:
                    return None
                session.expunge(job)
                return job
            except BaseException as error:
                await session.rollback()
                await self._release_claim(job_id)
                if isinstance(error, Exception) and _is_transient_no_progress(error):
                    self._last_error = sanitize_error_text(error)
                    return None
                raise

    async def _release_claim(self, job_id: int) -> None:
        """Flip a claimed-but-unread job back to ``queued``. ``attempt_count``
        stays as the claim UPDATE set it — the job never reached the worker."""
        now = self._now()
        await self._commit_update(
            update(PersistenceJob)
            .where(PersistenceJob.id == job_id, PersistenceJob.state == "running")
            .values(state="queued", next_attempt_at=now, updated_at=now)
        )

    async def recover_interrupted_jobs(self) -> int:
        """Flip every ``running`` job back to ``queued``. Startup-only: such a row
        is one a dead process left behind, and its transaction never committed."""
        now = self._now()
        async with self._session_factory() as session:
            try:
                result = await session.execute(
                    update(PersistenceJob)
                    .where(PersistenceJob.state == "running")
                    .values(
                        state="queued",
                        next_attempt_at=now,
                        updated_at=now,
                        failed_at=None,
                        last_error="interrupted job recovered at startup",
                    )
                )
                await session.commit()
                return result.rowcount or 0
            except Exception as error:
                await session.rollback()
                if _is_transient_no_progress(error):
                    self._last_error = sanitize_error_text(error)
                    return 0
                raise

    async def process_next(self) -> PersistenceJob | None:
        """Claim one job, persist it, flip it terminal, then emit its row.
        Telemetry runs after the commit, so a sink failure cannot requeue it."""
        job = await self.claim_next()
        if job is None:
            return None
        self._settling.add(job.request_id)
        try:
            try:
                async with self._session_factory() as session:
                    try:
                        await self._persistence_callback(session, job)
                        now = self._now()
                        result = await session.execute(
                            update(PersistenceJob)
                            .where(
                                PersistenceJob.id == job.id,
                                PersistenceJob.state == "running",
                            )
                            .values(
                                state="succeeded",
                                next_attempt_at=now,
                                updated_at=now,
                                last_error=None,
                                succeeded_at=now,
                            )
                        )
                        if not result.rowcount:
                            raise PersistenceOutboxError(
                                f"persistence job {job.id} is no longer running"
                            )
                        await session.commit()
                    except BaseException:
                        await session.rollback()
                        raise
            except asyncio.CancelledError:
                raise
            except Exception as error:
                await self._record_failure(job, error)
            else:
                await self._emit_terminal_telemetry(job.id)
            return await self._require_job(job.request_id)
        finally:
            self._settling.discard(job.request_id)

    async def emit_telemetry_backlog(self) -> int:
        """Re-emit every terminal job still owing telemetry, returning how many
        the sink accepted. Startup-only, after ``recover_interrupted_jobs``."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(PersistenceJob.id)
                .where(
                    PersistenceJob.state.in_({"succeeded", "failed"}),
                    PersistenceJob.telemetry_emitted_at.is_(None),
                )
                .order_by(PersistenceJob.id)
            )
            job_ids = list(result.scalars().all())
        emitted = 0
        for job_id in job_ids:
            emitted += int(await self._emit_terminal_telemetry(job_id))
        return emitted

    async def _emit_terminal_telemetry(self, job_id: int) -> bool:
        """Emit one terminal job's row and stamp ``telemetry_emitted_at``. A
        failed emission appends to ``last_error`` and returns False."""
        async with self._session_factory() as session:
            job = await session.get(PersistenceJob, job_id)
            if job is None:
                return False
            session.expunge(job)
        if job.state not in {"succeeded", "failed"} or job.telemetry_emitted_at is not None:
            return False
        try:
            await self._telemetry_callback(job)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            emission_error = f"telemetry emission failed: {_error_text(error)}"
            self._last_error = sanitize_error_text(emission_error)
            logger.error(
                "persistence job %s (%s) %s", job.id, job.request_id, emission_error
            )
            last_error = (
                f"{job.last_error} | {emission_error}" if job.last_error else emission_error
            )
            await self._commit_update(
                update(PersistenceJob)
                .where(PersistenceJob.id == job.id)
                .values(updated_at=self._now(), last_error=last_error)
            )
            return False
        now = self._now()
        await self._commit_update(
            update(PersistenceJob)
            .where(PersistenceJob.id == job.id)
            .values(telemetry_emitted_at=now, updated_at=now)
        )
        return True

    async def queue_health(self) -> QueueHealth:
        async with self._session_factory() as session:
            counts_result = await session.execute(
                select(PersistenceJob.state, func.count(PersistenceJob.id)).group_by(
                    PersistenceJob.state
                )
            )
            counts = {state: count for state, count in counts_result.all()}
            oldest = await session.scalar(
                select(func.min(PersistenceJob.created_at)).where(
                    PersistenceJob.state == "queued"
                )
            )
            last_error = await session.scalar(
                select(PersistenceJob.last_error)
                .where(PersistenceJob.last_error.is_not(None))
                .order_by(PersistenceJob.updated_at.desc(), PersistenceJob.id.desc())
                .limit(1)
            )
            return QueueHealth(
                queued=counts.get("queued", 0),
                running=counts.get("running", 0),
                succeeded=counts.get("succeeded", 0),
                failed=counts.get("failed", 0),
                oldest_queued=_as_utc(oldest) if oldest is not None else None,
                last_error=self._last_error or sanitize_error_text(last_error),
            )

    async def wait_for_job(
        self,
        request_id: str,
        *,
        timeout: float | None = None,
    ) -> PersistenceJob:
        deadline = None if timeout is None else asyncio.get_running_loop().time() + timeout
        while True:
            job = await self.get_job(request_id)
            if job is None:
                raise LookupError(f"unknown persistence job {request_id!r}")
            # Terminal state commits before telemetry, so a terminal row alone
            # does not mean the row was emitted.
            if job.state in {"succeeded", "failed"} and request_id not in self._settling:
                return job
            if deadline is not None:
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise TimeoutError(f"persistence job {request_id!r} did not finish")
                await self._sleep(min(self._poll_seconds, remaining))
            else:
                await self._sleep(self._poll_seconds)

    async def drain(self, *, timeout: float | None = None) -> DrainResult:
        limit = self._drain_timeout if timeout is None else timeout
        if limit < 0:
            raise ValueError("drain timeout cannot be negative")
        deadline = asyncio.get_running_loop().time() + limit
        processed = 0
        failed = 0
        while True:
            if asyncio.get_running_loop().time() >= deadline:
                failed += await self._fail_nonterminal("shutdown drain deadline exceeded")
                result = DrainResult(processed, failed, True)
                self._last_drain = result
                return result
            job = await self.process_next()
            if job is not None:
                processed += 1
                failed += int(job.state == "failed")
                continue
            health = await self.queue_health()
            # Empty queue is not enough: the worker may sit between a terminal
            # commit and its emission. Drained means every row was attempted.
            if health.queued + health.running == 0 and not self._settling:
                result = DrainResult(processed, failed, False)
                self._last_drain = result
                return result
            remaining = deadline - asyncio.get_running_loop().time()
            await self._sleep(min(self._poll_seconds, max(0.0, remaining)))

    async def start(self) -> None:
        async with self._admission_lock:
            if self._stopping or not self._accepting:
                raise RuntimeError("persistence outbox is stopping or stopped")
            if self._worker_task is None or self._worker_task.done():
                # Safe only here: no other worker can be mid-job at start, so
                # every stuck job and owed row belongs to a previous process.
                await self.recover_interrupted_jobs()
                await self.emit_telemetry_backlog()
            self._start_locked()

    async def stop(self, *, timeout: float | None = None) -> DrainResult:
        self._stopping = True
        async with self._admission_lock:
            self._accepting = False
            self._stop_event.set()
            self._wake_event.set()
            task = self._worker_task
        if task is None:
            return await self.drain(timeout=timeout)
        limit = self._drain_timeout if timeout is None else timeout
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=limit)
        except asyncio.TimeoutError:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.gather(task, return_exceptions=True)
            failed = await self._fail_nonterminal("shutdown stop deadline exceeded")
            self._last_drain = DrainResult(0, failed, True)
        return self._last_drain

    def _start_locked(self) -> None:
        if self._stopping or not self._accepting:
            raise RuntimeError("persistence outbox is stopping or stopped")
        if self._worker_task is not None and not self._worker_task.done():
            return
        self._stop_event.clear()
        self._wake_event.clear()
        self._worker_task = asyncio.create_task(self._worker_loop())

    def _ensure_accepting(self) -> None:
        if self._stopping or not self._accepting:
            raise PersistenceEnqueueError(
                "persistence outbox is not accepting enqueues"
            )

    async def _worker_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                if await self.process_next() is not None:
                    continue
            except asyncio.CancelledError:
                raise
            except Exception as error:
                self._last_error = sanitize_error_text(error)
                logger.error(
                    "persistence worker iteration failed: %s",
                    self._last_error,
                )
            self._wake_event.clear()
            try:
                await asyncio.wait_for(self._wake_event.wait(), timeout=self._poll_seconds)
            except asyncio.TimeoutError:
                pass
        await self.drain(timeout=self._drain_timeout)

    async def _record_failure(
        self,
        job: PersistenceJob,
        error: BaseException,
    ) -> None:
        """Requeue a transiently failed persistence attempt or fail the job. A
        job that goes terminal emits its telemetry row right after."""
        retry = (
            is_transient_database_error(error)
            and job.attempt_count < self._max_attempts
        )
        now = self._now()
        values: dict[str, Any] = {
            "updated_at": now,
            "last_error": _error_text(error),
        }
        if retry:
            values.update(
                state="queued",
                next_attempt_at=now
                + timedelta(seconds=self._retry_delay(job.attempt_count)),
            )
        else:
            values.update(
                state="failed",
                next_attempt_at=now,
                failed_at=now,
            )
        await self._commit_update(
            update(PersistenceJob)
            .where(
                PersistenceJob.id == job.id,
                PersistenceJob.state == "running",
            )
            .values(**values)
        )
        if not retry:
            await self._emit_terminal_telemetry(job.id)

    async def _commit_update(self, statement) -> None:
        """Run one UPDATE in its own session and commit it. Retried on transient
        errors; a non-transient error or the last attempt propagates."""
        update_attempts = len(self._retry_delays) + 1
        for update_attempt in range(update_attempts):
            try:
                async with self._session_factory() as session:
                    try:
                        await session.execute(statement)
                        await session.commit()
                    except BaseException:
                        await session.rollback()
                        raise
                return
            except asyncio.CancelledError:
                raise
            except Exception as update_error:
                self._last_error = sanitize_error_text(update_error)
                if (
                    not is_transient_database_error(update_error)
                    or update_attempt == update_attempts - 1
                ):
                    raise
                await self._sleep(self._retry_delay(update_attempt + 1))

        raise RuntimeError("update did not complete")

    async def _fail_nonterminal(self, message: str) -> int:
        """Fail every queued or running job, then emit each one's row. Shutdown-
        only; ids are selected first so the emission loop matches the flips."""
        now = self._now()
        error_text = sanitize_error_text(message)
        targets: list[tuple[int, str]] = []
        async with self._session_factory() as session:
            try:
                rows = await session.execute(
                    select(PersistenceJob.id, PersistenceJob.request_id)
                    .where(PersistenceJob.state.in_({"queued", "running"}))
                    .order_by(PersistenceJob.id)
                )
                targets = [(job_id, request_id) for job_id, request_id in rows.all()]
                if not targets:
                    await session.rollback()
                    return 0
                for _job_id, request_id in targets:
                    self._settling.add(request_id)
                result = await session.execute(
                    update(PersistenceJob)
                    .where(
                        PersistenceJob.id.in_([job_id for job_id, _ in targets]),
                        PersistenceJob.state.in_({"queued", "running"}),
                    )
                    .values(
                        state="failed",
                        next_attempt_at=now,
                        updated_at=now,
                        failed_at=now,
                        last_error=error_text,
                    )
                )
                await session.commit()
                failed = result.rowcount or 0
            except BaseException:
                await session.rollback()
                for _job_id, request_id in targets:
                    self._settling.discard(request_id)
                raise
        try:
            for job_id, _request_id in targets:
                await self._emit_terminal_telemetry(job_id)
        finally:
            for _job_id, request_id in targets:
                self._settling.discard(request_id)
        return failed

    def _claimable(self, now: datetime):
        return and_(
            PersistenceJob.state == "queued",
            PersistenceJob.next_attempt_at <= now,
        )

    @staticmethod
    async def _find_job(session: AsyncSession, request_id: str) -> PersistenceJob | None:
        result = await session.execute(
            select(PersistenceJob).where(PersistenceJob.request_id == request_id)
        )
        job = result.scalar_one_or_none()
        if job is not None:
            session.expunge(job)
        return job

    @staticmethod
    def _assert_duplicate_matches(
        existing: PersistenceJob,
        *,
        session_id: str,
        payload_schema_version: int,
        payload: Mapping[str, Any],
    ) -> None:
        if (
            existing.session_id != session_id
            or existing.payload_schema_version != payload_schema_version
            or _canonical_payload(existing.payload) != _canonical_payload(payload)
        ):
            raise PersistenceEnqueueError(
                "request_id already has a conflicting persistence payload"
            )

    async def _require_job(self, request_id: str) -> PersistenceJob:
        job = await self.get_job(request_id)
        if job is None:
            raise LookupError(f"persistence job {request_id!r} disappeared")
        return job


_configured_outbox: PersistenceOutbox | None = None


def get_bound_outbox(session: AsyncSession) -> PersistenceOutbox | None:
    """The outbox bound to ``session``, if any. Production never binds one and
    falls back to the process global; only tests bind per session."""
    return session.sync_session.info.get(_OUTBOX_INFO_KEY)


def configure_outbox(outbox: PersistenceOutbox | None) -> None:
    global _configured_outbox
    _configured_outbox = outbox


def get_configured_outbox() -> PersistenceOutbox:
    if _configured_outbox is None:
        raise PersistenceEnqueueError("persistence outbox is not configured")
    return _configured_outbox
