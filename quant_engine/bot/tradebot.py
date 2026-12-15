"""TradeBot: trades ONE asset class for ONE hourly window.

Lifecycle (driven by the engine calling step() every poll):
  * keep scanning its symbols for the highest-probability setup (on each new M5 bar)
  * at most one open position per symbol; each trade risks <= TLL and the bot never risks
    more than what's left of HLL
  * a trade losing TLL is closed (backstop to the server-side stop) and scanning resumes
  * the bot stops when: REWARD reached (closes all), HLL hit (closes all, no more trades),
    or the window ends (closes all)
"""
from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from typing import Callable

import pandas as pd

from quant_engine.broker.base import Broker
from quant_engine.learning import StrategyTracker
from quant_engine.models import ClosedTrade, SymbolSpec
from quant_engine.reporting.ledger import HourRecord, Ledger, TradeRecord
from quant_engine.risk import HourlyBudget, position_size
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
    risk_money: float
    open_time: datetime


class TradeBot:
    def __init__(self, asset: AssetClassRules, symbols: dict[str, SymbolSpec], broker: Broker,
                 window: HourWindow, start_equity: float, strategies: list[Strategy],
                 tracker: StrategyTracker, ledger: Ledger, settings: Settings, logger: logging.Logger,
                 daily_remaining: Callable[[], float] | None = None):
        self.asset, self.symbols, self.broker = asset, symbols, broker
        self.window, self.start_equity = window, start_equity
        self.strategies, self.tracker, self.ledger = strategies, tracker, ledger
        self.settings, self.log = settings, logger
        self.daily_remaining = daily_remaining or (lambda: float("inf"))
        self.budget = HourlyBudget.from_rules(asset.risk, start_equity)
        self.status = BotStatus.RUNNING
        self.realized = 0.0
        self.trades = 0
        self.wins = 0
        self.open: dict[int, OpenTrade] = {}
        self.per_symbol = Counter()
        self._last_bar: dict[str, pd.Timestamp] = {}
        self.log.info("bot up | %s | window %s | symbols %s | equity %.2f | TLL %.2f HLL %.2f REWARD %.2f",
                      asset.name, window.key, list(symbols), start_equity, self.budget.tll, self.budget.hll,
                      self.budget.reward)

    # ------------------------------------------------------------------ loop
    @property
    def running(self) -> bool:
        return self.status is BotStatus.RUNNING

    def step(self, now: datetime) -> None:
        if not self.running:
            return
        self._reconcile()
        mine = {p.ticket: p for p in self.broker.positions(self.settings.magic) if p.ticket in self.open}
        for t, p in mine.items():
            if p.profit <= -self.budget.tll:
                self.log.warning("TLL hit on %s (%.2f <= -%.2f), closing", p.symbol, p.profit, self.budget.tll)
                self._close(t, "tll")
        floating = sum(p.profit for p in self.broker.positions(self.settings.magic) if p.ticket in self.open)
        hour_pnl = self.realized + floating
        state = self.budget.status(hour_pnl)
        if state == "target":
            self.log.info("REWARD target reached: hour P&L %.2f >= %.2f", hour_pnl, self.budget.reward)
            self.finish(BotStatus.TARGET)
            return
        if state == "hll":
            self.log.warning("HLL hit: hour P&L %.2f <= -%.2f; no more trades this hour", hour_pnl, self.budget.hll)
            self.finish(BotStatus.HLL)
            return
        if now >= self.window.end - timedelta(seconds=self.settings.close_buffer_seconds):
            self.finish(BotStatus.WINDOW_END)
            return
        if now >= self.window.end - timedelta(minutes=self.settings.no_entry_last_minutes):
            return
        self._scan(now)

    def finish(self, status: BotStatus) -> HourRecord:
        """Close everything this bot owns and stop. Idempotent."""
        if self.running or self.open:
            for t in list(self.open):
                self._close(t, status.value)
            self._reconcile()
        if self.running:
            self.status = status
            self.log.info("bot done | status %s | realized %.2f (%.2f%%) | trades %d wins %d",
                          status.value, self.realized, self.roi_pct, self.trades, self.wins)
        return self.summary()

    @property
    def roi_pct(self) -> float:
        return 100 * self.realized / self.start_equity if self.start_equity else 0.0

    def summary(self) -> HourRecord:
        return HourRecord(self.window.trading_day.isoformat(), self.window.local_label, self.asset.name,
                          round(self.start_equity, 2), round(self.realized, 2), round(self.roi_pct, 4),
                          self.trades, self.wins, self.status.value)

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
        open_risk = sum(o.risk_money for o in self.open.values())
        risk_money = min(self.budget.trade_risk_allowed(self.realized, open_risk), self.daily_remaining())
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
        self.open[res.ticket] = OpenTrade(res.ticket, ctx.symbol, sig, volume, res.price, actual_risk, ctx.now)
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
        still_open = {p.ticket for p in self.broker.positions(self.settings.magic)}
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
        self.realized += pnl
        self.trades += 1
        self.wins += int(pnl > 0)
        self.tracker.record(self.asset.slug, ot.signal.strategy, r, pnl, closed.close_time)
        self.ledger.add_trade(TradeRecord(
            self.window.trading_day.isoformat(), self.window.local_label, self.asset.name, ot.symbol,
            ot.signal.strategy, ot.signal.side.value, ot.volume, ot.fill_price, closed.close_price,
            ot.signal.stop, ot.signal.target, ot.open_time.isoformat(), closed.close_time.isoformat(),
            round(ot.risk_money, 2), round(pnl, 2), round(r, 3), reason, ot.ticket))
        self.log.info("CLOSE #%d %s %s @ %.5g | P&L %.2f (%.2fR) | reason %s | hour realized %.2f",
                      ot.ticket, ot.symbol, ot.signal.strategy, closed.close_price, pnl, r, reason, self.realized)
