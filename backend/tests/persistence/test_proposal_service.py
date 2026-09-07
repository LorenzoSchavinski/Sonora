"""ProposalService's one-pending invariant: a newer proposal supersedes the older.
"""
from sqlalchemy import func, select

from app.models.profile_proposal import ProfileProposal
from app.services.profile_service import ProfileUpdate
from app.services.proposal_service import ProposalService

SESSION = "proposal-service"


def _update(display_text: str) -> ProfileUpdate:
    return ProfileUpdate(
        expected_version=1,
        values=(("profile_text", f"likes {display_text}"), ("display_text", display_text)),
    )


async def test_a_newer_proposal_supersedes_the_pending_one(db):
    service = ProposalService(db)

    first = await service.propose(SESSION, _update("jazz"), kind="chat", summary="jazz")
    assert await service.pending(SESSION) is first

    second = await service.propose(SESSION, _update("blues"), kind="chat", summary="blues")
    await db.refresh(first)

    assert await service.pending(SESSION) is second
    assert first.status == "superseded"
    assert first.resolved_at is not None
    assert second.status == "pending"
    pending_count = await db.scalar(
        select(func.count()).select_from(ProfileProposal).where(
            ProfileProposal.session_id == SESSION,
            ProfileProposal.status == "pending",
        )
    )
    assert pending_count == 1


async def test_pending_is_scoped_to_the_session(db):
    service = ProposalService(db)
    await service.propose(SESSION, _update("jazz"), kind="chat", summary="jazz")

    assert await service.pending("other-session") is None
