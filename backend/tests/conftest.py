import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import Settings
from app.database import Base, _install_sqlite_pragmas

# Import models so they register on Base.metadata before create_all.
from app.models.conversation import Conversation, Message  # noqa: F401
from app.models.enrichment_cache import EnrichmentCache  # noqa: F401
from app.models.feedback import Feedback  # noqa: F401
from app.models.generation_job import GenerationJob  # noqa: F401
from app.models.profile import UserProfile  # noqa: F401
from app.models.profile_proposal import ProfileProposal  # noqa: F401
from app.models.recommendation import Recommendation  # noqa: F401
from app.models.seen_track import SeenTrack  # noqa: F401
from app.models.persistence_job import PersistenceJob  # noqa: F401
from app.models.user import User  # noqa: F401
from app.models.auth_session import AuthSession  # noqa: F401
from app.services.persistence_handler import persist_response_job
from app.services.persistence_outbox import PersistenceOutbox
from app.services.request_telemetry import emit_persistence_job
from tests._outbox_binding import bind_outbox_factory, unbind_outbox


@pytest.fixture
async def session_factory(tmp_path):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'sonora.db'}",
        poolclass=NullPool,
    )
    _install_sqlite_pragmas(engine)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        yield session_factory
    finally:
        await engine.dispose()


@pytest.fixture
async def db(session_factory):
    """Fresh file-backed SQLite session per test with caller-commit semantics."""
    outbox = PersistenceOutbox(
        session_factory,
        persist_response_job,
        emit_persistence_job,
        settings=Settings(
            PERSISTENCE_MAX_ATTEMPTS=2,
            PERSISTENCE_RETRY_DELAYS_SECONDS=(0.0, 0.0),
            PERSISTENCE_POLL_SECONDS=0.001,
            PERSISTENCE_DRAIN_TIMEOUT_SECONDS=0.05,
        ),
    )
    bound_factory = bind_outbox_factory(session_factory, outbox)
    # Production starts the outbox in lifespan before any request; starting it here
    # keeps recovery off the request path so it does not block on the test session's write lock.
    await outbox.start()
    session = bound_factory()
    try:
        try:
            yield session
        finally:
            await session.rollback()
    finally:
        try:
            await session.close()
        finally:
            try:
                # Release the caller connection before the worker drains its own.
                await outbox.stop(timeout=0.05)
            finally:
                unbind_outbox(session)


@pytest.fixture
async def outbox(db):
    """The outbox bound to the current test database session."""
    yield db.sync_session.info["sonora.persistence_outbox"]


@pytest.fixture
def make_user(db):
    """Insert a bare User row and return its id, the fk ownership key every
    profile now requires."""
    async def _make(user_id: str = "test-user") -> str:
        user = User(id=user_id, email=f"{user_id}@test", password_hash="x")
        db.add(user)
        await db.flush()
        return user.id
    return _make


@pytest.fixture
def make_profile(db, make_user):
    """Insert a User and its UserProfile row, return the profile id."""
    async def _make(user_id: str = "test-session") -> int:
        await make_user(user_id)
        profile = UserProfile(
            user_id=user_id,
            profile_text="",
            display_text="",
            taste_features="{}",
            profile_version=1,
        )
        db.add(profile)
        await db.flush()
        return profile.id
    return _make


@pytest.fixture
async def profile_id(make_profile):
    return await make_profile("test-session")
