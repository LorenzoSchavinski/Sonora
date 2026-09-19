"""Run the frozen campaign described by one run manifest.

The manifest is the only source for roles, selectors, repetitions, pause,
artifacts, and output. Every turn requests ``NO_PERSIST`` and every committed
row advances the typed resume state.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from dataclasses import dataclass
from pathlib import Path

# Windows consoles default to a codepage that cannot encode the BR/PT prompts
# or the CJK fixture names.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

_REPO_ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(_REPO_ROOT / "backend"))

from app.catalog.text_normalize import alias_identity_override  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.llm.roles import role_assignment  # noqa: E402
from app.logging_config import configure_logging  # noqa: E402
from app.services import (  # noqa: E402
    conversation_service,
    planner,
    profile_service,
    recommendation_service,
)
from app.services.constraints import ConflictOverride, build_constraints  # noqa: E402
from app.services.memory_service import MemoryService  # noqa: E402
from app.services.request_telemetry import (  # noqa: E402
    HINTS_OFF,
    NO_PERSIST,
    PROPOSER_NAIVE_WORDING,
    RequestRecord,
    requested,
)
from scripts.measurement.cohorts import Cohort, load_cohorts, materialize  # noqa: E402
from scripts.measurement.grid import Case, load_cases, mismatches as grid_mismatches, validate  # noqa: E402
from scripts.measurement.runner import Row, RunAborted, frozen_keys, run  # noqa: E402
from scripts.measurement.campaign.manifest import (  # noqa: E402
    ManifestError,
    canonical_path,
    load_json,
    validate_run_manifest,
)
from scripts.measurement.campaign.lock import (  # noqa: E402
    ArtifactLock,
    ArtifactLockError,
    campaign_root_lock,
)
from scripts.measurement.campaign import resume_state  # noqa: E402

# The comparator arms: "full" requests no ablation, the other two exactly one
# switch each. NO_PERSIST is not an arm; campaign_record adds it to every turn.
ARMS: dict[str, tuple[str, ...]] = {
    "full": (),
    PROPOSER_NAIVE_WORDING: (PROPOSER_NAIVE_WORDING,),
    HINTS_OFF: (HINTS_OFF,),
}

class ProviderOutage(RuntimeError):
    """The turn ran but degraded to an outage path, so its row would measure the
    outage rather than the arm; status_code hands recovery to the runner's
    backoff ladder through llm.base.is_retryable."""

    status_code = 503


@dataclass(frozen=True)
class Unit:
    """One campaign cell: what a composite runner tag stands for."""

    arm: str
    cohort: Cohort
    case: Case


def campaign_record(arm: str) -> RequestRecord:
    """The record every campaign turn runs under; NO_PERSIST is built in because
    repetitions are independent samples only while no turn mutates the state the
    next one reads."""
    return RequestRecord(arms=requested(NO_PERSIST, *ARMS[arm]))


def _focus_branch(case: Case) -> bool:
    """Whether the case routes into the focus branch, which skips the proposer;
    read off the expect block so prompts.json stays the only list to maintain."""
    blocks = case.expect.get("any_of") or [case.expect]
    return any("more_by_artist" in block.get("flags", {}) for block in blocks)


def build_units(
    arms: list[str], cohorts: list[Cohort], cases: list[Case]
) -> tuple[list[Case], dict[str, Unit]]:
    """Flatten arm x cohort x prompt into runner cases. The composite tag is
    the runner's resume key, so an interrupted campaign restarts exactly after
    the last (arm, cohort, prompt, rep) it wrote."""
    if not arms or len(set(arms)) != len(arms) or any(arm not in ARMS for arm in arms):
        raise ManifestError("campaign arms must be unique scheduled arms")
    runner_cases: list[Case] = []
    units: dict[str, Unit] = {}
    for arm in arms:
        for cohort in cohorts:
            for case in cases:
                if case.group != cohort.prompt_set:
                    continue
                if arm == PROPOSER_NAIVE_WORDING and _focus_branch(case):
                    # The wording arm ablates the proposer prompt and a focus
                    # turn never builds one, so the cell is not applicable.
                    continue
                tag = f"{arm}|{cohort.name}|{case.tag}"
                runner_cases.append(Case(tag, case.prompt, case.expect, case.group))
                units[tag] = Unit(arm, cohort, case)
    return runner_cases, units


def validate_frozen_selectors(
    run_manifest: dict, cases: list[Case], cohorts: list[Cohort]
) -> None:
    """Require manifest selectors to remain known, unique, and byte-for-byte ordered."""
    matrix = run_manifest.get("matrix")
    if not isinstance(matrix, dict):
        raise ManifestError("frozen matrix is malformed")
    known = {
        "arms": set(ARMS),
        "cohorts": {cohort.name for cohort in cohorts},
        "prompt_ids": {case.tag for case in cases},
    }
    for name in ("arms", "cohorts", "prompt_ids"):
        selectors = run_manifest.get(name)
        if (
            not isinstance(selectors, list)
            or not selectors
            or any(type(item) is not str or not item or item != item.strip() for item in selectors)
        ):
            raise ManifestError(f"{name} selectors are malformed")
        if len(set(selectors)) != len(selectors):
            raise ManifestError(f"{name} selectors contain duplicates")
        unknown = [item for item in selectors if item not in known[name]]
        if unknown:
            raise ManifestError(f"unknown {name} selector(s): {unknown}")
        if matrix.get(name) != selectors:
            raise ManifestError(f"{name} selectors differ from the frozen order")
    if "mostpop" in {arm.casefold() for arm in run_manifest["arms"]}:
        raise ManifestError("MostPop is not a scheduled campaign arm")


def validate_frozen_execution(
    runner_cases: list[Case], reps: int, matrix: dict
) -> list[str]:
    if not runner_cases:
        raise ManifestError("frozen campaign has zero executable units")
    actual = frozen_keys(runner_cases, reps)
    expected = matrix.get("frozen_keys")
    if actual != expected or len(actual) != matrix.get("expected_turns"):
        raise ManifestError("runner units do not match the exact frozen key sequence")
    return actual


def validate_repetition_accounting(rows: list[Row], expected_keys: list[str]) -> None:
    actual: list[str] = []
    seen: dict[str, int] = {}
    for line, row in enumerate(rows, start=1):
        key = f"{row.case}|rep{row.rep}"
        if key in seen:
            raise ManifestError(
                f"duplicate frozen repetition key {key!r} at row {line}; "
                f"first seen at row {seen[key]}"
            )
        seen[key] = line
        actual.append(key)
    if actual != expected_keys:
        raise ManifestError("campaign rows do not account for the exact frozen repetitions")


async def run_turn(unit: Unit, record: RequestRecord, alias_mode: str) -> list[str]:
    """One request through the same orchestration api/recommendations.py runs,
    reported onto `record`. A fresh session per turn means nothing commits and
    closing it discards any stray flush."""
    try:
        if alias_mode not in {"on", "off"}:
            raise ManifestError("campaign alias mode must be on or off")
        with alias_identity_override(alias_mode == "on"):
            async with SessionLocal() as db:
                with record.stage("profile_load"):
                    profile = await profile_service.get_profile(
                        db, unit.cohort.user_id
                    )
                if profile is None:
                    raise RuntimeError(
                        f"cohort {unit.cohort.name!r} is not materialized — "
                        f"the campaign materializes on start, so the fixtures were "
                        f"torn down mid-run"
                    )
                conversation = await conversation_service.create_or_reuse_draft(
                    db, profile.id
                )
                with record.stage("planner"):
                    decision = await planner.plan(
                        profile.id, conversation.id, unit.case.prompt, db, record
                    )
                if decision.fallback_reason == "provider_error":
                    raise ProviderOutage("planner outage after retries")
                mismatches = grid_mismatches(decision, unit.case.expect)
                if mismatches:
                    return mismatches
                if decision.action == "recommend":
                    with record.stage("constraint_builder"):
                        constraints = await build_constraints(
                            decision,
                            profile.id,
                            MemoryService(db),
                            record,
                            conversation_id=conversation.id,
                        )
                    if isinstance(constraints, ConflictOverride):
                        # The row records the action actually answered, same as the route.
                        record.planner_action = "ask_followup"
                        record.conflict_override = constraints.reason
                        return []
                    await recommendation_service.generate_recommendations(
                        unit.case.prompt, None, profile.id, db, conversation,
                        plan=decision, constraints=constraints, record=record,
                    )
                    if record.funnel.get("proposer_failed"):
                        raise ProviderOutage("proposer outage after retries")
                    return []
                # update_profile and chitchat each need an LLM call the campaign
                # never makes; marked so their missing stages do not read as free.
                if decision.action in ("update_profile", "chitchat"):
                    record.outcome = "skipped"
                return []
    except BaseException as exc:
        record.failed(exc)
        raise
    finally:
        await record.finalize()


def _make_produce(units: dict[str, Unit], total: int, already: int, alias_mode: str):
    done = already

    async def produce(case: Case, rep: int) -> dict:
        nonlocal done
        unit = units[case.tag]
        record = campaign_record(unit.arm)
        mismatches = await run_turn(unit, record, alias_mode)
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
        # Campaign labels beside the untouched payload. `arm` is the grouping
        # label: a full-pipeline row requests no ablation, so `arms` cannot name it.
        return {
            "arm": unit.arm,
            "cohort": unit.cohort.name,
            "prompt": unit.case.tag,
            "record": payload,
            "grid_mismatches": mismatches,
        }

    return produce


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    return parser.parse_args()


def _apply_manifest_roles(run_manifest: dict) -> None:
    """Make the manifest's role assignment the only role configuration source."""
    for role, prefix in (
        ("planner", "PLANNER"), ("proposer", "PROPOSER"),
        ("responder", "RESPONDER"), ("profile", "PROFILE"),
    ):
        assignment = run_manifest["roles"][role]
        os.environ[f"{prefix}_PROVIDER"] = assignment["provider"]
        os.environ[f"{prefix}_MODEL"] = assignment["model"]
    get_settings.cache_clear()


