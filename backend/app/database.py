from typing import AsyncGenerator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.config import get_settings


class Base(DeclarativeBase):
    pass


settings = get_settings()
engine = create_async_engine(settings.DATABASE_URL, echo=False)
SessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def create_tables() -> None:
    # Import models so SQLAlchemy registers them on Base.metadata before create_all.
    from app.models.conversation import Conversation, Message  # noqa: F401
    from app.models.enrichment_cache import EnrichmentCache  # noqa: F401
    from app.models.feedback import Feedback  # noqa: F401
    from app.models.profile import UserProfile  # noqa: F401
    from app.models.recommendation import Recommendation  # noqa: F401
    from app.models.seen_track import SeenTrack  # noqa: F401

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with SessionLocal() as session:
        yield session
