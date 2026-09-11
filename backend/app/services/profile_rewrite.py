"""Auto-applied full profile rewrite, tripped once enough accepted changes and
verdicts pile up since the last one."""
import logging
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.profile_proposal import ProfileProposal
from app.services.memory_service import MemoryService
from app.services.profile_service import (
    ProfileConflictError,
    _apply_update,
    _diff_display_text,
    get_profile,
    rewrite_profile,
)
from app.services.proposal_service import ProposalService
from app.services.request_telemetry import RequestRecord, persisting

logger = logging.getLogger(__name__)

# Accepted additions (chat proposals or direct edits) the paired trigger needs. [TUNE]
ACCEPTED_CHANGES_THRESHOLD = 5
# Verdicts the paired trigger needs alongside those accepted changes. [TUNE]
PAIRED_FEEDBACK_THRESHOLD = 10
# Verdicts that trip a rewrite on their own, with no accepted change. [TUNE]
FEEDBACK_THRESHOLD = 30

_UNCHANGED_DISPLAY_SUMMARY = "Profile rewritten; the shown summary is unchanged."

# What the window counts as an addition.
_ADDITION_KINDS = ("chat", "edit")


@dataclass(frozen=True)
class RewriteOutcome:
    applied: bool
    display_text: str | None
    profile_version: int | None


_NOT_APPLIED = RewriteOutcome(applied=False, display_text=None, profile_version=None)


class ProfileRewriter:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def anchor(self, session_id: str) -> datetime | None:
        """When this session's last rewrite landed; None when none ever has, so
        the window counts everything."""
        return await self.db.scalar(
            select(ProfileProposal.resolved_at)
            .where(
                ProfileProposal.session_id == session_id,
                ProfileProposal.kind == "rewrite",
                ProfileProposal.status == "applied",
            )
            .order_by(ProfileProposal.resolved_at.desc(), ProfileProposal.id.desc())
            .limit(1)
        )

    async def _accepted_changes(
        self, session_id: str, anchor: datetime | None
    ) -> list[str]:
        """Summaries of the additions accepted since the anchor, oldest first."""
        statement = (
            select(ProfileProposal.summary)
            .where(
                ProfileProposal.session_id == session_id,
                ProfileProposal.kind.in_(_ADDITION_KINDS),
                ProfileProposal.status == "accepted",
            )
            .order_by(ProfileProposal.resolved_at, ProfileProposal.id)
        )
        if anchor is not None:
            statement = statement.where(ProfileProposal.resolved_at > anchor)
        return list(await self.db.scalars(statement))

    async def should_rewrite(self, session_id: str) -> bool:
        """Whether this session's window has tripped either threshold."""
        # A pending proposal is prepared against the current profile_version; a
        # rewrite would strand it on a version it cannot apply to.
        if await ProposalService(self.db).pending(session_id) is not None:
            return False
        anchor = await self.anchor(session_id)
        feedbacks = await MemoryService(self.db).feedback_count_since(session_id, anchor)
        if feedbacks >= FEEDBACK_THRESHOLD:
            return True
        if feedbacks < PAIRED_FEEDBACK_THRESHOLD:
            return False
        changes = await self._accepted_changes(session_id, anchor)
        return len(changes) >= ACCEPTED_CHANGES_THRESHOLD

    async def run(
        self, session_id: str, record: RequestRecord | None = None
    ) -> RewriteOutcome:
        """Rewrite the profile from the window and record the applied row that
        anchors the next one. Commit is the caller's."""
        # A run that may not write would spend a profile call for nothing.
        if not persisting(record):
            return _NOT_APPLIED

        anchor = await self.anchor(session_id)
        changes = await self._accepted_changes(session_id, anchor)
        liked, disliked = await MemoryService(self.db).feedback_tracks_since(
            session_id, anchor
        )

        update = await rewrite_profile(
            self.db, session_id, changes, liked, disliked, record
        )
        if update is None:
            # A like must not fail because the profile provider is down; the
            # window stays open and the next verdict tries again.
            logger.warning("Profile rewrite for session %s produced nothing", session_id)
            return _NOT_APPLIED

        profile = await get_profile(self.db, session_id)
        if profile is None or profile.profile_version != update.expected_version:
            # Written from a state the listener has already left.
            logger.warning(
                "Profile rewrite for session %s was prepared against a stale version",
                session_id,
            )
            return _NOT_APPLIED

        old_display = profile.display_text or ""
        values = dict(update.values)
        try:
            await _apply_update(self.db, profile, values, record, commit=False)
        except ProfileConflictError:
            logger.warning("Profile rewrite for session %s lost the version race", session_id)
            return _NOT_APPLIED

        new_display = profile.display_text or ""
        await ProposalService(self.db).record_applied(
            session_id,
            kind="rewrite",
            status="applied",
            values=values,
            expected_version=update.expected_version,
            summary=(
                _diff_display_text(old_display, new_display)
                if new_display != old_display
                else _UNCHANGED_DISPLAY_SUMMARY
            ),
        )
        return RewriteOutcome(
            applied=True,
            display_text=profile.display_text,
            profile_version=profile.profile_version,
        )


async def rewrite_if_due(
    db: AsyncSession, session_id: str, record: RequestRecord | None = None
) -> RewriteOutcome | None:
    """Rewrite when this session's window has tripped, else None. Commit is the
    caller's, so the rewrite lands with whatever tripped it."""
    rewriter = ProfileRewriter(db)
    if not await rewriter.should_rewrite(session_id):
        return None
    return await rewriter.run(session_id, record)


def rewrite_response_fields(outcome: RewriteOutcome | None) -> dict:
    """Envelope fields every route that may rewrite the profile merges in."""
    if outcome is None or not outcome.applied:
        return {"profile_rewritten": False}
    return {
        "profile_rewritten": True,
        "display_text": outcome.display_text,
        "profile_version": outcome.profile_version,
    }
