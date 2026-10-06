"""`app.catalog.mb_lookup` canonical-row tie-break, exact-spelling artist
preference, and the credit-reduction safety invariant applied before a
lookup query runs.

Canonical-row tie-break: the most-annotated row wins on one combined
genre+tag count, never a lexicographic (genres, tags) pair, with a stable id
tiebreak. The counting half needs a real MB Postgres, so only the picking
half is under test here, sliced verbatim out of the module constants and run
against SQLite over a stub table.

Exact-spelling preference: LiSA, LISA and Lisa share one loose key, so
`_pick_artist_row` prefers the row matching the query pre-casefold.
Exactness only ranks, never filters, leaving cross-script resolution on the
annotation order.

Credit reduction: `_clean_title` and `_primary_artist` must never empty their
input, since an emptied artist sent as NULL drops the artist constraint and
resolves the seed to someone else.

Credit order: a track lookup queries the whole credit before any member, so a
duo whose MB name carries the separator resolves as itself.

Pool status: a failed pool init is reported with the seconds left on its retry
cooldown, not as a terminal state.
"""
import sqlite3
from types import SimpleNamespace

import pytest

from app.catalog import mb_lookup
from app.catalog.mb_lookup import (
    _ARTIST_QUERY,
    _LOOKUP_QUERY,
    _RECORDING_QUERY,
    _clean_title,
    _primary_artist,
)
from app.catalog.text_normalize import mb_query_key


# --- canonical-row tie-break -------------------------------------------------


def _outer_select(query: str) -> str:
    """The final `SELECT ... FROM scored ORDER BY ...` of a CTE-ranked query;
    every nested SELECT is indented, so the last unindented one is the outer."""
    return query[query.rindex("\nSELECT ") :]


def _order_by_clause(query: str) -> str:
    """The row-ranking `ORDER BY ... LIMIT 1` of a query that ranks inside its CTE;
    the CTE body joins MB tables, but the ordering clause alone runs on SQLite
    given a stub table under the alias it references."""
    start = query.index("ORDER BY annotation_count")
    return query[start : query.index("LIMIT 1", start) + len("LIMIT 1")]


def _pick(select_sql: str, table: str, columns: list[str], rows: list[tuple]) -> tuple:
    """Run a shipped SELECT / ORDER BY over a stub table, return the winner."""
    con = sqlite3.connect(":memory:")
    con.execute(f"CREATE TABLE {table} ({', '.join(columns)})")
    placeholders = ", ".join("?" * len(columns))
    con.executemany(f"INSERT INTO {table} VALUES ({placeholders})", rows)
    return con.execute(select_sql).fetchone()


_ARTIST_COLUMNS = [
    "artist_id", "mbid", "name", "comment", "country_code",
    "curated_genres", "tag_genres", "tags", "annotation_count",
]

_RECORDING_COLUMNS = [
    "recording_id", "mbid", "title", "artist_name", "artist_id",
    "curated_genres", "tag_genres", "tags", "annotation_count",
]

_LOOKUP_COLUMNS = ["recording_id", "annotation_count"]


def _artist_row(artist_id: int, annotation_count: int) -> tuple:
    return (artist_id, "mbid", f"artist-{artist_id}", None, "GB", None, None, None,
            annotation_count)


def _recording_row(recording_id: int, annotation_count: int) -> tuple:
    return (recording_id, "mbid", f"title-{recording_id}", "artist", 1, None, None,
            None, annotation_count)


def _pick_artist(rows: list[tuple]) -> tuple:
    return _pick(_outer_select(_ARTIST_QUERY), "scored", _ARTIST_COLUMNS, rows)


def _pick_recording(rows: list[tuple]) -> tuple:
    return _pick(_outer_select(_RECORDING_QUERY), "scored", _RECORDING_COLUMNS, rows)


def _pick_lookup(rows: list[tuple]) -> tuple:
    # The clause orders `rn`-qualified columns, so the stub carries that alias.
    sql = f"SELECT recording_id FROM stub rn {_order_by_clause(_LOOKUP_QUERY)}"
    return _pick(sql, "stub", _LOOKUP_COLUMNS, rows)


