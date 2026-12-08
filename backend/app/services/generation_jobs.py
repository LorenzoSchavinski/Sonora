from __future__ import annotations

import asyncio
import logging
import uuid
from time import monotonic
from typing import Any, Awaitable, Callable

import httpx
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.llm.base import LLMMessage
from app.llm.fallback_telemetry import record_fallback
from app.llm.prompts.profile_prompt import (
    PROFILE_RESPONSE_FORMAT,
    build_playlist_profile_prompt,
    build_profile_generation_prompt,
)
from app.llm.roles import get_fallback_llm_for_role, get_llm_for_role
from app.models.generation_job import GenerationJob, GenerationJobSource
from app.services import profile_service
from app.services.memory_service import MemoryService
from app.services.playlist_import_service import (
    PlaylistImportError,
    PlaylistProviderError,
    Progress,
    deduplicate_tracks,
    extract_tracks_from_playlist,
    format_tracks_for_prompt,
)
from app.utc_time import utc_now

logger = logging.getLogger(__name__)

SessionFactory = Callable[[], AsyncSession]
ProfileWriter = Callable[[list[LLMMessage], GenerationJobSource], Awaitable[dict]]

# States a restart or a newer submission may still take over.
_ACTIVE = ("queued", "running")

_PROFILE_TEMPERATURE = 0.2
_PROFILE_MAX_TOKENS = 4000

# The user-facing message of each coded failure; provider detail stays in the log.
_PROFILE_LLM_FAILED = "Profile generation failed. Try again in a moment."
_TOO_FEW_TRACKS = "Playlist too short. At least 3 tracks required."
_INTERNAL_FAILURE = "Internal server error."

# Enrichment completes a track at a time; the row is not rewritten faster than this.
_PROGRESS_INTERVAL_SECONDS = 0.25


class GenerationJobsError(RuntimeError):
    pass


