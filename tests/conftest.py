# SPDX-License-Identifier: MIT
# Copyright (c) 2026 SA
from __future__ import annotations

from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest

from quant_engine.broker.feeds import BarStore
from quant_engine.broker.paper import PaperBroker
from quant_engine.clock import SimClock
from quant_engine.models import Side
from quant_engine.rules import parse_rules
from quant_engine.strategies import MarketContext, Signal, Strategy

UTC = timezone.utc

RULES_TEXT = """
ASSETS :
Metals : XAUUSD, XAGUSD
FX     : EURUSD, USDJPY
RISK
TLL : 1% , HLL : 2%
DLL : 5%
REWARD: 3%
SETTINGS
poll_seconds : 60
"""


def make_bars(closes, start="2026-12-01 00:00", freq="5min", wick=0.0) -> pd.DataFrame:
    closes = np.asarray(closes, dtype=float)
    opens = np.concatenate([[closes[0]], closes[:-1]])
    idx = pd.date_range(pd.Timestamp(start, tz="UTC"), periods=len(closes), freq=freq)
    hi = np.maximum(opens, closes) + wick
    lo = np.minimum(opens, closes) - wick
    return pd.DataFrame({"open": opens, "high": hi, "low": lo, "close": closes}, index=idx)


def store_with(bars: dict[str, pd.DataFrame], base_tf: str = "M5") -> BarStore:
    store = BarStore(base_tf)
    for sym, df in bars.items():
        store.set_bars(sym, df)
    return store


@pytest.fixture
def rules():
    return parse_rules(RULES_TEXT)


@pytest.fixture
def clock():
    return SimClock(datetime(2026, 12, 2, 12, 0, tzinfo=UTC))


@pytest.fixture
def flat_broker(clock):
    """Gold flat at 2000 for 30 days of M5 bars (bid prices), connected."""
    n = 30 * 288
    store = store_with({"XAUUSD": make_bars(np.full(n, 2000.0), start="2026-11-02 12:00", wick=0.5)})
    b = PaperBroker(clock, store, balance=10_000)
    b.connect()
    return b


class AlwaysSignal(Strategy):
    """Test strategy: always proposes a trade with a fixed stop/target distance."""

    name = "always"
    required_bars = {"M5": 1}

    def __init__(self, side: Side = Side.BUY, stop_dist: float = 5.0, rr: float = 2.0, confidence: float = 0.9):
        self.side, self.stop_dist, self.rr, self.conf = side, stop_dist, rr, confidence

    def evaluate(self, ctx: MarketContext) -> Signal | None:  # skip ATR checks in the base class
        return self._evaluate(ctx)

    def _evaluate(self, ctx):
        s = self.side.sign
        entry = ctx.tick.price_for(self.side)
        stop = entry - s * self.stop_dist
        return Signal(ctx.symbol, self.side, entry, stop, entry + s * self.rr * self.stop_dist, self.conf, self.name, "test")
