"""Measurement runner core: one flushed JSONL row per (case, rep), resume by
skipping rows already recorded, failures as rows rather than gaps, the
transient-retry ladder, and the consecutive-failure degrade.
"""
import asyncio
import json
from pathlib import Path

import pytest

from scripts.measurement.grid import Case
from scripts.measurement.runner import CorruptResults, RunAborted, run


class _RateLimited(Exception):
    def __init__(self):
        super().__init__("Rate limit reached.")
        self.status_code = 429


def _cases(*tags: str) -> list[Case]:
    return [Case(tag=tag, prompt=f"prompt {tag}", expect={}) for tag in tags]


def _lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


async def test_writes_one_row_per_case_and_rep(tmp_path):
    path = tmp_path / "rows.jsonl"

    async def produce(case, rep):
        return {"tag": case.tag, "rep": rep}

    rows = await run(_cases("a", "b"), 2, produce, path, pause=0)

    # Reps are the outer loop: a run cut short covers every case, not the head.
    assert [(row.case, row.rep) for row in rows] == [("a", 1), ("b", 1), ("a", 2), ("b", 2)]
    assert all(row.ok and row.error is None for row in rows)
    assert [line["data"]["tag"] for line in _lines(path)] == ["a", "b", "a", "b"]


async def test_resume_skips_rows_already_recorded(tmp_path):
    path = tmp_path / "rows.jsonl"
    produced = []

    async def produce(case, rep):
        produced.append((case.tag, rep))
        return {"n": len(produced)}

    await run(_cases("a", "b"), 1, produce, path, pause=0)
    rows = await run(_cases("a", "b"), 2, produce, path, pause=0)

    assert produced == [("a", 1), ("b", 1), ("a", 2), ("b", 2)]
    assert len(_lines(path)) == 4
    # The skipped rows come back as they were written, so a resumed run still
    # reports on the whole grid.
    assert [row.data["n"] for row in rows] == [1, 2, 3, 4]


async def test_resume_discards_a_torn_final_line(tmp_path):
    """A run killed between write and flush leaves a partial last line. Refusing
    to read past it would make an append-and-flush design unresumable, so it is
    dropped — with it, the file, or the next row would be appended onto its
    remains and become a mid-file corruption."""
    path = tmp_path / "rows.jsonl"

    async def produce(case, rep):
        return {"tag": case.tag}

    await run(_cases("a", "b"), 1, produce, path, pause=0)
    with path.open("a", encoding="utf-8") as sink:
        sink.write('{"case": "c", "rep": 1, "at": "2026-08-19T00')

    rows = await run(_cases("a", "b", "c"), 1, produce, path, pause=0)

    assert [(row.case, row.rep) for row in rows] == [("a", 1), ("b", 1), ("c", 1)]
    assert [line["case"] for line in _lines(path)] == ["a", "b", "c"]


async def test_resume_repairs_a_final_row_that_lost_its_newline(tmp_path):
    """A run killed after a row's JSON but before its newline leaves a file that
    parses fine, so no torn-line repair fires. Appending onto it would fuse the
    two rows into one unreadable mid-file line, which kills the whole file on
    the resume after that."""
    path = tmp_path / "rows.jsonl"

    async def produce(case, rep):
        return {"tag": case.tag}

    await run(_cases("a"), 1, produce, path, pause=0)
    path.write_text(path.read_text(encoding="utf-8").rstrip("\n"), encoding="utf-8")

    rows = await run(_cases("a", "b"), 1, produce, path, pause=0)

    assert [(row.case, row.rep) for row in rows] == [("a", 1), ("b", 1)]
    assert [line["case"] for line in _lines(path)] == ["a", "b"]
    assert path.read_text(encoding="utf-8").endswith("}\n")


@pytest.mark.parametrize(
    "damaged",
    [
        '{"case": "x", "rep": 1, "at": "2026',
        '{"case": "x", "rep": 1, "drifted": 2}',
        '{"case": "x", "rep": "1", "at": "2026", "elapsed": 0.1, "ok": true, '
        '"error": null, "data": {}}',
    ],
    ids=["unparseable", "schema_drift", "wrong_field_type"],
)
async def test_an_unreadable_line_that_is_not_the_last_stops_the_resume(tmp_path, damaged):
    """Only the tail can be an interrupted write. The same damage earlier is
    corruption or schema drift, and resuming over it would silently drop rows.
    A row whose field TYPES are wrong is the quiet form of that: it parses, so
    only a shape check keeps it out of the resume set."""
    path = tmp_path / "rows.jsonl"

    async def produce(case, rep):
        return {}

    await run(_cases("a", "b"), 1, produce, path, pause=0)
    kept = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join([damaged, *kept]) + "\n", encoding="utf-8")

    with pytest.raises(CorruptResults, match="corruption or schema drift"):
        await run(_cases("a", "b"), 1, produce, path, pause=0)


