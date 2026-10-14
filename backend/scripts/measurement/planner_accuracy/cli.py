from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

from app.logging_config import configure_logging
from scripts.measurement.shared import cli_args
from scripts.measurement.planner_accuracy.report import write_report
from scripts.measurement.planner_accuracy.rescore import rescore
from scripts.measurement.planner_accuracy.rows import DEFAULT_DIR
from scripts.measurement.planner_accuracy.run import run


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--dir", type=Path, default=DEFAULT_DIR, help=f"output directory (default {DEFAULT_DIR})")

    parser = argparse.ArgumentParser(description="planner action and flag accuracy on labelled requests")
    commands = parser.add_subparsers(dest="command", required=True)
    run_parser = commands.add_parser("run", parents=[common], help="call the planner per case x rep, then report")
    run_parser.add_argument("--reps", type=cli_args.reps, default=3)
    run_parser.add_argument("--pace-seconds", type=cli_args.pace_seconds, default=2.0, help="pause between calls")
    commands.add_parser("rescore", parents=[common], help="rescore runs.jsonl against current labels, then report")
    commands.add_parser("report", parents=[common], help="write report.md from runs.jsonl")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    configure_logging()
    root = args.dir.resolve()
    if args.command == "run":
        status = asyncio.run(run(root, args.reps, args.pace_seconds))
        if status:
            return status
    if args.command == "rescore":
        rescore(root)
    return write_report(root)
