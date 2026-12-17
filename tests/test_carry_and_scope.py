# SPDX-License-Identifier: MIT
# Copyright (c) 2026 SA
"""end_of_hour=carry_winners (trailing hand-over between hours) and risk_scope=per_asset|account."""
import csv
import logging
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pytest

from quant_engine.bot import BotStatus, TradeBot
from quant_engine.broker.paper import PaperBroker
from quant_engine.clock import SimClock
from quant_engine.learning import StrategyTracker
from quant_engine.reporting import Ledger
from quant_engine.rules import RulesError, parse_rules
from quant_engine.trading_calendar import HourWindow
from tests.conftest import AlwaysSignal, make_bars, store_with
from tests.test_engine import SUNDAY_OPEN, PctStop, build, hours

T0 = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
CARRY_RULES = """
ASSETS
Metals : XAUUSD
RISK
TLL : 1%, HLL : 2%, REWARD : 10%, DLL : 20%
SETTINGS
end_of_hour : carry_winners
carry_min_r : 0.5
trail_atr_mult : 3
"""


def rise_then_fall(clock):
    """Flat for 2 days, then +1/bar for 90 min after T0, then -3/bar."""
    start = T0 - timedelta(days=2)
    flat = np.full(2 * 288, 2000.0)
    up = 2000 + np.arange(1, 19) * 1.0
    down = up[-1] - np.arange(1, 200) * 3.0
    store = store_with({"XAUUSD": make_bars(np.concatenate([flat, up, down]), start=start.strftime("%Y-%m-%d %H:%M"), wick=1.0)})
    b = PaperBroker(clock, store, balance=10_000)
    b.connect()
    return b


def bot_for(broker, rules, tmp_path, clock, start, strategies, allow_carry=True):
    window = HourWindow(start, start + timedelta(hours=1), date(2026, 12, 2), start.strftime("%H:00"))
    return TradeBot(rules.asset_classes[0], {"XAUUSD": broker.symbol_spec("XAUUSD")}, broker, window,
                    broker.account().equity, strategies, StrategyTracker(None), Ledger(tmp_path), rules.settings,
                    logging.getLogger("test.carry"), allow_carry=allow_carry)


def run_until_done(bot, clock, max_minutes=70):
    for _ in range(max_minutes):
        bot.step(clock.now())
        if not bot.running:
            return
        clock.sleep(60)


def test_rules_accept_flow_settings():
    rules = parse_rules(CARRY_RULES)
    assert rules.settings.end_of_hour == "carry_winners" and rules.settings.risk_scope == "per_asset"
    acct = parse_rules(CARRY_RULES.replace("end_of_hour : carry_winners", "risk_scope : ACCOUNT"))
    assert acct.settings.risk_scope == "account"
    with pytest.raises(RulesError, match="end_of_hour"):
        parse_rules(CARRY_RULES.replace("carry_winners", "sometimes"))
    with pytest.raises(RulesError, match="risk_scope"):
        parse_rules(CARRY_RULES + "risk_scope : galaxy\n")


def test_winner_is_carried_trailed_and_accounted_per_hour(tmp_path):
    clock = SimClock(T0)
    rules = parse_rules(CARRY_RULES)
    broker = rise_then_fall(clock)

    hour1 = bot_for(broker, rules, tmp_path, clock, T0, [AlwaysSignal(stop_dist=5, rr=20)])
    run_until_done(hour1, clock)
    rec1 = hour1.summary()
    assert hour1.status is BotStatus.WINDOW_END and rec1.carried == 1 and rec1.trades == 0
    (pos,) = broker.positions()
    carried = hour1.carried_out[0]
    assert pos.sl >= carried.fill_price and pos.tp == 0  # breakeven or better, TP removed
    assert rec1.pnl == pytest.approx(rec1.carried_value) and rec1.carried_value > 0

    clock.advance_to(T0 + timedelta(hours=1))
    hour2 = bot_for(broker, rules, tmp_path, clock, T0 + timedelta(hours=1), [])
    hour2.adopt(hour1.carried_out)
    sl_at_adopt = broker.positions()[0].sl
    run_until_done(hour2, clock)
    rows = list(csv.DictReader(open(tmp_path / "trades.csv")))
    assert len(rows) == 1 and rows[0]["reason"] == "sl" and rows[0]["hours_carried"] == "1"
    total = float(rows[0]["pnl"])
    assert total > 0  # trailing stop locked in a profit after the reversal
    assert float(rows[0]["exit"]) > sl_at_adopt  # the stop trailed up before being hit
    # every dollar is credited to exactly one hour
    assert rec1.pnl + hour2.summary().pnl == pytest.approx(total, abs=0.01)


def test_losers_and_small_winners_are_not_carried(tmp_path):
    clock = SimClock(T0)
    rules = parse_rules(CARRY_RULES.replace("carry_min_r : 0.5", "carry_min_r : 50"))
    broker = rise_then_fall(clock)
    bot = bot_for(broker, rules, tmp_path, clock, T0, [AlwaysSignal(stop_dist=5, rr=20)])
    run_until_done(bot, clock)
    assert bot.summary().carried == 0 and broker.positions() == []


def test_no_carry_in_last_window_of_day(tmp_path):
    clock = SimClock(T0)
    broker = rise_then_fall(clock)
    bot = bot_for(broker, parse_rules(CARRY_RULES), tmp_path, clock, T0, [AlwaysSignal(stop_dist=5, rr=20)],
                  allow_carry=False)
    run_until_done(bot, clock)
    assert bot.summary().carried == 0 and broker.positions() == []


def falling_two_symbols():
    start = SUNDAY_OPEN - timedelta(days=2)
    n_flat, n = 2 * 288, 5 * 288
    gold = np.concatenate([np.full(n_flat, 2000.0), 2000 - 3.0 * np.arange(1, n - n_flat + 1)])
    eur = np.concatenate([np.full(n_flat, 1.05), 1.05 - 0.0015 * np.arange(1, n - n_flat + 1)])
    s = start.strftime("%Y-%m-%d %H:%M")
    return store_with({"XAUUSD": make_bars(gold, start=s, wick=2.0), "EURUSD": make_bars(eur, start=s, wick=0.0008)})


@pytest.mark.parametrize("scope, expected_loss", [("per_asset", 200.0), ("account", 100.0)])
def test_risk_scope_per_asset_vs_account(tmp_path, scope, expected_loss):
    engine, broker, clock = build(tmp_path, falling_two_symbols(), extra=f"risk_scope : {scope}")
    engine.strategies_factory = lambda: [PctStop()]
    engine.run(until=SUNDAY_OPEN + timedelta(minutes=55))
    first = [r for r in hours(tmp_path) if r["hour"] == "19:00"]
    assert {r["asset_class"] for r in first} == {"Metals", "FX"}
    assert all(r["status"] == "hll" for r in first)
    hour_loss = -sum(float(r["pnl"]) for r in first)
    # HLL is 1% of 10,000 per pool: two pools (per asset) vs one shared pool (account)
    assert expected_loss * 0.85 <= hour_loss <= expected_loss * 1.05
    assert {r["risk_pool"] for r in first} == ({"ACCOUNT"} if scope == "account" else {"Metals", "FX"})
