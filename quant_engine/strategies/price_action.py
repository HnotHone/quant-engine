# SPDX-License-Identifier: MIT
# Copyright (c) 2026 SA
"""Price-action strategies: order blocks and S/R breakout-retest."""
from __future__ import annotations

from quant_engine.market.structure import Trend
from quant_engine.models import Side
from quant_engine.strategies.base import MarketContext, Signal, Strategy


class OrderBlockRetest(Strategy):
    """Price returns into an unmitigated H1 order block and the M5 bar rejects from it."""

    name = "order_block"
    required_bars = {"M5": 30, "H1": 150}

    def _evaluate(self, ctx: MarketContext) -> Signal | None:
        price, atr_h1 = ctx.price, ctx.atr_h1
        bar = ctx.m5.iloc[-1]
        for ob in reversed(ctx.h1_order_blocks):  # most recent first
            if ob.side is Side.BUY and ctx.h1_trend is Trend.DOWN:
                continue
            if ob.side is Side.SELL and ctx.h1_trend is Trend.UP:
                continue
            if not ob.contains(price, 0.1 * atr_h1):
                continue
            if ob.side is Side.BUY and not (bar["low"] <= ob.high and bar["close"] > bar["open"] and bar["close"] > ob.low):
                continue
            if ob.side is Side.SELL and not (bar["high"] >= ob.low and bar["close"] < bar["open"] and bar["close"] < ob.high):
                continue
            side = ob.side
            stop = ob.low - 0.25 * atr_h1 if side is Side.BUY else ob.high + 0.25 * atr_h1
            entry = ctx.tick.price_for(side)
            target, blocked = ctx.target_with_levels(side, entry, stop, 2.0)
            aligned = (ctx.h1_trend is Trend.UP) if side is Side.BUY else (ctx.h1_trend is Trend.DOWN)
            conf = 0.6 + 0.1 * aligned - 0.15 * blocked
            return self.signal(ctx, side, stop, target, conf,
                               f"retest of H1 {'demand' if side is Side.BUY else 'supply'} block {ob.low:.5g}-{ob.high:.5g}")
        return None


class SRBreakRetest(Strategy):
    """A strong H1 S/R level was broken; price retests it from the other side and holds."""

    name = "sr_break_retest"
    required_bars = {"M5": 40, "H1": 200}

    def _evaluate(self, ctx: MarketContext) -> Signal | None:
        atr_h1 = ctx.atr_h1
        recent_h1 = ctx.h1.iloc[-6:]
        for lvl in ctx.h1_levels:
            if lvl.touches < 2 or abs(ctx.price - lvl.price) > 0.25 * atr_h1:
                continue
            # broken upward recently: some of the last 6 H1 bars opened below and the last closed above
            broke_up = (recent_h1["open"] < lvl.price).any() and recent_h1["close"].iloc[-1] > lvl.price
            broke_dn = (recent_h1["open"] > lvl.price).any() and recent_h1["close"].iloc[-1] < lvl.price
            if broke_up and ctx.h1_trend is not Trend.DOWN and ctx.bullish_rejection(lvl.price, 0.15 * atr_h1):
                side = Side.BUY
            elif broke_dn and ctx.h1_trend is not Trend.UP and ctx.bearish_rejection(lvl.price, 0.15 * atr_h1):
                side = Side.SELL
            else:
                continue
            stop = lvl.price - side.sign * 0.4 * atr_h1
            entry = ctx.tick.price_for(side)
            target, blocked = ctx.target_with_levels(side, entry, stop, 1.8)
            conf = 0.55 + min(0.15, 0.05 * lvl.touches) - 0.15 * blocked
            return self.signal(ctx, side, stop, target, conf, f"retest of broken level {lvl.price:.5g} ({lvl.touches} touches)")
        return None
