import logging
from itertools import islice
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.identity import get_profile_id
from app.api.track_item import rows_with_verdict, track_item
from app.catalog.text_normalize import normalize_dedup_key
from app.database import get_db
from app.models.feedback import Feedback
from app.models.recommendation import Recommendation
from app.services.profile_rewrite import next_verdict_fields
from app.utc_time import as_utc

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/library", tags=["library"])

_DATABASE_UNAVAILABLE = "Service temporarily unavailable. Try again in a moment."

_VERDICT_FILTERS = {
    # Spelled out: `!= "negative"` would drop the unrated rows in SQL.
    "all": Feedback.sentiment.is_(None) | (Feedback.sentiment == "positive"),
    "liked": Feedback.sentiment == "positive",
    "disliked": Feedback.sentiment == "negative",
}


def _matches(recommendation: Recommendation, words: list[str]) -> bool:
    # The displayed fields, not title_key: canonical_title strips "live", "remix" and the like.
    shown = normalize_dedup_key(f"{recommendation.artist} {recommendation.title}")
    return all(word in shown for word in words)


@router.get("")
async def list_library(
    filter: Literal["all", "liked", "disliked"] = "all",
    q: str = "",
    cursor: int | None = None,
    limit: int = Query(30, ge=1, le=60),
    profile_id: int = Depends(get_profile_id),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Every track recommended to the profile, newest first, paged by row id.
    Only the first page carries rewrite_on_next_verdict."""
    statement = (
        rows_with_verdict(profile_id)
        .where(Recommendation.profile_id == profile_id, _VERDICT_FILTERS[filter])
        .order_by(Recommendation.id.desc())
    )
    if cursor is not None:
        statement = statement.where(Recommendation.id < cursor)
    words = normalize_dedup_key(q).split()
    if not words:
        statement = statement.limit(limit + 1)
    try:
        next_verdict = {} if cursor is not None else await next_verdict_fields(db, profile_id)
        result = await db.execute(statement)
    except SQLAlchemyError as exc:
        logger.warning("library database unavailable: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail=_DATABASE_UNAVAILABLE) from exc

    # Search runs in Python over the owned rows: few per profile, and the key is memoized.
    if words:
        rows = list(islice((row for row in result if _matches(row[0], words)), limit + 1))
    else:
        rows = result.all()
    page = rows[:limit]
    return {
        "items": [
            track_item(row, verdict)
            | {"recommendation_id": row.id, "created_at": as_utc(row.created_at)}
            for row, verdict in page
        ],
        "next_cursor": page[-1][0].id if len(rows) > limit else None,
    } | next_verdict
