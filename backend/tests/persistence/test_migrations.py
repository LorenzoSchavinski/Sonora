import asyncio

from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app import database
from app.database import _FROZEN_0002_METADATA, upgrade_database


async def _build_revision_0002(database_url: str) -> None:
    """A database holding exactly the 0002 tables, stamped at 0002."""
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(_FROZEN_0002_METADATA.create_all)
            await conn.execute(
                text(
                    "CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL "
                    "CONSTRAINT alembic_version_pkc PRIMARY KEY)"
                )
            )
            await conn.execute(
                text("INSERT INTO alembic_version (version_num) VALUES ('0002')")
            )
    finally:
        await engine.dispose()


async def _readiness(engine: AsyncEngine) -> dict[str, object]:
    """schema_readiness against a caller-supplied engine, disposed afterwards."""
    try:
        return await database.schema_readiness()
    finally:
        await engine.dispose()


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


async def _columns(database_url: str, table: str) -> dict[str, dict]:
    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as conn:
            columns = await conn.run_sync(lambda sync: inspect(sync).get_columns(table))
            return {column["name"]: column for column in columns}
    finally:
        await engine.dispose()


def test_fresh_database_reaches_head(tmp_path):
    """A fresh database upgrades to the alembic head and lands the tables the
    ORM models expect."""
    database_url = f"sqlite+aiosqlite:///{tmp_path / 'fresh.db'}"

    upgrade_database(database_url=database_url)

    tables, revision = asyncio.run(_tables_and_revision(database_url))
    assert revision == "0010"
    assert {
        "conversations",
        "messages",
        "users",
        "auth_sessions",
        "user_profiles",
        "recommendations",
        "seen_tracks",
        "feedback",
        "enrichment_cache",
        "persistence_jobs",
        "profile_proposals",
        "generation_jobs",
    } <= tables


def test_database_at_0002_upgrades_to_head(tmp_path, monkeypatch):
    """A database stamped at 0002 reaches the head and reports itself ready."""
    database_url = f"sqlite+aiosqlite:///{tmp_path / 'upgrade.db'}"
    asyncio.run(_build_revision_0002(database_url))

    upgrade_database(database_url=database_url)

    tables, revision = asyncio.run(_tables_and_revision(database_url))
    assert revision == "0010"
    assert "profile_proposals" in tables
    # schema_readiness reads the module-level engine, so point it at this file.
    probe = create_async_engine(database_url)
    monkeypatch.setattr(database, "engine", probe)
    assert asyncio.run(_readiness(probe)) == {
        "ready": True,
        "status": "ready",
        "revision": "0010",
    }


def test_0005_adds_the_profile_language_column_defaulting_to_english(tmp_path):
    """Rows written before the column existed read as English profiles."""
    database_url = f"sqlite+aiosqlite:///{tmp_path / 'language.db'}"
    asyncio.run(_build_revision_0002(database_url))

    upgrade_database(database_url=database_url)

    language = asyncio.run(_columns(database_url, "user_profiles"))["language"]
    assert language["nullable"] is False
    assert language["default"] == "'en'"


def test_0006_adds_a_nullable_translation_column(tmp_path):
    """A profile with no pt-BR summary yet reads as untranslated."""
    database_url = f"sqlite+aiosqlite:///{tmp_path / 'translation.db'}"
    asyncio.run(_build_revision_0002(database_url))

    upgrade_database(database_url=database_url)

    column = asyncio.run(_columns(database_url, "user_profiles"))["display_text_pt"]
    assert column["nullable"] is True
