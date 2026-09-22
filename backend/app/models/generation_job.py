import uuid
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    JSON,
    String,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.utc_time import utc_now

GenerationJobSource = Literal["text", "playlist"]
GenerationJobStatus = Literal[
    "queued", "running", "succeeded", "failed", "interrupted"
]
GenerationJobStage = Literal["fetching", "enriching", "writing", "saving"]


class GenerationJob(Base):
    """One profile generation run: the progress a client polls while it works and
    the profile or coded error it leaves behind."""

    __tablename__ = "generation_jobs"
    __table_args__ = (
        CheckConstraint(
            "source IN ('text', 'playlist')",
            name="ck_generation_jobs_source",
        ),
        CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed', 'interrupted')",
            name="ck_generation_jobs_status",
        ),
        CheckConstraint(
            "stage IS NULL OR stage IN ('fetching', 'enriching', 'writing', 'saving')",
            name="ck_generation_jobs_stage",
        ),
        CheckConstraint("done >= 0", name="ck_generation_jobs_done"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    source: Mapped[GenerationJobSource] = mapped_column(String(16), nullable=False)
    status: Mapped[GenerationJobStatus] = mapped_column(
        String(16),
        default="queued",
        server_default=text("'queued'"),
        nullable=False,
    )
    # NULL until the run starts; indeterminate stages leave total NULL.
    stage: Mapped[GenerationJobStage | None] = mapped_column(String(16), nullable=True)
    done: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0"), nullable=False
    )
    total: Mapped[int | None] = mapped_column(Integer, nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    error: Mapped[dict[str, str] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        server_default=text("CURRENT_TIMESTAMP"),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        server_default=text("CURRENT_TIMESTAMP"),
        nullable=False,
    )
