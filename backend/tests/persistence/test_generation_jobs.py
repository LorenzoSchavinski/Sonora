"""Profile generation as a durable job: the stages a run walks, the counters it
publishes, its coded failures, and the runs a restart or a resubmit takes away."""
import asyncio

from sqlalchemy import select

from app.models.generation_job import GenerationJob
from app.services import generation_jobs
from app.services import playlist_import_service as pis
from tests._generation_binding import configured_generation_jobs
from tests._profile_helpers import commit_user

_TEXT_PAYLOAD = {"description": "I like jazz", "language": "en"}
_PLAYLIST_PAYLOAD = {"url": "https://www.deezer.com/playlist/1", "language": "en"}


async def _write_profile(_messages, _source) -> dict:
    return {"profile_text": "likes jazz", "display_text": "jazz"}


async def _only_job(session_factory) -> GenerationJob:
    async with session_factory() as session:
        return (await session.scalars(select(GenerationJob))).one()


async def _until(jobs, user_id: str, job_id: str, ready) -> GenerationJob:
    """The job row once `ready` holds, polled while its task runs."""
    for _ in range(200):
        job = await jobs.get_owned(user_id, job_id)
        if ready(job):
            return job
        await asyncio.sleep(0.01)
    raise AssertionError(f"job {job_id} never became ready")


async def test_a_text_run_writes_then_saves_and_carries_the_profile(session_factory):
    stages: list[str] = []

    async def write_profile(messages, source):
        stages.append((await _only_job(session_factory)).stage)
        return await _write_profile(messages, source)

    user_id = await commit_user(session_factory, "text-job")
    async with configured_generation_jobs(session_factory, write_profile) as jobs:
        job_id = await jobs.submit(user_id, "text", _TEXT_PAYLOAD)
        await jobs.run_inline(job_id)
        job = await jobs.get_owned(user_id, job_id)

    assert stages == ["writing"]
    assert (job.status, job.stage, job.error) == ("succeeded", "saving", None)
    assert job.result["profile_text"] == "likes jazz"
    assert job.result["profile_version"] == 1


async def test_a_playlist_run_publishes_its_enrichment_counts(session_factory, monkeypatch):
    """The counters move while the fan-out is still in flight: the gather at the
    end of the enrichment would otherwise report nothing until it was over."""
    monkeypatch.setattr(generation_jobs, "_PROGRESS_INTERVAL_SECONDS", 0.0)
    last_track = asyncio.Event()

    async def enrich_track(track):
        if track["title"] == "T3":
            await last_track.wait()
        return track, {}

    async def extract(_url, progress=None):
        tracks = [{"title": f"T{i}", "artist": "A"} for i in range(4)]
        return await pis._enrich_tracks(tracks, progress), False, "deezer"

    monkeypatch.setattr(pis.enrichment_cascade, "enrich_track", enrich_track)
    monkeypatch.setattr(generation_jobs, "extract_tracks_from_playlist", extract)

    user_id = await commit_user(session_factory, "playlist-job")
    async with configured_generation_jobs(session_factory, _write_profile) as jobs:
        job_id = await jobs.submit(user_id, "playlist", _PLAYLIST_PAYLOAD)
        parked = await _until(jobs, user_id, job_id, lambda job: job.done == 3)
        assert (parked.status, parked.stage, parked.total) == ("running", "enriching", 4)

        last_track.set()
        await jobs.run_inline(job_id)
        job = await jobs.get_owned(user_id, job_id)

    assert job.status == "succeeded"
    assert job.result["preferred_catalog"] == "deezer"
    assert (job.done, job.total) == (0, None)


async def test_a_playlist_too_short_to_profile_fails_by_code(session_factory, monkeypatch):
    async def extract(_url, progress=None):
        return [{"title": "T0", "artist": "A"}, {"title": "T1", "artist": "A"}], False, "deezer"

    monkeypatch.setattr(generation_jobs, "extract_tracks_from_playlist", extract)

    user_id = await commit_user(session_factory, "short-playlist")
    async with configured_generation_jobs(session_factory, _write_profile) as jobs:
        job_id = await jobs.submit(user_id, "playlist", _PLAYLIST_PAYLOAD)
        await jobs.run_inline(job_id)
        job = await jobs.get_owned(user_id, job_id)

    assert (job.status, job.result) == ("failed", None)
    assert job.error == {
        "code": "too_few_tracks",
        "message": "Playlist too short. At least 3 tracks required.",
    }


async def test_a_profile_call_no_provider_answers_fails_by_code(session_factory, monkeypatch):
    def unavailable(_role):
        raise RuntimeError("provider down")

    monkeypatch.setattr(generation_jobs, "get_llm_for_role", unavailable)
    monkeypatch.setattr(generation_jobs, "get_fallback_llm_for_role", lambda _role: None)

    user_id = await commit_user(session_factory, "llm-outage")
    async with configured_generation_jobs(
        session_factory, generation_jobs.generate_profile
    ) as jobs:
        job_id = await jobs.submit(user_id, "text", _TEXT_PAYLOAD)
        await jobs.run_inline(job_id)
        job = await jobs.get_owned(user_id, job_id)

    assert job.status == "failed"
    assert job.error == {
        "code": "profile_llm_failed",
        "message": "Profile generation failed. Try again in a moment.",
    }


async def test_start_interrupts_a_run_a_dead_process_left_behind(session_factory):
    user_id = await commit_user(session_factory, "leftover")
    async with session_factory() as session:
        session.add(
            GenerationJob(
                id="leftover-job",
                user_id=user_id,
                source="text",
                status="running",
                stage="writing",
                payload=_TEXT_PAYLOAD,
            )
        )
        await session.commit()

    async with configured_generation_jobs(session_factory, _write_profile) as jobs:
        await jobs.start()
        job = await jobs.get_owned(user_id, "leftover-job")

    assert job.status == "interrupted"


async def test_a_second_submission_takes_the_run_away_from_the_first(session_factory):
    released = asyncio.Event()

    async def write_profile(messages, source):
        await released.wait()
        return await _write_profile(messages, source)

    user_id = await commit_user(session_factory, "resubmit")
    async with configured_generation_jobs(session_factory, write_profile) as jobs:
        first = await jobs.submit(user_id, "text", _TEXT_PAYLOAD)
        await _until(jobs, user_id, first, lambda job: job.stage == "writing")

        second = await jobs.submit(user_id, "text", _TEXT_PAYLOAD)
        assert (await jobs.get_owned(user_id, first)).status == "interrupted"

        released.set()
        await jobs.run_inline(second)
        assert (await jobs.get_owned(user_id, second)).status == "succeeded"
        assert (await jobs.get_owned(user_id, first)).status == "interrupted"
