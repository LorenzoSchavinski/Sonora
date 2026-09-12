"""Reads over the proposals log: the last rewrite anchor and the changes
accepted since it, as the proposer and the rewrite prompts render them."""
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.profile_proposal import ProfileProposal, ProposalKind

# What the rewrite window counts as an addition.
ADDITION_KINDS: tuple[ProposalKind, ...] = ("chat", "edit")
# Newest accepted changes a prompt carries: enough to show a pattern, few enough
# that the stored profile stays the spine.
MAX_ACCEPTED_CHANGES = 10


def diff_lines(
    added: Sequence[str], removed: Sequence[str], avoid_genres: Sequence[str] = ()
) -> list[str]:
    """A change as the user reads it: the display_text diff, then one line for
    the rejections, which name the avoid list rather than a shown line."""
    lines = [f"+ {line}" for line in added] + [f"- {line}" for line in removed]
    if avoid_genres:
        lines.append(f"avoid: {', '.join(avoid_genres)}")
    return lines


@dataclass(frozen=True)
class AcceptedChange:
    added: tuple[str, ...]
    removed: tuple[str, ...]
    summary: str
    avoid_genres: tuple[str, ...] = ()

    def lines(self) -> list[str]:
        """Its diff; a recorded edit carries none and reads as its summary."""
        lines = diff_lines(self.added, self.removed)
        lines += [f"- {genre} (avoid)" for genre in self.avoid_genres]
        return lines or [self.summary]


def _change(diff: str | None, summary: str) -> AcceptedChange:
    stored = json.loads(diff) if diff else {}
    return AcceptedChange(
        added=tuple(stored.get("added", ())),
        removed=tuple(stored.get("removed", ())),
        summary=summary,
        avoid_genres=tuple(stored.get("avoid_genres", ())),
    )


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
    """The "+ / -" lines of the newest chat proposals accepted since the last
    rewrite: they moved display_text only, so the profile lists lag them."""
    anchor = await rewrite_anchor(db, session_id)
    changes = await accepted_changes_since(db, session_id, anchor, kinds=("chat",))
    return [line for change in changes[-MAX_ACCEPTED_CHANGES:] for line in change.lines()]
