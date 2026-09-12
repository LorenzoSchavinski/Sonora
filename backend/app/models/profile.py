from datetime import datetime, timezone
from typing import Literal

from sqlalchemy import DateTime, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

# The language display_text is written in and replies are spoken in;
# profile_text and taste_features stay English for the downstream prompts.
LANGUAGES = ("en", "pt-BR")
Language = Literal["en", "pt-BR"]


class UserProfile(Base):
    __tablename__ = "user_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    profile_text: Mapped[str] = mapped_column(Text, default="")
    display_text: Mapped[str] = mapped_column(Text, default="")
    taste_features: Mapped[str] = mapped_column(Text, default="{}")  # JSON string
    preferred_catalog: Mapped[str] = mapped_column(String(16), default="deezer", nullable=False)
    language: Mapped[Language] = mapped_column(
        String(5), default="en", server_default=text("'en'"), nullable=False
    )
    profile_version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )
