"""Conversation, recommendation, seen-track, and feedback persistence. Every
write flushes without committing — the caller owns the transaction. Artist and
title keys go through track_key on both writes and reads.
"""
import json
import logging
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog.text_normalize import normalize_dedup_key, track_key
from app.models.conversation import Conversation, Message
from app.models.feedback import Feedback
from app.models.recommendation import Recommendation
from app.models.seen_track import SeenTrack

logger = logging.getLogger(__name__)

# Seen/recommended entries older than this leave the active blocklist.
# Negatively-rated tracks never decay. [TUNE]
DECAY_MONTHS = 6
# Exposure counts only consider this trailing window. [TUNE]
EXPOSURE_WINDOW_DAYS = 90
# The only verdicts Feedback.sentiment accepts; the blocklist keys off
# "negative", so an unknown value would silently never reject anything.
SENTIMENTS = frozenset({"positive", "negative"})


@dataclass(frozen=True)
class RecentRecommendation:
    """One recommendation as a verdict addresses it: the row id to write the
    verdict against, display fields to match on, message_id for its reply."""
    id: int
    artist: str
    title: str
    message_id: int | None


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _decay_cutoff() -> datetime:
    # 30-day months: the window is a heuristic, calendar precision is moot.
    return _utcnow() - timedelta(days=DECAY_MONTHS * 30)


def _clean_genres(genres) -> list[str]:
    """Lowercased, stripped, order-preserving unique genre strings. A bare
    string is rejected rather than iterated into its characters."""
    if not isinstance(genres, (list, tuple)):
        return []
    cleaned: dict[str, None] = {}
    for genre in genres:
        if isinstance(genre, str) and (name := genre.strip().lower()):
            cleaned.setdefault(name)
    return list(cleaned)


def _rated_track_line(artist: str, title: str, genres_json: str | None) -> str:
    """One rated track as the profile rewrite reads it, genre bracket omitted
    rather than left empty when the row stored none."""
    try:
        genres = json.loads(genres_json or "[]")
    except ValueError:
        genres = []
    names = _clean_genres(genres)
    label = f"{artist} — {title}"
    return f"{label} [{', '.join(names)}]" if names else label


