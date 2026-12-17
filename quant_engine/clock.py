# SPDX-License-Identifier: MIT
# Copyright (c) 2026 SA
"""Injectable clocks so the same engine runs live (RealClock) or simulated (SimClock)."""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Protocol


class Clock(Protocol):
    def now(self) -> datetime: ...

    def sleep(self, seconds: float) -> None: ...

    @property
    def simulated(self) -> bool: ...


class RealClock:
    simulated = False

    def now(self) -> datetime:
        return datetime.now(timezone.utc)

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            time.sleep(seconds)


class SimClock:
    """Deterministic clock: sleep() advances time instantly."""

    simulated = True

    def __init__(self, start: datetime):
        if start.tzinfo is None:
            raise ValueError("SimClock start must be timezone-aware")
        self._now = start.astimezone(timezone.utc)

    def now(self) -> datetime:
        return self._now

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            self._now += timedelta(seconds=seconds)

    def advance_to(self, when: datetime) -> None:
        if when > self._now:
            self._now = when.astimezone(timezone.utc)
