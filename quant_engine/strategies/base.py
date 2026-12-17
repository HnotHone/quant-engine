# SPDX-License-Identifier: MIT
# Copyright (c) 2026 SA
"""Strategy interface and the shared market context strategies read from."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from functools import cached_property

import numpy as np
import pandas as pd

from quant_engine.market import indicators as ind
from quant_engine.market.structure import Level, OrderBlock, Trend, market_structure, nearest_levels, order_blocks, support_resistance
from quant_engine.models import Side, SymbolSpec, Tick

# Bars every strategy may rely on: timeframe -> count
REQUIRED_BARS = {"M5": 300, "H1": 300, "H4": 150, "D1": 120, "W1": 60}


@dataclass(frozen=True)
class Signal:
    symbol: str
    side: Side
    entry: float
    stop: float
    target: float
    confidence: float  # 0..1, the strategy's own conviction
    strategy: str
    reason: str

    @property
    def risk(self) -> float:
        return abs(self.entry - self.stop)

    @property
    def reward_risk(self) -> float:
        return abs(self.target - self.entry) / self.risk if self.risk > 0 else 0.0

    def is_valid(self) -> bool:
        s = self.side.sign
        return (self.risk > 0 and s * (self.target - self.entry) > 0 and s * (self.entry - self.stop) > 0
                and all(np.isfinite([self.entry, self.stop, self.target])))


class MarketContext:
    """Lazily computed view of one symbol at one moment. Strategies share these computations."""

    def __init__(self, symbol: str, spec: SymbolSpec, tick: Tick, bars: dict[str, pd.DataFrame],
                 now: datetime, window_start: datetime):
        self.symbol, self.spec, self.tick, self.bars = symbol, spec, tick, bars
        self.now, self.window_start = now, window_start

    def has(self, tf: str, n: int) -> bool:
        df = self.bars.get(tf)
        return df is not None and len(df) >= n

    @property
    def price(self) -> float:
        return self.tick.mid

    @cached_property
    def m5(self) -> pd.DataFrame:
        return self.bars["M5"]

    @cached_property
    def h1(self) -> pd.DataFrame:
        return self.bars["H1"]

    @cached_property
    def atr_m5(self) -> float:
        return ind.last(ind.atr(self.m5, 14))

    @cached_property
    def atr_h1(self) -> float:
        return ind.last(ind.atr(self.h1, 14))

    @cached_property
    def h1_ema20(self) -> pd.Series:
        return ind.ema(self.h1["close"], 20)

    @cached_property
    def h1_ema50(self) -> pd.Series:
        return ind.ema(self.h1["close"], 50)

    @cached_property
    def m5_ema20(self) -> pd.Series:
        return ind.ema(self.m5["close"], 20)

    @cached_property
    def m5_ema50(self) -> pd.Series:
        return ind.ema(self.m5["close"], 50)

    @cached_property
    def h1_structure(self) -> Trend:
        return market_structure(self.h1.iloc[-120:])

    @cached_property
    def h1_er(self) -> float:
        return ind.last(ind.efficiency_ratio(self.h1["close"], 20))

    @cached_property
    def h1_trend(self) -> Trend:
        """EMA alignment confirmed by structure (structure may be RANGE but not opposite)."""
        e20, e50, close = ind.last(self.h1_ema20), ind.last(self.h1_ema50), float(self.h1["close"].iloc[-1])
        if e20 > e50 and close > e50 and self.h1_structure is not Trend.DOWN:
            return Trend.UP
        if e20 < e50 and close < e50 and self.h1_structure is not Trend.UP:
            return Trend.DOWN
        return Trend.RANGE

    @cached_property
    def h1_levels(self) -> list[Level]:
        return support_resistance(self.h1.iloc[-200:], self.price, tolerance=0.35 * self.atr_h1)

    @cached_property
    def h1_nearest(self) -> tuple[Level | None, Level | None]:
        return nearest_levels(self.h1_levels, self.price)

    @cached_property
    def h1_order_blocks(self) -> list[OrderBlock]:
        return order_blocks(self.h1, ind.atr(self.h1, 14), lookback=120)

    @cached_property
    def minutes_into_window(self) -> float:
        return (self.now - self.window_start).total_seconds() / 60

    def bars_since_window_start(self, tf: str = "M5") -> pd.DataFrame:
        df = self.bars[tf]
        return df[df.index >= pd.Timestamp(self.window_start)]

    def bullish_rejection(self, level: float, tol: float) -> bool:
        """Last M5 bar dipped to `level` (within tol) and closed back above it, bullish body."""
        b = self.m5.iloc[-1]
        return b["low"] <= level + tol and b["close"] > level and b["close"] > b["open"]

    def bearish_rejection(self, level: float, tol: float) -> bool:
        b = self.m5.iloc[-1]
        return b["high"] >= level - tol and b["close"] < level and b["close"] < b["open"]

    def target_with_levels(self, side: Side, entry: float, stop: float, rr: float) -> tuple[float, bool]:
        """rr-multiple target; flag=True if an opposing S/R level sits in the way (< 1R away)."""
        risk = abs(entry - stop)
        target = entry + side.sign * rr * risk
        support, resistance = self.h1_nearest
        blocker = resistance if side is Side.BUY else support
        blocked = blocker is not None and abs(blocker.price - entry) < risk
        return target, blocked


class Strategy(ABC):
    name: str = "base"
    required_bars: dict[str, int] = {"M5": 100, "H1": 100}

    def evaluate(self, ctx: MarketContext) -> Signal | None:
        if not all(ctx.has(tf, n) for tf, n in self.required_bars.items()):
            return None
        if not (np.isfinite(ctx.atr_m5) and np.isfinite(ctx.atr_h1)) or ctx.atr_m5 <= 0 or ctx.atr_h1 <= 0:
            return None
        sig = self._evaluate(ctx)
        return sig if sig is not None and sig.is_valid() else None

    @abstractmethod
    def _evaluate(self, ctx: MarketContext) -> Signal | None: ...

    def signal(self, ctx: MarketContext, side: Side, stop: float, target: float, confidence: float,
               reason: str) -> Signal:
        entry = ctx.tick.price_for(side)
        return Signal(ctx.symbol, side, entry, stop, target, float(min(max(confidence, 0.0), 1.0)), self.name, reason)
