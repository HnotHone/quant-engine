# SPDX-License-Identifier: MIT
# Copyright (c) 2026 SA
import csv
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np

from quant_engine.broker.feeds import SyntheticFeed
from quant_engine.broker.paper import PaperBroker
from quant_engine.clock import SimClock
from quant_engine.engine import Engine
from quant_engine.models import Side
from quant_engine.notify import Notifier
from quant_engine.rules import parse_rules
from tests.conftest import AlwaysSignal, make_bars, store_with

CT = ZoneInfo("America/Chicago")
SUNDAY_OPEN = datetime(2026, 12, 6, 19, 0, tzinfo=CT).astimezone(timezone.utc)
DAY_END = datetime(2026, 12, 7, 15, 0, tzinfo=CT).astimezone(timezone.utc)

RULES = """
ASSETS
Metals : XAUUSD, XAGUSD
FX : EURUSD, USDJPY
RISK
TLL : 0.5%, HLL : 1%, REWARD : 2%, DLL : {dll}%
SETTINGS
poll_seconds : 60
auth_retry_wait_seconds : 5
{extra}
"""


def build(tmp_path, feed, dll=50, fail_logins=0, side=Side.BUY, extra=""):
    rules = parse_rules(RULES.format(dll=dll, extra=extra))
    clock = SimClock(SUNDAY_OPEN - timedelta(minutes=20))
    broker = PaperBroker(clock, feed, balance=10_000, fail_logins=fail_logins)
    engine = Engine(rules, broker, clock, state_dir=tmp_path / "state",
                    log_dir=tmp_path / "logs", report_dir=tmp_path / "reports", notifier=Notifier(),
                    strategies_factory=lambda: [AlwaysSignal(side=side, stop_dist=0, rr=1.5)],
                    strict=True, idle_sleep_cap=3600)
    return engine, broker, clock


class PctStop(AlwaysSignal):
    """Stop = 0.3% of price, so it works for every symbol."""

    def _evaluate(self, ctx):
        self.stop_dist = ctx.tick.bid * 0.003
        return super()._evaluate(ctx)


def hours(tmp_path):
    return list(csv.DictReader(open(tmp_path / "state" / "ledger" / "hours.csv")))


def test_full_trading_day_cycle(tmp_path):
    feed = SyntheticFeed(SUNDAY_OPEN - timedelta(days=3), ["XAUUSD", "XAGUSD", "EURUSD", "USDJPY"])
    engine, broker, clock = build(tmp_path, feed)
    engine.strategies_factory = lambda: [PctStop()]
    engine.run(until=DAY_END + timedelta(minutes=2))

    rows = hours(tmp_path)
    labels = [r["hour"] for r in rows if r["asset_class"] == "Metals"]
    assert labels[0] == "19:00" and labels[-1] == "14:00" and len(labels) <= 20
    assert all(r["trading_day"] == "2026-12-07" for r in rows)
    assert broker.positions() == []  # flat at end of day
    assert (tmp_path / "reports" / "2026-12-07" / "report.md").exists()
    assert (tmp_path / "logs" / "tradebot_metals_20261206_1900.log").exists()
    assert (tmp_path / "logs" / "tradebot_fx_20261207_1400.log").exists()
    trades = list(csv.DictReader(open(tmp_path / "state" / "ledger" / "trades.csv")))
    assert trades and all(r["strategy"] == "always" for r in trades)
    assert (tmp_path / "state" / "strategy_stats.json").exists()


def test_auth_failure_skips_first_hour_and_alerts(tmp_path):
    feed = SyntheticFeed(SUNDAY_OPEN - timedelta(days=3), ["XAUUSD", "XAGUSD", "EURUSD", "USDJPY"])
    engine, broker, clock = build(tmp_path, feed, fail_logins=3)  # 1 try + 2 retries all fail
    engine.strategies_factory = lambda: [PctStop()]
    engine.run(until=SUNDAY_OPEN + timedelta(hours=2, minutes=5))
    assert broker.login_attempts == 4
    assert any("will be skipped" in m for _, m in engine.notifier.sent)
    assert [r["hour"] for r in hours(tmp_path) if r["asset_class"] == "Metals"][0] == "20:00"


def test_repeated_auth_failures_pause_logins(tmp_path):
    feed = SyntheticFeed(SUNDAY_OPEN - timedelta(days=3), ["XAUUSD"])
    engine, broker, clock = build(tmp_path, feed, fail_logins=1000)
    engine.run(until=SUNDAY_OPEN + timedelta(hours=6))
    assert engine.auth_paused
    assert broker.login_attempts == 3 * 3  # 3 windows x (1 + 2 retries), then stops trying


def test_daily_loss_limit_halts_trading_for_the_day(tmp_path):
    start = SUNDAY_OPEN - timedelta(days=2)
    n = 5 * 288
    closes = np.concatenate([np.full(2 * 288, 2000.0), 2000 - 1.0 * np.arange(1, n - 2 * 288 + 1)])
    store = store_with({"XAUUSD": make_bars(closes, start=start.strftime("%Y-%m-%d %H:%M"), wick=0.5)})
    engine, broker, clock = build(tmp_path, store, dll=2)
    engine.strategies_factory = lambda: [PctStop()]
    engine.run(until=DAY_END + timedelta(minutes=2))
    assert any("DAILY LOSS LIMIT" in m for _, m in engine.notifier.sent)
    rows = hours(tmp_path)
    assert any(r["status"] == "daily_limit" for r in rows)
    assert len(rows) < 20  # remaining hours of the day were not traded
    assert broker.balance >= 10_000 * (1 - 0.02) - 60  # stopped near the 2% floor (one trade of slippage)
