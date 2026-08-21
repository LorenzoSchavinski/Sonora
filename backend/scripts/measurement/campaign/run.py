"""§15 campaign harness: comparator arms x cohorts x prompts x N reps through
the REAL v2 pipeline (planner -> constraint builder -> proposer -> catalog
verification -> gates -> ranker -> responder), one JSONL row per turn.

Run from the repo root (so .env and the sqlite path resolve):
    uv run python backend/scripts/measurement/campaign/run.py \
        [--out PATH] [--reps 3] [--pause 45] \
        [--arms full,proposer_naive_wording,hints_off] \
        [--cohorts cold,heavy,niche_brpt,contradictory] \
        [--planner PROVIDER:MODEL] [--proposer PROVIDER:MODEL] \
        [--responder PROVIDER:MODEL] [--profile-role PROVIDER:MODEL]
    uv run python backend/scripts/measurement/campaign/run.py --teardown

Cohort fixtures (cohorts.json) are re-materialised to their pristine state
before the first turn, so a fresh checkout runs without setup; --teardown
removes them once the campaign era is over.

Every turn runs under NO_PERSIST — built into campaign_record, not a flag —
so repetitions are independent samples and the fixtures stay pristine.

Resume is the runner's: rerunning the same --out path skips every
(arm, cohort, prompt, rep) already recorded. Failures are rows too — delete a
failure's line to run that turn again. One writer per path.

Rate limits are the binding constraint (measured 8,000 tokens/min per Groq
model, ~7-11k tokens per recommend turn), so consecutive turns need ~60-80s of
wall time between starts; the turn itself covers ~20s and --pause covers the
rest. A planner or proposer outage raises instead of recording a turn that
measured the outage, handing recovery to the runner's backoff ladder and its
consecutive-failure abort.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from dataclasses import dataclass
from pathlib import Path

# Windows consoles default to a legacy codepage that cannot encode the BR/PT
# prompts, CJK fixture names, or the § markers.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

_REPO_ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(_REPO_ROOT / "backend"))

from app.config import get_settings  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.llm.roles import role_assignment  # noqa: E402
from app.logging_config import configure_logging  # noqa: E402
from app.services import planner, profile_service, recommendation_service  # noqa: E402
from app.services.constraints import ConflictOverride, build_constraints  # noqa: E402
from app.services.memory_service import MemoryService  # noqa: E402
from app.services.request_telemetry import (  # noqa: E402
    HINTS_OFF,
    NO_PERSIST,
    PROPOSER_NAIVE_WORDING,
    RequestRecord,
    requested,
)
from scripts.measurement.cohorts import Cohort, load_cohorts, materialize, teardown  # noqa: E402
from scripts.measurement.grid import Case, load_cases, validate  # noqa: E402
from scripts.measurement.runner import RunAborted, run  # noqa: E402

# §15's comparator arms: "full" requests no ablation; the other two request
# exactly one switch each. NO_PERSIST is not an arm — campaign_record adds it
# to every turn unconditionally.
ARMS: dict[str, tuple[str, ...]] = {
    "full": (),
    PROPOSER_NAIVE_WORDING: (PROPOSER_NAIVE_WORDING,),
    HINTS_OFF: (HINTS_OFF,),
}

_DEFAULT_PAUSE_S = 45.0


class ProviderOutage(RuntimeError):
    """The turn ran, but the planner or proposer degraded to its outage path,
    so a row would measure the outage rather than the arm. status_code makes
    llm.base.is_retryable treat this like the 5xx it stands for, handing
    recovery to the runner's backoff ladder and consecutive-failure abort."""

    status_code = 503


@dataclass(frozen=True)
class Unit:
    """One campaign cell: what a composite runner tag stands for."""

    arm: str
    cohort: Cohort
    case: Case


def campaign_record(arm: str) -> RequestRecord:
    """The §15 record every campaign turn runs under. NO_PERSIST is part of
    the constructor rather than a flag: repetitions are independent samples
    only while no turn mutates the state the next one reads."""
    return RequestRecord(arms=requested(NO_PERSIST, *ARMS[arm]))


