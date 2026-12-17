# SPDX-License-Identifier: MIT
# Copyright (c) 2026 SA
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from quant_engine.broker.feeds import SyntheticFeed
from quant_engine.broker.paper import PaperBroker
from quant_engine.clock import SimClock
from quant_engine.market import timeframes as tfs
from quant_engine.models import Side, Tick
from quant_engine.strategies import ALL_STRATEGIES, REQUIRED_BARS, MarketContext, build_strategies
from quant_engine.strategies.quant import HourOpeningRange
from tests.conftest import make_bars

T0 = datetime(2026, 6, 1, tzinfo=timezone.utc)


def test_registry_names_unique_and_buildable():
    names = [c.name for c in ALL_STRATEGIES]
    assert len(names) == len(set(names))
    assert len(build_strategies()) == len(names)
    with pytest.raises(ValueError):
        build_strategies(["nope"])


def test_all_strategies_only_emit_valid_signals_on_random_markets():
    """Fuzz: across many synthetic contexts every signal must be internally consistent."""
    syms = ["XAUUSD", "EURUSD", "NAS100", "BTCUSD"]
    feed = SyntheticFeed(T0, syms, seed=3)
    clock = SimClock(T0 + timedelta(days=150))
    broker = PaperBroker(clock, feed)
    spec = {s: broker.symbol_spec(s) for s in syms}
    strategies = build_strategies()
    fired = set()
    for step in range(120):
        clock.sleep(37 * 60)
        for sym in syms:
            bars = {tf: broker.bars(sym, tf, n) for tf, n in REQUIRED_BARS.items()}
            ctx = MarketContext(sym, spec[sym], broker.tick(sym), bars, clock.now(), clock.now() - timedelta(minutes=20))
            for st in strategies:
                sig = st.evaluate(ctx)
                if sig is None:
                    continue
                fired.add(st.name)
                assert sig.is_valid() and 0 <= sig.confidence <= 1 and sig.strategy == st.name
                assert sig.entry == ctx.tick.price_for(sig.side)
    assert len(fired) >= 4, f"too few strategies ever fired: {fired}"


def _ctx_from_m5(m5: pd.DataFrame, now, window_start, symbol="XAUUSD"):
    from quant_engine.broker.catalog import CATALOG
    bars = {"M5": m5, "H1": tfs.resample(m5, "H1")}
    last = float(m5["close"].iloc[-1])
    return MarketContext(symbol, CATALOG[symbol].spec, Tick(symbol, now, last, last + 0.2), bars, now, window_start)


def test_hour_opening_range_breakout_long():
    # 70 hours of a gentle up-drift (so H1 trend is not down), then a tight opening range and a breakout.
    rng = np.random.default_rng(0)
    base = 2000 + np.cumsum(rng.normal(0.05, 0.6, 70 * 12))
    window_start = pd.Timestamp("2026-12-01 00:00", tz="UTC") + pd.Timedelta(hours=70)
    level = base[-1]
    opening = [level + 0.5, level - 0.5, level + 0.3]  # first 15 min of the hour
    after = [level + 0.2, level + 4.0]  # holds inside, then breaks out
    m5 = make_bars(np.concatenate([base, opening, after]), wick=0.3)
    now = window_start.to_pydatetime() + timedelta(minutes=25)
    ctx = _ctx_from_m5(m5, now, window_start.to_pydatetime())
    sig = HourOpeningRange().evaluate(ctx)
    assert sig is not None and sig.side is Side.BUY
    assert sig.stop < sig.entry < sig.target
    assert sig.reward_risk == pytest.approx(1.5)


def test_hour_opening_range_waits_for_15_minutes():
    m5 = make_bars(2000 + np.arange(900) * 0.01, wick=0.3)
    ws = m5.index[-2].to_pydatetime()
    ctx = _ctx_from_m5(m5, ws + timedelta(minutes=10), ws)
    assert HourOpeningRange().evaluate(ctx) is None
