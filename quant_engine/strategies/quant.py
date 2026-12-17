# SPDX-License-Identifier: MIT
# Copyright (c) 2026 SA
"""Classic systematic (quant-desk) strategies: breakout, mean reversion, opening range."""
from __future__ import annotations

from quant_engine.market import indicators as ind
from quant_engine.market.structure import Trend
from quant_engine.models import Side
from quant_engine.strategies.base import MarketContext, Signal, Strategy


class DonchianBreakout(Strategy):
    """Time-series momentum: fresh break of the 20-bar H1 channel during volatility expansion."""

    name = "donchian_breakout"
    required_bars = {"M5": 10, "H1": 120}

    def _evaluate(self, ctx: MarketContext) -> Signal | None:
        h1 = ctx.h1
        ch_hi, ch_lo = float(h1["high"].iloc[-20:].max()), float(h1["low"].iloc[-20:].min())
        atr_long = ind.last(ind.atr(h1, 100))
        if not atr_long > 0 or ctx.atr_h1 / atr_long < 1.0 or not ctx.h1_er > 0.25:
            return None
        prev_close, price, buf = float(ctx.m5["close"].iloc[-2]), ctx.price, 0.05 * ctx.atr_h1
        if price > ch_hi + buf and prev_close <= ch_hi:
            side = Side.BUY
        elif price < ch_lo - buf and prev_close >= ch_lo:
            side = Side.SELL
        else:
            return None
        entry = ctx.tick.price_for(side)
        stop = entry - side.sign * 0.8 * ctx.atr_h1
        target = entry + side.sign * 1.5 * abs(entry - stop)
        aligned = ctx.h1_structure == (Trend.UP if side is Side.BUY else Trend.DOWN)
        conf = 0.55 + 0.1 * (ctx.h1_er > 0.4) + 0.05 * aligned
        return self.signal(ctx, side, stop, target, conf, f"20-bar H1 channel break, ER {ctx.h1_er:.2f}")


class ZScoreReversion(Strategy):
    """Statistical mean reversion on M5 in a ranging H1 regime, fading 2+ sigma stretches."""

    name = "zscore_reversion"
    required_bars = {"M5": 120, "H1": 60}

    def _evaluate(self, ctx: MarketContext) -> Signal | None:
        if ctx.h1_trend is not Trend.RANGE or not ctx.h1_er < 0.3:
            return None
        close = ctx.m5["close"]
        z, r = ind.last(ind.zscore(close, 48)), ind.last(ind.rsi(close, 14))
        mean = ind.last(ind.sma(close, 48))
        bar = ctx.m5.iloc[-1]
        if z <= -2.2 and r < 30 and bar["close"] > bar["open"]:
            side = Side.BUY
        elif z >= 2.2 and r > 70 and bar["close"] < bar["open"]:
            side = Side.SELL
        else:
            return None
        last3 = ctx.m5.iloc[-3:]
        stop = last3["low"].min() - 0.5 * ctx.atr_m5 if side is Side.BUY else last3["high"].max() + 0.5 * ctx.atr_m5
        support, resistance = ctx.h1_nearest
        lvl = support if side is Side.BUY else resistance
        near_level = lvl is not None and abs(ctx.price - lvl.price) <= 0.5 * ctx.atr_h1
        conf = 0.55 + 0.1 * near_level + 0.05 * (abs(z) > 3)
        return self.signal(ctx, side, stop, mean, conf, f"z={z:.2f}, RSI={r:.0f}, ranging H1")


class HourOpeningRange(Strategy):
    """Breakout of the first 15 minutes of the current hourly window (fits the hourly cycle)."""

    name = "hour_orb"
    required_bars = {"M5": 30, "H1": 60}

    def _evaluate(self, ctx: MarketContext) -> Signal | None:
        if not 15 <= ctx.minutes_into_window <= 40:
            return None
        window_bars = ctx.bars_since_window_start("M5")
        if len(window_bars) < 4:
            return None
        opening = window_bars.iloc[:3]
        hi, lo = float(opening["high"].max()), float(opening["low"].min())
        width = hi - lo
        if not 0.2 * ctx.atr_h1 <= width <= 1.2 * ctx.atr_h1:
            return None
        after = window_bars.iloc[3:]
        last_close = float(after["close"].iloc[-1])
        earlier = after["close"].iloc[:-1]
        buf = 0.1 * ctx.atr_m5
        if last_close > hi + buf and (earlier <= hi).all() and ctx.h1_trend is not Trend.DOWN:
            side = Side.BUY
        elif last_close < lo - buf and (earlier >= lo).all() and ctx.h1_trend is not Trend.UP:
            side = Side.SELL
        else:
            return None
        stop = (hi + lo) / 2
        entry = ctx.tick.price_for(side)
        target = entry + side.sign * 1.5 * abs(entry - stop)
        aligned = ctx.h1_trend is (Trend.UP if side is Side.BUY else Trend.DOWN)
        return self.signal(ctx, side, stop, target, 0.55 + 0.1 * aligned, f"hour opening range {lo:.5g}-{hi:.5g} break")