def build_units(
    arms: list[str], cohorts: list[Cohort], cases: list[Case]
) -> tuple[list[Case], dict[str, Unit]]:
    """Flatten arm x cohort x prompt into runner cases. The composite tag is
    the runner's resume key, so an interrupted campaign restarts exactly after
    the last (arm, cohort, prompt, rep) it wrote."""
    runner_cases: list[Case] = []
    units: dict[str, Unit] = {}
    for arm in arms:
        for cohort in cohorts:
            for case in cases:
                if case.group != cohort.prompt_set:
                    continue
                tag = f"{arm}|{cohort.name}|{case.tag}"
                runner_cases.append(Case(tag, case.prompt, case.expect, case.group))
                units[tag] = Unit(arm, cohort, case)
    return runner_cases, units


async def run_turn(unit: Unit, record: RequestRecord) -> None:
    """One request through the same orchestration api/recommendations.py runs,
    reported onto `record`. A fresh session per turn: NO_PERSIST means nothing
    commits, and closing the session discards any stray flush."""
    async with SessionLocal() as db:
        profile = await profile_service.get_profile(db, unit.cohort.session_id)
        if profile is None:
            raise RuntimeError(
                f"cohort {unit.cohort.name!r} is not materialized — "
                f"the campaign materializes on start, so the fixtures were "
                f"torn down mid-run"
            )
        with record.stage("planner"):
            decision = await planner.plan(
                unit.cohort.session_id, unit.case.prompt, db, record
            )
        if decision.fallback_reason == "provider_error":
            raise ProviderOutage("planner outage after retries")
        if decision.action == "recommend":
            with record.stage("constraint_builder"):
                constraints = await build_constraints(
                    decision, unit.cohort.session_id, MemoryService(db), record
                )
            if isinstance(constraints, ConflictOverride):
                # §6.1 is authoritative: the row records the answered action,
                # same as the route (the contradictory cohort's proof).
                record.planner_action = "ask_followup"
                record.conflict_override = constraints.reason
                return
            await recommendation_service.generate_recommendations(
                profile, unit.case.prompt, None, unit.cohort.session_id, db,
                plan=decision, constraints=constraints, record=record,
            )
            if record.funnel.get("proposer_failed"):
                raise ProviderOutage("proposer outage after retries")
            return
        # ask_followup rows are complete as they stand — the contradictory
        # cohort's other endpoint. update_profile and chitchat would each need
        # an LLM call the campaign deliberately never makes; marked so an
        # aggregator cannot read the missing stages as free ones.
        if decision.action in ("update_profile", "chitchat"):
            record.outcome = "skipped"


def _make_produce(units: dict[str, Unit], total: int, already: int):
    done = already

    async def produce(case: Case, rep: int) -> dict:
        nonlocal done
        unit = units[case.tag]
        record = campaign_record(unit.arm)
        try:
            await run_turn(unit, record)
        except BaseException as exc:
            # Same classification the route applies; the runner still records
            # the raised error as the row (with an empty payload).
            record.failed(exc)
            raise
        payload = record.payload()
        done += 1
        conflict = payload["conflict_override"]
        print(
            f"  [{done}/{total}] {case.tag} rep{rep}: "
            f"{payload['planner_action'] or payload['outcome']}"
            f"{f' conflict={conflict}' if conflict else ''}"
            f" delivered={payload['funnel'].get('delivered', 0)}"
            f"{' DEGRADED' if payload['degraded'] else ''}"
            f" {payload['total']:.1f}s"
        )
        # Row layout: campaign labels beside the untouched §15 payload. The
        # record already self-describes its arms, models and planner action;
        # `arm` is the grouping label (a full-pipeline row requests no
        # ablation, so its `arms` alone cannot name its arm).
        return {
            "arm": unit.arm,
            "cohort": unit.cohort.name,
            "prompt": unit.case.tag,
            "record": payload,
        }

    return produce


def _role(value: str) -> tuple[str, str]:
    provider, sep, model = value.partition(":")
    if not sep or not provider or not model:
        raise argparse.ArgumentTypeError(f"expected PROVIDER:MODEL, got {value!r}")
    return provider, model


