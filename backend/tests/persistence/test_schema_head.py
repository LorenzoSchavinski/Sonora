"""The three schema bricks must agree: every ORM table, column, and CHECK
constraint matches the frozen head metadata, and the newest alembic revision is
the head the app expects.
"""
import importlib.util
from pathlib import Path

from sqlalchemy import CheckConstraint, Table

from app import database
from app.database import SCHEMA_HEAD, _SCHEMA_METADATA, Base, _normalize_sql

_VERSIONS_DIR = Path(database.__file__).resolve().parents[1] / "alembic" / "versions"


def _checks(table: Table) -> set[tuple[str, str]]:
    """The table's CHECK constraints as (name, normalized sqltext)."""
    return {
        (constraint.name, _normalize_sql(constraint.sqltext))
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
    }


def _revision_links() -> dict[str, str | None]:
    """revision -> down_revision for every migration module in the versions dir."""
    links: dict[str, str | None] = {}
    for path in _VERSIONS_DIR.glob("*.py"):
        spec = importlib.util.spec_from_file_location(path.stem, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        links[module.revision] = module.down_revision
    return links


def test_orm_tables_are_frozen_at_head():
    frozen = _SCHEMA_METADATA[SCHEMA_HEAD].tables
    assert set(Base.metadata.tables) <= set(frozen)
    for name, table in Base.metadata.tables.items():
        frozen_columns = frozen[name].columns
        assert set(table.columns.keys()) == set(frozen_columns.keys()), name
        for column_name, column in table.columns.items():
            assert type(column.type) is type(frozen_columns[column_name].type), (
                f"{name}.{column_name}"
            )


def test_orm_check_constraints_are_frozen_at_head():
    """A vocabulary widened on the model alone would only surface as a failed
    insert, so the frozen head must spell out the same CHECKs the ORM builds."""
    frozen = _SCHEMA_METADATA[SCHEMA_HEAD].tables
    for name, table in Base.metadata.tables.items():
        assert _checks(table) == _checks(frozen[name]), name


def test_alembic_head_matches_schema_head():
    links = _revision_links()
    heads = set(links) - {down for down in links.values() if down is not None}
    assert heads == {SCHEMA_HEAD}
