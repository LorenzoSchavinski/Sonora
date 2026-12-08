"""Console setup and exit handling shared by every measurement tool's __main__."""
from __future__ import annotations

import sys
from collections.abc import Callable
from typing import NoReturn


def run(main: Callable[[], int]) -> NoReturn:
    # Windows consoles default to a codepage that cannot encode CJK and accented names.
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        # The in-flight call is dropped unwritten; every written row stays.
        print("\ninterrupted: finished calls are on disk, rerun to continue")
        raise SystemExit(130)
