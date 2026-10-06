from datetime import datetime, timezone

from sqlalchemy import JSON, DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

CACHE_PAYLOAD_VERSION = 4
CACHE_PROVENANCE_SOURCES = frozenset({"musicbrainz", "lastfm", "deezer", "discogs"})


class EnrichmentCache(Base):
    """One enrichment record per track key, shared across sessions.

    Keyed by (artist_key, title_key), so "Song (Live)" and "Song" collapse.
    """
    __tablename__ = "enrichment_cache"

    artist_key: Mapped[str] = mapped_column(String(500), primary_key=True)
    title_key: Mapped[str] = mapped_column(String(500), primary_key=True)
    # {"version", "record", "provenance": {field: source}, "artist_id": MBID}
    payload: Mapped[dict] = mapped_column(JSON)
    # Cross-script cache reuse; the stored key stays script-preserving.
    artist_alias_key: Mapped[str | None] = mapped_column(String(500), nullable=True, index=True)
    title_alias_key: Mapped[str | None] = mapped_column(String(500), nullable=True, index=True)
    # Drives the TTL check; onupdate keeps a refresh from serving stale twice.
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )
