# SPDX-License-Identifier: MIT
# Copyright (c) 2026 SA
"""Trend-following strategies built on moving averages (the user's core ideas)."""
from __future__ import annotations

from quant_engine.market import indicators as ind
from quant_engine.market.structure import Trend
from quant_engine.models import Side
from quant_engine.strategies.base import MarketContext, Signal, Strategy


def _trend_side(trend: Trend) -> Side | None:
    return {Trend.UP: Side.BUY, Trend.DOWN: Side.SELL}.get(trend)


class MAPullback(Strategy):
    """Trade with the H1 trend after price pulls back to the M5 EMA20/EMA50 and rejects it.

    "Wait for price to catch up with the MAs" in a regular (non-momentum) environment.
    """

    name = "ma_pullback"
    required_bars = {"M5": 120, "H1": 120}

    def _evaluate(self, ctx: MarketContext) -> Signal | None:
        side = _trend_side(ctx.h1_trend)
        if side is None:
            return None
        s, atr = side.sign, ctx.atr_m5
        e20, e50 = ind.last(ctx.m5_ema20), ind.last(ctx.m5_ema50)
        if s * (e20 - e50) <= 0:
            return None
        recent = ctx.m5.iloc[-13:-1]
        stretch = (s * (recent["close"] - ctx.m5_ema20.iloc[-13:-1])).max()
        if stretch < 1.0 * atr:  # must have been extended before pulling back
            return None
        tol = 0.15 * atr
        reject = ctx.bullish_rejection if side is Side.BUY else ctx.bearish_rejection
        touched = next((name for name, lvl in (("EMA20", e20), ("EMA50", e50)) if reject(lvl, tol)), None)
        if touched is None:
            return None
        last6 = ctx.m5.iloc[-6:]
        stop = last6["low"].min() - 0.3 * atr if side is Side.BUY else last6["high"].max() + 0.3 * atr
        entry = ctx.tick.price_for(side)
        target, blocked = ctx.target_with_levels(side, entry, stop, 2.0)
        conf = 0.6 + 0.1 * (ctx.h1_structure == ctx.h1_trend) + 0.1 * (ctx.h1_er > 0.35) - 0.15 * blocked
        return self.signal(ctx, side, stop, target, conf, f"H1 {ctx.h1_trend.value}, pullback to M5 {touched}")


class MTFConfluence(Strategy):
    """Bounce off a higher-timeframe MA (H4 EMA50, D1 EMA20/SMA50, W1 EMA20); more MAs = stronger."""

    name = "mtf_ma_confluence"
    required_bars = {"M5": 60, "H1": 60, "H4": 60, "D1": 60}

    def _evaluate(self, ctx: MarketContext) -> Signal | None:
        d1, h4 = ctx.bars["D1"], ctx.bars["H4"]
        mas = {
            "H4 EMA50": ind.last(ind.ema(h4["close"], 50)),
            "D1 EMA20": ind.last(ind.ema(d1["close"], 20)),
            "D1 SMA50": ind.last(ind.sma(d1["close"], 50)),
        }
        if ctx.has("W1", 20):
            mas["W1 EMA20"] = ind.last(ind.ema(ctx.bars["W1"]["close"], 20))
        d1_close, d1_sma50 = float(d1["close"].iloc[-1]), mas["D1 SMA50"]
        if d1_close > d1_sma50 and ctx.h1_trend is not Trend.DOWN:
            side = Side.BUY
        elif d1_close < d1_sma50 and ctx.h1_trend is not Trend.UP:
            side = Side.SELL
        else:
            return None
        s, atr_h1, price = side.sign, ctx.atr_h1, ctx.price
        # MAs price is sitting on (from the trend side), within a fraction of an hourly ATR
        near = {k: v for k, v in mas.items() if v == v and abs(price - v) <= 0.35 * atr_h1 and s * (price - v) >= -0.1 * atr_h1}
        if not near:
            return None
        key, ma = min(near.items(), key=lambda kv: abs(price - kv[1]))
        reject = ctx.bullish_rejection if side is Side.BUY else ctx.bearish_rejection
        if not reject(ma, 0.25 * atr_h1):
            return None
        stop = ma - s * 0.4 * atr_h1
        entry = ctx.tick.price_for(side)
        if s * (entry - stop) <= 0:
            return None
        target, blocked = ctx.target_with_levels(side, entry, stop, 1.8)
        conf = min(0.55 + 0.1 * len(near), 0.9) - 0.15 * blocked
        return self.signal(ctx, side, stop, target, conf, f"bounce off {', '.join(near)}")


class MASpreadMomentum(Strategy):
    """Wide and widening H1 EMA20/EMA50 gap = high momentum; enter on a fresh M5 breakout."""

    name = "ma_spread_momentum"
    required_bars = {"M5": 60, "H1": 80}

    def _evaluate(self, ctx: MarketContext) -> Signal | None:
        spread = (ctx.h1_ema20 - ctx.h1_ema50) / ind.atr(ctx.h1, 14)
        now, before = ind.last(spread), float(spread.iloc[-4])
        if not abs(now) >= 1.0 or abs(now) <= abs(before):
            return None
        side = Side.BUY if now > 0 else Side.SELL
        s, atr = side.sign, ctx.atr_m5
        m5 = ctx.m5
        prior = m5.iloc[-13:-1]
        close = float(m5["close"].iloc[-1])
        if side is Side.BUY and not close > prior["high"].max():
            return None
        if side is Side.SELL and not close < prior["low"].min():
            return None
        last6 = m5.iloc[-6:]
        stop = last6["low"].min() - 0.2 * atr if side is Side.BUY else last6["high"].max() + 0.2 * atr
        entry = ctx.tick.price_for(side)
        if abs(entry - stop) > 1.0 * ctx.atr_h1:
            return None
        target, blocked = ctx.target_with_levels(side, entry, stop, 1.5)
        conf = 0.55 + min(0.25, (abs(now) - 1.0) * 0.15) + 0.05 * (ctx.h1_structure == ctx.h1_trend) - 0.1 * blocked
        return self.signal(ctx, side, stop, target, conf, f"EMA spread {now:.2f} ATR and widening, M5 breakout")
