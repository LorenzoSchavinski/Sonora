"""Reads over the proposals log: the last rewrite anchor and the changes
accepted since it, as the proposer and the rewrite prompts render them."""
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.profile_proposal import ProfileProposal, ProposalKind
from app.services.profile_diff import ProfileDiff

# What the rewrite window counts as an addition.
ADDITION_KINDS: tuple[ProposalKind, ...] = ("chat", "edit")
# Newest accepted changes a prompt carries: enough to show a pattern, few enough
# that the stored profile stays the spine.
MAX_ACCEPTED_CHANGES = 10
# Lines one of them contributes: a hand edit may rewrite the whole summary, and
# one such change must not fill the window on its own.
MAX_CHANGE_LINES = 8


@dataclass(frozen=True)
class AcceptedChange:
    diff: ProfileDiff
    summary: str

    def lines(self) -> list[str]:
        """Its diff as a prompt reads it, or its summary when the diff is empty."""
        return (self.diff.sentences() or self.summary.splitlines())[:MAX_CHANGE_LINES]


def _change(diff: str | None, summary: str) -> AcceptedChange:
    return AcceptedChange(ProfileDiff.from_json(json.loads(diff) if diff else {}), summary)


async def rewrite_anchor(db: AsyncSession, session_id: str) -> datetime | None:
    """When this session's last rewrite landed; None when none ever has, so
    the window counts everything."""
    return await db.scalar(
        select(ProfileProposal.resolved_at)
        .where(
            ProfileProposal.session_id == session_id,
            ProfileProposal.kind == "rewrite",
            ProfileProposal.status == "applied",
        )
        .order_by(ProfileProposal.resolved_at.desc(), ProfileProposal.id.desc())
        .limit(1)
    )


async def accepted_changes_since(
    db: AsyncSession,
    session_id: str,
    anchor: datetime | None,
    kinds: Sequence[ProposalKind] = ADDITION_KINDS,
) -> list[AcceptedChange]:
    """The additions accepted since the anchor, oldest first."""
    statement = (
        select(ProfileProposal.diff, ProfileProposal.summary)
        .where(
            ProfileProposal.session_id == session_id,
            ProfileProposal.kind.in_(kinds),
            ProfileProposal.status == "accepted",
        )
        .order_by(ProfileProposal.resolved_at, ProfileProposal.id)
    )
    if anchor is not None:
        statement = statement.where(ProfileProposal.resolved_at > anchor)
    result = await db.execute(statement)
    return [_change(diff, summary) for diff, summary in result.all()]


async def recent_chat_feedback(db: AsyncSession, session_id: str) -> list[str]:
    """The newest chat proposals and hand edits accepted since the last rewrite, as
    a prompt reads them: they moved display_text and the taste lists, so profile_text lags them."""
    anchor = await rewrite_anchor(db, session_id)
    changes = await accepted_changes_since(db, session_id, anchor)
    return [line for change in changes[-MAX_ACCEPTED_CHANGES:] for line in change.lines()]
