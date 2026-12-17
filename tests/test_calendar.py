# SPDX-License-Identifier: MIT
# Copyright (c) 2026 SA
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from quant_engine.trading_calendar import TradingCalendar

CT = ZoneInfo("America/Chicago")
cal = TradingCalendar()


def ct(*args):
    return datetime(*args, tzinfo=CT).astimezone(timezone.utc)


def test_sunday_evening_opens_monday_session():
    assert cal.trading_day_at(ct(2026, 12, 13, 18, 59)) is None  # Sunday before open
    day = cal.trading_day_at(ct(2026, 12, 13, 19, 0))
    assert day.day == date(2026, 12, 14)  # labelled by the session's end date (Monday)
    assert len(day.windows()) == 20
    assert day.windows()[0].local_label == "19:00" and day.windows()[-1].local_label == "14:00"


def test_gap_between_sessions_and_weekend():
    assert cal.trading_day_at(ct(2026, 12, 15, 15, 0)) is None  # Tue 15:00-19:00 closed
    assert cal.trading_day_at(ct(2026, 12, 18, 16, 0)) is None  # Friday after close
    assert cal.trading_day_at(ct(2026, 12, 19, 12, 0)) is None  # Saturday
    nxt = cal.next_window(ct(2026, 12, 18, 16, 0))
    assert nxt.start == ct(2026, 12, 20, 19, 0)  # Sunday 19:00


def test_window_lookup():
    w = cal.window_at(ct(2026, 12, 15, 9, 30))
    assert w.local_label == "09:00" and w.trading_day == date(2026, 12, 15)
    assert cal.next_window(ct(2026, 12, 15, 9, 30)).local_label == "10:00"


def test_dst_session_hours_stay_local():
    # US DST starts Sun 2026-03-08 02:00; the Sunday 19:00 open is CDT (UTC-5) vs CST (UTC-6) before.
    before = cal.session_ending(date(2026, 3, 6))
    after = cal.session_ending(date(2026, 3, 9))
    assert before.start.hour == 1 and after.start.hour == 0  # 19:00 CST = 01:00Z, 19:00 CDT = 00:00Z
    assert len(after.windows()) == 20
