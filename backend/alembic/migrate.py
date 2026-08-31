from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.database import MigrationRequiredError, upgrade_database


if __name__ == "__main__":
    try:
        upgrade_database()
    except MigrationRequiredError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2) from exc
