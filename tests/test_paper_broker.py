# SPDX-License-Identifier: MIT
# Copyright (c) 2026 SA
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from quant_engine.broker.base import AuthError
from quant_engine.broker.feeds import SyntheticFeed
from quant_engine.broker.paper import PaperBroker
from quant_engine.clock import SimClock
from quant_engine.models import Side
from tests.conftest import make_bars, store_with

T0 = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)


def broker_on(closes, wick=0.0, start_after=1):
    df = make_bars(closes, start="2026-12-01 00:00", wick=wick)
    clock = SimClock(T0 + timedelta(minutes=5 * start_after))
    b = PaperBroker(clock, store_with({"XAUUSD": df}), balance=10_000)
    b.connect()
    return b, clock


def test_fills_at_ask_and_bid():
    b, _ = broker_on([2000.0] * 10)
    t = b.tick("XAUUSD")
    assert t.ask - t.bid == pytest.approx(0.25)
    r = b.market_order("XAUUSD", Side.BUY, 0.1, 1990, 2010, 1, "t")
    assert r.ok and r.price == t.ask
    assert b.positions()[0].profit == pytest.approx(-0.25 * 0.1 * 100)  # spread cost


def test_stop_loss_hit_on_later_bar():
    b, clock = broker_on([2000, 2000, 1995, 1985, 1985])
    r = b.market_order("XAUUSD", Side.BUY, 0.1, 1990, 2010, 1, "t")
    clock.sleep(5 * 60 * 4)
    assert b.positions() == []
    closed = b.closed_trade(r.ticket)
    assert closed.reason == "sl" and closed.close_price == pytest.approx(1990)
    assert b.balance == pytest.approx(10_000 + (1990 - 2000.25) * 10)


def test_gap_through_stop_fills_at_open():
    df = make_bars([2000, 2000, 1980, 1980])
    df.iloc[2] = [1980, 1981, 1979, 1980]  # bar gaps down through the 1990 stop
    clock = SimClock(T0 + timedelta(minutes=5))
    b = PaperBroker(clock, store_with({"XAUUSD": df}))
    b.connect()
    r = b.market_order("XAUUSD", Side.BUY, 0.1, 1990, 2010, 1, "t")
    clock.sleep(5 * 60 * 3)
    assert b.closed_trade(r.ticket).close_price == pytest.approx(1980)  # worse than the stop


def test_take_profit_and_same_bar_conflict():
    b, clock = broker_on([2000, 2000, 2015, 2015])
    r = b.market_order("XAUUSD", Side.BUY, 0.1, 1990, 2010, 1, "t")
    clock.sleep(5 * 60 * 3)
    assert b.closed_trade(r.ticket).reason == "tp"

    b, clock = broker_on([2000, 2000, 2000, 2000], wick=20)  # touches both SL and TP
    r = b.market_order("XAUUSD", Side.BUY, 0.1, 1990, 2010, 1, "t")
    clock.sleep(5 * 60 * 3)
    assert b.closed_trade(r.ticket).reason == "sl"  # conservative


def test_rejects_bad_orders():
    b, _ = broker_on([2000.0] * 5)
    assert not b.market_order("XAUUSD", Side.BUY, 0.005, 1990, 2010, 1, "t").ok  # below min lot
    assert not b.market_order("XAUUSD", Side.BUY, 0.1, 2005, 2010, 1, "t").ok  # stop above price
    assert not b.market_order("NOPE", Side.BUY, 0.1, 1, 2, 1, "t").ok


def test_simulated_auth_failures():
    clock = SimClock(T0)
    b = PaperBroker(clock, store_with({"XAUUSD": make_bars([2000.0] * 3)}), fail_logins=2)
    with pytest.raises(AuthError):
        b.connect()
    with pytest.raises(AuthError):
        b.connect()
    b.connect()
    assert b.is_connected() and b.login_attempts == 3


def test_jpy_profit_converted_to_usd():
    clock = SimClock(T0 + timedelta(hours=1))
    store = store_with({"USDJPY": make_bars(np.full(20, 150.0))})
    b = PaperBroker(clock, store)
    # 1 lot USDJPY, +1.00 yen move = 100,000 JPY = ~666.67 USD at 150
    assert b.calc_profit("USDJPY", Side.BUY, 1.0, 150.0, 151.0) == pytest.approx(100_000 / 150, rel=1e-6)


def test_synthetic_feed_is_deterministic_and_has_no_lookahead():
    syms = ["XAUUSD", "EURUSD"]
    f1, f2 = SyntheticFeed(T0, syms, seed=1), SyntheticFeed(T0, syms, seed=1)
    now = T0 + timedelta(days=3, minutes=7)
    a, b = f1.completed("XAUUSD", "M5", now, 100), f2.completed("XAUUSD", "M5", now, 100)
    assert a.equals(b)
    assert a.index[-1] + timedelta(minutes=5) <= now
    h1 = f1.completed("XAUUSD", "H1", now, 5)
    assert h1.index[-1] + timedelta(hours=1) <= now
