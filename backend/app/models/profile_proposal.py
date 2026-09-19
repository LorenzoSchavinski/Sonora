from datetime import datetime
from typing import Literal

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.utc_time import utc_now

# "chat" and "edit" both count as accepted additions toward the rewrite window;
# "rewrite" closes a window and anchors the next.
PROPOSAL_KINDS = frozenset({"chat", "edit", "rewrite"})
PROPOSAL_STATUSES = frozenset({"pending", "accepted", "rejected", "superseded", "applied"})
ProposalKind = Literal["chat", "edit", "rewrite"]
ProposalStatus = Literal["pending", "accepted", "rejected", "superseded", "applied"]
# Statuses valid for a change recorded already applied, never awaiting the user.
ResolvedProposalStatus = Literal["accepted", "applied"]


def _in_list(vocabulary: frozenset[str]) -> str:
    """Sorted, so the text matches the literals migration 0003 and the frozen
    head metadata spell out."""
    return ", ".join(f"'{value}'" for value in sorted(vocabulary))


class ProfileProposal(Base):
    """A profile change, either held for the user's verdict or recorded already applied."""

    __tablename__ = "profile_proposals"
    __table_args__ = (
        Index("ix_profile_proposals_profile_status", "profile_id", "status"),
        CheckConstraint(
            f"kind IN ({_in_list(PROPOSAL_KINDS)})",
            name="ck_profile_proposals_kind",
        ),
        CheckConstraint(
            f"status IN ({_in_list(PROPOSAL_STATUSES)})",
            name="ck_profile_proposals_status",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    profile_id: Mapped[int] = mapped_column(ForeignKey("user_profiles.id"), nullable=False)
    kind: Mapped[ProposalKind] = mapped_column(String(16), nullable=False)
    status: Mapped[ProposalStatus] = mapped_column(
        String(16),
        default="pending",
        server_default=text("'pending'"),
        nullable=False,
    )
    # JSON object of the sparse profile columns to write: profile_text,
    # display_text, taste_features (itself a JSON string), preferred_catalog.
    values: Mapped[str] = mapped_column(Text, nullable=False)
    # The profile_version the values were prepared against; the CAS on accept.
    expected_version: Mapped[int] = mapped_column(Integer, nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    # JSON {"added", "removed", "features": {list: {"add", "remove"}}}: the
    # display_text lines and taste-list moves a chat proposal or hand edit makes.
    # Null for recorded rewrites.
    diff: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        server_default=text("CURRENT_TIMESTAMP"),
        nullable=False,
    )
    resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # The conversation the proposal was made in; None for a hand edit or a rewrite.
    conversation_id: Mapped[int | None] = mapped_column(
        ForeignKey("conversations.id"), nullable=True
    )
