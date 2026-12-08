"""One planner call per rep x case, one synced row per call; reruns skip rows on disk.
A provider error stops the run unwritten, so outages never count as planner mistakes."""
from __future__ import annotations

import asyncio
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter

from app.llm.roles import get_llm_for_role, role_assignment
from app.services.planner import _MAX_TOKENS, _TEMPERATURE, parse_plan
from scripts.measurement.shared.jsonl_log import append_row, read_rows
from scripts.measurement.planner_accuracy.cases import Case, load_cases
from scripts.measurement.planner_accuracy.rows import runs_path
from scripts.measurement.planner_accuracy.scoring import passed, score


async def _call_row(llm, case: Case, rep: int, planner: str) -> dict:
    messages = case.prompt()
    started = perf_counter()
    response = await llm.generate(messages, temperature=_TEMPERATURE, max_tokens=_MAX_TOKENS)
    row = {
        "case_id": case.id,
        "rep": rep,
        "at": datetime.now(timezone.utc).isoformat(),
        "planner": planner,
        "latency_ms": round((perf_counter() - started) * 1000, 1),
        "usage": response.usage,
        # The system prompt is the same on every call; the user turn carries the case.
        "prompt": messages[-1].content,
        "raw_output": response.content,
        "parsed": None,
        "parse_error": None,
        "checks": None,
        "passed": False,
    }
    try:
        decision = parse_plan(response.content)
    except ValueError as exc:
        row["parse_error"] = str(exc)
        return row
    checks = score(decision, case.expected)
    row.update(parsed=asdict(decision), checks=checks, passed=passed(checks))
    return row


async def run(root: Path, reps: int, pace_seconds: float) -> int:
    provider, model = role_assignment()["planner"]
    planner = f"{provider}:{model}"
    out = runs_path(root)
    existing = read_rows(out)
    foreign = {row["planner"] for row in existing} - {planner}
    if foreign:
        print(f"{out} holds rows for another planner {sorted(foreign)}; use a new --dir")
        return 1
    done = {(row["case_id"], row["rep"]) for row in existing}
    cases = load_cases()
    # Reps outermost, so a run that stops early still covers every case once.
    pending = [(case, rep) for rep in range(1, reps + 1) for case in cases if (case.id, rep) not in done]
    print(
        f"planner={planner} | {len(cases)} case(s) x {reps} rep(s): "
        f"{len(done)} on disk, {len(pending)} pending, pace {pace_seconds:.0f}s -> {out}"
    )
    llm = get_llm_for_role("planner")
    for index, (case, rep) in enumerate(pending):
        if index:
            await asyncio.sleep(pace_seconds)
        try:
            row = await _call_row(llm, case, rep, planner)
        except Exception as exc:
            print(f"\nSTOPPED at {case.id} rep{rep}: {type(exc).__name__}: {exc}\nrerun to resume")
            return 1
        append_row(out, row)
        status = "PARSE_ERROR" if row["parse_error"] else ("PASS" if row["passed"] else "FAIL")
        print(f"  [{index + 1}/{len(pending)}] {case.id} rep{rep}: {status} {row['latency_ms'] / 1000:.1f}s")
    return 0
