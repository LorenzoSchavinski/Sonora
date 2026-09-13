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
    assert revision == "0006"
    assert {
        "conversations",
        "messages",
        "user_profiles",
        "recommendations",
        "seen_tracks",
        "feedback",
        "enrichment_cache",
        "persistence_jobs",
        "profile_proposals",
    } <= tables


def test_database_at_0002_upgrades_to_head(tmp_path, monkeypatch):
    """A database stamped at 0002 reaches the head and reports itself ready."""
    database_url = f"sqlite+aiosqlite:///{tmp_path / 'upgrade.db'}"
    asyncio.run(_build_revision_0002(database_url))

    upgrade_database(database_url=database_url)

    tables, revision = asyncio.run(_tables_and_revision(database_url))
    assert revision == "0006"
    assert "profile_proposals" in tables
    # schema_readiness reads the module-level engine, so point it at this file.
    probe = create_async_engine(database_url)
    monkeypatch.setattr(database, "engine", probe)
    assert asyncio.run(_readiness(probe)) == {
        "ready": True,
        "status": "ready",
        "revision": "0006",
    }


def test_0005_adds_the_profile_language_column_defaulting_to_english(tmp_path):
    """Rows written before the column existed read as English profiles."""
    database_url = f"sqlite+aiosqlite:///{tmp_path / 'language.db'}"
    asyncio.run(_build_revision_0002(database_url))

    upgrade_database(database_url=database_url)

    language = asyncio.run(_columns(database_url, "user_profiles"))["language"]
    assert language["nullable"] is False
    assert language["default"] == "'en'"


async def _insert_profile(database_url: str, session_id: str, display_text: str) -> None:
    """One profile row as a pre-0005 database holds it."""
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO user_profiles (session_id, profile_text, display_text, "
                    "taste_features, preferred_catalog, profile_version, created_at, "
                    "updated_at) VALUES (:session_id, '', :display_text, '{}', 'deezer', "
                    "1, '2026-01-01 00:00:00', '2026-01-01 00:00:00')"
                ),
                {"session_id": session_id, "display_text": display_text},
            )
    finally:
        await engine.dispose()


async def _profile_texts(database_url: str, session_id: str) -> tuple[str, str | None]:
    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as conn:
            row = await conn.execute(
                text(
                    "SELECT display_text, display_text_pt FROM user_profiles "
                    "WHERE session_id = :session_id"
                ),
                {"session_id": session_id},
            )
            return tuple(row.one())
    finally:
        await engine.dispose()


def test_0006_adds_a_nullable_translation_column_keeping_existing_rows(tmp_path):
    """A profile written before the column existed survives the upgrade with
    its summary intact and no translation yet."""
    database_url = f"sqlite+aiosqlite:///{tmp_path / 'translation.db'}"
    asyncio.run(_build_revision_0002(database_url))
    asyncio.run(_insert_profile(database_url, "owner", "rock"))

    upgrade_database(database_url=database_url)

    column = asyncio.run(_columns(database_url, "user_profiles"))["display_text_pt"]
    assert column["nullable"] is True
    assert asyncio.run(_profile_texts(database_url, "owner")) == ("rock", None)
