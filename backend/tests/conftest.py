import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.database import Base

# Import models so they register on Base.metadata before create_all.
from app.models.conversation import Conversation, Message  # noqa: F401
from app.models.enrichment_cache import EnrichmentCache  # noqa: F401
from app.models.feedback import Feedback  # noqa: F401
from app.models.profile import UserProfile  # noqa: F401
from app.models.recommendation import Recommendation  # noqa: F401
from app.models.seen_track import SeenTrack  # noqa: F401


@pytest.fixture
async def db():
    """Fresh in-memory SQLite session per test. Caller-commit semantics like
    the app's get_db — tests rely on flush visibility within the session."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()
