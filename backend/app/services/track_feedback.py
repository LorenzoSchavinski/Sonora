"""Verdicts on individual tracks: resolving which recommendation one names, and
writing it."""
import logging
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog.text_normalize import track_key
from app.models.feedback import Feedback
from app.models.recommendation import Recommendation
from app.services.memory_service import MemoryService, RecentRecommendation
from app.services.planner import TrackFeedback

logger = logging.getLogger(__name__)

# How far back a verdict can reach, and so how many lines the planner's
# <recent_recommendations> block holds.
RECENT_RECOMMENDATIONS_LIMIT = 10


async def apply_track_feedback(
    db: AsyncSession,
    profile_id: int,
    conversation_id: int,
    *,
    source: str,
    source_id: str,
    sentiment: str,
    comment: str | None = None,
) -> Feedback | None:
    """Attach a verdict to that chat's newest recommendation of the catalog
    track, None when it was never recommended there. Commit is the caller's."""
    memory = MemoryService(db)
    recommendation = await memory.newest_recommendation(
        profile_id, conversation_id, source, source_id
    )
    if recommendation is None:
        return None
    return await memory.record_feedback(profile_id, recommendation.id, sentiment, comment)


async def apply_verdict_by_id(
    db: AsyncSession, profile_id: int, recommendation_id: int, sentiment: str
) -> Feedback | None:
    """Write a verdict on one of the profile's recommendation rows, None when
    the row is not the profile's. Commit is the caller's."""
    result = await db.execute(
        select(Recommendation.id).where(
            Recommendation.id == recommendation_id,
            Recommendation.profile_id == profile_id,
        )
    )
    if result.scalar_one_or_none() is None:
        return None
    return await MemoryService(db).record_feedback(profile_id, recommendation_id, sentiment)


def recent_labels(recent: Sequence[RecentRecommendation]) -> list[str]:
    """The recent picks as the planner block lists them: oldest reply first,
    numbered from 1 within each reply. `recent` is newest-first."""
    replies: dict[int, list[RecentRecommendation]] = {}
    for recommendation in reversed(recent):
        replies.setdefault(recommendation.message_id, []).append(recommendation)
    return [
        f"{position}. {recommendation.artist} — {recommendation.title}"
        for reply in replies.values()
        for position, recommendation in enumerate(reply, start=1)
    ]


def match_recent(
    entries: Sequence[TrackFeedback], recent: Sequence[RecentRecommendation]
) -> list[tuple[RecentRecommendation, str]]:
    """Pair each verdict with the recommendation it names, dropping the ones no
    recommendation matches. Keys are recomputed from both sides' display fields."""
    by_key: dict[tuple[str, str], RecentRecommendation] = {}
    for recommendation in recent:
        by_key.setdefault(track_key(recommendation.artist, recommendation.title), recommendation)

    matched = [
        (found, entry.sentiment)
        for entry in entries
        if (found := by_key.get(track_key(entry.artist, entry.title))) is not None
    ]
    if entries and not matched:
        # The wording named nothing in the pool it was handed.
        logger.info(
            "[track_feedback] %d verdict(s) matched none of %d recent recommendation(s)",
            len(entries),
            len(recent),
        )
    return matched