class GenerationError(Exception):
    """A failure the polling client is told about by code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


async def generate_profile(
    messages: list[LLMMessage], source: GenerationJobSource
) -> dict:
    """Primary provider, then one fallback attempt; `profile_llm_failed` means neither answered."""
    try:
        llm = get_llm_for_role("profile")
        return await llm.generate_json(
            messages,
            temperature=_PROFILE_TEMPERATURE,
            max_tokens=_PROFILE_MAX_TOKENS,
            response_format=PROFILE_RESPONSE_FORMAT,
        )
    except Exception as exc:
        logger.exception("profile generation from %s failed", source)
        primary_failure = exc

    try:
        # Acquisition inside the guard: a fallback naming a keyless provider
        # fails like the outage it is.
        llm = get_fallback_llm_for_role("profile")
        if llm is not None:
            record_fallback("profile")
            logger.warning("profile generation falling back to its secondary provider")
            return await llm.generate_json(
                messages,
                temperature=_PROFILE_TEMPERATURE,
                max_tokens=_PROFILE_MAX_TOKENS,
                response_format=PROFILE_RESPONSE_FORMAT,
            )
    except Exception as exc:
        logger.warning("profile fallback provider failed: %s: %s", type(exc).__name__, exc)
    raise GenerationError("profile_llm_failed", _PROFILE_LLM_FAILED) from primary_failure


class GenerationJobs:
    """Profile generation as a durable row plus one asyncio task per run, so a
    client polls progress instead of holding a request open for minutes."""

    def __init__(
        self, session_factory: SessionFactory, profile_writer: ProfileWriter
    ) -> None:
        self._session_factory = session_factory
        self._profile_writer = profile_writer
        self._tasks: dict[str, asyncio.Task[None]] = {}

    async def start(self) -> None:
        """Safe only here: no task of this process can be mid-job yet, so every
        unfinished row belongs to a process that died."""
        await self._interrupt()

    async def stop(self) -> None:
        await self._cancel(list(self._tasks))
        await self._interrupt()

    async def submit(
        self, user_id: str, source: GenerationJobSource, payload: dict[str, Any]
    ) -> str:
        """Queue one run for `user_id`, dropping whatever it had in flight."""
        await self._interrupt_user(user_id)
        job_id = str(uuid.uuid4())
        async with self._session_factory() as session:
            session.add(
                GenerationJob(
                    id=job_id, user_id=user_id, source=source, payload=payload
                )
            )
            await session.commit()
        task = asyncio.create_task(self._run(job_id))
        self._tasks[job_id] = task
        task.add_done_callback(lambda _task: self._tasks.pop(job_id, None))
        return job_id

    async def get_owned(self, user_id: str, job_id: str) -> GenerationJob | None:
        async with self._session_factory() as session:
            job = await session.get(GenerationJob, job_id)
            if job is None or job.user_id != user_id:
                return None
            session.expunge(job)
            return job

    async def run_inline(self, job_id: str) -> None:
        """Finish the job on the caller's task rather than by polling: awaits the
        task submit spawned, or runs the stages here when none is left."""
        task = self._tasks.get(job_id)
        if task is not None:
            await task
            return
        await self._run(job_id)

    async def _run(self, job_id: str) -> None:
        job = await self._claim(job_id)
        if job is None:
            return
        try:
            await self._stages(job)
        except GenerationError as error:
            logger.warning("generation job %s failed: %s", job_id, error.code)
            await self._write(
                job_id,
                status="failed",
                error={"code": error.code, "message": error.message},
            )
        except Exception:
            logger.exception("generation job %s failed", job_id)
            await self._write(
                job_id,
                status="failed",
                error={"code": "internal", "message": _INTERNAL_FAILURE},
            )

    async def _stages(self, job: GenerationJob) -> None:
        language = job.payload.get("language", "en")
        if job.source == "text":
            data = await self._compose(
                job.id, build_profile_generation_prompt(job.payload["description"]), "text"
            )
            await self._save(job.id, job.user_id, data, language)
            return
        tracks, catalog = await self._import(job.id, job.payload["url"])
        data = await self._compose(
            job.id, build_playlist_profile_prompt(format_tracks_for_prompt(tracks)), "playlist"
        )
        await self._save(
            job.id, job.user_id, data, language, catalog=catalog, seen=tracks
        )

    async def _import(self, job_id: str, url: str) -> tuple[list[dict], str]:
        await self._write(job_id, stage="fetching")
        try:
            tracks, _truncated, catalog = await extract_tracks_from_playlist(
                url, self._progress(job_id)
            )
        except (PlaylistProviderError, httpx.HTTPError) as exc:
            logger.warning("playlist provider failed: %s", type(exc).__name__)
            raise GenerationError(
                "playlist_unreachable", PlaylistProviderError.user_message
            ) from exc
        except PlaylistImportError as exc:
            logger.warning("track extraction failed: %s", type(exc).__name__)
            raise GenerationError("playlist_invalid", exc.user_message) from exc
        tracks = deduplicate_tracks(tracks)
        if len(tracks) < 3:
            raise GenerationError("too_few_tracks", _TOO_FEW_TRACKS)
        return tracks, catalog

    async def _compose(
        self, job_id: str, messages: list[LLMMessage], source: GenerationJobSource
    ) -> dict:
        await self._write(job_id, stage="writing", done=0, total=None)
        return await self._profile_writer(messages, source)

    async def _save(
        self,
        job_id: str,
        user_id: str,
        data: dict,
        language: str,
        *,
        catalog: str | None = None,
        seen: list[dict] | None = None,
    ) -> None:
        """One commit covers profile, seen tracks and the succeeded job: no
        outcome a client can poll survives a write that rolled back."""
        await self._write(job_id, stage="saving")
        async with self._session_factory() as session:
            profile = await profile_service.save_profile(
                session, user_id, data, language=language, preferred_catalog=catalog
            )
            if seen is not None:
                # The imported playlist counts as already heard.
                await MemoryService(session).add_seen_tracks(
                    profile.id, seen, source="playlist_import"
                )
            job = await session.get(GenerationJob, job_id)
            job.status = "succeeded"
            job.result = profile_service.serialize_profile(profile)
            await session.commit()

    def _progress(self, job_id: str) -> Progress:
        """Enrichment counters for one job: rate-limited except the final one, and
        serialized so a slow early write can't land after a later one."""
        last = 0.0
        lock = asyncio.Lock()

        async def report(done: int, total: int) -> None:
            nonlocal last
            now = monotonic()
            if done < total and now - last < _PROGRESS_INTERVAL_SECONDS:
                return
            last = now
            async with lock:
                await self._write(job_id, stage="enriching", done=done, total=total)

        return report

    async def _claim(self, job_id: str) -> GenerationJob | None:
        """Take the job for this frame; a second runner for the same id gets None."""
        async with self._session_factory() as session:
            claimed = await session.execute(
                update(GenerationJob)
                .where(GenerationJob.id == job_id, GenerationJob.status == "queued")
                .values(status="running", updated_at=utc_now())
            )
            if not claimed.rowcount:
                await session.rollback()
                return None
            job = await session.get(GenerationJob, job_id)
            await session.commit()
            session.expunge(job)
            return job

    async def _write(self, job_id: str, **values: Any) -> None:
        """One short transaction per stage, progress step or outcome."""
        async with self._session_factory() as session:
            await session.execute(
                update(GenerationJob)
                .where(GenerationJob.id == job_id)
                .values(updated_at=utc_now(), **values)
            )
            await session.commit()

    async def _interrupt_user(self, user_id: str) -> None:
        async with self._session_factory() as session:
            job_ids = list(
                await session.scalars(
                    select(GenerationJob.id).where(
                        GenerationJob.user_id == user_id,
                        GenerationJob.status.in_(_ACTIVE),
                    )
                )
            )
        if not job_ids:
            return
        await self._cancel(job_ids)
        await self._interrupt(GenerationJob.id.in_(job_ids))

    async def _interrupt(self, *scope) -> None:
        """Mark unfinished rows interrupted; a run that finished on its own
        between the cancellation and here keeps its outcome."""
        async with self._session_factory() as session:
            await session.execute(
                update(GenerationJob)
                .where(GenerationJob.status.in_(_ACTIVE), *scope)
                .values(status="interrupted", updated_at=utc_now())
            )
            await session.commit()

    async def _cancel(self, job_ids: list[str]) -> None:
        """Stop the tasks running `job_ids` and wait for their frames to unwind."""
        popped = (self._tasks.pop(job_id, None) for job_id in job_ids)
        tasks = [task for task in popped if task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


_configured_jobs: GenerationJobs | None = None


def configure_generation_jobs(jobs: GenerationJobs | None) -> None:
    global _configured_jobs
    _configured_jobs = jobs


def get_configured_generation_jobs() -> GenerationJobs:
    if _configured_jobs is None:
        raise GenerationJobsError("generation jobs are not configured")
    return _configured_jobs
