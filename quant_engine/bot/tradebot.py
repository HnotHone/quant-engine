# SPDX-License-Identifier: MIT
# Copyright (c) 2026 SA
"""TradeBot: trades ONE asset class for ONE hourly window.

Lifecycle (driven by the engine calling step() every poll):
  * keep scanning its symbols for the highest-probability setup (on each new M5 bar)
  * at most one open position per symbol; a new trade risks <= min(TLL, HLL left in its pool)
  * a trade losing TLL is closed (backstop to the server-side stop) and scanning resumes
  * the bot stops when its risk pool hits REWARD (closes all) or HLL (closes all, no more
    trades), or when the window ends
  * window end: end_of_hour=close_all -> close everything;
                end_of_hour=carry_winners -> winners (>= carry_min_r R) are handed to the next
                hour's bot with SL at breakeven or better, trailing, TP removed; the rest close

Hour P&L is mark-to-market: closed trades + change in value of open trades since the hour
began (or since a carried trade was adopted). So an hour is credited only with what it earned.
"""
from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import Enum
from typing import Callable

import pandas as pd

from quant_engine.broker.base import Broker
from quant_engine.learning import StrategyTracker
from quant_engine.market import indicators as ind
from quant_engine.models import ClosedTrade, Position, Side, SymbolSpec
from quant_engine.reporting.ledger import HourRecord, Ledger, TradeRecord
from quant_engine.risk import HourlyBudget, HourRiskPool, position_size
from quant_engine.rules import AssetClassRules, Settings
from quant_engine.strategies import REQUIRED_BARS, MarketContext, Signal, Strategy
from quant_engine.trading_calendar import HourWindow


class BotStatus(str, Enum):
    RUNNING = "running"
    TARGET = "target"
    HLL = "hll"
    WINDOW_END = "window_end"
    DAILY_LIMIT = "daily_limit"
    STOPPED = "stopped"


@dataclass
class OpenTrade:
    ticket: int
    symbol: str
    signal: Signal
    volume: float
    fill_price: float
    risk_money: float  # money at risk when opened (1R)
    open_time: datetime
    sl: float
    tp: float
    baseline: float = 0.0  # floating P&L already credited to earlier hours
    hours_carried: int = 0

    @property
    def side(self) -> Side:
        return self.signal.side


def trade_record(window: HourWindow, asset_name: str, ot: OpenTrade, closed: ClosedTrade, reason: str) -> TradeRecord:
    r = closed.profit / ot.risk_money if ot.risk_money > 0 else 0.0
    return TradeRecord(
        window.trading_day.isoformat(), window.local_label, asset_name, ot.symbol, ot.signal.strategy,
        ot.side.value, ot.volume, ot.fill_price, closed.close_price, ot.signal.stop, ot.signal.target,
        ot.open_time.isoformat(), closed.close_time.isoformat(), round(ot.risk_money, 2),
        round(closed.profit, 2), round(r, 3), reason, ot.ticket, ot.hours_carried)


