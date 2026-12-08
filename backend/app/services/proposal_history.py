"""Reads over the proposals log: the last rewrite anchor and the changes
accepted since it, as the proposer, responder and rewrite prompts render them."""
import json
from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.profile_proposal import ProfileProposal, ProposalKind
from app.services.profile_diff import FeatureMoves, ProfileDiff

# What the rewrite window counts as an addition.
ADDITION_KINDS: tuple[ProposalKind, ...] = ("chat", "edit")
# Newest accepted changes a prompt carries: enough to show a pattern, few enough
# that the stored profile stays the spine.
MAX_ACCEPTED_CHANGES = 10
# Lines one of them contributes: a whole summary's worth (display_text holds up
# to 20 lines), so a hand edit rewriting it reads in full yet stays bounded.
MAX_CHANGE_LINES = 20


def _capped(lines: list[str]) -> list[str]:
    """The first lines, with a count of the rest so a cut change never reads as whole."""
    if len(lines) <= MAX_CHANGE_LINES:
        return lines
    return [*lines[:MAX_CHANGE_LINES], f"({len(lines) - MAX_CHANGE_LINES} more lines not shown)"]


@dataclass(frozen=True)
class AcceptedChange:
    diff: ProfileDiff
    summary: str
    kind: ProposalKind

    def lines(self, held_avoid: Collection[str] = ()) -> list[str]:
        """Its diff as a prompt reads it, minus avoid adds already held; its summary when the diff is empty."""
        if self.diff == ProfileDiff():
            return _capped(self.summary.splitlines())
        held = {term.casefold() for term in held_avoid}
        avoid = FeatureMoves(
            add=tuple(term for term in self.diff.avoid.add if term.casefold() not in held),
            remove=self.diff.avoid.remove,
        )
        return _capped(replace(self.diff, avoid=avoid).sentences())


def _change(diff: str | None, summary: str, kind: ProposalKind) -> AcceptedChange:
    return AcceptedChange(ProfileDiff.from_json(json.loads(diff) if diff else {}), summary, kind)


async def rewrite_anchor(db: AsyncSession, profile_id: int) -> datetime | None:
    """When this session's last rewrite landed; None when none ever has, so
    the window counts everything."""
    return await db.scalar(
        select(ProfileProposal.resolved_at)
        .where(
            ProfileProposal.profile_id == profile_id,
            ProfileProposal.kind == "rewrite",
            ProfileProposal.status == "applied",
        )
        .order_by(ProfileProposal.resolved_at.desc(), ProfileProposal.id.desc())
        .limit(1)
    )


async def accepted_changes_since(
    db: AsyncSession,
    profile_id: int,
    anchor: datetime | None,
    kinds: Sequence[ProposalKind] = ADDITION_KINDS,
    until: datetime | None = None,
) -> list[AcceptedChange]:
    """The additions accepted after the anchor and up to `until`, oldest first."""
    statement = (
        select(ProfileProposal.diff, ProfileProposal.summary, ProfileProposal.kind)
        .where(
            ProfileProposal.profile_id == profile_id,
            ProfileProposal.kind.in_(kinds),
            ProfileProposal.status == "accepted",
        )
        .order_by(ProfileProposal.resolved_at, ProfileProposal.id)
    )
    if anchor is not None:
        statement = statement.where(ProfileProposal.resolved_at > anchor)
    if until is not None:
        statement = statement.where(ProfileProposal.resolved_at <= until)
    result = await db.execute(statement)
    return [_change(diff, summary, kind) for diff, summary, kind in result.all()]


async def recent_changes(
    db: AsyncSession, profile_id: int, held_avoid: Collection[str]
) -> list[str]:
    """The newest chat proposals and hand edits accepted since the last rewrite, as
    a prompt reads them: they moved display_text and the taste lists, so profile_text lags them."""
    anchor = await rewrite_anchor(db, profile_id)
    changes = await accepted_changes_since(db, profile_id, anchor)
    return [
        line
        for change in changes[-MAX_ACCEPTED_CHANGES:]
        for line in change.lines(held_avoid)
    ]
