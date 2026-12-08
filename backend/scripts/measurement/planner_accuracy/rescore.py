"""Rescores logged planner outputs against the current labels, without new calls."""
from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

from app.services.planner import parse_plan
from scripts.measurement.shared.jsonl_log import read_rows, write_rows
from scripts.measurement.planner_accuracy.cases import load_cases
from scripts.measurement.planner_accuracy.rows import runs_path
from scripts.measurement.planner_accuracy.scoring import passed, score


def rescore(root: Path) -> None:
    cases = {case.id: case for case in load_cases()}
    rows = read_rows(runs_path(root))
    for row in rows:
        if row["parse_error"]:
            continue
        decision = parse_plan(row["raw_output"])
        checks = score(decision, cases[row["case_id"]].expected)
        row.update(parsed=asdict(decision), checks=checks, passed=passed(checks))
    write_rows(runs_path(root), rows)