class TradeBot:
    def __init__(self, asset: AssetClassRules, symbols: dict[str, SymbolSpec], broker: Broker,
                 window: HourWindow, start_equity: float, strategies: list[Strategy],
                 tracker: StrategyTracker, ledger: Ledger, settings: Settings, logger: logging.Logger,
                 daily_remaining: Callable[[], float] | None = None, pool: HourRiskPool | None = None,
                 allow_carry: bool = False):
        self.asset, self.symbols, self.broker = asset, symbols, broker
        self.window, self.start_equity = window, start_equity
        self.strategies, self.tracker, self.ledger = strategies, tracker, ledger
        self.settings, self.log = settings, logger
        self.daily_remaining = daily_remaining or (lambda: float("inf"))
        own = HourlyBudget.from_rules(asset.risk, start_equity)
        self.tll = own.tll
        self.pool = pool or HourRiskPool(asset.name, own)
        self.pool.join(self)
        self.allow_carry = allow_carry and settings.end_of_hour == "carry_winners"
        self.status = BotStatus.RUNNING
        self.realized = 0.0  # this hour's share of closed trades
        self.trades = 0
        self.wins = 0
        self.open: dict[int, OpenTrade] = {}
        self.carried_out: list[OpenTrade] = []
        self.per_symbol = Counter()
        self._last_bar: dict[str, pd.Timestamp] = {}
        b = self.pool.budget
        self.log.info("bot up | %s | window %s | symbols %s | equity %.2f | TLL %.2f | pool '%s' HLL %.2f REWARD %.2f"
                      " | end_of_hour %s", asset.name, window.key, list(symbols), start_equity, self.tll,
                      self.pool.name, b.hll, b.reward, "carry_winners" if self.allow_carry else "close_all")

    # ------------------------------------------------------------ accounting
    @property
    def running(self) -> bool:
        return self.status is BotStatus.RUNNING

    def _my_positions(self) -> dict[int, Position]:
        return {p.ticket: p for p in self.broker.positions(self.settings.magic) if p.ticket in self.open}

    def hour_pnl(self) -> float:
        """Mark-to-market P&L earned in this hour."""
        floating = sum(p.profit - self.open[t].baseline for t, p in self._my_positions().items())
        return self.realized + floating

    def open_risk(self) -> float:
        """Money still at risk if every open stop is hit (0 for trades whose stop locks in profit)."""
        total = 0.0
        for ot in self.open.values():
            at_stop = self.broker.calc_profit(ot.symbol, ot.side, ot.volume, ot.fill_price, ot.sl)
            total += max(0.0, -at_stop)
        return total

    def summary(self) -> HourRecord:
        carried = sum(o.baseline for o in self.carried_out)  # value handed to the next hour
        pnl = self.realized + carried
        return HourRecord(self.window.trading_day.isoformat(), self.window.local_label, self.asset.name,
                          round(self.start_equity, 2), round(pnl, 2), round(self.realized, 2), round(carried, 2),
                          len(self.carried_out), round(100 * pnl / self.start_equity, 4) if self.start_equity else 0.0,
                          self.trades, self.wins, self.status.value, self.pool.name)

    # ------------------------------------------------------------------ loop
    def adopt(self, trades: list[OpenTrade]) -> None:
        """Take over winners carried from the previous hour.

        Their baseline stays at the value marked at hand-over (credited to the previous hour), so
        any move between hand-over and adoption is credited to this hour, never lost or double counted.
        """
        live = self._live_positions()
        for ot in trades:
            pos = live.get(ot.ticket)
            if pos is None:
                continue  # closed in between (e.g. trailing stop hit at the boundary)
            ot.hours_carried += 1
            self.open[ot.ticket] = ot
            self.per_symbol[ot.symbol] += 1
            self.log.info("ADOPT #%d %s %s carried from previous hour, P&L so far %.2f, SL %.5g",
                          ot.ticket, ot.side.value.upper(), ot.symbol, pos.profit, ot.sl)

    def _live_positions(self) -> dict[int, Position]:
        return {p.ticket: p for p in self.broker.positions(self.settings.magic)}

    def step(self, now: datetime) -> None:
        if not self.running:
            return
        self._reconcile()
        for t, p in self._my_positions().items():
            if p.profit <= -self.tll:
                self.log.warning("TLL hit on %s (%.2f <= -%.2f), closing", p.symbol, p.profit, self.tll)
                self._close(t, "tll")
        self._trail(carried_only=True)
        state = self.pool.status()
        if state == "target":
            self.log.info("REWARD reached in pool '%s': %.2f >= %.2f", self.pool.name, self.pool.pnl(), self.pool.budget.reward)
            self.finish(BotStatus.TARGET)
            return
        if state == "hll":
            self.log.warning("HLL hit in pool '%s': %.2f <= -%.2f; no more trades this hour",
                             self.pool.name, self.pool.pnl(), self.pool.budget.hll)
            self.finish(BotStatus.HLL)
            return
        if now >= self.window.end - timedelta(seconds=self.settings.close_buffer_seconds):
            self.finish(BotStatus.WINDOW_END)
            return
        if now >= self.window.end - timedelta(minutes=self.settings.no_entry_last_minutes):
            return
        self._scan(now)

    def finish(self, status: BotStatus) -> HourRecord:
        """Stop. Window end may carry winners; any other reason closes everything. Idempotent."""
        if self.running:
            self._reconcile()
            carry = self.allow_carry and status is BotStatus.WINDOW_END
            for t in list(self.open):
                if not (carry and self._try_carry(t)):
                    self._close(t, status.value)
            self._reconcile()
            self.status = status
            s = self.summary()
            self.log.info("bot done | status %s | hour P&L %.2f (%.2f%%) realized %.2f carried %d (%.2f) | trades %d wins %d",
                          status.value, s.pnl, s.roi_pct, s.realized_pnl, s.carried, s.carried_value, self.trades, self.wins)
        return self.summary()

    # ------------------------------------------------------- carry & trailing
    def _trail_distance(self, symbol: str) -> float | None:
        bars = self.broker.bars(symbol, self.settings.trail_atr_tf, 30)
        if len(bars) < 15:
            return None
        atr = ind.last(ind.atr(bars, 14))
        return self.settings.trail_atr_mult * atr if atr > 0 else None

    def _better_stop(self, ot: OpenTrade, lock_breakeven: bool) -> float | None:
        """Trailing stop candidate, or None if it would not improve the current stop."""
        tick = self.broker.tick(ot.symbol)
        dist = self._trail_distance(ot.symbol)
        if tick is None or dist is None:
            return None
        s = ot.side.sign
        exit_px = tick.price_for(ot.side, closing=True)
        candidate = exit_px - s * dist
        if lock_breakeven and s * (exit_px - ot.fill_price) > 0:
            candidate = s * max(s * candidate, s * ot.fill_price)  # never worse than breakeven
        if s * (exit_px - candidate) <= 0:
            return None
        min_step = 0.1 * dist
        return candidate if s * (candidate - ot.sl) > min_step else None

    def _try_carry(self, ticket: int) -> bool:
        ot = self.open[ticket]
        pos = self._live_positions().get(ticket)
        if pos is None or pos.profit <= 0 or pos.profit < self.settings.carry_min_r * ot.risk_money:
            return False
        new_sl = self._better_stop(ot, lock_breakeven=True)
        sl = new_sl if new_sl is not None else ot.sl
        if ot.side.sign * (sl - ot.fill_price) < 0:
            return False  # can't lock breakeven (e.g. too close to price) -> don't carry unprotected
        res = self.broker.modify_position(ticket, sl, 0.0)
        if not res.ok:
            self.log.warning("carry #%d: could not move stop (%s), closing instead", ticket, res.message)
            return False
        ot.sl, ot.tp, ot.baseline = sl, 0.0, pos.profit
        self.carried_out.append(self.open.pop(ticket))
        self.log.info("CARRY #%d %s %s into next hour | P&L %.2f (%.2fR) | SL -> %.5g (trailing), TP removed",
                      ticket, ot.side.value.upper(), ot.symbol, pos.profit, pos.profit / ot.risk_money, sl)
        return True

    def _trail(self, carried_only: bool) -> None:
        for ot in list(self.open.values()):
            if carried_only and ot.hours_carried == 0:
                continue
            new_sl = self._better_stop(ot, lock_breakeven=True)
            if new_sl is None:
                continue
            if self.broker.modify_position(ot.ticket, new_sl, ot.tp).ok:
                self.log.info("TRAIL #%d %s SL %.5g -> %.5g", ot.ticket, ot.symbol, ot.sl, new_sl)
                ot.sl = new_sl

    # --------------------------------------------------------------- trading
    def _scan(self, now: datetime) -> None:
        for symbol, spec in self.symbols.items():
            if any(o.symbol == symbol for o in self.open.values()):
                continue
            if self.per_symbol[symbol] >= self.settings.max_trades_per_symbol_hour:
                continue
            last = self.broker.bars(symbol, "M5", 1)
            if last.empty or self._last_bar.get(symbol) == last.index[-1]:
                continue  # evaluate once per completed M5 bar
            self._last_bar[symbol] = last.index[-1]
            tick = self.broker.tick(symbol)
            if tick is None:
                continue
            bars = {tf: self.broker.bars(symbol, tf, n) for tf, n in REQUIRED_BARS.items()}
            ctx = MarketContext(symbol, spec, tick, bars, now, self.window.start)
            picked = self._select(ctx, now)
            if picked:
                self._enter(ctx, *picked)

    def _select(self, ctx: MarketContext, now: datetime) -> tuple[Signal, float] | None:
        signals: list[Signal] = []
        for strat in self.strategies:
            try:
                sig = strat.evaluate(ctx)
            except Exception:  # one broken strategy must not take the bot down
                self.log.exception("strategy %s failed on %s", strat.name, ctx.symbol)
                continue
            if sig is not None:
                signals.append(sig)
        if not signals:
            return None
        if len({s.side for s in signals}) > 1:
            self.log.info("%s: conflicting signals %s, standing aside", ctx.symbol,
                          [(s.strategy, s.side.value) for s in signals])
            return None
        scored = [(s, s.confidence * self.tracker.weight(self.asset.slug, s.strategy, now)) for s in signals]
        best, score = max(scored, key=lambda x: x[1])
        score = min(0.95, score + 0.05 * (len(signals) - 1))  # confluence bonus
        self.log.info("%s: %d signal(s), best %s %s score %.2f (%s)", ctx.symbol, len(signals), best.strategy,
                      best.side.value, score, best.reason)
        if score < self.settings.min_score:
            return None
        return best, score

    def _enter(self, ctx: MarketContext, sig: Signal, score: float) -> None:
        s = self.settings
        if ctx.tick.spread > s.max_spread_atr * ctx.atr_m5:
            self.log.info("%s: spread %.5g too wide vs ATR %.5g, skip", ctx.symbol, ctx.tick.spread, ctx.atr_m5)
            return
        if sig.reward_risk < s.min_reward_risk:
            self.log.info("%s: R:R %.2f below %.2f, skip", ctx.symbol, sig.reward_risk, s.min_reward_risk)
            return
        if sig.risk < 2 * ctx.tick.spread:
            self.log.info("%s: stop inside 2x spread, skip", ctx.symbol)
            return
        risk_money = min(self.pool.risk_allowed(self.tll), self.daily_remaining())
        volume = position_size(self.broker, ctx.spec, sig.side, sig.entry, sig.stop, risk_money)
        if volume <= 0:
            self.log.info("%s: risk budget %.2f too small for min lot, skip", ctx.symbol, risk_money)
            return
        actual_risk = abs(self.broker.calc_profit(ctx.symbol, sig.side, volume, sig.entry, sig.stop))
        comment = f"qe:{self.asset.slug}:{sig.strategy}"
        res = self.broker.market_order(ctx.symbol, sig.side, volume, sig.stop, sig.target, s.magic, comment)
        if not res.ok:
            self.log.error("%s: order rejected: %s", ctx.symbol, res.message)
            return
        self.open[res.ticket] = OpenTrade(res.ticket, ctx.symbol, sig, volume, res.price, actual_risk, ctx.now,
                                          sig.stop, sig.target)
        self.per_symbol[ctx.symbol] += 1
        self.log.info("OPEN #%d %s %s %.2f lots @ %.5g SL %.5g TP %.5g risk %.2f | %s score %.2f | %s",
                      res.ticket, sig.side.value.upper(), ctx.symbol, volume, res.price, sig.stop, sig.target,
                      actual_risk, sig.strategy, score, sig.reason)

    def _close(self, ticket: int, reason: str) -> None:
        res = self.broker.close_position(ticket, reason)
        if not res.ok:
            self.log.warning("close #%d failed: %s", ticket, res.message)
        self._reconcile(reason_override={ticket: reason} if res.ok else None)

    def _reconcile(self, reason_override: dict[int, str] | None = None) -> None:
        """Book trades that are no longer open (server-side SL/TP or our own closes)."""
        if not self.open:
            return
        still_open = set(self._live_positions())
        for ticket in [t for t in self.open if t not in still_open]:
            closed = self.broker.closed_trade(ticket)
            if closed is None:
                self.log.debug("#%d closed but history not available yet", ticket)
                continue
            reason = (reason_override or {}).get(ticket, closed.reason)
            self._book(self.open.pop(ticket), closed, reason)

    def _book(self, ot: OpenTrade, closed: ClosedTrade, reason: str) -> None:
        pnl = closed.profit
        r = pnl / ot.risk_money if ot.risk_money > 0 else 0.0
        self.realized += pnl - ot.baseline  # earlier hours were already credited the baseline
        self.trades += 1
        self.wins += int(pnl > 0)
        self.tracker.record(self.asset.slug, ot.signal.strategy, r, pnl, closed.close_time)
        self.ledger.add_trade(trade_record(self.window, self.asset.name, ot, closed, reason))
        self.log.info("CLOSE #%d %s %s @ %.5g | P&L %.2f (%.2fR) | reason %s | hours carried %d | hour realized %.2f",
                      ot.ticket, ot.symbol, ot.signal.strategy, closed.close_price, pnl, r, reason,
                      ot.hours_carried, self.realized)
