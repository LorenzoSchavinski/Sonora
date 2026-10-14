"""Experiment directory layout shared by fetch, run and report."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

DEFAULT_DIR = Path(__file__).resolve().parent / "out"


def tracks_path(root: Path, playlist_id: str) -> Path:
    return root / "tracks" / f"{playlist_id}.json"


def summary_path(root: Path) -> Path:
    return root / "fetch_summary.json"


def runs_path(root: Path) -> Path:
    return root / "runs.jsonl"


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def fetched_playlists(root: Path) -> list[dict]:
    """Summary entries of the playlists whose tracks are on disk, in manifest order."""
    return [entry for entry in read_json(summary_path(root))["playlists"] if entry["ok"]]
