import asyncio
from pathlib import Path
from typing import AsyncGenerator

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    JSON,
    MetaData,
    PrimaryKeyConstraint,
    String,
    Table,
    Text,
    UniqueConstraint,
    event,
    inspect,
    text,
)
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.config import get_settings


class Base(DeclarativeBase):
    pass


SCHEMA_BASELINE = "0001"
SCHEMA_HEAD = "0010"
MIGRATION_COMMAND = "uv run python backend/alembic/migrate.py"


def _define_baseline_schema(metadata: MetaData) -> None:
    Table(
        "conversations",
        metadata,
        Column("id", Integer(), nullable=False),
        Column("session_id", String(length=64), nullable=False),
        Column("is_active", Boolean(), nullable=False),
        Column("created_at", DateTime(timezone=True), nullable=False),
        Index("ix_conversations_session_id", "session_id"),
        PrimaryKeyConstraint("id"),
    )
    Table(
        "messages",
        metadata,
        Column("id", Integer(), nullable=False),
        Column("conversation_id", Integer(), nullable=False),
        Column("role", String(length=20), nullable=False),
        Column("content", Text(), nullable=False),
        Column("created_at", DateTime(timezone=True), nullable=False),
        ForeignKeyConstraint(["conversation_id"], ["conversations.id"]),
        Index("ix_messages_conversation_created", "conversation_id", "created_at"),
        PrimaryKeyConstraint("id"),
    )
    Table(
        "user_profiles",
        metadata,
        Column("id", Integer(), nullable=False),
        Column("session_id", String(length=64), nullable=False),
        Column("profile_text", Text(), nullable=False),
        Column("display_text", Text(), nullable=False),
        Column("taste_features", Text(), nullable=False),
        Column("preferred_catalog", String(length=16), nullable=False),
        Column("profile_version", Integer(), nullable=False),
        Column("created_at", DateTime(timezone=True), nullable=False),
        Column("updated_at", DateTime(timezone=True), nullable=False),
        Index("ix_user_profiles_session_id", "session_id", unique=True),
        PrimaryKeyConstraint("id"),
    )
    Table(
        "recommendations",
        metadata,
        Column("id", Integer(), nullable=False),
        Column("session_id", String(length=64), nullable=False),
        Column("message_id", Integer(), nullable=True),
        Column("source", String(length=20), nullable=False),
        Column("source_id", String(length=255), nullable=True),
        Column("title", String(length=500), nullable=False),
        Column("artist", String(length=500), nullable=False),
        Column("title_key", String(length=500), nullable=False),
        Column("artist_key", String(length=500), nullable=False),
        Column("album", String(length=500), nullable=True),
        Column("cover_url", String(length=1000), nullable=True),
        Column("preview_url", String(length=1000), nullable=True),
        Column("external_url", String(length=1000), nullable=False),
        Column("explanation", Text(), nullable=False),
        Column("genres", Text(), nullable=False),
        Column("created_at", DateTime(timezone=True), nullable=False),
        ForeignKeyConstraint(["message_id"], ["messages.id"]),
        Index("ix_recommendations_session_created", "session_id", "created_at"),
        Index(
            "ix_recommendations_session_keys",
            "session_id",
            "artist_key",
            "title_key",
        ),
        PrimaryKeyConstraint("id"),
    )
    Table(
        "seen_tracks",
        metadata,
        Column("id", Integer(), nullable=False),
        Column("session_id", String(length=64), nullable=False),
        Column("title", String(length=500), nullable=False),
        Column("artist", String(length=500), nullable=False),
        Column("title_key", String(length=500), nullable=False),
        Column("artist_key", String(length=500), nullable=False),
        Column("source", String(length=30), nullable=False),
        Column("created_at", DateTime(timezone=True), nullable=False),
        Index("ix_seen_tracks_session_created", "session_id", "created_at"),
        PrimaryKeyConstraint("id"),
        UniqueConstraint("session_id", "artist_key", "title_key"),
    )
    Table(
        "feedback",
        metadata,
        Column("id", Integer(), nullable=False),
        Column("session_id", String(length=64), nullable=False),
        Column("recommendation_id", Integer(), nullable=False),
        Column("sentiment", String(length=20), nullable=False),
        Column("comment", Text(), nullable=True),
        Column("created_at", DateTime(timezone=True), nullable=False),
        ForeignKeyConstraint(["recommendation_id"], ["recommendations.id"]),
        Index("ix_feedback_session_id", "session_id"),
        PrimaryKeyConstraint("id"),
        UniqueConstraint("recommendation_id", "session_id"),
    )
    Table(
        "enrichment_cache",
        metadata,
        Column("artist_key", String(length=500), nullable=False),
        Column("title_key", String(length=500), nullable=False),
        Column("payload", JSON(), nullable=False),
        Column("artist_alias_key", String(length=500), nullable=True),
        Column("title_alias_key", String(length=500), nullable=True),
        Column("updated_at", DateTime(timezone=True), nullable=False),
        Index("ix_enrichment_cache_artist_alias_key", "artist_alias_key"),
        Index("ix_enrichment_cache_title_alias_key", "title_alias_key"),
        PrimaryKeyConstraint("artist_key", "title_key"),
    )


