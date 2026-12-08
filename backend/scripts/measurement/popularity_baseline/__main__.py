from __future__ import annotations

import sys
from pathlib import Path

# backend/ replaces the tool folder on the path, so tool modules never shadow stdlib names.
sys.path[0] = str(Path(__file__).resolve().parents[3])

from scripts.measurement.popularity_baseline.cli import main  # noqa: E402
from scripts.measurement.shared import bootstrap  # noqa: E402

if __name__ == "__main__":
    bootstrap.run(main)
