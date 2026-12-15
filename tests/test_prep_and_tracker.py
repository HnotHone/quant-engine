from datetime import datetime, timedelta, timezone

import numpy as np

from quant_engine.broker.paper import PaperBroker
from quant_engine.clock import SimClock
from quant_engine.engine.prep import connect_with_retries, prepare, resolve_symbol
from quant_engine.learning import StrategyTracker
from quant_engine.models import AccountInfo
from tests.conftest import make_bars, store_with

T0 = datetime(2026, 12, 1, tzinfo=timezone.utc)


def test_resolve_symbol_variants():
    avail = ["XAUUSD.m", "EURUSDm", "#BTCUSD", "USTEC", "GER40", "EURUSD.pro"]
    assert resolve_symbol("XAUUSD", avail) == "XAUUSD.m"
    assert resolve_symbol("EURUSD", ["EURUSD", "EURUSD.m"]) == "EURUSD"
    assert resolve_symbol("BTCUSD", avail) == "#BTCUSD"
    assert resolve_symbol("NAS100", avail) == "USTEC"
    assert resolve_symbol("GER30", avail) == "GER40"
    assert resolve_symbol("SOLUSD", avail) is None


def _broker(fail_logins=0):
    clock = SimClock(T0 + timedelta(hours=2))
    store = store_with({"XAUUSD": make_bars(np.full(50, 2000.0)), "EURUSD": make_bars(np.full(50, 1.05))})
    return PaperBroker(clock, store, fail_logins=fail_logins), clock


def test_connect_retries_twice_then_gives_up():
    b, clock = _broker(fail_logins=5)
    t = clock.now()
    ok, err, auth = connect_with_retries(b, None, retries=2, wait_seconds=20, clock=clock)
    assert not ok and auth and b.login_attempts == 3
    assert clock.now() - t == timedelta(seconds=40)  # waited between attempts, not after the last


def test_connect_succeeds_on_retry():
    b, clock = _broker(fail_logins=1)
    ok, _, _ = connect_with_retries(b, None, retries=2, wait_seconds=1, clock=clock)
    assert ok and b.login_attempts == 2


def test_prepare_validates_symbols(rules):
    b, clock = _broker()
    res, auth = prepare(b, rules, lambda: None, clock, allow_real=False)
    assert res.ok and not auth
    assert list(res.classes["Metals"]) == ["XAUUSD"] and res.missing["Metals"] == ["XAGUSD"]
    assert list(res.classes["FX"]) == ["EURUSD"] and res.missing["FX"] == ["USDJPY"]


def test_prepare_refuses_real_account(rules, monkeypatch):
    b, clock = _broker()
    monkeypatch.setattr(b, "account", lambda: AccountInfo(1, 1000, 1000, "USD", is_demo=False))
    res, _ = prepare(b, rules, lambda: None, clock, allow_real=False)
    assert not res.ok and "REAL" in res.error
    b2, clock2 = _broker()
    monkeypatch.setattr(b2, "account", lambda: AccountInfo(1, 1000, 1000, "USD", is_demo=False))
    assert prepare(b2, rules, lambda: None, clock2, allow_real=True)[0].ok


def test_tracker_rewards_winners_and_forgives_over_time(tmp_path):
    tr = StrategyTracker(tmp_path / "stats.json", half_life_days=7)
    for _ in range(20):
        tr.record("fx", "good", 1.5, 100, T0)
        tr.record("fx", "bad", -1.0, -100, T0)
    assert tr.weight("fx", "good", T0) > 1.3
    assert tr.weight("fx", "bad", T0) < 0.5
    assert tr.weight("fx", "unknown", T0) == 1.0
    later = T0 + timedelta(days=60)
    assert tr.weight("fx", "bad", later) > 0.9  # decays back toward neutral -> gets re-explored
    reloaded = StrategyTracker(tmp_path / "stats.json", half_life_days=7)
    assert reloaded.stats["fx/good"].trades == 20
