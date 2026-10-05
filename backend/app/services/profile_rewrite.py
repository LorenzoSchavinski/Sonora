"""Auto-applied full profile rewrite, tripped once enough accepted changes and
verdicts pile up since the last one."""
import logging
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.memory_service import MemoryService
from app.services.profile_display import shown_display_text
from app.models.profile import UserProfile
from app.services.profile_service import (
    ProfileConflictError,
    apply_update,
    diff_display_text,
    rewrite_profile,
)
from app.services.proposal_history import accepted_changes_since, rewrite_anchor
from app.services.proposal_service import ProposalService
from app.services.request_telemetry import RequestRecord, persisting

logger = logging.getLogger(__name__)

# Accepted additions (chat proposals or direct edits) that trip a rewrite. [TUNE]
ACCEPTED_CHANGES_THRESHOLD = 5
# Verdicts that trip a rewrite on their own, with no accepted change. [TUNE]
FEEDBACK_THRESHOLD = 30

_UNCHANGED_DISPLAY_SUMMARY = "Profile rewritten; the shown summary is unchanged."


@dataclass(frozen=True)
class RewriteOutcome:
    applied: bool
    display_text: str | None
    profile_version: int | None


_NOT_APPLIED = RewriteOutcome(applied=False, display_text=None, profile_version=None)


class ProfileRewriter:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def should_rewrite(self, profile_id: int, added_verdicts: int = 0) -> bool:
        """Whether this profile's window has tripped either threshold, counting
        `added_verdicts` more than are recorded."""
        # A pending proposal is prepared against the current profile_version; a
        # rewrite would strand it on a version it cannot apply to.
        if await ProposalService(self.db).pending(profile_id) is not None:
            return False
        anchor = await rewrite_anchor(self.db, profile_id)
        feedbacks = await MemoryService(self.db).feedback_count_since(profile_id, anchor)
        if feedbacks + added_verdicts >= FEEDBACK_THRESHOLD:
            return True
        changes = await accepted_changes_since(self.db, profile_id, anchor)
        return len(changes) >= ACCEPTED_CHANGES_THRESHOLD

    async def run(
        self, profile_id: int, record: RequestRecord | None = None
    ) -> RewriteOutcome:
        """Rewrite the profile from the window and record the applied row that
        anchors the next one. Commit is the caller's."""
        # A run that may not write would spend a profile call for nothing.
        if not persisting(record):
            return _NOT_APPLIED

        anchor = await rewrite_anchor(self.db, profile_id)
        changes = await accepted_changes_since(self.db, profile_id, anchor)
        liked, disliked = await MemoryService(self.db).feedback_tracks_since(
            profile_id, anchor
        )

        update = await rewrite_profile(
            self.db,
            profile_id,
            ["\n".join(change.lines()) for change in changes],
            liked,
            disliked,
            record,
        )
        if update is None:
            # A like must not fail because the profile provider is down; the
            # window stays open and the next verdict tries again.
            logger.warning("Profile rewrite for profile %s produced nothing", profile_id)
            return _NOT_APPLIED

        profile = await self.db.get(UserProfile, profile_id)
        if profile is None or profile.profile_version != update.expected_version:
            # Written from a state the listener has already left.
            logger.warning(
                "Profile rewrite for profile %s was prepared against a stale version",
                profile_id,
            )
            return _NOT_APPLIED

        old_display = profile.display_text or ""
        values = dict(update.values)
        try:
            await apply_update(self.db, profile, values, record, commit=False)
        except ProfileConflictError:
            logger.warning("Profile rewrite for profile %s lost the version race", profile_id)
            return _NOT_APPLIED

        new_display = profile.display_text or ""
        await ProposalService(self.db).record_applied(
            profile_id,
            kind="rewrite",
            status="applied",
            values=values,
            expected_version=update.expected_version,
            summary=(
                diff_display_text(old_display, new_display)
                if new_display != old_display
                else _UNCHANGED_DISPLAY_SUMMARY
            ),
        )
        return RewriteOutcome(
            applied=True,
            display_text=shown_display_text(profile),
            profile_version=profile.profile_version,
        )


async def rewrite_if_due(
    db: AsyncSession, profile_id: int, record: RequestRecord | None = None
) -> RewriteOutcome | None:
    """Rewrite when this profile's window has tripped, else None. Commit is the
    caller's, so the rewrite lands with whatever tripped it."""
    rewriter = ProfileRewriter(db)
    if not await rewriter.should_rewrite(profile_id):
        return None
    return await rewriter.run(profile_id, record)


async def next_verdict_fields(db: AsyncSession, profile_id: int) -> dict:
    """Whether one more verdict trips the rewrite, so a client can show the wait
    from the moment it sends that verdict."""
    tripped = await ProfileRewriter(db).should_rewrite(profile_id, added_verdicts=1)
    return {"rewrite_on_next_verdict": tripped}


def rewrite_response_fields(outcome: RewriteOutcome | None) -> dict:
    """Envelope fields every route that may rewrite the profile merges in."""
    if outcome is None or not outcome.applied:
        return {"profile_rewritten": False}
    return {
        "profile_rewritten": True,
        "display_text": outcome.display_text,
        "profile_version": outcome.profile_version,
    }
