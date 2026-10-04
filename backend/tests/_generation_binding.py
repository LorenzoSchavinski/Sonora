"""Test-only wiring of GenerationJobs to the test database; production configures
its instance in the lifespan the tests run without."""
from __future__ import annotations

from contextlib import asynccontextmanager

from app.services.generation_jobs import (
    GenerationJobs,
    ProfileWriter,
    SessionFactory,
    configure_generation_jobs,
)


@asynccontextmanager
async def configured_generation_jobs(
    session_factory: SessionFactory, profile_writer: ProfileWriter
):
    """The process-global instance the profile routes reach for, on the test
    database, stopped and unconfigured afterwards."""
    jobs = GenerationJobs(session_factory, profile_writer)
    configure_generation_jobs(jobs)
    try:
        yield jobs
    finally:
        await jobs.stop()
        configure_generation_jobs(None)
