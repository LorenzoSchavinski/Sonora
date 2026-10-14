"""Wait-and-retry for a shared provider quota; each tool supplies its own busy test."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import TypeVar

T = TypeVar("T")

WAIT_SECONDS = 90
ATTEMPTS = 4


class StillBusy(RuntimeError):
    """Every attempt found the provider busy; the caller stops and leaves the row pending."""

    def __init__(self, attempts: int) -> None:
        super().__init__(f"busy {attempts} times")
        self.attempts = attempts


async def retry_while_busy(
    call: Callable[[], Awaitable[T]],
    *,
    busy_result: Callable[[T], bool] = lambda result: False,
    busy_error: Callable[[Exception], bool] = lambda error: False,
    on_wait: Callable[[], None] = lambda: None,
    wait_seconds: float = WAIT_SECONDS,
    attempts: int = ATTEMPTS,
) -> T:
    """Reruns call after a pause while it raises a busy error or returns a busy result; other errors propagate."""
    for attempt in range(1, attempts + 1):
        try:
            result = await call()
        except Exception as exc:
            if not busy_error(exc):
                raise
        else:
            if not busy_result(result):
                return result
        if attempt == attempts:
            raise StillBusy(attempts)
        on_wait()
        await asyncio.sleep(wait_seconds)
