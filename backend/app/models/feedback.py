from datetime import datetime, timezone

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

# The only verdicts Feedback.sentiment accepts; the blocklist keys off
# "negative", so an unknown value would silently never reject anything.
SENTIMENTS = frozenset({"positive", "negative"})


class Feedback(Base):
    __tablename__ = "feedback"
    # One verdict per (recommendation, profile); a second submission updates it.
    __table_args__ = (
        UniqueConstraint("recommendation_id", "profile_id"),
        # Sorted, so the text matches the literal migration 0004 and the frozen
        # head metadata spell out.
        CheckConstraint(
            f"sentiment IN ({', '.join(f'{s!r}' for s in sorted(SENTIMENTS))})",
            name="ck_feedback_sentiment",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    profile_id: Mapped[int] = mapped_column(ForeignKey("user_profiles.id"), index=True)
    recommendation_id: Mapped[int] = mapped_column(ForeignKey("recommendations.id"))
    sentiment: Mapped[str] = mapped_column(String(20))
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
