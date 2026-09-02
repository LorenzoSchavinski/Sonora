"""Measurement runner core: run every (case, rep) through a caller-supplied
coroutine and append one JSONL row per result, each synced as produced so a
killed run resumes against the same path. Failures are rows too, since a gap
cannot be told apart from a case that was never reached.
"""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter

from app.llm.base import is_retryable

from scripts.measurement.grid import Case
from scripts.measurement.campaign.lock import (
    ArtifactLock,
    ArtifactLockError,
    artifact_lock,
    campaign_root_lock,
)

# Backoff ladder for provider transients, longer than the pipeline's own stage
# retry: no user waits here, and a minute of recovery beats rerunning the grid.
_BACKOFF_SECONDS = (5.0, 20.0, 60.0)
# A provider that is down rather than throttled would otherwise fill the file
# with failure rows before anyone reads the output.
_MAX_CONSECUTIVE_FAILURES = 5
_PAUSE_SECONDS = 1.0  # courtesy pause between provider calls

Produce = Callable[[Case, int], Awaitable[dict]]


class RunAborted(RuntimeError):
    """The run stopped before its frozen key list was complete: consecutive
    failures reached the degrade limit, or an official row failed for good."""


class CorruptResults(RuntimeError):
    """An existing results file has an unreadable row that is not its last."""


class DuplicateLogicalKey(CorruptResults):
    """An existing results file repeats one (case, rep) logical row."""


def frozen_keys(cases: Sequence[Case], reps: int) -> list[str]:
    """Return the exact repetition order a runner is allowed to execute."""
    if type(reps) is not int or reps < 1:
        raise CorruptResults("repetitions must be at least one")
    tags = [case.tag for case in cases]
    if len(set(tags)) != len(tags):
        raise CorruptResults("runner cases contain duplicate logical tags")
    return [
        f"{case.tag}|rep{rep}"
        for rep in range(1, reps + 1)
        for case in cases
    ]


# `cls(**json.loads(line))` rejects wrong keys but accepts wrong values, so a
# drifted row would silently enter the resume set as work this run then skips.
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
    """One (case, rep) result, one JSONL line; `elapsed` times the successful
    attempt alone so backoff waits stay out of the latency sample."""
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
        """The row, or TypeError/ValueError for anything not exactly this
        shape."""
        payload = json.loads(line)
        if not isinstance(payload, dict):
            raise TypeError("row must be a JSON object")
        row = cls(**payload)
        for name, expected in _FIELD_TYPES.items():
            value = getattr(row, name)
            if (
                type(value) not in expected
                if isinstance(expected, tuple)
                else type(value) is not expected
            ):
                raise TypeError(f"field {name!r} is a {type(value).__name__}")
        return row


def _resume(
    path: Path, *, expected_keys: Sequence[str] | None = None
) -> tuple[dict[tuple[str, int], Row], bytes]:
    """Rows to resume from, keyed by (case, rep), leaving the file appendable."""
    if not path.exists():
        return {}, b"\n"
    raw = path.read_bytes()
    parts = raw.split(b"\n")
    complete = parts[:-1]
    torn = parts[-1]
    last_separator: bytes | None = None
    records: list[tuple[int, bytes, bytes, bool]] = []
    for number, content in enumerate(complete, start=1):
        separator = b"\r\n" if content.endswith(b"\r") else b"\n"
        last_separator = separator
        line = content[:-1] if separator == b"\r\n" else content
        if line.strip():
            records.append((number, line, content + b"\n", False))
    if torn.strip():
        records.append((len(complete) + 1, torn, torn, True))

    resumed: dict[tuple[str, int], Row] = {}
    seen_lines: dict[tuple[str, int], int] = {}
    ordered_keys: list[str] = []
    kept: list[bytes] = []
    for number, line, original, is_torn in records:
        try:
            row = Row.from_json(line.decode("utf-8"))
        except (TypeError, ValueError) as exc:
            if not is_torn:
                raise CorruptResults(
                    f"{path}:{number} is unreadable ({exc}) and is not a torn "
                    f"final line, so this is corruption or schema drift, not an "
                    f"interrupted write. Move the file aside and rerun."
                ) from exc
            print(f"discarding torn final line {path.name}:{number} ({exc})")
            break
        key = (row.case, row.rep)
        if key in resumed:
            raise DuplicateLogicalKey(
                f"{path}:{number} duplicates logical key {key!r}, first seen "
                f"at line {seen_lines[key]}; refusing to overwrite or resume it."
            )
        resumed[key] = row
        seen_lines[key] = number
        ordered_keys.append(f"{row.case}|rep{row.rep}")
        kept.append(original)
    if expected_keys is not None:
        expected = list(expected_keys)
        if ordered_keys != expected[: len(ordered_keys)]:
            raise CorruptResults(
                "existing result rows do not match the exact frozen key sequence"
            )
    separator = last_separator if resumed and last_separator is not None else b"\n"
    if records and records[-1][3] and len(kept) == len(records):
        kept[-1] += separator
    appendable = b"".join(kept)
    if appendable != raw:
        # Written aside and swapped in atomically: a truncating rewrite
        # interrupted midway would destroy the very rows it was repairing.
        repair: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb", dir=path.parent,
                prefix=f".{path.name}.repair.", delete=False,
            ) as temporary:
                repair = Path(temporary.name)
                temporary.write(appendable)
                temporary.flush()
                os.fsync(temporary.fileno())
            with repair.open("r+b") as sink:
                os.fsync(sink.fileno())
            os.replace(repair, path)
            repair = None
        finally:
            if repair is not None:
                repair.unlink(missing_ok=True)
    return resumed, separator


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