def _csv(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="JSONL results path, default under _tmp/measurement/")
    parser.add_argument("--reps", type=int, default=3, help="repetitions per (arm, cohort, prompt) — §15's N (default 3)")
    parser.add_argument("--pause", type=float, default=_DEFAULT_PAUSE_S, help=f"seconds between turns (default {_DEFAULT_PAUSE_S:.0f}; see the rate-limit arithmetic above)")
    parser.add_argument("--arms", type=_csv, default=list(ARMS), help="comma-separated arm subset (default: all three)")
    parser.add_argument("--cohorts", type=_csv, help="comma-separated cohort subset (default: all four)")
    parser.add_argument("--planner", type=_role, help="override the planner role, PROVIDER:MODEL")
    parser.add_argument("--proposer", type=_role, help="override the proposer role, PROVIDER:MODEL")
    parser.add_argument("--responder", type=_role, help="override the responder role, PROVIDER:MODEL")
    parser.add_argument("--profile-role", type=_role, help="override the profile role, PROVIDER:MODEL")
    parser.add_argument("--teardown", action="store_true", help="remove the cohort fixtures and exit")
    args = parser.parse_args()
    if args.reps < 1:
        parser.error("--reps must be at least 1")
    unknown = [arm for arm in args.arms if arm not in ARMS]
    if unknown:
        parser.error(f"unknown arm(s) {unknown}, expected a subset of {list(ARMS)}")
    return args


def _apply_role_overrides(args: argparse.Namespace) -> None:
    """Role overrides land as env before the first settings read; get_settings
    is lru_cached, so the cache is cleared in case an import resolved it."""
    for attr, prefix in (
        ("planner", "PLANNER"),
        ("proposer", "PROPOSER"),
        ("responder", "RESPONDER"),
        ("profile_role", "PROFILE"),
    ):
        value = getattr(args, attr)
        if value:
            provider, model = value
            os.environ[f"{prefix}_PROVIDER"] = provider
            os.environ[f"{prefix}_MODEL"] = model
    get_settings.cache_clear()


def _default_out(assignment: dict[str, tuple[str, str]]) -> Path:
    # Named after the proposer, the model under study; one campaign per model.
    provider, model = assignment["proposer"]
    name = f"campaign_{provider}_{model.replace('/', '_')}.jsonl"
    # _tmp/ is git-excluded: run artifacts must never become committable.
    return _REPO_ROOT / "_tmp" / "measurement" / name


def _already(path: Path) -> int:
    """Rows already on disk, for the progress display only — the runner's
    resume is the authority on which of them count."""
    if not path.exists():
        return 0
    return sum(1 for line in path.read_text(encoding="utf-8").splitlines() if line.strip())


async def main() -> int:
    args = _parse_args()
    _apply_role_overrides(args)
    configure_logging()

    if args.teardown:
        async with SessionLocal() as db:
            await teardown(db)
        print("campaign fixtures removed.")
        return 0

    cases = load_cases()
    validate(cases)
    cohorts = load_cohorts()
    if args.cohorts:
        known = {cohort.name for cohort in cohorts}
        unknown = [name for name in args.cohorts if name not in known]
        if unknown:
            raise SystemExit(f"unknown cohort(s) {unknown}, expected a subset of {sorted(known)}")
        cohorts = [cohort for cohort in cohorts if cohort.name in args.cohorts]

    async with SessionLocal() as db:
        fixed = await materialize(db)
    print(f"fixtures materialized: {', '.join(cohort.session_id for cohort in fixed)}")

    assignment = role_assignment()
    out = args.out or _default_out(assignment)
    out.parent.mkdir(parents=True, exist_ok=True)
    runner_cases, units = build_units(args.arms, cohorts, cases)
    total = len(runner_cases) * args.reps
    print("roles: " + ", ".join(f"{role}={provider}:{model}" for role, (provider, model) in assignment.items()))
    print(
        f"{len(args.arms)} arm(s) x {len(cohorts)} cohort(s) -> {len(runner_cases)} unit(s) "
        f"x {args.reps} rep(s) = {total} turn(s), pause {args.pause:.0f}s -> {out}"
    )

    try:
        rows = await run(
            runner_cases, args.reps, _make_produce(units, total, _already(out)),
            out, pause=args.pause,
        )
    except RunAborted as exc:
        print(f"\nABORTED: {exc}")
        return 1
    ok = sum(row.ok for row in rows)
    print(f"\ndone: {ok}/{len(rows)} turn(s) ok -> {out}")
    return 0 if ok == len(rows) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
