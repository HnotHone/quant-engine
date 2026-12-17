# SPDX-License-Identifier: MIT
# Copyright (c) 2026 SA
"""Timeframe names (MT5 style) and their bar lengths."""
from __future__ import annotations

from datetime import timedelta

import pandas as pd

MINUTES = {"M1": 1, "M5": 5, "M15": 15, "M30": 30, "H1": 60, "H4": 240, "D1": 1440, "W1": 10080}

# Weekly bars open on Sunday (MT5 convention).
_WEEK_ORIGIN = pd.Timestamp("1970-01-04", tz="UTC")


def minutes(tf: str) -> int:
    try:
        return MINUTES[tf]
    except KeyError:
        raise ValueError(f"unknown timeframe {tf!r}; use one of {list(MINUTES)}") from None


def duration(tf: str) -> timedelta:
    return timedelta(minutes=minutes(tf))


def resample(base: pd.DataFrame, tf: str) -> pd.DataFrame:
    """Aggregate OHLC bars (DatetimeIndex = bar open time, UTC) to a higher timeframe."""
    m = minutes(tf)
    origin = _WEEK_ORIGIN if tf == "W1" else "epoch"
    agg = {"open": "first", "high": "max", "low": "min", "close": "last"}
    cols = [c for c in agg if c in base.columns]
    out = base[cols].resample(f"{m}min", origin=origin, label="left", closed="left").agg({c: agg[c] for c in cols})
    return out.dropna(subset=["close"])
