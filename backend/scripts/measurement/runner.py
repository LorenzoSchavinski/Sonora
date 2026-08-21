"""Measurement runner core: run every (case, rep) through a caller-supplied
coroutine and append one JSONL row per result.

Each row is written and flushed as it is produced, so a run killed by a rate
limit or a crash resumes by rerunning against the same path: rows already
present are skipped and returned as they stand. Failures are rows too — a gap
in the file cannot be told apart from a case that was never reached.

The loop is deliberately generic. What a row means lives entirely in `data`,
which is whatever the callable returns: the planner gate stores a decision and
its mismatches, a full-pipeline consumer will store a §15 request record.
"""
from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter

from app.llm.base import is_retryable

from scripts.measurement.grid import Case

# Backoff ladder for provider-side transients (429/5xx/timeouts). Longer than
# the pipeline's own stage retry on purpose: no user is waiting on a
# measurement run, and a provider that recovers in a minute must not cost a
# rerun of the whole grid.
_BACKOFF_SECONDS = (5.0, 20.0, 60.0)
# A provider that is down rather than throttled would otherwise fill the file
# with failure rows and burn the whole grid before anyone reads the output.
_MAX_CONSECUTIVE_FAILURES = 5
_PAUSE_SECONDS = 1.0  # courtesy pause between provider calls

Produce = Callable[[Case, int], Awaitable[dict]]


class RunAborted(RuntimeError):
    """Consecutive failures reached the degrade limit and the run stopped."""


class CorruptResults(RuntimeError):
    """An existing results file has an unreadable row that is not its last."""


# Read back per field: `cls(**json.loads(line))` alone rejects wrong KEYS but
# accepts wrong VALUES, so a row whose types have drifted would enter the resume
# set as work this run then skips — the silent version of the corruption
# `_resume` refuses to read past.
_FIELD_TYPES: dict[str, type | tuple[type, ...]] = {
    "case": str,
    "rep": int,
    "at": str,
    "elapsed": float,
    "ok": bool,
    "error": (str, type(None)),
    "data": dict,
}


@dataclass(frozen=True)
class Row:
    """One (case, rep) result, one JSONL line.

    `elapsed` is the successful attempt alone: backoff waits are excluded so
    the number stays a latency sample, the way the §15 record keeps a stage
    timing apart from its retry accounting.
    """
    case: str
    rep: int
    at: str  # ISO-8601 UTC, attempt start
    elapsed: float
    ok: bool
    error: str | None
    data: dict

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)

    @classmethod
    def from_json(cls, line: str) -> Row:
        """The row, or TypeError/ValueError for anything that is not exactly
        this shape — the same failure a malformed line gives `_resume`."""
        row = cls(**json.loads(line))
        for name, expected in _FIELD_TYPES.items():
            value = getattr(row, name)
            if not isinstance(value, expected):
                raise TypeError(f"field {name!r} is a {type(value).__name__}")
        return row


def _resume(path: Path) -> dict[tuple[str, int], Row]:
    """Rows to resume from, keyed by (case, rep), leaving the file appendable.

    A torn LAST line is the expected damage of a run killed between write and
    flush, and refusing to read past it would defeat the point of appending row
    by row: it is dropped and its (case, rep) simply runs again. The same damage
    anywhere else is corruption or schema drift, which resuming would silently
    paper over: that raises instead.

    Dropping that line, a kill landing between a complete row and its own
    newline, and a tail of blank or whitespace-only bytes all leave a file
    `run()` cannot simply append to: it reopens in append mode, so anything
    after the last newline fuses the next row onto it, becoming the mid-file
    corruption above, which kills the whole campaign file on the following
    resume. Hence the rewrite whenever the raw file is not exactly the kept
    rows, one newline each — compared against the raw bytes, so a healthy file
    is never rewritten.
    """
    if not path.exists():
        return {}
    raw = path.read_text(encoding="utf-8")
    lines = [line for line in raw.splitlines() if line.strip()]
    resumed: dict[tuple[str, int], Row] = {}
    for number, line in enumerate(lines, start=1):
        try:
            row = Row.from_json(line)
        except (TypeError, ValueError) as exc:
            if number < len(lines):
                raise CorruptResults(
                    f"{path}:{number} is unreadable ({exc}) and is not the last "
                    f"line, so this is corruption or schema drift, not an "
                    f"interrupted write. Move the file aside and rerun."
                ) from exc
            print(f"discarding torn final line {path.name}:{number} ({exc})")
            del lines[-1]
            break
        resumed[(row.case, row.rep)] = row
    appendable = "".join(f"{line}\n" for line in lines)
    if appendable != raw:
        # Written aside and swapped in atomically: a truncating rewrite
        # interrupted midway would destroy the very rows it was repairing.
        repair = path.with_name(path.name + ".repair")
        repair.write_text(appendable, encoding="utf-8")
        os.replace(repair, path)
    return resumed


def _row(case: Case, rep: int, at: str, clock: float, *, error: str | None, data: dict) -> Row:
    return Row(
        case=case.tag,
        rep=rep,
        at=at,
        elapsed=round(perf_counter() - clock, 4),
        ok=error is None,
        error=error,
        data=data,
    )


async def _produce_row(case: Case, rep: int, produce: Produce) -> Row:
    """One row, retrying provider-side transients down the backoff ladder.
    The last rung is None: no wait left, so the failure becomes the row."""
    for delay in (*_BACKOFF_SECONDS, None):
        at = datetime.now(timezone.utc).isoformat()
        clock = perf_counter()
        try:
            data = await produce(case, rep)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            if delay is None or not is_retryable(exc):
                return _row(case, rep, at, clock, error=error, data={})
            print(f"  [rep {rep}] {case.tag}: {error}, retrying in {delay:.0f}s")
            await asyncio.sleep(delay)
            continue
        return _row(case, rep, at, clock, error=None, data=data)


async def run(
    cases: Sequence[Case],
    reps: int,
    produce: Produce,
    path: Path,
    *,
    pause: float = _PAUSE_SECONDS,
) -> list[Row]:
    """Every (case, rep) row, produced or read back from `path`.

    Reps are the outer loop: a run that dies halfway then covers every case a
    few times rather than the first few cases completely.

    One writer per `path`, assumed and not enforced: the resume read, the tail
    repair and the appends are unsynchronised, so two concurrent runs would
    interleave rows and truncate each other's repairs. Locking is not worth
    building for a grid a person starts by hand — run them one after another, or
    give the second run its own path.
    """
    done = _resume(path)
    if done:
        print(f"resuming: {len(done)} row(s) already in {path.name}")
    rows: list[Row] = []
    consecutive = 0
    called = False
    with path.open("a", encoding="utf-8") as sink:
        for rep in range(1, reps + 1):
            for case in cases:
                recorded = done.get((case.tag, rep))
                if recorded is not None:
                    rows.append(recorded)
                    continue
                if called:
                    await asyncio.sleep(pause)
                called = True
                row = await _produce_row(case, rep, produce)
                sink.write(row.to_json() + "\n")
                sink.flush()
                rows.append(row)
                print(f"  [rep {rep}] {case.tag}: {'ok' if row.ok else row.error}")
                consecutive = 0 if row.ok else consecutive + 1
                if consecutive >= _MAX_CONSECUTIVE_FAILURES:
                    raise RunAborted(
                        f"{consecutive} consecutive failures, stopping. Fix the "
                        f"provider and rerun to resume from {path}."
                    )
    return rows
