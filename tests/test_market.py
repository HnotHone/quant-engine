# SPDX-License-Identifier: MIT
# Copyright (c) 2026 SA
import numpy as np
import pandas as pd

from quant_engine.market import indicators as ind
from quant_engine.market import timeframes as tfs
from quant_engine.market.structure import Trend, market_structure, order_blocks, support_resistance, swing_points
from quant_engine.models import Side
from tests.conftest import make_bars


def zigzag(start, legs):
    """Piecewise-linear path through the given turning points (5 bars per leg)."""
    pts = [start, *legs]
    return np.concatenate([np.linspace(a, b, 6)[:-1] for a, b in zip(pts, pts[1:])] + [[pts[-1]]])


def test_atr_and_ema_basics():
    df = make_bars(np.full(50, 100.0), wick=1.0)
    assert abs(ind.last(ind.atr(df, 14)) - 2.0) < 1e-9
    assert abs(ind.last(ind.ema(df["close"], 10)) - 100.0) < 1e-9
    assert np.isnan(ind.ema(df["close"], 10).iloc[0])


def test_efficiency_ratio_trend_vs_noise():
    trend = pd.Series(np.arange(100.0))
    noise = pd.Series(np.tile([0.0, 1.0], 50))
    assert ind.last(ind.efficiency_ratio(trend, 20)) == 1.0
    assert ind.last(ind.efficiency_ratio(noise, 20)) < 0.1


def test_market_structure():
    up = make_bars(zigzag(100, [110, 104, 115, 109, 120, 114]))
    down = make_bars(zigzag(120, [110, 116, 105, 111, 100, 106]))
    assert market_structure(up) is Trend.UP
    assert market_structure(down) is Trend.DOWN
    assert market_structure(make_bars(np.full(40, 100.0))) is Trend.RANGE


def test_swings_are_confirmed_only():
    df = make_bars(zigzag(100, [110, 104, 115]))
    swings = swing_points(df)
    assert {s.kind for s in swings} == {"high", "low"}
    assert all(s.index <= len(df) - 3 for s in swings)


def test_support_resistance_clusters():
    df = make_bars(zigzag(100, [110, 100.2, 110.1, 99.9, 109.9, 100.1, 105]))
    levels = support_resistance(df, price=105, tolerance=0.5)
    kinds = {round(lv.price): lv.kind for lv in levels}
    assert kinds.get(110) == "resistance" and kinds.get(100) == "support"


def test_bullish_order_block_detected_and_mitigated():
    closes = [100, 100, 100, 99, 101, 104, 107, 108, 108, 108]
    df = make_bars(closes)
    atr = pd.Series(1.0, index=df.index)
    blocks = order_blocks(df, atr, impulse_mult=1.5, impulse_bars=3)
    assert any(b.side is Side.BUY and b.low <= 99 <= b.high for b in blocks)
    df2 = make_bars(closes + [98])  # later close below the block -> mitigated
    assert not any(b.side is Side.BUY for b in order_blocks(df2, pd.Series(1.0, index=df2.index)))


def test_resample_h1():
    df = make_bars(np.arange(24.0))  # 2 hours of M5
    h1 = tfs.resample(df, "H1")
    assert len(h1) == 2
    assert h1["open"].iloc[0] == 0 and h1["close"].iloc[0] == 11 and h1["high"].iloc[1] == 23
