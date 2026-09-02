"""Test-only helpers that bind a PersistenceOutbox to database sessions.

Production only reads a bound outbox and falls back to the configured global
one, so these writers live with the tests that need the seam.
"""
from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.persistence_outbox import (
    _OUTBOX_INFO_KEY,
    PersistenceOutbox,
    SessionFactory,
)


def bind_outbox(session: AsyncSession, outbox: PersistenceOutbox) -> None:
    """Inject the outbox used by work performed in ``session``."""
    session.sync_session.info[_OUTBOX_INFO_KEY] = outbox


def unbind_outbox(session: AsyncSession) -> None:
    """Remove the outbox binding from ``session``."""
    session.sync_session.info.pop(_OUTBOX_INFO_KEY, None)


def bind_outbox_factory(
    session_factory: SessionFactory, outbox: PersistenceOutbox
) -> SessionFactory:
    """Return a session factory that injects ``outbox`` into every session."""

    def bound_factory() -> AsyncSession:
        session = session_factory()
        bind_outbox(session, outbox)
        return session

    return bound_factory
