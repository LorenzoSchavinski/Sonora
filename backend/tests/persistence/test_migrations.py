import asyncio

from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import create_async_engine

from app.database import upgrade_database


async def _tables_and_revision(database_url: str) -> tuple[set[str], str]:
    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as conn:
            tables = set(await conn.run_sync(lambda sync: inspect(sync).get_table_names()))
            revision = (
                await conn.execute(text("SELECT version_num FROM alembic_version"))
            ).scalar_one()
            return tables, revision
    finally:
        await engine.dispose()


def test_fresh_database_reaches_head(tmp_path):
    """A fresh database upgrades to the alembic head and lands the tables the
    ORM models expect."""
    database_url = f"sqlite+aiosqlite:///{tmp_path / 'fresh.db'}"

    upgrade_database(database_url=database_url)

    tables, revision = asyncio.run(_tables_and_revision(database_url))
    assert revision == "0002"
    assert {
        "conversations",
        "messages",
        "user_profiles",
        "recommendations",
        "seen_tracks",
        "feedback",
        "enrichment_cache",
        "persistence_jobs",
    } <= tables
