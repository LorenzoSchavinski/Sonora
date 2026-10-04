from datetime import datetime, timezone

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class SeenTrack(Base):
    __tablename__ = "seen_tracks"
    # The unique constraint doubles as the (profile_id, artist_key, title_key)
    # lookup index for blocklist reads; the index covers the decay-window scan.
    __table_args__ = (
        UniqueConstraint("profile_id", "artist_key", "title_key"),
        Index("ix_seen_tracks_profile_created", "profile_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    profile_id: Mapped[int] = mapped_column(ForeignKey("user_profiles.id"))
    title: Mapped[str] = mapped_column(String(500))
    artist: Mapped[str] = mapped_column(String(500))
    # normalize_dedup_key forms, computed at write time.
    title_key: Mapped[str] = mapped_column(String(500))
    artist_key: Mapped[str] = mapped_column(String(500))
    source: Mapped[str] = mapped_column(String(30), default="playlist_import")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
