from datetime import datetime, timezone
from typing import Any, Literal

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

PERSISTENCE_PAYLOAD_VERSION = 2
PERSISTENCE_JOB_STATES = frozenset({"queued", "running", "succeeded", "failed"})
PersistenceJobState = Literal["queued", "running", "succeeded", "failed"]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class PersistenceJob(Base):
    __tablename__ = "persistence_jobs"
    __table_args__ = (
        Index(
            "ix_persistence_jobs_claim",
            "state",
            "next_attempt_at",
        ),
        CheckConstraint(
            "state IN ('queued', 'running', 'succeeded', 'failed')",
            name="ck_persistence_jobs_state",
        ),
        CheckConstraint(
            "attempt_count >= 0",
            name="ck_persistence_jobs_attempt_count",
        ),
        CheckConstraint(
            "payload_schema_version >= 1",
            name="ck_persistence_jobs_payload_schema_version",
        ),
        UniqueConstraint("request_id", name="uq_persistence_jobs_request_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    request_id: Mapped[str] = mapped_column(String(128), nullable=False)
    profile_id: Mapped[int] = mapped_column(
        ForeignKey("user_profiles.id"), index=True, nullable=False
    )
    payload_schema_version: Mapped[int] = mapped_column(
        Integer,
        default=PERSISTENCE_PAYLOAD_VERSION,
        server_default=text("2"),
        nullable=False,
    )
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    state: Mapped[PersistenceJobState] = mapped_column(
        String(16),
        default="queued",
        server_default=text("'queued'"),
        nullable=False,
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer,
        default=0,
        server_default=text("0"),
        nullable=False,
    )
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utc_now,
        server_default=text("CURRENT_TIMESTAMP"),
        nullable=False,
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utc_now,
        server_default=text("CURRENT_TIMESTAMP"),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utc_now,
        onupdate=_utc_now,
        server_default=text("CURRENT_TIMESTAMP"),
        nullable=False,
    )
    claimed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    succeeded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    failed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Set once the telemetry row reached the sink; NULL means the sweep owes it.
    telemetry_emitted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
