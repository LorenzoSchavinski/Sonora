from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path

from app.config import Settings, get_settings
from scripts.measurement.catalog_resolution.rows import DEFAULT_DIR, runs_path
from scripts.measurement.shared import cli_args


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--dir", type=Path, default=DEFAULT_DIR, help=f"output directory (default {DEFAULT_DIR})")

    parser = argparse.ArgumentParser(description="Q2 catalog resolution through the production route")
    commands = parser.add_subparsers(dest="command", required=True)
    pipeline = commands.add_parser(
        "pipeline", parents=[common], help="run each request through the production route on a database copy"
    )
    pipeline.add_argument("--profile-id", type=int, required=True, help="stored profile every request runs as")
    pipeline.add_argument("--reps", type=cli_args.reps, default=3)
    pipeline.add_argument("--pace", type=cli_args.pace_seconds, default=20.0, help="seconds between turns")
    commands.add_parser("report", parents=[common], help="write report.md from runs.jsonl")
    return parser


def _uses_dev_database() -> bool:
    return get_settings().DATABASE_URL == Settings.model_fields["DATABASE_URL"].default


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    logging.basicConfig(level=logging.WARNING)
    root = args.dir.resolve()
    # Imported per step, so report loads none of the route's code.
    if args.command == "pipeline":
        if _uses_dev_database():
            print("refusing: DATABASE_URL is the dev database; point it at a copy, the route writes every turn")
            return 1
        from scripts.measurement.catalog_resolution.pipeline_run import run
        return asyncio.run(run(runs_path(root), args.profile_id, args.reps, args.pace))
    from scripts.measurement.catalog_resolution.report import run
    return run(root)
