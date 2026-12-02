"""Time source abstraction.

Every timestamp written into state or events comes from a ``Clock``. Tests use
``ManualClock`` so that expiry, deadlines and relaxation are deterministic.
"""

from __future__ import annotations

import time
from typing import Protocol, runtime_checkable


@runtime_checkable
class Clock(Protocol):
    def now(self) -> float:
        """Wall-clock seconds since the Unix epoch."""

    def monotonic(self) -> float:
        """Monotonic seconds; only differences are meaningful."""


class SystemClock:
    def now(self) -> float:
        return time.time()

    def monotonic(self) -> float:
        return time.monotonic()


class ManualClock:
    """Clock that only moves when a test advances it."""

    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self._now = float(start)
        self._mono = 0.0

    def now(self) -> float:
        return self._now

    def monotonic(self) -> float:
        return self._mono

    def advance(self, seconds: float) -> None:
        delta = float(seconds)
        if delta < 0:
            raise ValueError("ManualClock cannot go backwards")
        self._now += delta
        self._mono += delta

    def set(self, timestamp: float) -> None:
        delta = float(timestamp) - self._now
        if delta < 0:
            raise ValueError("ManualClock cannot go backwards")
        self.advance(delta)
