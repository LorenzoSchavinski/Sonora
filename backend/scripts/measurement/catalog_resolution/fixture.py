"""The shared request fixture for Q2 and Q4."""
from __future__ import annotations

import json
from pathlib import Path

_PATH = Path(__file__).with_name("requests.json")


def load_requests() -> list[dict]:
    return json.loads(_PATH.read_text(encoding="utf-8"))
