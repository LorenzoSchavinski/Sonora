"""Conversation, recommendation, seen-track, and feedback persistence.

Every write flushes without committing — the caller owns the transaction,
matching database.get_db's non-committing session. All artist/title keys are
computed with track_key at write time and compared as-is at read time
(spec §0 "normalized comparison", §10 dedup).
"""
import json
import logging
from collections import Counter
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog.text_normalize import track_key
from app.models.conversation import Conversation, Message
from app.models.feedback import Feedback
from app.models.recommendation import Recommendation
from app.models.seen_track import SeenTrack

logger = logging.getLogger(__name__)

# Seen/recommended entries older than this leave the active blocklist.
# Negatively-rated tracks never decay. [TUNE per spec §10]
DECAY_MONTHS = 6
# Exposure counts only consider this trailing window. [TUNE per spec §0]
EXPOSURE_WINDOW_DAYS = 90
# The only verdicts Feedback.sentiment accepts; the blocklist keys off
# "negative", so an unknown value would silently never reject anything.
SENTIMENTS = frozenset({"positive", "negative"})


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _decay_cutoff() -> datetime:
    # 30-day months: the decay window is a [TUNE] heuristic, calendar
    # precision is not required.
    return _utcnow() - timedelta(days=DECAY_MONTHS * 30)


def _clean_genres(genres) -> list[str]:
    """Lowercased, stripped, order-preserving unique genre strings.

    Genres arrive from provider metadata, so non-strings and casing variants
    are possible; the column is read back by genre_exposure without joins.
    A bare string is rejected rather than iterated into its characters.
    """
    if not isinstance(genres, (list, tuple)):
        return []
    cleaned: dict[str, None] = {}
    for genre in genres:
        if isinstance(genre, str) and (name := genre.strip().lower()):
            cleaned.setdefault(name)
    return list(cleaned)


