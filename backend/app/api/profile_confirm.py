import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.profile import _unknown_terms, _version_conflict
from app.api.session import get_session_id
from app.database import get_db
from app.models.profile_proposal import ProfileProposal
from app.services import profile_service
from app.services.profile_display import shown_display_text
from app.services.profile_rewrite import rewrite_if_due, rewrite_response_fields
from app.services.profile_service import ProfileConflictError
from app.services.proposal_service import EditedValues, ProposalNotFound, ProposalService
from app.services.request_telemetry import RequestRecord, persisting
from app.services.taste_lists import UnknownTermsError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/profile", tags=["profile"])

_DATABASE_UNAVAILABLE = "Service temporarily unavailable. Try again in a moment."


class ConfirmProposalRequest(BaseModel):
    proposal_id: int
    accept: bool
    edited: EditedValues | None = None


def _serialize(proposal: ProfileProposal) -> dict:
    return {"proposal_id": proposal.id, "status": proposal.status}


@router.post("/confirm")
async def confirm_proposal(
    payload: ConfirmProposalRequest,
    session_id: str = Depends(get_session_id),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Accept (optionally edited) or reject the session's pending proposal."""
    # No telemetry row here; the record only carries the no_persist switch.
    record = RequestRecord()
    try:
        proposal = await ProposalService(db).confirm(
            session_id, payload.proposal_id, payload.accept, payload.edited, record
        )
        # Inline, so a rewrite this accept triggers shares the single commit below.
        outcome = (
            await rewrite_if_due(db, session_id, record)
            if proposal.status == "accepted"
            else None
        )
        if persisting(record):
            await db.commit()
        fields = rewrite_response_fields(outcome)
        # An applied rewrite already reported the version and text it landed on.
        if proposal.status == "accepted" and not fields["profile_rewritten"]:
            profile = await profile_service.get_profile(db, session_id)
            fields |= {
                "profile_version": profile.profile_version,
                "display_text": shown_display_text(profile),
            }
    except ProposalNotFound as exc:
        raise HTTPException(status_code=404, detail="No pending proposal with that id.") from exc
    except ProfileConflictError as exc:
        raise _version_conflict(session_id) from exc
    except UnknownTermsError as exc:
        raise _unknown_terms(exc.terms) from exc
    except SQLAlchemyError as exc:
        logger.warning("profile confirm database unavailable: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail=_DATABASE_UNAVAILABLE) from exc
    return _serialize(proposal) | fields
