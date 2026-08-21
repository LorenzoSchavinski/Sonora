"""Planner nuance-grid gate (spec §15): every case in prompts.json run N times
through a REAL planner model, asserting the action and the flags its expect
block declares. Prints a pass/fail table and the overall rate, exits nonzero on
any failure, so it is scriptable as a gate before adopting a model.

Run from the repo root (so .env resolves):
    uv run python backend/scripts/measurement/gates/nuance_grid.py \
        [--provider groq --model llama-3.3-70b-versatile] [--reps N] [--out PATH]

Without --provider/--model it tests whatever the planner role is configured to
use. Results are appended as JSONL under _tmp/measurement/; rerunning the same
path resumes a run that a rate limit cut short — one run at a time per path,
since the runner assumes a single writer and does not lock.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from dataclasses import asdict
from pathlib import Path

# Windows consoles default to a legacy codepage that cannot encode the BR/PT
# prompts or the § markers below.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

_REPO_ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(_REPO_ROOT / "backend"))


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", help="provider to test, default: the configured planner role")
    parser.add_argument("--model", help="model to test, default: the configured planner role")
    parser.add_argument("--reps", type=int, default=2, help="runs per case (default 2)")
    parser.add_argument("--out", type=Path, help="JSONL results path, default under _tmp/measurement/")
    args = parser.parse_args()
    if args.reps < 1:
        parser.error("--reps must be at least 1")
    if bool(args.provider) != bool(args.model):
        parser.error("--provider and --model must be given together")
    return args


_ARGS = _parse_args()
# The model under test is applied as the planner role's config, before the first
# settings read (get_settings is lru_cached). llm/roles.py stays the single
# resolution point, so what /health would report is what this gate runs.
if _ARGS.provider:
    os.environ["PLANNER_PROVIDER"] = _ARGS.provider
    os.environ["PLANNER_MODEL"] = _ARGS.model

from app.llm.prompts.planner_prompt import build_planner_prompt  # noqa: E402
from app.llm.roles import get_llm_for_role, role_assignment  # noqa: E402
from app.services import planner  # noqa: E402
from scripts.measurement.grid import Case, load_cases, mismatches, validate  # noqa: E402
from scripts.measurement.runner import RunAborted, Row, run  # noqa: E402


def _default_out(provider: str, model: str) -> Path:
    # _tmp/ is git-excluded: run artifacts must never become committable.
    name = f"nuance_grid_{provider}_{model.replace('/', '_')}.jsonl"
    return _REPO_ROOT / "_tmp" / "measurement" / name


def _report(cases: list[Case], reps: int, rows: list[Row]) -> int:
    by_key = {(row.case, row.rep): row for row in rows}
    width = max(len(case.tag) for case in cases)
    print(f"\n{'case':{width}} " + " ".join(f"rep{rep}" for rep in range(1, reps + 1)))
    failures = []
    passed = 0
    for case in cases:
        marks = []
        for rep in range(1, reps + 1):
            row = by_key[(case.tag, rep)]
            ok = row.ok and row.data["passed"]
            passed += ok
            marks.append("PASS" if ok else "FAIL")
            if not ok:
                failures.append(
                    (case.tag, rep, row.error or "; ".join(row.data["mismatches"]))
                )
        print(f"{case.tag:{width}} " + " ".join(f"{mark:4}" for mark in marks))
    if failures:
        print("\nfailures:")
        for tag, rep, reason in failures:
            print(f"  {tag} rep{rep}: {reason}")
    total = len(cases) * reps
    print(f"\noverall: {passed}/{total} ({passed / total:.0%})")
    return 0 if passed == total else 1


async def main() -> int:
    cases = load_cases()
    validate(cases)
    provider, model = role_assignment()["planner"]
    llm = get_llm_for_role("planner")
    out = _ARGS.out or _default_out(provider, model)
    out.parent.mkdir(parents=True, exist_ok=True)
    print(f"planner under test: {provider} {model}")
    print(f"{len(cases)} case(s) x {_ARGS.reps} rep(s) -> {out}")

    async def plan_case(case: Case, _rep: int) -> dict:
        # Same call terms as planner.plan, read off the module so the gate
        # cannot drift from what production asks the model for.
        messages = build_planner_prompt(case.prompt, [], "")
        response = await llm.generate(
            messages, temperature=planner._TEMPERATURE, max_tokens=planner._MAX_TOKENS
        )
        decision = planner.parse_plan(response.content)
        problems = mismatches(decision, case.expect)
        return {
            "passed": not problems,
            "action": decision.action,
            "flags": asdict(decision.flags),
            "mismatches": problems,
        }

    try:
        rows = await run(cases, _ARGS.reps, plan_case, out)
    except RunAborted as exc:
        print(f"\nABORTED: {exc}")
        return 1
    return _report(cases, _ARGS.reps, rows)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
