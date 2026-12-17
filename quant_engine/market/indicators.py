# SPDX-License-Identifier: MIT
# Copyright (c) 2026 SA
"""Vectorised technical indicators. All take/return pandas objects; no lookahead."""
from __future__ import annotations

import numpy as np
import pandas as pd


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False, min_periods=n).mean()


def sma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=n).mean()


def true_range(df: pd.DataFrame) -> pd.Series:
    prev = df["close"].shift(1)
    return pd.concat([df["high"] - df["low"], (df["high"] - prev).abs(), (df["low"] - prev).abs()], axis=1).max(axis=1)


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    """Wilder's ATR."""
    return true_range(df).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def rsi(s: pd.Series, n: int = 14) -> pd.Series:
    d = s.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    rs = up / dn.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).fillna(100.0).where(up.notna())


def zscore(s: pd.Series, n: int) -> pd.Series:
    mean = s.rolling(n, min_periods=n).mean()
    std = s.rolling(n, min_periods=n).std()
    return (s - mean) / std.replace(0, np.nan)


def efficiency_ratio(s: pd.Series, n: int = 20) -> pd.Series:
    """Kaufman efficiency ratio: 1 = straight-line trend, 0 = pure noise."""
    change = (s - s.shift(n)).abs()
    noise = s.diff().abs().rolling(n, min_periods=n).sum()
    return change / noise.replace(0, np.nan)


def donchian(df: pd.DataFrame, n: int) -> tuple[pd.Series, pd.Series]:
    """Channel of the *previous* n bars (excludes the current bar)."""
    return df["high"].shift(1).rolling(n, min_periods=n).max(), df["low"].shift(1).rolling(n, min_periods=n).min()


def last(s: pd.Series) -> float:
    """Last value as float (nan if empty)."""
    return float(s.iloc[-1]) if len(s) else float("nan")
