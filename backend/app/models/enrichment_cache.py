from datetime import datetime, timezone

from sqlalchemy import JSON, DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class EnrichmentCache(Base):
    """One §9 enrichment record per track key, shared across sessions.

    The key is track_key's (artist_key, title_key) pair, so version qualifiers
    collapse — "Song (Live)" and "Song" resolve to the same enrichment (§0).
    """
    __tablename__ = "enrichment_cache"

    artist_key: Mapped[str] = mapped_column(String(500), primary_key=True)
    title_key: Mapped[str] = mapped_column(String(500), primary_key=True)
    # {"record": {...}, "provenance": {field: source}}
    payload: Mapped[dict] = mapped_column(JSON)
    # Drives the TTL check; onupdate keeps a refresh from serving stale twice.
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )
