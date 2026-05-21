import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.services import profile_service, recommendation_service
from app.services.recommendation_service import QueryGenerationError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/recommendations", tags=["recommendations"])


def get_session_id(request: Request) -> str:
    return request.state.session_id


class RecommendationsRequest(BaseModel):
    message: str | None = Field(None)
    limit: int | None = Field(None)


@router.post("")
async def recommend(
    payload: RecommendationsRequest,
    session_id: str = Depends(get_session_id),
    db: AsyncSession = Depends(get_db),
) -> dict:
    profile = await profile_service.get_profile(db, session_id)
    if profile is None:
        raise HTTPException(status_code=404, detail="No profile for this session yet.")

    message = payload.message.strip() if payload.message else None
    if not message:
        message = None

    try:
        return await recommendation_service.generate_recommendations(
            profile,
            message,
            payload.limit,
            db,
        )
    except QueryGenerationError as e:
        raise HTTPException(status_code=502, detail=f"Query LLM unavailable: {e}") from e
    except Exception as e:
        logger.exception("recommendation generation failed")
        raise HTTPException(status_code=400, detail=f"{type(e).__name__}: {e}")
