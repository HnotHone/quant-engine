# SPDX-License-Identifier: MIT
# Copyright (c) 2026 SA
"""Trading calendar: sessions run 19:00 -> 15:00 (America/Chicago), Sun evening to Fri afternoon.

A trading day is labelled by the date its session *ends* (futures convention), so the
session Sun 19:00 -> Mon 15:00 is trading day "Monday".
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class HourWindow:
    start: datetime  # UTC
    end: datetime  # UTC
    trading_day: date
    local_label: str  # e.g. "19:00" in the session timezone

    @property
    def key(self) -> str:
        return f"{self.trading_day.isoformat()} {self.local_label}"

    def contains(self, t: datetime) -> bool:
        return self.start <= t < self.end


@dataclass(frozen=True)
class TradingDay:
    day: date
    start: datetime  # UTC
    end: datetime  # UTC
    tz: ZoneInfo

    def windows(self) -> list[HourWindow]:
        out, t = [], self.start
        while t < self.end:
            nxt = min(t + timedelta(hours=1), self.end)
            label = t.astimezone(self.tz).strftime("%H:%M")
            out.append(HourWindow(t, nxt, self.day, label))
            t = nxt
        return out

    def contains(self, t: datetime) -> bool:
        return self.start <= t < self.end


class TradingCalendar:
    def __init__(
        self,
        tz: str = "America/Chicago",
        start_hour: int = 19,
        end_hour: int = 15,
        end_weekdays: tuple[int, ...] = (0, 1, 2, 3, 4),  # sessions END Mon..Fri
    ):
        if not (0 <= start_hour < 24 and 0 <= end_hour < 24) or start_hour == end_hour:
            raise ValueError("invalid session hours")
        self.tz = ZoneInfo(tz)
        self.start_hour = start_hour
        self.end_hour = end_hour
        self.end_weekdays = set(end_weekdays)

    def session_ending(self, end_date: date) -> TradingDay | None:
        if end_date.weekday() not in self.end_weekdays:
            return None
        start_date = end_date - timedelta(days=1) if self.start_hour > self.end_hour else end_date
        start = datetime.combine(start_date, time(self.start_hour), self.tz)
        end = datetime.combine(end_date, time(self.end_hour), self.tz)
        return TradingDay(end_date, start.astimezone(timezone.utc), end.astimezone(timezone.utc), self.tz)

    def trading_day_at(self, t: datetime) -> TradingDay | None:
        local = t.astimezone(self.tz).date()
        for d in (local, local + timedelta(days=1)):
            s = self.session_ending(d)
            if s and s.contains(t):
                return s
        return None

    def next_trading_day(self, t: datetime) -> TradingDay:
        """The session containing t, or else the next one to start."""
        local = t.astimezone(self.tz).date()
        for i in range(0, 15):
            s = self.session_ending(local + timedelta(days=i))
            if s and s.end > t:
                return s
        raise RuntimeError("no trading session within 15 days; check calendar settings")

    def window_at(self, t: datetime) -> HourWindow | None:
        day = self.trading_day_at(t)
        if not day:
            return None
        return next((w for w in day.windows() if w.contains(t)), None)

    def next_window(self, t: datetime) -> HourWindow:
        """First window starting strictly after t."""
        day = self.next_trading_day(t)
        for _ in range(3):
            for w in day.windows():
                if w.start > t:
                    return w
            day = self.next_trading_day(day.end + timedelta(seconds=1))
        raise RuntimeError("could not find next window")