# A degraded or skipped turn does not measure its arm, so a run past this
# fraction exits non-zero instead of reading as a clean campaign.
_MAX_UNUSABLE = 0.10


@dataclass(frozen=True)
class Summary:
    """The four turn endings, disjoint: an error row carries no record, a
    skipped turn never ran past the planner, a degraded turn reached the
    listener through a failure path, and ok is the rest."""

    ok: int
    degraded: int
    skipped: int
    error: int
    grid_mismatches: int = 0

    def exit_code(self, total: int) -> int:
        """0 only when every row measured its arm: no error row, and the
        degraded + skipped count within _MAX_UNUSABLE of the run."""
        if total < 1 or self.error or self.grid_mismatches:
            return 1
        return 0 if self.degraded + self.skipped <= _MAX_UNUSABLE * total else 1


def summarize(rows: list[Row]) -> Summary:
    ok = degraded = skipped = error = grid_mismatches = 0
    for row in rows:
        if not row.ok or not isinstance(row.data, dict) or not isinstance(row.data.get("record"), dict):
            error += 1
        elif row.data.get("grid_mismatches"):
            grid_mismatches += 1
        elif row.data["record"]["outcome"] == "skipped":
            skipped += 1
        elif row.data["record"]["degraded"]:
            degraded += 1
        else:
            ok += 1
    return Summary(ok, degraded, skipped, error, grid_mismatches)