@pytest.mark.parametrize(
    ("picker", "row_factory"),
    [
        (_pick_artist, _artist_row),
        (_pick_recording, _recording_row),
        (_pick_lookup, lambda id_, count: (id_, count)),
    ],
)
def test_combined_count_wins_and_ties_break_on_lowest_id(picker, row_factory):
    # 1 curated genre and 0 tags must lose to 0 curated genres and 10 tags.
    assert picker([row_factory(10, 1), row_factory(20, 10)])[0] == 20
    # Equal counts break on the lowest id.
    rows = [row_factory(30, 7), row_factory(11, 7), row_factory(25, 7)]
    assert picker(rows)[0] == 11


# --- exact-spelling artist preference ---------------------------------------


def _mb_row(artist_id: int, name: str) -> dict:
    return {
        "artist_id": artist_id, "mbid": f"mbid-{artist_id}", "name": name,
        "comment": None, "country_code": None,
        "curated_genres": None, "tag_genres": None, "tags": None,
    }


def _install(monkeypatch, rows: list[dict]) -> None:
    """Serve `rows` as the SQL-ordered homograph set (most annotated first)."""
    async def fake_pool():
        return object()

    async def fake_fetch_rows(pool, query, *params):
        if query == mb_lookup._ARTIST_IDENTITY_QUERY:
            return [{"name": row["name"]} for row in rows]
        assert query == mb_lookup._ARTIST_QUERY
        return rows

    monkeypatch.setattr(mb_lookup, "_require_pool", fake_pool)
    monkeypatch.setattr(mb_lookup, "_fetch_rows", fake_fetch_rows)


async def test_annotation_order_only_matters_without_an_exact_match(monkeypatch):
    """"similar to LiSA" must not resolve to the more-annotated LISA; but when
    no row matches the query pre-casefold, the SQL's annotation order decides."""
    _install(monkeypatch, [_mb_row(1, "LISA"), _mb_row(2, "LiSA")])
    resolved = await mb_lookup.resolve_artist("LiSA")
    assert resolved is not None
    assert (resolved["artist_id"], resolved["name"]) == (2, "LiSA")

    _install(monkeypatch, [_mb_row(1, "LISA"), _mb_row(2, "Lisa")])
    resolved = await mb_lookup.resolve_artist("lisa")
    assert resolved is not None
    assert (resolved["artist_id"], resolved["name"]) == (1, "LISA")


# --- credit reduction never empties its input --------------------------------


def test_a_reduction_never_empties_its_input():
    assert _clean_title("(feat. X)") == "(feat. X)"
    assert _primary_artist("feat. X") == "feat. X"


# --- the whole credit is queried before its members --------------------------


def _lookup_row(artist: str) -> dict:
    return {
        "title": "Cadeira Cativa", "artist": artist, "mbid": "m", "artist_id": "a",
        "genres": ["sertanejo"], "tags": [], "artist_genres": [], "artist_tags": [],
        "country": None, "instruments": [], "release_year": None,
    }


async def test_lookup_queries_the_whole_credit_before_its_members(monkeypatch):
    known = {mb_query_key(name): name for name in ("Zé Neto & Cristiano", "Natanzinho Lima")}

    async def fake_pool():
        return object()

    async def fake_fetch_row(pool, query, title_loose, artist_loose, aliases):
        return _lookup_row(known[artist_loose]) if artist_loose in known else None

    monkeypatch.setattr(mb_lookup, "_get_pool", fake_pool)
    monkeypatch.setattr(mb_lookup, "_fetch_row", fake_fetch_row)

    duo = await mb_lookup.lookup_track("Cadeira Cativa", "Zé Neto & Cristiano")
    assert duo is not None and duo["artist"] == "Zé Neto & Cristiano"

    lead = await mb_lookup.lookup_track("Cadeira Cativa", "Natanzinho Lima, Mc Tato")
    assert lead is not None and lead["artist"] == "Natanzinho Lima"


# --- pool status carries the init-retry countdown ----------------------------


def test_init_failed_reports_the_seconds_left_before_the_retry(monkeypatch):
    """A failed init only disables MB for the cooldown, so /health must say when
    the next lookup retries instead of reading as permanent."""
    monkeypatch.setattr(
        mb_lookup, "get_settings", lambda: SimpleNamespace(MUSICBRAINZ_ENABLED=True)
    )
    monkeypatch.setattr(mb_lookup, "_init_failed_at", 1000.0)
    monkeypatch.setattr(mb_lookup.time, "monotonic", lambda: 1015.0)

    assert mb_lookup.pool_status() == {
        "status": "init_failed",
        "retry_in": mb_lookup._POOL_INIT_RETRY_COOLDOWN_S - 15.0,
    }
