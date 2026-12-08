"""argparse types for the run flags the measurement tools share."""
from __future__ import annotations

import argparse
import math


def reps(value: str) -> int:
    count = int(value)
    if count < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return count


def pace_seconds(value: str) -> float:
    seconds = float(value)
    if not math.isfinite(seconds) or seconds < 0:
        raise argparse.ArgumentTypeError("must be non-negative")
    return seconds
