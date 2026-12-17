# SPDX-License-Identifier: MIT
# Copyright (c) 2026 SA
import csv
import logging
from dataclasses import replace
from datetime import date, timedelta

import numpy as np
import pytest

from quant_engine.bot import BotStatus, TradeBot
from quant_engine.broker.paper import PaperBroker
from quant_engine.learning import StrategyTracker
from quant_engine.models import Side
from quant_engine.reporting import Ledger
from quant_engine.trading_calendar import HourWindow
from tests.conftest import AlwaysSignal, make_bars, store_with


def make_bot(broker, rules, tmp_path, strategy, clock):
    metals = rules.asset_classes[0]
    window = HourWindow(clock.now(), clock.now() + timedelta(hours=1), date(2026, 12, 2), "06:00")
    specs = {"XAUUSD": broker.symbol_spec("XAUUSD")}
    return TradeBot(metals, specs, broker, window, broker.account().equity, [strategy], StrategyTracker(None),
                    Ledger(tmp_path), rules.settings, logging.getLogger("test.bot"))


def trending_broker(clock, step_per_bar, start_price=2000.0):
    start = clock.now() - timedelta(days=2)
    n = 4 * 288
    pre = np.full(2 * 288, start_price)
    post = start_price + step_per_bar * np.arange(1, n - len(pre) + 1)
    store = store_with({"XAUUSD": make_bars(np.concatenate([pre, post]), start=start.strftime("%Y-%m-%d %H:%M"), wick=1.0)})
    b = PaperBroker(clock, store, balance=10_000)
    b.connect()
    return b


def test_opens_one_trade_sized_to_tll(flat_broker, rules, tmp_path, clock):
    bot = make_bot(flat_broker, rules, tmp_path, AlwaysSignal(stop_dist=5), clock)
    bot.step(clock.now())
    (pos,) = flat_broker.positions()
    # TLL 1% of 10,000 = 100; $5 stop on 100oz contract -> 0.2 lots
    assert pos.volume == pytest.approx(0.2) and pos.side is Side.BUY
    clock.sleep(600)
    bot.step(clock.now())
    assert len(flat_broker.positions()) == 1  # one position per symbol at a time


def test_window_end_closes_everything(flat_broker, rules, tmp_path, clock):
    bot = make_bot(flat_broker, rules, tmp_path, AlwaysSignal(stop_dist=5), clock)
    bot.step(clock.now())
    clock.advance_to(bot.window.end - timedelta(seconds=30))
    bot.step(clock.now())
    assert bot.status is BotStatus.WINDOW_END and flat_broker.positions() == []
    rows = list(csv.DictReader(open(tmp_path / "trades.csv")))
    assert len(rows) == 1 and rows[0]["reason"] == "window_end"


def test_stop_losses_then_hll_stops_the_bot(clock, rules, tmp_path):
    broker = trending_broker(clock, step_per_bar=-2.0)
    bot = make_bot(broker, rules, tmp_path, AlwaysSignal(stop_dist=5), clock)
    for _ in range(40):
        bot.step(clock.now())
        clock.sleep(60)
        if not bot.running:
            break
    assert bot.status is BotStatus.HLL
    assert bot.trades == 2 and bot.realized == pytest.approx(-200, abs=1e-6)  # 2 x TLL = HLL
    assert broker.positions() == []
    n_before = bot.trades
    bot.step(clock.now() + timedelta(minutes=5))
    assert bot.trades == n_before  # no trading after HLL


def test_reward_target_closes_and_stops(clock, rules, tmp_path):
    broker = trending_broker(clock, step_per_bar=+5.0)
    bot = make_bot(broker, rules, tmp_path, AlwaysSignal(stop_dist=5, rr=20), clock)
    for _ in range(60):
        bot.step(clock.now())
        clock.sleep(60)
        if not bot.running:
            break
    assert bot.status is BotStatus.TARGET
    assert bot.realized >= 300  # REWARD 3% of 10,000


def test_tll_backstop_closes_losing_trade(flat_broker, rules, tmp_path, clock, monkeypatch):
    bot = make_bot(flat_broker, rules, tmp_path, AlwaysSignal(stop_dist=5), clock)
    bot.step(clock.now())
    real_positions = flat_broker.positions
    monkeypatch.setattr(flat_broker, "positions",
                        lambda magic=None: [replace(p, profit=-150.0) for p in real_positions(magic)])
    bot.step(clock.now())
    rows = list(csv.DictReader(open(tmp_path / "trades.csv")))
    assert rows[0]["reason"] == "tll" and real_positions() == []


def test_learning_weight_can_veto_a_strategy(flat_broker, rules, tmp_path, clock):
    bot = make_bot(flat_broker, rules, tmp_path, AlwaysSignal(stop_dist=5, confidence=0.6), clock)
    for _ in range(30):
        bot.tracker.record("metals", "always", -1.0, -100, clock.now())
    bot.step(clock.now())
    assert flat_broker.positions() == []  # 0.6 * low weight < min_score
