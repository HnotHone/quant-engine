"""The engine: runs forever, drives the hourly cycle and enforces the daily loss limit.

Per hourly window:
  1. wake `prep_lead_minutes` before the hour
  2. prep: connect (1 + N retries, then give up on that hour and alert), validate symbols
  3. at the hour: one TradeBot per asset class (each with its own log file)
  4. step all bots every `poll_seconds` until each finishes or the hour ends
Across the day: halt everything if equity falls DLL% below the day-start equity; at the end of
the trading day (15:00 CT) write the daily report.

The engine is single-threaded on purpose: bots are stepped cooperatively, which keeps MT5
calls on one thread and makes the whole thing deterministic under a simulated clock.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from quant_engine.bot import BotStatus, OpenTrade, TradeBot, trade_record
from quant_engine.broker.base import Broker, BrokerError, Credentials
from quant_engine.clock import Clock
from quant_engine.engine.prep import PrepResult, prepare
from quant_engine.learning import StrategyTracker
from quant_engine.logs import bot_logger, close_logger
from quant_engine.notify import Notifier
from quant_engine.reporting import Ledger, build_daily_report
from quant_engine.risk import DailyGuard, HourlyBudget, HourRiskPool
from quant_engine.rules import Rules
from quant_engine.strategies import Strategy, build_strategies
from quant_engine.trading_calendar import HourWindow, TradingCalendar, TradingDay

log = logging.getLogger("qe.engine")


class Engine:
    def __init__(self, rules: Rules, broker: Broker, clock: Clock, *,
                 creds_provider: Callable[[], Credentials | None],
                 state_dir: str | Path, log_dir: str | Path, report_dir: str | Path,
                 notifier: Notifier | None = None, tracker: StrategyTracker | None = None,
                 strategies_factory: Callable[[], list[Strategy]] = build_strategies,
                 calendar: TradingCalendar | None = None, allow_real: bool = False, strict: bool = False,
                 idle_sleep_cap: float = 60.0):
        s = rules.settings
        self.rules, self.broker, self.clock = rules, broker, clock
        self.creds_provider = creds_provider
        self.log_dir, self.report_dir = Path(log_dir), Path(report_dir)
        self.ledger = Ledger(Path(state_dir) / "ledger")
        self.tracker = tracker or StrategyTracker(Path(state_dir) / "strategy_stats.json")
        self.notifier = notifier or Notifier(Path(log_dir) / "alerts.log")
        self.strategies_factory = strategies_factory
        self.calendar = calendar or TradingCalendar(s.timezone, s.session_start_hour, s.session_end_hour)
        self.allow_real, self.strict = allow_real, strict
        self.idle_sleep_cap = idle_sleep_cap

        self.prepared: dict[str, PrepResult] = {}
        self.handled: set[str] = set()  # windows started or skipped
        self.active: HourWindow | None = None
        self.bots: list[TradeBot] = []
        self.day: TradingDay | None = None
        self.daily: DailyGuard | None = None
        self.failed_auth_windows = 0
        self.auth_paused = False
        self.reports: list[Path] = []
        self.carried: dict[str, list[OpenTrade]] = {}  # asset class -> winners handed to the next hour
        self._missing_alerted: set[str] = set()

    # ---------------------------------------------------------------- driver
    def run(self, until: datetime | None = None) -> None:
        log.info("engine started (%s clock); sessions %02d:00-%02d:00 %s", "simulated" if self.clock.simulated else "real",
                 self.rules.settings.session_start_hour, self.rules.settings.session_end_hour, self.rules.settings.timezone)
        try:
            while until is None or self.clock.now() < until:
                self.tick()
                self.clock.sleep(self._sleep_seconds())
        finally:
            self.shutdown()

    def tick(self) -> None:
        try:
            self._tick(self.clock.now())
        except Exception as exc:
            if self.strict:
                raise
            log.exception("engine tick failed: %s", exc)
            self.notifier.notify("error", f"engine error (will keep running): {exc}")

    def _tick(self, now: datetime) -> None:
        if self.active is None and self.day is not None and now >= self.day.end:
            self._end_day()

        if self.active is not None:
            self._step_active(now)

        s = self.rules.settings
        nxt = self.calendar.next_window(now)
        if now >= nxt.start - timedelta(minutes=s.prep_lead_minutes) and nxt.key not in self.prepared and nxt.key not in self.handled:
            self._prepare(nxt)

        cur = self.calendar.window_at(now)
        if cur is not None and self.active is None and cur.key not in self.handled:
            if cur.key not in self.prepared:
                if cur.end - now < timedelta(minutes=s.min_window_minutes):
                    self.handled.add(cur.key)
                    return
                self._prepare(cur)
            self._start_window(cur, now)

    def _sleep_seconds(self) -> float:
        s = self.rules.settings
        if self.active is not None:
            return float(s.poll_seconds)
        now = self.clock.now()
        nxt = self.calendar.next_window(now)
        events = [nxt.start - timedelta(minutes=s.prep_lead_minutes), nxt.start]
        if self.day is not None:
            events.append(self.day.end)
        future = [(e - now).total_seconds() for e in events if e > now]
        wait = min(future) if future else s.poll_seconds
        return max(1.0, min(wait, self.idle_sleep_cap))

    # ------------------------------------------------------------ lifecycle
    def _prepare(self, window: HourWindow) -> None:
        if self.auth_paused:
            self.prepared[window.key] = PrepResult(False, error="auth paused after repeated failures")
            return
        log.info("prep for window %s", window.key)
        result, auth_fail = prepare(self.broker, self.rules, self.creds_provider, self.clock, self.allow_real)
        self.prepared[window.key] = result
        if result.ok:
            self.failed_auth_windows = 0
            for cls, syms in result.missing.items():
                key = f"{window.trading_day}:{cls}:{','.join(syms)}"
                if key not in self._missing_alerted:
                    self._missing_alerted.add(key)
                    self.notifier.notify("warning", f"{cls}: symbols not available at broker, skipped: {syms}")
            return
        self.notifier.notify("error", f"window {window.key} will be skipped: {result.error}")
        if auth_fail:
            self.failed_auth_windows += 1
            if self.failed_auth_windows >= self.rules.settings.max_failed_auth_windows:
                self.auth_paused = True
                self.notifier.notify("error", "login failed for several hours in a row; pausing login attempts to "
                                              "avoid an account lockout. Fix credentials and restart the engine.")

    def _start_window(self, window: HourWindow, now: datetime) -> None:
        self.handled.add(window.key)
        prep = self.prepared.get(window.key)
        if prep is None or not prep.ok:
            self._release_carried(window, "window_skipped")
            return
        if self.day is None or self.day.day != window.trading_day:
            self._begin_day(window, prep.equity)
        if self.daily and self.daily.halted:
            log.info("window %s skipped: daily loss limit already hit", window.key)
            self._release_carried(window, "daily_limit")
            return
        try:
            self._close_orphans()
            equity = self.broker.account().equity
        except BrokerError as exc:
            self.notifier.notify("error", f"window {window.key} skipped: {exc}")
            return
        s = self.rules.settings
        shared = (HourRiskPool("ACCOUNT", HourlyBudget.from_rules(self.rules.risk, equity))
                  if s.risk_scope == "account" else None)
        allow_carry = self.day is not None and window.end < self.day.end  # never carry past the session close
        stamp = window.start.astimezone(self.calendar.tz).strftime("%Y%m%d_%H%M")
        for ac in self.rules.asset_classes:
            specs = prep.classes.get(ac.name)
            if not specs:
                continue
            logger = bot_logger(self.log_dir, ac.slug, stamp)
            bot = TradeBot(ac, specs, self.broker, window, equity, self.strategies_factory(), self.tracker,
                           self.ledger, s, logger, daily_remaining=self._daily_remaining, pool=shared,
                           allow_carry=allow_carry)
            bot.adopt(self.carried.pop(ac.name, []))
            self.bots.append(bot)
        self._release_carried(window, "no_bot")  # classes that have no bot this hour
        self.active = window if self.bots else None
        log.info("window %s started with %d bot(s), equity %.2f, risk scope %s", window.key, len(self.bots),
                 equity, s.risk_scope)

    def _step_active(self, now: datetime) -> None:
        assert self.active is not None
        for bot in self.bots:
            bot.step(now)
        # A shared (account) pool can be pushed over its limit by a bot stepped after the others.
        pools = {id(b.pool): b.pool for b in self.bots if b.running}
        for pool in pools.values():
            state = pool.status()
            if state in ("target", "hll"):
                log.info("pool '%s' %s: %.2f", pool.name, state, pool.pnl())
                for b in self.bots:
                    if b.pool is pool:
                        b.finish(BotStatus.TARGET if state == "target" else BotStatus.HLL)
        equity = self.broker.account().equity
        if self.daily and not self.daily.halted and self.daily.check(equity):
            for bot in self.bots:
                bot.finish(BotStatus.DAILY_LIMIT)
            self.notifier.notify("error", f"DAILY LOSS LIMIT hit: equity {equity:.2f} <= {self.daily.floor:.2f}. "
                                          f"No more trading until the next trading day.")
        if now >= self.active.end or all(not b.running for b in self.bots):
            self._end_window()

    def _end_window(self) -> None:
        summary = {}
        for bot in self.bots:
            rec = bot.finish(BotStatus.WINDOW_END)
            self.ledger.add_hour(rec)
            if bot.carried_out:
                self.carried[bot.asset.name] = bot.carried_out
            summary[bot.asset.name] = f"{rec.pnl:+.2f} ({rec.status}{', carried %d' % rec.carried if rec.carried else ''})"
            close_logger(bot.log)
        log.info("window %s finished: %s", self.active.key if self.active else "?", summary)
        self.bots = []
        self.active = None

    def _begin_day(self, window: HourWindow, equity: float) -> None:
        if self.day is not None:
            self._end_day()
        self.day = self.calendar.trading_day_at(window.start)
        self.daily = DailyGuard(equity, self.rules.risk.dll_pct)
        log.info("trading day %s begins: equity %.2f, daily floor %.2f", self.day.day, equity, self.daily.floor)

    def _end_day(self) -> None:
        assert self.day is not None and self.daily is not None
        try:
            end_equity = self.broker.account().equity if self.broker.is_connected() else None
        except BrokerError:
            end_equity = None
        report = build_daily_report(self.ledger.dir, self.day.day.isoformat(), self.daily.start_equity, end_equity)
        path = report.write(self.report_dir)
        self.reports.append(path)
        self.notifier.notify("info", f"daily report for {self.day.day} written to {path}")
        self.prepared = {k: v for k, v in self.prepared.items() if not k.startswith(self.day.day.isoformat())}
        self.day, self.daily = None, None

    def _daily_remaining(self) -> float:
        if self.daily is None:
            return float("inf")
        return self.daily.remaining(self.broker.account().equity)

    def _release_carried(self, window: HourWindow, reason: str) -> None:
        """Close carried winners that no bot will adopt (window skipped, class has no bot, daily halt)."""
        for asset_name, trades in list(self.carried.items()):
            for ot in trades:
                try:
                    res = self.broker.close_position(ot.ticket, reason)
                    closed = self.broker.closed_trade(ot.ticket) if res.ok else None
                except BrokerError as exc:
                    self.notifier.notify("warning", f"could not close carried #{ot.ticket} {ot.symbol} ({exc}); "
                                                    f"its trailing stop stays on the server")
                    continue
                if closed is not None:
                    self.ledger.add_trade(trade_record(window, asset_name, ot, closed, reason))
                    log.info("closed carried #%d %s (%s): P&L %.2f", ot.ticket, ot.symbol, reason, closed.profit)
            del self.carried[asset_name]

    def _close_orphans(self) -> None:
        """Positions with our magic number not owned by a live bot (e.g. after a crash/restart)."""
        carried = {ot.ticket for trades in self.carried.values() for ot in trades}
        for p in self.broker.positions(self.rules.settings.magic):
            if p.ticket in carried:
                continue
            log.warning("closing orphan position #%d %s", p.ticket, p.symbol)
            self.broker.close_position(p.ticket, "orphan")

    def shutdown(self) -> None:
        if self.active is not None:
            log.info("shutdown: closing active window")
            self._end_window()
        if self.carried:
            log.warning("shutdown with carried positions %s; they keep their server-side stops and are "
                        "closed as orphans at the next start", [ot.ticket for t in self.carried.values() for ot in t])