def _canonical_campaign_root(campaign_root: str | Path | None) -> Path:
    if campaign_root is None:
        raise ArtifactLockError("official runner requires a canonical campaign root")
    raw = Path(campaign_root)
    canonical = raw.resolve(strict=False)
    if not raw.is_absolute() or ".." in raw.parts or raw != canonical:
        raise ArtifactLockError("official runner requires a canonical campaign root")
    return canonical


def _lock_for_run(
    path: Path, *, official: bool, campaign_root: str | Path | None
) -> ArtifactLock:
    if official:
        return campaign_root_lock(_canonical_campaign_root(campaign_root))
    return artifact_lock(path)


async def _produce_row(
    case: Case, rep: int, produce: Produce, *, official: bool = False
) -> Row:
    """One row, retrying provider transients down the backoff ladder; the last
    rung is None, so the failure becomes the row.

    Official campaigns abort instead, since a checkpointed error row cannot be
    repaired mid-file; the key stays pending for the next resume."""
    for delay in (*_BACKOFF_SECONDS, None):
        at = datetime.now(timezone.utc).isoformat()
        clock = perf_counter()
        try:
            data = await produce(case, rep)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            if delay is None or not is_retryable(exc):
                if official:
                    raise RunAborted(
                        f"[rep {rep}] {case.tag}: {error}; official ledgers "
                        "hold no error rows, so the key stays pending. Fix the "
                        "provider and rerun to resume from the same key."
                    ) from exc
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
    on_commit: Callable[[Row], None] | None = None,
    expected_keys: Sequence[str] | None = None,
    lock: ArtifactLock | None = None,
    campaign_root: str | Path | None = None,
    official: bool = False,
) -> list[Row]:
    """Every (case, rep) row, produced or read back from `path`.

    Reps are the outer loop, so a run that dies halfway covers every case a few
    times rather than the first few cases completely. Official campaigns hold
    the campaign root lock; diagnostic runs lock the output artifact.
    """
    path = path.resolve(strict=False)
    canonical_root = _canonical_campaign_root(campaign_root) if official else None
    expected_lock = _lock_for_run(
        path, official=official, campaign_root=canonical_root
    )
    if official and lock is None:
        raise ArtifactLockError("official runner requires a held campaign root lock")
    if lock is None:
        with expected_lock as acquired:
            return await _run_locked(
                cases, reps, produce, path, pause=pause, on_commit=on_commit,
                expected_keys=expected_keys, lock=acquired, official=False,
                campaign_root=None,
            )
    lock.require_held(expected_lock.path)
    return await _run_locked(
        cases, reps, produce, path, pause=pause, on_commit=on_commit,
        expected_keys=expected_keys, lock=lock, official=official,
        campaign_root=canonical_root,
    )


async def _run_locked(
    cases: Sequence[Case],
    reps: int,
    produce: Produce,
    path: Path,
    *,
    pause: float,
    on_commit: Callable[[Row], None] | None,
    expected_keys: Sequence[str] | None,
    lock: ArtifactLock,
    official: bool,
    campaign_root: Path | None,
) -> list[Row]:
    lock.require_held(
        _lock_for_run(path, official=official, campaign_root=campaign_root).path
    )
    frozen = frozen_keys(cases, reps)
    if expected_keys is not None and list(expected_keys) != frozen:
        raise CorruptResults("runner cases do not match the exact frozen key sequence")
    done, separator = _resume(path, expected_keys=frozen)
    if done:
        print(f"resuming: {len(done)} row(s) already in {path.name}")
    rows: list[Row] = []
    consecutive = 0
    called = False
    sink = None
    try:
        for rep in range(1, reps + 1):
            for case in cases:
                recorded = done.get((case.tag, rep))
                if recorded is not None:
                    rows.append(recorded)
                    continue
                if called:
                    await asyncio.sleep(pause)
                called = True
                row = await _produce_row(case, rep, produce, official=official)
                payload = row.to_json().encode("utf-8") + separator
                if sink is None:
                    sink = path.open("ab")
                sink.write(payload)
                sink.flush()
                os.fsync(sink.fileno())
                rows.append(row)
                if on_commit is not None:
                    on_commit(row)
                print(f"  [rep {rep}] {case.tag}: {'ok' if row.ok else row.error}")
                consecutive = 0 if row.ok else consecutive + 1
                if consecutive >= _MAX_CONSECUTIVE_FAILURES:
                    raise RunAborted(
                        f"{consecutive} consecutive failures, stopping. Fix the "
                        f"provider and rerun to resume from {path}."
                    )
    finally:
        if sink is not None:
            sink.close()
    return rows
