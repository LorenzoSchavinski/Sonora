"""The profile's chats: the draft a new one reuses, the history list, the
ownership check every conversation route goes through, and the turn write.
Writes flush without committing, except `record_turn`, which owns its commit.
"""
import re

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.conversation import TITLE_MAX_CHARS, Conversation, Message
from app.services.memory_service import MemoryService
from app.utc_time import utc_now

# Newest chats the history list holds; no paging.
LIST_LIMIT = 50

_WHITESPACE = re.compile(r"\s+")


async def create_or_reuse_draft(db: AsyncSession, profile_id: int) -> Conversation:
    """The newest chat with nothing said in it, restamped, or a new one: repeated
    "new chat" taps must not pile up blank rows, nor bury the reused one."""
    draft = await db.scalar(
        select(Conversation)
        .where(
            Conversation.profile_id == profile_id,
            ~select(Message.id)
            .where(Message.conversation_id == Conversation.id)
            .exists(),
        )
        .order_by(Conversation.id.desc())
        .limit(1)
    )
    if draft is not None:
        touch(draft)
        await db.flush()
        return draft
    conversation = Conversation(profile_id=profile_id)
    db.add(conversation)
    await db.flush()
    return conversation


async def list_conversations(
    db: AsyncSession, profile_id: int, limit: int = LIST_LIMIT
) -> list[Conversation]:
    """The profile's chats, last active first."""
    result = await db.execute(
        select(Conversation)
        .where(Conversation.profile_id == profile_id)
        .order_by(Conversation.updated_at.desc(), Conversation.id.desc())
        .limit(limit)
    )
    return list(result.scalars().all())


async def get_owned(
    db: AsyncSession, profile_id: int, conversation_id: int
) -> Conversation:
    """The caller's own chat. Another profile's is missing, not forbidden: the
    answer must not confirm that it exists."""
    conversation = await db.get(Conversation, conversation_id)
    if conversation is None or conversation.profile_id != profile_id:
        raise HTTPException(
            status_code=404,
            detail={"code": "no_conversation", "message": "No such conversation."},
        )
    return conversation


def set_title_if_empty(conversation: Conversation, first_user_message: str) -> None:
    """The chat is named after what opened it; later turns leave the name alone."""
    if conversation.title:
        return
    title = _WHITESPACE.sub(" ", first_user_message).strip()[:TITLE_MAX_CHARS]
    if title:
        conversation.title = title


def touch(conversation: Conversation) -> None:
    conversation.updated_at = utc_now()


async def record_turn(
    db: AsyncSession,
    conversation: Conversation,
    user_text: str,
    assistant_text: str,
    *,
    proposal_id: int | None = None,
) -> int:
    """Write the turn's two messages, name and restamp the chat, then commit and
    return the reply's id: the transcript must outlive a failed durable enqueue."""
    memory = MemoryService(db)
    await memory.save_user_message(conversation.id, user_text)
    reply = await memory.save_assistant_message(
        conversation.id, assistant_text, proposal_id
    )
    set_title_if_empty(conversation, user_text)
    touch(conversation)
    await db.commit()
    return reply.id
