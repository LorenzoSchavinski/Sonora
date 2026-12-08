from __future__ import annotations

import argparse
import asyncio
import math
from pathlib import Path

from app.logging_config import configure_logging
from scripts.measurement.shared import cli_args
from scripts.measurement.profile_ablation.artifacts import DEFAULT_DIR
from scripts.measurement.profile_ablation.fetch import MANIFEST_PATH, fetch
from scripts.measurement.profile_ablation.report import write_report
from scripts.measurement.profile_ablation.run import run

# Slow enough that the Vercel free tier does not reject calls in bursts.
_DEFAULT_PACE_SECONDS = 65.0


def _assignment(value: str) -> tuple[str, str]:
    provider, separator, model = value.partition(":")
    if not separator or not provider or not model:
        raise argparse.ArgumentTypeError("expected PROVIDER:MODEL")
    return provider, model


def _positive(flag: str, value: str) -> float:
    parsed = float(value)
    if not math.isfinite(parsed) or parsed <= 0:
        raise argparse.ArgumentTypeError(f"{flag} must be positive")
    return parsed


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--dir", type=Path, default=DEFAULT_DIR, help=f"experiment directory (default {DEFAULT_DIR})")

    parser = argparse.ArgumentParser(description="profile generation from a playlist with and without enrichment")
    commands = parser.add_subparsers(dest="command", required=True)

    fetch_parser = commands.add_parser("fetch", parents=[common], help="extract and enrich each playlist once")
    fetch_parser.add_argument("--manifest", type=Path, default=MANIFEST_PATH)

    run_parser = commands.add_parser("run", parents=[common], help="call the profile role per playlist x arm x rep")
    run_parser.add_argument("--profile-model", type=_assignment, required=True, metavar="PROVIDER:MODEL")
    run_parser.add_argument("--profile-fallback", type=_assignment, default=None, metavar="PROVIDER:MODEL")
    run_parser.add_argument("--reps", type=cli_args.reps, default=2)
    run_parser.add_argument(
        "--pace-seconds", type=cli_args.pace_seconds, default=_DEFAULT_PACE_SECONDS, help="pause between calls"
    )
    run_parser.add_argument(
        "--timeout-seconds", type=lambda v: _positive("--timeout-seconds", v), default=180.0,
        help="per-call LLM timeout",
    )
    run_parser.add_argument(
        "--max-wait-minutes", type=lambda v: _positive("--max-wait-minutes", v), default=30.0,
        help="ceiling on polling a transiently unavailable provider",
    )
    run_parser.add_argument(
        "--max-tokens", type=lambda v: int(_positive("--max-tokens", v)), default=4000,
        help="max_tokens for the generate call (production: 4000)",
    )

    commands.add_parser("report", parents=[common], help="write report.json and report.md")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    configure_logging()
    root = args.dir.resolve()
    if args.command == "fetch":
        return asyncio.run(fetch(args.manifest, root))
    if args.command == "run":
        return asyncio.run(
            run(
                root, args.profile_model, args.profile_fallback, args.reps, args.pace_seconds,
                args.timeout_seconds, args.max_wait_minutes, args.max_tokens,
            )
        )
    return write_report(root)