async def test_a_failure_is_a_row_not_a_gap(tmp_path):
    path = tmp_path / "rows.jsonl"

    async def produce(case, rep):
        if case.tag == "b":
            raise ValueError("bad payload")
        return {}

    rows = await run(_cases("a", "b", "c"), 1, produce, path, pause=0)

    assert [row.ok for row in rows] == [True, False, True]
    assert rows[1].error == "ValueError: bad payload"
    assert rows[1].data == {}
    assert len(_lines(path)) == 3


async def test_a_transient_failure_is_retried_down_the_backoff_ladder(tmp_path, monkeypatch):
    path = tmp_path / "rows.jsonl"
    delays = []
    attempts = []

    async def fake_sleep(seconds):
        delays.append(seconds)

    async def produce(case, rep):
        attempts.append(rep)
        if len(attempts) == 1:
            raise _RateLimited()
        return {}

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    rows = await run(_cases("a"), 1, produce, path, pause=0)

    assert delays == [5.0]
    assert len(attempts) == 2
    assert rows[0].ok
    assert len(_lines(path)) == 1


async def test_a_non_transient_failure_is_not_retried(tmp_path, monkeypatch):
    path = tmp_path / "rows.jsonl"
    delays = []
    attempts = []

    async def fake_sleep(seconds):
        delays.append(seconds)

    async def produce(case, rep):
        attempts.append(rep)
        raise ValueError("malformed expectation")

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    rows = await run(_cases("a"), 1, produce, path, pause=0)

    assert len(attempts) == 1
    assert delays == []
    assert rows[0].ok is False


async def test_a_dead_provider_aborts_instead_of_filling_the_file(tmp_path):
    path = tmp_path / "rows.jsonl"

    async def produce(case, rep):
        raise ValueError("provider down")

    with pytest.raises(RunAborted):
        await run(_cases(*"abcdefg"), 1, produce, path, pause=0)

    assert len(_lines(path)) == 5  # the degrade limit, not all seven cases


@pytest.mark.parametrize(
    "existing",
    ["", "\n", "  \n\t\n", "   "],
    ids=["empty", "one_blank_line", "only_blank_lines", "whitespace_no_newline"],
)
async def test_resume_leaves_an_appendable_file_for_any_empty_shape(tmp_path, existing):
    """A file holding no rows still has to end appendable. The last shape is the
    dangerous one: whitespace with no newline is not a torn row, so no repair
    fires, and the first append lands straight after it."""
    path = tmp_path / "rows.jsonl"
    path.write_text(existing, encoding="utf-8")

    async def produce(case, rep):
        return {"tag": case.tag}

    rows = await run(_cases("a"), 1, produce, path, pause=0)

    assert [(row.case, row.rep) for row in rows] == [("a", 1)]
    assert [line["case"] for line in _lines(path)] == ["a"]


async def test_resume_repairs_a_whitespace_tail_after_a_real_row(tmp_path):
    """Trailing whitespace after a healthy row is filtered out of the resume set
    but stays in the file, so without normalisation the next row is appended
    after it and the line is no longer JSON."""
    path = tmp_path / "rows.jsonl"

    async def produce(case, rep):
        return {"tag": case.tag}

    await run(_cases("a"), 1, produce, path, pause=0)
    with path.open("a", encoding="utf-8") as sink:
        sink.write("   ")

    rows = await run(_cases("a", "b"), 1, produce, path, pause=0)

    assert [(row.case, row.rep) for row in rows] == [("a", 1), ("b", 1)]
    assert [line["case"] for line in _lines(path)] == ["a", "b"]


async def test_an_interrupted_repair_cannot_lose_recorded_rows(tmp_path, monkeypatch):
    """The repair rewrites the file. If that write dies halfway a truncating
    rewrite would take the good rows with it, so it goes through a temporary
    file and an atomic replace: the original survives untouched."""
    path = tmp_path / "rows.jsonl"

    async def produce(case, rep):
        return {"tag": case.tag}

    await run(_cases("a", "b"), 1, produce, path, pause=0)
    path.write_text(path.read_text(encoding="utf-8").rstrip("\n"), encoding="utf-8")
    before = path.read_text(encoding="utf-8")

    def die(*args, **kwargs):
        raise OSError("disk full mid-repair")

    monkeypatch.setattr(Path, "write_text", die)
    with pytest.raises(OSError):
        await run(_cases("a", "b", "c"), 1, produce, path, pause=0)

    assert path.read_text(encoding="utf-8") == before