class MemoryService:
    def __init__(self, db: AsyncSession):
        self.db = db

    # -- conversations / messages ------------------------------------------

    async def _active_conversation(self, session_id: str) -> Conversation | None:
        result = await self.db.execute(
            select(Conversation)
            .where(Conversation.session_id == session_id, Conversation.is_active)
            .order_by(Conversation.created_at.desc(), Conversation.id.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def get_or_create_conversation(self, session_id: str) -> Conversation:
        conversation = await self._active_conversation(session_id)
        if conversation is None:
            conversation = Conversation(session_id=session_id)
            self.db.add(conversation)
            await self.db.flush()
        return conversation

    async def get_recent_messages(self, session_id: str, limit: int = 4) -> list[Message]:
        """Last `limit` messages of the active conversation, oldest first.

        Default 4: the planner context window (spec §3).
        """
        conversation = await self._active_conversation(session_id)
        if conversation is None:
            return []
        result = await self.db.execute(
            select(Message)
            .where(Message.conversation_id == conversation.id)
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(limit)
        )
        return list(reversed(result.scalars().all()))

    async def save_user_message(self, session_id: str, content: str) -> Message:
        conversation = await self.get_or_create_conversation(session_id)
        message = Message(conversation_id=conversation.id, role="user", content=content)
        self.db.add(message)
        await self.db.flush()
        return message

    async def save_assistant_message(
        self,
        session_id: str,
        content: str,
        recommendations: list[dict] | None = None,
    ) -> tuple[Message, list[Recommendation]]:
        """Persist the reply and one Recommendation row per recommended track."""
        conversation = await self.get_or_create_conversation(session_id)
        message = Message(conversation_id=conversation.id, role="assistant", content=content)
        self.db.add(message)
        await self.db.flush()

        recs: list[Recommendation] = []
        for track in recommendations or []:
            artist_key, title_key = track_key(track.get("artist", ""), track.get("title", ""))
            rec = Recommendation(
                session_id=session_id,
                message_id=message.id,
                source=track.get("source", ""),
                source_id=track.get("source_id"),
                title=track.get("title", ""),
                artist=track.get("artist", ""),
                title_key=title_key,
                artist_key=artist_key,
                album=track.get("album"),
                cover_url=track.get("cover_url"),
                preview_url=track.get("preview_url"),
                external_url=track.get("external_url", ""),
                explanation=track.get("explanation", ""),
                genres=json.dumps(_clean_genres(track.get("genres")), ensure_ascii=False),
            )
            self.db.add(rec)
            recs.append(rec)
        if recs:
            await self.db.flush()
        logger.info("[memory] persisted %d recommendation(s)", len(recs))
        return message, recs

    async def recent_recommendation_labels(self, session_id: str, limit: int = 50) -> list[str]:
        """Newest-first "Artist — Title" labels for the query prompt.

        Display form, not the normalized keys: this feeds an LLM prompt, while
        filtering uses active_blocklist.
        """
        result = await self.db.execute(
            select(Recommendation.artist, Recommendation.title)
            .where(Recommendation.session_id == session_id)
            .order_by(Recommendation.created_at.desc(), Recommendation.id.desc())
            .limit(limit)
        )
        return [f"{artist} — {title}" for artist, title in result.all()]

    # -- blocklist / seen tracks -------------------------------------------

    async def active_blocklist(self, session_id: str) -> set[tuple[str, str]]:
        """Normalized (artist_key, title_key) pairs to filter against (spec §0).

        (seen tracks ∪ past recommendations) younger than DECAY_MONTHS, plus
        every negatively-rated recommendation regardless of age — rejected
        keys are permanent (spec §10).
        """
        cutoff = _decay_cutoff()
        keys: set[tuple[str, str]] = set()

        for model in (SeenTrack, Recommendation):
            result = await self.db.execute(
                select(model.artist_key, model.title_key).where(
                    model.session_id == session_id, model.created_at >= cutoff
                )
            )
            keys.update((row[0], row[1]) for row in result.all())

        # Feedback carries its own session: a verdict given in another session
        # must not reach this one, even though the recommendation row does.
        rejected = await self.db.execute(
            select(Recommendation.artist_key, Recommendation.title_key)
            .join(Feedback, Feedback.recommendation_id == Recommendation.id)
            .where(
                Recommendation.session_id == session_id,
                Feedback.session_id == session_id,
                Feedback.sentiment == "negative",
            )
        )
        keys.update((row[0], row[1]) for row in rejected.all())

        # Empty-key guard: a missing artist or title makes the pair match every
        # other track with the same gap, so it would block unrelated results.
        blocklist = {key for key in keys if key[0] and key[1]}
        logger.info("[memory] active_blocklist size=%d", len(blocklist))
        return blocklist

    async def add_seen_tracks(
        self, session_id: str, tracks: list[dict], source: str = "playlist_import"
    ) -> int:
        """Insert seen tracks with normalized keys; returns how many were new.

        In-batch duplicates collapse in Python first. Then a single pre-query
        against the composite unique index filters out rows already stored
        for this session, so the remainder can be batch-added without
        per-row savepoints. The unique constraint remains the DB-level
        backstop; a concurrent duplicate insert would surface as
        IntegrityError to the caller (acceptable: sqlite serializes writers).
        """
        batch: dict[tuple[str, str], dict] = {}
        for track in tracks:
            key = track_key(track.get("artist", ""), track.get("title", ""))
            if not key[0] or not key[1]:
                continue
            batch.setdefault(key, track)

        if not batch:
            return 0

        existing = await self.db.execute(
            select(SeenTrack.artist_key, SeenTrack.title_key).where(
                SeenTrack.session_id == session_id
            )
        )
        existing_keys = set(existing.all())

        added = 0
        for (artist_key, title_key), track in batch.items():
            if (artist_key, title_key) in existing_keys:
                continue
            self.db.add(
                SeenTrack(
                    session_id=session_id,
                    title=track.get("title", ""),
                    artist=track.get("artist", ""),
                    artist_key=artist_key,
                    title_key=title_key,
                    source=source,
                )
            )
            added += 1
        if added:
            await self.db.flush()
        return added

    # -- exposure ----------------------------------------------------------

    async def artist_exposure(self, session_id: str) -> dict[str, int]:
        """Recommendation count per artist_key over the exposure window."""
        cutoff = _utcnow() - timedelta(days=EXPOSURE_WINDOW_DAYS)
        result = await self.db.execute(
            select(Recommendation.artist_key).where(
                Recommendation.session_id == session_id,
                Recommendation.created_at >= cutoff,
            )
        )
        return dict(Counter(key for (key,) in result.all() if key))

    async def genre_exposure(self, session_id: str) -> dict[str, int]:
        """Recommendation count per genre over the exposure window.

        Reads the denormalized genres JSON column — no joins.
        """
        cutoff = _utcnow() - timedelta(days=EXPOSURE_WINDOW_DAYS)
        result = await self.db.execute(
            select(Recommendation.genres).where(
                Recommendation.session_id == session_id,
                Recommendation.created_at >= cutoff,
            )
        )
        counts: Counter[str] = Counter()
        for (genres_json,) in result.all():
            # Rows written before the sanitizer (or by hand) may not hold a
            # JSON list — exposure is a ranking hint, so a bad row is skipped.
            try:
                genres = json.loads(genres_json or "[]")
            except ValueError:
                continue
            if isinstance(genres, list):
                counts.update(g for g in genres if isinstance(g, str) and g)
        return dict(counts)

    # -- feedback ----------------------------------------------------------

    async def record_feedback(
        self,
        session_id: str,
        recommendation_id: int,
        sentiment: str,
        comment: str | None = None,
    ) -> Feedback:
        """Upsert on (recommendation_id, session_id): resubmission updates.

        Sentiment is current state, not history: flipping negative → positive
        deliberately un-rejects the track. The §10 permanence rule applies to
        rejections that still stand, not to every rejection ever recorded.
        """
        if sentiment not in SENTIMENTS:
            raise ValueError(f"sentiment must be one of {sorted(SENTIMENTS)}, got {sentiment!r}")
        result = await self.db.execute(
            select(Feedback).where(
                Feedback.recommendation_id == recommendation_id,
                Feedback.session_id == session_id,
            )
        )
        feedback = result.scalar_one_or_none()
        if feedback is None:
            feedback = Feedback(
                session_id=session_id,
                recommendation_id=recommendation_id,
                sentiment=sentiment,
                comment=comment,
            )
            self.db.add(feedback)
        else:
            feedback.sentiment = sentiment
            feedback.comment = comment
        await self.db.flush()
        return feedback