def _define_persistence_job_schema(metadata: MetaData) -> None:
    Table(
        "persistence_jobs",
        metadata,
        Column("id", Integer(), nullable=False),
        Column("request_id", String(length=128), nullable=False),
        Column("session_id", String(length=64), nullable=False),
        Column(
            "payload_schema_version",
            Integer(),
            server_default=text("2"),
            nullable=False,
        ),
        Column("payload", JSON(), nullable=False),
        Column(
            "state",
            String(length=16),
            server_default=text("'queued'"),
            nullable=False,
        ),
        Column("attempt_count", Integer(), server_default=text("0"), nullable=False),
        Column(
            "next_attempt_at",
            DateTime(timezone=True),
            server_default=text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        Column("last_error", Text(), nullable=True),
        Column(
            "created_at",
            DateTime(timezone=True),
            server_default=text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        Column(
            "updated_at",
            DateTime(timezone=True),
            server_default=text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        Column("claimed_at", DateTime(timezone=True), nullable=True),
        Column("succeeded_at", DateTime(timezone=True), nullable=True),
        Column("failed_at", DateTime(timezone=True), nullable=True),
        Column("telemetry_emitted_at", DateTime(timezone=True), nullable=True),
        CheckConstraint(
            "state IN ('queued', 'running', 'succeeded', 'failed')",
            name="ck_persistence_jobs_state",
        ),
        CheckConstraint(
            "attempt_count >= 0",
            name="ck_persistence_jobs_attempt_count",
        ),
        CheckConstraint(
            "payload_schema_version >= 1",
            name="ck_persistence_jobs_payload_schema_version",
        ),
        Index("ix_persistence_jobs_session_id", "session_id"),
        Index(
            "ix_persistence_jobs_claim",
            "state",
            "next_attempt_at",
        ),
        PrimaryKeyConstraint("id"),
        UniqueConstraint("request_id", name="uq_persistence_jobs_request_id"),
    )


def _define_profile_proposal_schema(metadata: MetaData) -> None:
    Table(
        "profile_proposals",
        metadata,
        Column("id", Integer(), nullable=False),
        Column("session_id", String(length=64), nullable=False),
        Column("kind", String(length=16), nullable=False),
        Column(
            "status",
            String(length=16),
            server_default=text("'pending'"),
            nullable=False,
        ),
        Column("values", Text(), nullable=False),
        Column("expected_version", Integer(), nullable=False),
        Column("summary", Text(), nullable=False),
        Column(
            "created_at",
            DateTime(timezone=True),
            server_default=text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        Column("resolved_at", DateTime(timezone=True), nullable=True),
        # Literals, not the model's constants: this snapshot describes revision
        # 0003 on disk. They match app.models.profile_proposal exactly.
        CheckConstraint(
            "kind IN ('chat', 'edit', 'rewrite')",
            name="ck_profile_proposals_kind",
        ),
        CheckConstraint(
            "status IN ('accepted', 'applied', 'pending', 'rejected', 'superseded')",
            name="ck_profile_proposals_status",
        ),
        Index("ix_profile_proposals_session_status", "session_id", "status"),
        PrimaryKeyConstraint("id"),
    )


def _define_proposal_diff_and_sentiment_check(metadata: MetaData) -> None:
    # ADD COLUMN appends, so `diff` sits last on disk whatever the model says.
    metadata.tables["profile_proposals"].append_column(
        Column("diff", Text(), nullable=True)
    )
    # Literal, not the model's constant: this snapshot describes revision
    # 0004 on disk. It matches app.models.feedback exactly.
    metadata.tables["feedback"].append_constraint(
        CheckConstraint(
            "sentiment IN ('negative', 'positive')",
            name="ck_feedback_sentiment",
        )
    )


def _define_profile_language(metadata: MetaData) -> None:
    # ADD COLUMN appends, so `language` sits last on disk whatever the model says.
    metadata.tables["user_profiles"].append_column(
        Column(
            "language",
            String(length=5),
            server_default=text("'en'"),
            nullable=False,
        )
    )


def _define_profile_display_text_pt(metadata: MetaData) -> None:
    # ADD COLUMN appends, so `display_text_pt` sits last on disk whatever the model says.
    metadata.tables["user_profiles"].append_column(
        Column("display_text_pt", Text(), nullable=True)
    )


# Tables recreated whole by revision 0007 rather than carried over via to_metadata.
_RENAMED_IN_0007 = frozenset(
    {"conversations", "recommendations", "seen_tracks", "feedback", "profile_proposals", "persistence_jobs"}
)


def _define_0007_profile_id_rename(metadata: MetaData) -> None:
    """The owning-profile key everywhere becomes profile_id (int, fk
    user_profiles.id); user_profiles.session_id itself is untouched."""
    Table(
        "conversations",
        metadata,
        Column("id", Integer(), nullable=False),
        Column("profile_id", Integer(), nullable=False),
        Column("is_active", Boolean(), nullable=False),
        Column("created_at", DateTime(timezone=True), nullable=False),
        ForeignKeyConstraint(["profile_id"], ["user_profiles.id"]),
        Index("ix_conversations_profile_id", "profile_id"),
        PrimaryKeyConstraint("id"),
    )
    Table(
        "recommendations",
        metadata,
        Column("id", Integer(), nullable=False),
        Column("profile_id", Integer(), nullable=False),
        Column("message_id", Integer(), nullable=True),
        Column("source", String(length=20), nullable=False),
        Column("source_id", String(length=255), nullable=True),
        Column("title", String(length=500), nullable=False),
        Column("artist", String(length=500), nullable=False),
        Column("title_key", String(length=500), nullable=False),
        Column("artist_key", String(length=500), nullable=False),
        Column("album", String(length=500), nullable=True),
        Column("cover_url", String(length=1000), nullable=True),
        Column("preview_url", String(length=1000), nullable=True),
        Column("external_url", String(length=1000), nullable=False),
        Column("explanation", Text(), nullable=False),
        Column("genres", Text(), nullable=False),
        Column("created_at", DateTime(timezone=True), nullable=False),
        ForeignKeyConstraint(["profile_id"], ["user_profiles.id"]),
        ForeignKeyConstraint(["message_id"], ["messages.id"]),
        Index("ix_recommendations_profile_created", "profile_id", "created_at"),
        Index(
            "ix_recommendations_profile_keys",
            "profile_id",
            "artist_key",
            "title_key",
        ),
        PrimaryKeyConstraint("id"),
    )
    Table(
        "seen_tracks",
        metadata,
        Column("id", Integer(), nullable=False),
        Column("profile_id", Integer(), nullable=False),
        Column("title", String(length=500), nullable=False),
        Column("artist", String(length=500), nullable=False),
        Column("title_key", String(length=500), nullable=False),
        Column("artist_key", String(length=500), nullable=False),
        Column("source", String(length=30), nullable=False),
        Column("created_at", DateTime(timezone=True), nullable=False),
        ForeignKeyConstraint(["profile_id"], ["user_profiles.id"]),
        Index("ix_seen_tracks_profile_created", "profile_id", "created_at"),
        PrimaryKeyConstraint("id"),
        UniqueConstraint("profile_id", "artist_key", "title_key"),
    )
    Table(
        "feedback",
        metadata,
        Column("id", Integer(), nullable=False),
        Column("profile_id", Integer(), nullable=False),
        Column("recommendation_id", Integer(), nullable=False),
        Column("sentiment", String(length=20), nullable=False),
        Column("comment", Text(), nullable=True),
        Column("created_at", DateTime(timezone=True), nullable=False),
        ForeignKeyConstraint(["profile_id"], ["user_profiles.id"]),
        ForeignKeyConstraint(["recommendation_id"], ["recommendations.id"]),
        CheckConstraint(
            "sentiment IN ('negative', 'positive')",
            name="ck_feedback_sentiment",
        ),
        Index("ix_feedback_profile_id", "profile_id"),
        PrimaryKeyConstraint("id"),
        UniqueConstraint("recommendation_id", "profile_id"),
    )
    Table(
        "profile_proposals",
        metadata,
        Column("id", Integer(), nullable=False),
        Column("profile_id", Integer(), nullable=False),
        Column("kind", String(length=16), nullable=False),
        Column(
            "status",
            String(length=16),
            server_default=text("'pending'"),
            nullable=False,
        ),
        Column("values", Text(), nullable=False),
        Column("expected_version", Integer(), nullable=False),
        Column("summary", Text(), nullable=False),
        Column("diff", Text(), nullable=True),
        Column(
            "created_at",
            DateTime(timezone=True),
            server_default=text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        Column("resolved_at", DateTime(timezone=True), nullable=True),
        ForeignKeyConstraint(["profile_id"], ["user_profiles.id"]),
        CheckConstraint(
            "kind IN ('chat', 'edit', 'rewrite')",
            name="ck_profile_proposals_kind",
        ),
        CheckConstraint(
            "status IN ('accepted', 'applied', 'pending', 'rejected', 'superseded')",
            name="ck_profile_proposals_status",
        ),
        Index("ix_profile_proposals_profile_status", "profile_id", "status"),
        PrimaryKeyConstraint("id"),
    )
    Table(
        "persistence_jobs",
        metadata,
        Column("id", Integer(), nullable=False),
        Column("request_id", String(length=128), nullable=False),
        Column("profile_id", Integer(), nullable=False),
        Column(
            "payload_schema_version",
            Integer(),
            server_default=text("2"),
            nullable=False,
        ),
        Column("payload", JSON(), nullable=False),
        Column(
            "state",
            String(length=16),
            server_default=text("'queued'"),
            nullable=False,
        ),
        Column("attempt_count", Integer(), server_default=text("0"), nullable=False),
        Column(
            "next_attempt_at",
            DateTime(timezone=True),
            server_default=text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        Column("last_error", Text(), nullable=True),
        Column(
            "created_at",
            DateTime(timezone=True),
            server_default=text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        Column(
            "updated_at",
            DateTime(timezone=True),
            server_default=text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        Column("claimed_at", DateTime(timezone=True), nullable=True),
        Column("succeeded_at", DateTime(timezone=True), nullable=True),
        Column("failed_at", DateTime(timezone=True), nullable=True),
        Column("telemetry_emitted_at", DateTime(timezone=True), nullable=True),
        ForeignKeyConstraint(["profile_id"], ["user_profiles.id"]),
        CheckConstraint(
            "state IN ('queued', 'running', 'succeeded', 'failed')",
            name="ck_persistence_jobs_state",
        ),
        CheckConstraint(
            "attempt_count >= 0",
            name="ck_persistence_jobs_attempt_count",
        ),
        CheckConstraint(
            "payload_schema_version >= 1",
            name="ck_persistence_jobs_payload_schema_version",
        ),
        Index("ix_persistence_jobs_profile_id", "profile_id"),
        Index(
            "ix_persistence_jobs_claim",
            "state",
            "next_attempt_at",
        ),
        PrimaryKeyConstraint("id"),
        UniqueConstraint("request_id", name="uq_persistence_jobs_request_id"),
    )


def _define_0008_user_accounts(metadata: MetaData) -> None:
    """Accounts own profiles: user_profiles.session_id becomes user_id, and a
    login is a hashed token row."""
    Table(
        "users",
        metadata,
        Column("id", String(length=36), nullable=False),
        Column("email", String(length=255), nullable=False),
        Column("password_hash", String(length=255), nullable=False),
        Column("created_at", DateTime(timezone=True), nullable=False),
        Index("ix_users_email", "email", unique=True),
        PrimaryKeyConstraint("id"),
    )
    Table(
        "auth_sessions",
        metadata,
        Column("token_hash", String(length=64), nullable=False),
        Column("user_id", String(length=36), nullable=False),
        Column("created_at", DateTime(timezone=True), nullable=False),
        Column("expires_at", DateTime(timezone=True), nullable=False),
        Column("revoked_at", DateTime(timezone=True), nullable=True),
        ForeignKeyConstraint(["user_id"], ["users.id"]),
        Index("ix_auth_sessions_user_id", "user_id"),
        PrimaryKeyConstraint("token_hash"),
    )
    Table(
        "user_profiles",
        metadata,
        Column("id", Integer(), nullable=False),
        Column("user_id", String(length=36), nullable=False),
        Column("profile_text", Text(), nullable=False),
        Column("display_text", Text(), nullable=False),
        Column("taste_features", Text(), nullable=False),
        Column("preferred_catalog", String(length=16), nullable=False),
        Column("profile_version", Integer(), nullable=False),
        Column("created_at", DateTime(timezone=True), nullable=False),
        Column("updated_at", DateTime(timezone=True), nullable=False),
        Column(
            "language",
            String(length=5),
            server_default=text("'en'"),
            nullable=False,
        ),
        Column("display_text_pt", Text(), nullable=True),
        ForeignKeyConstraint(["user_id"], ["users.id"]),
        Index("ix_user_profiles_user_id", "user_id", unique=True),
        PrimaryKeyConstraint("id"),
    )


def _define_0009_conversation_titles_and_links(metadata: MetaData) -> None:
    """A conversation carries a title and its last activity; a message and a
    proposal each point at the other's row."""
    Table(
        "conversations",
        metadata,
        Column("id", Integer(), nullable=False),
        Column("profile_id", Integer(), nullable=False),
        Column("title", String(length=40), nullable=True),
        Column("created_at", DateTime(timezone=True), nullable=False),
        Column("updated_at", DateTime(timezone=True), nullable=False),
        ForeignKeyConstraint(["profile_id"], ["user_profiles.id"]),
        Index("ix_conversations_profile_id", "profile_id"),
        PrimaryKeyConstraint("id"),
    )
    # ADD COLUMN appends, so both links sit last on disk whatever the models say.
    metadata.tables["messages"].append_column(
        Column("proposal_id", Integer(), ForeignKey("profile_proposals.id"), nullable=True)
    )
    metadata.tables["profile_proposals"].append_column(
        Column("conversation_id", Integer(), ForeignKey("conversations.id"), nullable=True)
    )


def _define_0010_generation_jobs(metadata: MetaData) -> None:
    """Profile generation becomes a durable job carrying its own progress."""
    Table(
        "generation_jobs",
        metadata,
        Column("id", String(length=36), nullable=False),
        Column("user_id", String(length=36), nullable=False),
        Column("source", String(length=16), nullable=False),
        Column(
            "status",
            String(length=16),
            server_default=text("'queued'"),
            nullable=False,
        ),
        Column("stage", String(length=16), nullable=True),
        Column("done", Integer(), server_default=text("0"), nullable=False),
        Column("total", Integer(), nullable=True),
        Column("payload", JSON(), nullable=False),
        Column("result", JSON(), nullable=True),
        Column("error", JSON(), nullable=True),
        Column(
            "created_at",
            DateTime(timezone=True),
            server_default=text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        Column(
            "updated_at",
            DateTime(timezone=True),
            server_default=text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        ForeignKeyConstraint(["user_id"], ["users.id"]),
        # Literals, not the model's constants: this snapshot describes revision
        # 0010 on disk. They match app.models.generation_job exactly.
        CheckConstraint(
            "source IN ('text', 'playlist')",
            name="ck_generation_jobs_source",
        ),
        CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed', 'interrupted')",
            name="ck_generation_jobs_status",
        ),
        CheckConstraint(
            "stage IS NULL OR stage IN ('fetching', 'enriching', 'writing', 'saving')",
            name="ck_generation_jobs_stage",
        ),
        CheckConstraint("done >= 0", name="ck_generation_jobs_done"),
        Index("ix_generation_jobs_user_id", "user_id"),
        PrimaryKeyConstraint("id"),
    )


_FROZEN_0001_METADATA = MetaData()
_define_baseline_schema(_FROZEN_0001_METADATA)

_FROZEN_0002_METADATA = MetaData()
for _table in _FROZEN_0001_METADATA.tables.values():
    _table.to_metadata(_FROZEN_0002_METADATA)
_define_persistence_job_schema(_FROZEN_0002_METADATA)

_FROZEN_0003_METADATA = MetaData()
for _table in _FROZEN_0002_METADATA.tables.values():
    _table.to_metadata(_FROZEN_0003_METADATA)
_define_profile_proposal_schema(_FROZEN_0003_METADATA)

_FROZEN_0004_METADATA = MetaData()
for _table in _FROZEN_0003_METADATA.tables.values():
    _table.to_metadata(_FROZEN_0004_METADATA)
_define_proposal_diff_and_sentiment_check(_FROZEN_0004_METADATA)

_FROZEN_0005_METADATA = MetaData()
for _table in _FROZEN_0004_METADATA.tables.values():
    _table.to_metadata(_FROZEN_0005_METADATA)
_define_profile_language(_FROZEN_0005_METADATA)

_FROZEN_0006_METADATA = MetaData()
for _table in _FROZEN_0005_METADATA.tables.values():
    _table.to_metadata(_FROZEN_0006_METADATA)
_define_profile_display_text_pt(_FROZEN_0006_METADATA)

_FROZEN_0007_METADATA = MetaData()
for _table in _FROZEN_0006_METADATA.tables.values():
    if _table.name not in _RENAMED_IN_0007:
        _table.to_metadata(_FROZEN_0007_METADATA)
_define_0007_profile_id_rename(_FROZEN_0007_METADATA)

_FROZEN_0008_METADATA = MetaData()
for _table in _FROZEN_0007_METADATA.tables.values():
    if _table.name != "user_profiles":
        _table.to_metadata(_FROZEN_0008_METADATA)
_define_0008_user_accounts(_FROZEN_0008_METADATA)

_FROZEN_0009_METADATA = MetaData()
for _table in _FROZEN_0008_METADATA.tables.values():
    if _table.name != "conversations":
        _table.to_metadata(_FROZEN_0009_METADATA)
_define_0009_conversation_titles_and_links(_FROZEN_0009_METADATA)

_FROZEN_0010_METADATA = MetaData()
for _table in _FROZEN_0009_METADATA.tables.values():
    _table.to_metadata(_FROZEN_0010_METADATA)
_define_0010_generation_jobs(_FROZEN_0010_METADATA)

_SCHEMA_METADATA = {
    SCHEMA_BASELINE: _FROZEN_0001_METADATA,
    "0002": _FROZEN_0002_METADATA,
    "0003": _FROZEN_0003_METADATA,
    "0004": _FROZEN_0004_METADATA,
    "0005": _FROZEN_0005_METADATA,
    "0006": _FROZEN_0006_METADATA,
    "0007": _FROZEN_0007_METADATA,
    "0008": _FROZEN_0008_METADATA,
    "0009": _FROZEN_0009_METADATA,
    "0010": _FROZEN_0010_METADATA,
}


class MigrationRequiredError(RuntimeError):
    pass


# WAL lets readers run beside SQLite's single writer; this makes a second writer
# wait for the commit instead of failing "database is locked" (default is 5 s).
_BUSY_TIMEOUT_MS = 10_000


def _sqlite_pragmas(dbapi_connection, _connection_record) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}")
    cursor.close()


def _install_sqlite_pragmas(database_engine: AsyncEngine) -> None:
    if database_engine.sync_engine.dialect.name == "sqlite":
        event.listen(database_engine.sync_engine, "connect", _sqlite_pragmas)


settings = get_settings()
engine = create_async_engine(settings.DATABASE_URL, echo=False)
_install_sqlite_pragmas(engine)
SessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


def _type_signature(type_, dialect) -> str:
    return type_.compile(dialect=dialect).upper()


def _normalize_sql(value: object) -> str:
    return "".join(str(value).split()).casefold()


def _schema_mismatches(connection, expected_metadata: MetaData) -> list[str]:
    inspector = inspect(connection)
    expected_tables = expected_metadata.tables
    actual_tables = set(inspector.get_table_names()) - {"alembic_version"}
    expected_table_names = set(expected_tables)
    mismatches: list[str] = []

    missing_tables = sorted(expected_table_names - actual_tables)
    extra_tables = sorted(actual_tables - expected_table_names)
    if missing_tables:
        mismatches.append(f"missing tables: {', '.join(missing_tables)}")
    if extra_tables:
        mismatches.append(f"unexpected tables: {', '.join(extra_tables)}")

    for table_name, table in expected_tables.items():
        if table_name not in actual_tables:
            continue
        actual_columns = inspector.get_columns(table_name)
        expected_columns = list(table.columns)
        actual_column_names = [column["name"] for column in actual_columns]
        expected_column_names = [column.name for column in expected_columns]
        if actual_column_names != expected_column_names:
            mismatches.append(
                f"{table_name} columns differ: expected {expected_column_names}, "
                f"found {actual_column_names}"
            )
            continue
        for expected, actual in zip(expected_columns, actual_columns):
            actual_type = _type_signature(actual["type"], connection.dialect)
            expected_type = _type_signature(expected.type, connection.dialect)
            if actual_type != expected_type:
                mismatches.append(
                    f"{table_name}.{expected.name} type differs: expected "
                    f"{expected_type}, found {actual_type}"
                )
            if bool(actual["nullable"]) != bool(expected.nullable):
                mismatches.append(
                    f"{table_name}.{expected.name} nullability differs"
                )
            expected_default = (
                None
                if expected.server_default is None
                else str(expected.server_default.arg)
            )
            if actual.get("default") != expected_default:
                mismatches.append(
                    f"{table_name}.{expected.name} default differs: expected "
                    f"{expected_default!r}, found {actual.get('default')!r}"
                )

        expected_pk = tuple(column.name for column in table.primary_key.columns)
        actual_pk = tuple(
            inspector.get_pk_constraint(table_name).get("constrained_columns") or ()
        )
        if actual_pk != expected_pk:
            mismatches.append(
                f"{table_name} primary key differs: expected {expected_pk}, "
                f"found {actual_pk}"
            )

        expected_fks = sorted(
            [
                (
                    constraint.name,
                    tuple(column.name for column in constraint.columns),
                    tuple(
                        (element.target_fullname.rsplit(".", 1)[0], element.column.name)
                        for element in constraint.elements
                    ),
                )
                for constraint in table.foreign_key_constraints
            ],
            key=repr,
        )
        actual_fks = sorted(
            [
                (
                    foreign_key["name"],
                    tuple(foreign_key["constrained_columns"]),
                    tuple(
                        zip(
                            [foreign_key["referred_table"]]
                            * len(foreign_key["referred_columns"]),
                            foreign_key["referred_columns"],
                        )
                    ),
                )
                for foreign_key in inspector.get_foreign_keys(table_name)
            ],
            key=repr,
        )
        if actual_fks != expected_fks:
            mismatches.append(f"{table_name} foreign keys differ")

        expected_indexes = sorted(
            (index.name, bool(index.unique), tuple(index.columns.keys()))
            for index in table.indexes
        )
        actual_indexes = sorted(
            (
                index["name"],
                bool(index["unique"]),
                tuple(index["column_names"]),
            )
            for index in inspector.get_indexes(table_name)
        )
        if actual_indexes != expected_indexes:
            mismatches.append(f"{table_name} indexes differ")

        expected_unique = sorted(
            [
                (
                    constraint.name,
                    tuple(constraint.columns.keys()),
                )
                for constraint in table.constraints
                if isinstance(constraint, UniqueConstraint)
            ],
            key=repr,
        )
        actual_unique = sorted(
            [
                (
                    constraint["name"],
                    tuple(constraint["column_names"]),
                )
                for constraint in inspector.get_unique_constraints(table_name)
            ],
            key=repr,
        )
        if actual_unique != expected_unique:
            mismatches.append(f"{table_name} unique constraints differ")

        expected_checks = sorted(
            [
                (constraint.name, _normalize_sql(constraint.sqltext))
                for constraint in table.constraints
                if isinstance(constraint, CheckConstraint)
            ],
            key=repr,
        )
        actual_checks = sorted(
            [
                (constraint["name"], _normalize_sql(constraint["sqltext"]))
                for constraint in inspector.get_check_constraints(table_name)
            ],
            key=repr,
        )
        if actual_checks != expected_checks:
            mismatches.append(f"{table_name} check constraints differ")

    return mismatches


def _baseline_schema_mismatches(connection) -> list[str]:
    return _schema_mismatches(connection, _FROZEN_0001_METADATA)


def _versioned_schema_mismatches(connection, revision: str) -> list[str]:
    return _schema_mismatches(connection, _SCHEMA_METADATA[revision])


def verify_legacy_schema(connection) -> None:
    mismatches = _baseline_schema_mismatches(connection)
    if mismatches:
        raise MigrationRequiredError(
            "migration required: existing unversioned database does not match "
            f"the {SCHEMA_BASELINE} baseline; " + "; ".join(mismatches)
        )


def _schema_state(connection) -> tuple[set[str], tuple[str, ...]]:
    tables = set(inspect(connection).get_table_names())
    if "alembic_version" not in tables:
        return tables, ()
    revisions = tuple(
        row[0]
        for row in connection.execute(
            text("SELECT version_num FROM alembic_version ORDER BY version_num")
        )
    )
    return tables, revisions


async def _load_schema_state(database_url: str) -> tuple[set[str], tuple[str, ...]]:
    probe = create_async_engine(database_url, echo=False)
    try:
        async with probe.connect() as connection:
            return await connection.run_sync(_schema_state)
    finally:
        await probe.dispose()


async def _load_versioned_schema_mismatches(
    database_url: str, revision: str
) -> list[str]:
    probe = create_async_engine(database_url, echo=False)
    try:
        async with probe.connect() as connection:
            return await connection.run_sync(
                lambda sync: _versioned_schema_mismatches(sync, revision)
            )
    finally:
        await probe.dispose()


def _sqlite_database_path(database_url: str | URL) -> Path | None:
    url = make_url(database_url)
    if url.get_backend_name() != "sqlite" or not url.database:
        return None
    if url.database == ":memory:":
        return None
    return Path(url.database).expanduser().resolve()


def upgrade_database(
    database_url: str | None = None,
    config_path: str | Path | None = None,
) -> None:
    """Run the explicit Alembic upgrade, including the legacy baseline gate."""
    from alembic import command
    from alembic.config import Config

    from app.config import get_settings

    root = Path(__file__).resolve().parents[2]
    config = Config(str(config_path or root / "alembic.ini"))
    url = database_url or get_settings().DATABASE_URL
    config.attributes["database_url"] = url
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))

    tables, revisions = asyncio.run(_load_schema_state(url))
    application_tables = tables - {"alembic_version"}
    if not revisions:
        if application_tables:
            probe = create_async_engine(url, echo=False)
            try:
                async def verify() -> None:
                    async with probe.connect() as connection:
                        await connection.run_sync(verify_legacy_schema)

                asyncio.run(verify())
            finally:
                asyncio.run(probe.dispose())
            command.stamp(config, SCHEMA_BASELINE)
        command.upgrade(config, "head")
        return

    if len(revisions) != 1:
        raise MigrationRequiredError(
            "migration required: alembic_version contains multiple revisions: "
            + ", ".join(revisions)
        )
    if revisions[0] not in _SCHEMA_METADATA:
        raise MigrationRequiredError(
            f"migration required: unsupported Alembic revision {revisions[0]!r}"
        )
    mismatches = asyncio.run(
        _load_versioned_schema_mismatches(url, revisions[0])
    )
    if mismatches:
        raise MigrationRequiredError(
            f"migration required: schema at revision {revisions[0]} does not match; "
            + "; ".join(mismatches)
        )
    command.upgrade(config, "head")


def _schema_status(connection) -> dict[str, object]:
    tables, revisions = _schema_state(connection)
    revision = revisions[0] if len(revisions) == 1 else None
    result: dict[str, object] = {
        "ready": False,
        "status": "migration_required",
        "revision": revision,
    }
    if len(revisions) > 1:
        result["detail"] = (
            "migration required: alembic_version contains multiple revisions: "
            + ", ".join(revisions)
        )
        return result
    if revision in _SCHEMA_METADATA:
        mismatches = _versioned_schema_mismatches(connection, revision)
        if mismatches:
            result["detail"] = (
                f"migration required: schema at revision {revision} does not match; "
                + "; ".join(mismatches)
            )
            return result
        if revision == SCHEMA_HEAD:
            return {"ready": True, "status": "ready", "revision": SCHEMA_HEAD}
        result["detail"] = (
            f"migration required: database is at revision {revision}; "
            f"run {MIGRATION_COMMAND}"
        )
        return result
    if not (tables - {"alembic_version"}):
        result["status"] = "uninitialized"
        result["detail"] = f"run {MIGRATION_COMMAND}"
        return result
    try:
        verify_legacy_schema(connection)
    except MigrationRequiredError as exc:
        result["detail"] = str(exc)
    else:
        result["detail"] = (
            f"migration required: unversioned database matches {SCHEMA_BASELINE}; "
            f"run {MIGRATION_COMMAND}"
        )
    return result


async def schema_readiness() -> dict[str, object]:
    try:
        sqlite_path = _sqlite_database_path(engine.url)
        if sqlite_path is not None and not sqlite_path.exists():
            return {
                "ready": False,
                "status": "unavailable",
                "revision": None,
                "detail": f"sqlite database file does not exist: {sqlite_path}",
            }
        async with engine.connect() as connection:
            return await connection.run_sync(_schema_status)
    except Exception as exc:
        return {
            "ready": False,
            "status": "unavailable",
            "revision": None,
            "detail": f"schema check failed: {type(exc).__name__}: {exc}",
        }


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with SessionLocal() as session:
        yield session
