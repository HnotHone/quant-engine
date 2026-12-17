# SPDX-License-Identifier: MIT
# Copyright (c) 2026 SA
"""Price-action structure: swing points, market structure, S/R levels, order blocks."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

import numpy as np
import pandas as pd

from quant_engine.models import Side


class Trend(str, Enum):
    UP = "up"
    DOWN = "down"
    RANGE = "range"


@dataclass(frozen=True)
class Swing:
    index: int
    time: pd.Timestamp
    price: float
    kind: str  # "high" | "low"


@dataclass(frozen=True)
class Level:
    price: float
    touches: int
    kind: str  # "support" | "resistance"


@dataclass(frozen=True)
class OrderBlock:
    side: Side  # BUY = bullish (demand) block, SELL = bearish (supply) block
    low: float
    high: float
    index: int
    time: pd.Timestamp

    def contains(self, price: float, tolerance: float = 0.0) -> bool:
        return self.low - tolerance <= price <= self.high + tolerance


def swing_points(df: pd.DataFrame, left: int = 2, right: int = 2) -> list[Swing]:
    """Fractal swings. Only *confirmed* swings (with `right` bars after them) are returned."""
    highs, lows = df["high"].to_numpy(), df["low"].to_numpy()
    out: list[Swing] = []
    # strictly beyond the bars on the left, at least as extreme as those on the right (plateaus -> first bar)
    for i in range(left, len(df) - right):
        if highs[i] > highs[i - left: i].max() and highs[i] >= highs[i + 1: i + right + 1].max():
            out.append(Swing(i, df.index[i], float(highs[i]), "high"))
        if lows[i] < lows[i - left: i].min() and lows[i] <= lows[i + 1: i + right + 1].min():
            out.append(Swing(i, df.index[i], float(lows[i]), "low"))
    return out


def market_structure(df: pd.DataFrame, left: int = 2, right: int = 2) -> Trend:
    """UP = higher highs + higher lows, DOWN = lower highs + lower lows, else RANGE."""
    swings = swing_points(df, left, right)
    hs = [s.price for s in swings if s.kind == "high"][-2:]
    ls = [s.price for s in swings if s.kind == "low"][-2:]
    if len(hs) < 2 or len(ls) < 2:
        return Trend.RANGE
    if hs[1] > hs[0] and ls[1] > ls[0]:
        return Trend.UP
    if hs[1] < hs[0] and ls[1] < ls[0]:
        return Trend.DOWN
    return Trend.RANGE


def support_resistance(df: pd.DataFrame, price: float, tolerance: float, min_touches: int = 2) -> list[Level]:
    """Cluster swing prices within `tolerance`; clusters touched >= min_touches times are levels."""
    prices = sorted(s.price for s in swing_points(df))
    clusters: list[list[float]] = []
    for p in prices:
        if clusters and p - clusters[-1][-1] <= tolerance:
            clusters[-1].append(p)
        else:
            clusters.append([p])
    levels = []
    for c in clusters:
        if len(c) >= min_touches:
            lvl = float(np.mean(c))
            levels.append(Level(lvl, len(c), "support" if lvl < price else "resistance"))
    return levels


def nearest_levels(levels: list[Level], price: float) -> tuple[Level | None, Level | None]:
    below = [lv for lv in levels if lv.price < price]
    above = [lv for lv in levels if lv.price > price]
    return (max(below, key=lambda lv: lv.price) if below else None,
            min(above, key=lambda lv: lv.price) if above else None)


def order_blocks(df: pd.DataFrame, atr: pd.Series, impulse_mult: float = 1.5, impulse_bars: int = 3,
                 lookback: int = 100) -> list[OrderBlock]:
    """Unmitigated order blocks.

    Bullish block: the last bearish candle before an up-move of >= impulse_mult*ATR within
    `impulse_bars` bars. It is mitigated (invalid) once a later bar *closes* below its low.
    Bearish blocks mirror this.
    """
    start = max(1, len(df) - lookback)
    o, h, lo, c = (df[k].to_numpy() for k in ("open", "high", "low", "close"))
    a = atr.to_numpy()
    blocks: list[OrderBlock] = []
    for i in range(start, len(df) - impulse_bars):
        if not np.isfinite(a[i]) or a[i] <= 0:
            continue
        fwd_close = c[i + 1: i + 1 + impulse_bars]
        if c[i] < o[i] and fwd_close.max() - h[i] >= impulse_mult * a[i]:
            if not (c[i + 1:] < lo[i]).any():
                blocks.append(OrderBlock(Side.BUY, float(lo[i]), float(h[i]), i, df.index[i]))
        elif c[i] > o[i] and lo[i] - fwd_close.min() >= impulse_mult * a[i]:
            if not (c[i + 1:] > h[i]).any():
                blocks.append(OrderBlock(Side.SELL, float(lo[i]), float(h[i]), i, df.index[i]))
    return blocks
