"""Canonical-row (ambiguity tie-break) rule for MB lookups.

Spec §5.1/§5.2/§9: "most-annotated row wins (genre+tag count desc, stable id
tiebreak)" — ONE combined count, not a lexicographic (genres, tags) pair.
Covers all three canonical-row queries: `_ARTIST_QUERY` and `_RECORDING_QUERY`
(seed resolution) plus `_LOOKUP_QUERY` (enrichment).

What these tests can and cannot reach: the counting half of the rule needs a
real Postgres with the MusicBrainz + `app_search` schemas, so it is covered
here only by asserting the shape of the shipped SQL. The picking half — the
`ORDER BY ... LIMIT 1` — is plain SQL, so it is sliced verbatim out of the
module constants and executed against SQLite over a stub table. No
reimplementation of the ordering in Python.
"""
import sqlite3

from app.catalog.mb_lookup import _ARTIST_QUERY, _LOOKUP_QUERY, _RECORDING_QUERY


def _outer_select(query: str) -> str:
    """The final `SELECT ... FROM scored ORDER BY ...` of a CTE-ranked query.

    Every nested SELECT in these constants is indented (inside a CTE body or a
    scalar subquery), so the last unindented one is the outer query.
    """
    return query[query.rindex("\nSELECT ") :]


def _order_by_clause(query: str) -> str:
    """The `ORDER BY ... LIMIT 1` of a query that ranks inside its CTE.

    `_LOOKUP_QUERY` picks its row in the `picked` CTE, whose body joins MB
    tables and cannot run on SQLite — but its ordering clause alone can, once
    given a stub table under the alias it references.
    """
    start = query.index("ORDER BY")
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


def test_artist_combined_count_beats_higher_genre_count():
    """The regression: 1 curated genre + 0 tags (total 1) must LOSE to
    0 curated genres + 10 tags (total 10)."""
    assert _pick_artist([_artist_row(10, 1), _artist_row(20, 10)])[0] == 20


def test_artist_ties_break_on_lowest_id():
    rows = [_artist_row(30, 7), _artist_row(11, 7), _artist_row(25, 7)]
    assert _pick_artist(rows)[0] == 11


def test_recording_combined_count_beats_higher_genre_count():
    assert _pick_recording([_recording_row(10, 1), _recording_row(20, 10)])[0] == 20


def test_recording_ties_break_on_lowest_id():
    rows = [_recording_row(30, 4), _recording_row(11, 4), _recording_row(25, 4)]
    assert _pick_recording(rows)[0] == 11


def test_lookup_combined_count_beats_higher_genre_count():
    assert _pick_lookup([(10, 1), (20, 10)])[0] == 20


def test_lookup_ties_break_on_lowest_recording_id():
    assert _pick_lookup([(30, 5), (11, 5), (25, 5)])[0] == 11


def test_seed_resolution_queries_sum_curated_genres_and_tags_into_one_count():
    """Static check on the half that needs a real MB Postgres: the CTE must
    add the curated-genre count to the tag count, and the ORDER BY must not
    fall back to the lexicographic (genres, tags) pair."""
    for query in (_ARTIST_QUERY, _RECORDING_QUERY):
        assert "+ count(DISTINCT t.name) AS annotation_count" in query
        assert "count(DISTINCT cg.name)" in query
        assert "annotation_count DESC" in _outer_select(query)
        assert "cardinality(curated_genres)" not in query
        assert "tag_count" not in query


def test_lookup_query_sums_genre_tags_and_tags_into_one_count():
    """Same static check for the enrichment path, where genres are the subset
    of tags present in `musicbrainz.genre` rather than a curated relation."""
    assert (
        "count(DISTINCT g.name) + count(DISTINCT t.name) AS annotation_count"
        in _LOOKUP_QUERY
    )
    assert _order_by_clause(_LOOKUP_QUERY).startswith(
        "ORDER BY annotation_count DESC, rn.recording_id"
    )
    assert "count(DISTINCT g.name) DESC" not in _LOOKUP_QUERY
