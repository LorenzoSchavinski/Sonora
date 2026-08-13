from datetime import datetime, timezone

from sqlalchemy import DateTime, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class SeenTrack(Base):
    __tablename__ = "seen_tracks"
    # The unique constraint doubles as the (session_id, artist_key, title_key)
    # lookup index for blocklist reads; the index covers the decay-window scan.
    __table_args__ = (
        UniqueConstraint("session_id", "artist_key", "title_key"),
        Index("ix_seen_tracks_session_created", "session_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_id: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(500))
    artist: Mapped[str] = mapped_column(String(500))
    # normalize_dedup_key forms, computed at write time (spec §0 / §10).
    title_key: Mapped[str] = mapped_column(String(500))
    artist_key: Mapped[str] = mapped_column(String(500))
    source: Mapped[str] = mapped_column(String(30), default="playlist_import")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
