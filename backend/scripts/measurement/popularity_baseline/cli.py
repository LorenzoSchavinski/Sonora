from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path

from scripts.measurement.catalog_resolution import rows as catalog_rows
from scripts.measurement.shared import cli_args

DEFAULT_DIR = Path(__file__).resolve().parent / "out"
DEFAULT_RUNS = catalog_rows.runs_path(catalog_rows.DEFAULT_DIR)


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--dir", type=Path, default=DEFAULT_DIR, help=f"output directory (default {DEFAULT_DIR})")
    common.add_argument("--runs", type=Path, default=DEFAULT_RUNS, help=f"Q2 runs.jsonl to compare against (default {DEFAULT_RUNS})")

    parser = argparse.ArgumentParser(description="Q4 popularity of Sonora's delivery against the LLM alone")
    commands = parser.add_subparsers(dest="command", required=True)
    llm_only = commands.add_parser(
        "llm_only", parents=[common], help="ask the proposer model alone for as many tracks as each run delivered"
    )
    llm_only.add_argument("--pace", type=cli_args.pace_seconds, default=20.0, help="seconds between calls")
    commands.add_parser("popularity", parents=[common], help="fetch Last.fm listener counts into the cache")
    commands.add_parser("report", parents=[common], help="write report.md")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    logging.basicConfig(level=logging.WARNING)
    root, runs = args.dir.resolve(), args.runs.resolve()
    # Imported per step, so report and popularity load none of the route's code.
    if args.command == "llm_only":
        from scripts.measurement.popularity_baseline.baseline import run
        return asyncio.run(run(runs, root / "llm_only.jsonl", args.pace))
    if args.command == "popularity":
        from scripts.measurement.popularity_baseline.popularity import run
        return asyncio.run(run(root, runs))
    from scripts.measurement.popularity_baseline.report import run
    return run(root, runs)