def _stored_track_key(
    artist: str | None,
    title: str | None,
    artist_key: str | None,
    title_key: str | None,
) -> tuple[str, str]:
    """Read old rows through the current identity contract: display fields win
    because legacy key columns may hold raw spellings or version qualifiers."""
    stored_artist = artist.strip() if isinstance(artist, str) else ""
    stored_title = title.strip() if isinstance(title, str) else ""
    return track_key(
        stored_artist or (artist_key or ""),
        stored_title or (title_key or ""),
    )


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
        """Last `limit` messages of the active conversation, oldest first."""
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
        """Newest-first "Artist — Title" labels for the query prompt. Display
        form, not normalized keys — filtering uses active_blocklist."""
        result = await self.db.execute(
            select(Recommendation.artist, Recommendation.title)
            .where(Recommendation.session_id == session_id)
            .order_by(Recommendation.created_at.desc(), Recommendation.id.desc())
            .limit(limit)
        )
        return [f"{artist} — {title}" for artist, title in result.all()]

    async def recent_recommendations(
        self, session_id: str, limit: int
    ) -> tuple[RecentRecommendation, ...]:
        """Newest-first recent recommendations, the pool a verdict named in chat
        is resolved against."""
        result = await self.db.execute(
            select(
                Recommendation.id,
                Recommendation.artist,
                Recommendation.title,
                Recommendation.message_id,
            )
            .where(Recommendation.session_id == session_id)
            .order_by(Recommendation.created_at.desc(), Recommendation.id.desc())
            .limit(limit)
        )
        return tuple(RecentRecommendation(*row) for row in result.all())

    # -- blocklist / seen tracks -------------------------------------------

    async def persisted_seen_history(self, session_id: str) -> set[tuple[str, str]]:
        """All persisted seen and recommendation keys, regardless of age.
        ``active_blocklist`` decays because it only governs delivery filtering."""
        keys: set[tuple[str, str]] = set()
        for model in (SeenTrack, Recommendation):
            result = await self.db.execute(
                select(model.artist, model.title, model.artist_key, model.title_key).where(
                    model.session_id == session_id
                )
            )
            keys.update(_stored_track_key(*row) for row in result.all())
        return {key for key in keys if key[0] and key[1]}

    async def rejected_history(self, session_id: str) -> set[tuple[str, str]]:
        """All permanently rejected recommendation keys for this session."""
        result = await self.db.execute(
            select(
                Recommendation.artist,
                Recommendation.title,
                Recommendation.artist_key,
                Recommendation.title_key,
            )
            .join(Feedback, Feedback.recommendation_id == Recommendation.id)
            .where(
                Recommendation.session_id == session_id,
                Feedback.session_id == session_id,
                Feedback.sentiment == "negative",
            )
        )
        keys = {_stored_track_key(*row) for row in result.all()}
        return {key for key in keys if key[0] and key[1]}

    async def active_blocklist(self, session_id: str) -> set[tuple[str, str]]:
        """Normalized (artist_key, title_key) pairs to filter against: recent
        seen and recommendations, plus every rejection regardless of age."""
        cutoff = _decay_cutoff()
        keys: set[tuple[str, str]] = set()

        for model in (SeenTrack, Recommendation):
            result = await self.db.execute(
                select(model.artist, model.title, model.artist_key, model.title_key).where(
                    model.session_id == session_id, model.created_at >= cutoff
                )
            )
            keys.update(_stored_track_key(*row) for row in result.all())

        keys.update(await self.rejected_history(session_id))

        # A missing artist or title would match every other track with the same
        # gap, blocking unrelated results.
        blocklist = {key for key in keys if key[0] and key[1]}
        logger.info("[memory] active_blocklist size=%d", len(blocklist))
        return blocklist

    async def add_seen_tracks(
        self, session_id: str, tracks: list[dict], source: str = "playlist_import"
    ) -> int:
        """Insert seen tracks with normalized keys; returns how many were new.
        The unique constraint stays the backstop and raises to the caller."""
        batch: dict[tuple[str, str], dict] = {}
        for track in tracks:
            key = track_key(track.get("artist", ""), track.get("title", ""))
            if not key[0] or not key[1]:
                continue
            batch.setdefault(key, track)

        if not batch:
            return 0

        existing = await self.db.execute(
            select(SeenTrack.artist, SeenTrack.title, SeenTrack.artist_key, SeenTrack.title_key).where(
                SeenTrack.session_id == session_id
            )
        )
        existing_keys = {_stored_track_key(*row) for row in existing.all()}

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
        """Recommendation count per genre over the exposure window."""
        cutoff = _utcnow() - timedelta(days=EXPOSURE_WINDOW_DAYS)
        result = await self.db.execute(
            select(Recommendation.genres).where(
                Recommendation.session_id == session_id,
                Recommendation.created_at >= cutoff,
            )
        )
        counts: Counter[str] = Counter()
        for (genres_json,) in result.all():
            # Exposure is only a ranking hint, so a malformed row is skipped.
            try:
                genres = json.loads(genres_json or "[]")
            except ValueError:
                continue
            if isinstance(genres, list):
                counts.update(g for g in genres if isinstance(g, str) and g)
        return dict(counts)

    async def artist_sentiments(self, session_id: str) -> dict[str, int]:
        """Likes minus dislikes per artist_key across this session's feedback,
        counted per rated recommendation so repeated verdicts stack."""
        result = await self.db.execute(
            select(
                Recommendation.artist,
                Recommendation.artist_key,
                Feedback.sentiment,
            )
            .join(Feedback, Feedback.recommendation_id == Recommendation.id)
            .where(
                Recommendation.session_id == session_id,
                Feedback.session_id == session_id,
            )
        )
        counts: Counter[str] = Counter()
        for artist, artist_key, sentiment in result.all():
            # Same identity rule as rejected_history: the display field wins
            # because the stored key column may hold a legacy spelling.
            stored_artist = artist.strip() if isinstance(artist, str) else ""
            key = normalize_dedup_key(stored_artist or artist_key or "")
            if key:
                counts[key] += 1 if sentiment == "positive" else -1
        return dict(counts)

    # -- feedback ----------------------------------------------------------

    async def feedback_count_since(self, session_id: str, since: datetime | None) -> int:
        """Verdicts this session recorded after `since`; all of them when None."""
        statement = select(func.count()).select_from(Feedback).where(
            Feedback.session_id == session_id
        )
        if since is not None:
            statement = statement.where(Feedback.created_at > since)
        return await self.db.scalar(statement) or 0

    async def feedback_tracks_since(
        self, session_id: str, since: datetime | None, limit: int = 30
    ) -> tuple[list[str], list[str]]:
        """(liked, disliked) track lines rated after `since`, newest first, capped."""
        statement = (
            select(
                Recommendation.artist,
                Recommendation.title,
                Recommendation.genres,
                Feedback.sentiment,
            )
            .join(Feedback, Feedback.recommendation_id == Recommendation.id)
            .where(
                Recommendation.session_id == session_id,
                Feedback.session_id == session_id,
            )
            .order_by(Feedback.created_at.desc(), Feedback.id.desc())
        )
        if since is not None:
            statement = statement.where(Feedback.created_at > since)
        result = await self.db.execute(statement)

        liked: list[str] = []
        disliked: list[str] = []
        for artist, title, genres_json, sentiment in result.all():
            bucket = liked if sentiment == "positive" else disliked
            if len(bucket) < limit:
                bucket.append(_rated_track_line(artist, title, genres_json))
        return liked, disliked

    async def newest_recommendation(
        self, session_id: str, source: str, source_id: str
    ) -> Recommendation | None:
        """The session's most recent recommendation of that catalog track."""
        result = await self.db.execute(
            select(Recommendation)
            .where(
                Recommendation.session_id == session_id,
                Recommendation.source == source,
                Recommendation.source_id == source_id,
            )
            .order_by(Recommendation.created_at.desc(), Recommendation.id.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def record_feedback(
        self,
        session_id: str,
        recommendation_id: int,
        sentiment: str,
        comment: str | None = None,
    ) -> Feedback:
        """Upsert the verdict on (recommendation_id, session_id): a resubmission
        replaces the stored sentiment and comment in either direction."""
        if sentiment not in SENTIMENTS:
            raise ValueError(f"sentiment must be one of {sorted(SENTIMENTS)}, got {sentiment!r}")
        statement = sqlite_insert(Feedback).values(
            session_id=session_id,
            recommendation_id=recommendation_id,
            sentiment=sentiment,
            comment=comment,
        )
        await self.db.execute(
            statement.on_conflict_do_update(
                index_elements=[Feedback.recommendation_id, Feedback.session_id],
                set_={
                    "sentiment": statement.excluded.sentiment,
                    "comment": statement.excluded.comment,
                    # The timestamp tracks the verdict that stands, not the first.
                    "created_at": _utcnow(),
                },
            )
        )
        # populate_existing: the upsert runs below the ORM, so a row already
        # loaded in this session would otherwise read back its pre-upsert state.
        result = await self.db.execute(
            select(Feedback)
            .where(
                Feedback.recommendation_id == recommendation_id,
                Feedback.session_id == session_id,
            )
            .execution_options(populate_existing=True)
        )
        return result.scalar_one()