async def _run_locked(
    args: argparse.Namespace, lock: ArtifactLock, root: Path
) -> int:
    lock.require_held(campaign_root_lock(root).path)
    try:
        manifest_path = args.manifest.resolve()
        run_manifest = validate_run_manifest(
            manifest_path, require_official=True, expected_root=root
        )
        _apply_manifest_roles(run_manifest)
        config_path = Path(run_manifest["config_manifest"])
        out = canonical_path(run_manifest["paths"]["campaign"], root)
        state_path = canonical_path(run_manifest["paths"]["resume_state"], root)
        # Must stay ahead of materialization and `run`, the first path that can
        # reach a provider call.
        resume_state.reconcile_state(
            state_path, root, config_path, manifest_path, campaign=out, lock=lock,
        )
        state = resume_state.validate_state(
            state_path, root, config_path, manifest_path, campaign=out, lock=lock,
        )
        if (
            state["database_checkpoint"] is not None
            and state["database_checkpoint"]["mode"] != "no_persist"
        ):
            raise ManifestError("campaign resume requires a no_persist checkpoint")
        all_cases = load_cases()
        all_cohorts = load_cohorts()
        validate_frozen_selectors(run_manifest, all_cases, all_cohorts)
        loaded_cases = {case.tag: case for case in all_cases}
        cases = [loaded_cases[tag] for tag in run_manifest["prompt_ids"]]
        validate(cases)
        loaded_cohorts = {cohort.name: cohort for cohort in all_cohorts}
        cohorts = [loaded_cohorts[name] for name in run_manifest["cohorts"]]
        runner_cases, units = build_units(run_manifest["arms"], cohorts, cases)
        expected_keys = validate_frozen_execution(
            runner_cases, run_manifest["reps"], run_manifest["matrix"]
        )
        total = len(expected_keys)
    except (ManifestError, OSError, KeyError, ValueError) as exc:
        print(f"campaign rejected: {exc}")
        return 1

    async with SessionLocal() as db:
        fixed = await materialize(db)
    print(f"fixtures materialized: {', '.join(cohort.user_id for cohort in fixed)}")

    assignment = role_assignment()
    print("roles: " + ", ".join(f"{role}={provider}:{model}" for role, (provider, model) in assignment.items()))
    print(
        f"{len(run_manifest['arms'])} arm(s) x {len(cohorts)} cohort(s) -> {len(runner_cases)} unit(s) "
        f"x {run_manifest['reps']} rep(s) = {total} turn(s), pause {run_manifest['pause']:.0f}s -> {out}"
    )

    state = resume_state.validate_state(
        state_path, root, config_path, manifest_path, campaign=out, lock=lock
    )
    if (
        state["database_checkpoint"] is not None
        and state["database_checkpoint"]["mode"] != "no_persist"
    ):
        raise ManifestError("campaign resume requires a no_persist checkpoint")
    completed = list(state["completed_keys"])
    pending = list(state["pending_keys"])
    last_checkpoint: dict | None = state["database_checkpoint"]

    def checkpoint(row: Row) -> None:
        nonlocal last_checkpoint, state
        key = f"{row.case}|rep{row.rep}"
        if key not in pending or key != pending[0]:
            raise ManifestError(f"row is not the next frozen key: {key}")
        pending.pop(0)
        completed.append(key)
        # The checkpoint is the resume position: which keys are done and where
        # the ledger ended once this row was appended.
        checkpoint_data = {
            "mode": "no_persist",
            "batch_id": key,
            "completed_keys": list(completed),
            "ledger_offset": out.stat().st_size,
        }
        resume_state.replace_state(
            state_path, state, completed, pending, checkpoint_data, "running",
            lock=lock,
        )
        state = resume_state.validate_state(
            state_path, root, config_path, manifest_path, campaign=out, lock=lock,
        )
        last_checkpoint = state["database_checkpoint"]

    try:
        rows = await run(
            runner_cases, run_manifest["reps"],
            _make_produce(units, total, len(completed), run_manifest["alias_mode"]),
            out, pause=run_manifest["pause"],
            on_commit=checkpoint,
            expected_keys=expected_keys,
            lock=lock,
            campaign_root=root,
            official=True,
        )
    except RunAborted as exc:
        if last_checkpoint is not None:
            resume_state.replace_state(
                state_path, state, completed, pending, last_checkpoint, "failed",
                lock=lock,
            )
        print(f"\nABORTED: {exc}")
        return 1
    validate_repetition_accounting(rows, expected_keys)
    summary = summarize(rows)
    print(
        f"\ndone: {summary.ok}/{len(rows)} ok, {summary.degraded} degraded, "
        f"{summary.skipped} skipped, {summary.error} error -> {out}"
    )
    if pending:
        raise SystemExit("campaign ended before the frozen key list was complete")
    if completed:
        resume_state.replace_state(
            state_path, state, completed, pending, last_checkpoint, "completed",
            lock=lock,
        )
        resume_state.validate_state(
            state_path, root, config_path, manifest_path, campaign=out, lock=lock,
        )
    return summary.exit_code(len(rows))


async def main() -> int:
    args = _parse_args()
    configure_logging()
    try:
        manifest_path = args.manifest.resolve()
        candidate_root = manifest_path.parent.parent
        with campaign_root_lock(candidate_root) as lock:
            raw = load_json(manifest_path)
            root = canonical_path(
                raw["canonical_campaign_root"], None, require_absolute=True
            )
            lock.require_held(campaign_root_lock(root).path)
            return await _run_locked(args, lock, root)
    except (ManifestError, ArtifactLockError, OSError, KeyError, ValueError) as exc:
        print(f"campaign rejected: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
