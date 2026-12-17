# SPDX-License-Identifier: MIT
# Copyright (c) 2026 SA
from quant_engine.models import Side
from quant_engine.risk import DailyGuard, HourlyBudget, position_size
from quant_engine.rules import RiskRules


def test_hourly_budget_amounts_and_status():
    b = HourlyBudget.from_rules(RiskRules(1, 2, 3), 10_000)
    assert (b.tll, b.hll, b.reward) == (100, 200, 300)
    assert b.status(300) == "target" and b.status(-200) == "hll" and b.status(50) == "ok"


def test_trade_risk_respects_remaining_hll():
    b = HourlyBudget.from_rules(RiskRules(1, 2, 3), 10_000)
    assert b.trade_risk_allowed(realized=0, open_risk=0) == 100
    assert b.trade_risk_allowed(realized=-150, open_risk=0) == 50
    assert b.trade_risk_allowed(realized=-100, open_risk=100) == 0
    assert b.trade_risk_allowed(realized=500, open_risk=0) == 100  # profits don't raise risk


def test_daily_guard_latches():
    g = DailyGuard(10_000, 20)
    assert g.floor == 8_000 and not g.check(8_500)
    assert g.check(8_050)  # < 5% of the 2,000 daily budget left -> exhausted
    assert g.check(9_000)  # stays halted
    assert g.remaining(8_500) == 500


def test_position_size_rounds_down(flat_broker):
    spec = flat_broker.symbol_spec("XAUUSD")  # contract 100 oz
    # $100 risk over a $5 stop: 100 / (5 * 100) = 0.2 lots
    assert position_size(flat_broker, spec, Side.BUY, 2000, 1995, 100) == 0.2
    assert position_size(flat_broker, spec, Side.BUY, 2000, 1995, 109) == 0.21
    assert position_size(flat_broker, spec, Side.BUY, 2000, 1995, 4) == 0.0  # below 0.01 lot
