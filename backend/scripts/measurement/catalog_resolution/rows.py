"""Where pipeline and report keep the raw turn log: one jsonl row per request and rep."""
from __future__ import annotations

from pathlib import Path

DEFAULT_DIR = Path(__file__).resolve().parent / "out"


def runs_path(root: Path) -> Path:
    return root / "runs.jsonl"
