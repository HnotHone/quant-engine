# SPDX-License-Identifier: MIT
# Copyright (c) 2026 SA
"""Price feeds for the paper broker: synthetic (random but realistic-ish) or CSV replay."""
from __future__ import annotations

import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from quant_engine.broker.catalog import CATALOG, PaperSymbol
from quant_engine.market import timeframes as tfs

OHLC = ["open", "high", "low", "close"]


class BarStore:
    """Holds base-timeframe bars per symbol and serves *completed* bars of any higher timeframe."""

    def __init__(self, base_tf: str):
        self.base_tf = base_tf
        self._base_dur = tfs.duration(base_tf)
        self._data: dict[str, pd.DataFrame] = {}
        self._cache: dict[tuple[str, str], pd.DataFrame] = {}

    def symbols(self) -> list[str]:
        return list(self._data)

    def set_bars(self, symbol: str, df: pd.DataFrame) -> None:
        self._data[symbol] = df
        for key in [k for k in self._cache if k[0] == symbol]:
            del self._cache[key]

    def ensure(self, now: datetime) -> None:
        """Hook for feeds that generate data lazily."""

    def _frame(self, symbol: str, tf: str) -> pd.DataFrame:
        if tfs.minutes(tf) < tfs.minutes(self.base_tf):
            raise ValueError(f"{tf} is finer than the feed's base timeframe {self.base_tf}")
        if tf == self.base_tf:
            return self._data[symbol]
        key = (symbol, tf)
        if key not in self._cache:
            self._cache[key] = tfs.resample(self._data[symbol], tf)
        return self._cache[key]

    def completed(self, symbol: str, tf: str, now: datetime, count: int) -> pd.DataFrame:
        self.ensure(now)
        if symbol not in self._data:
            return pd.DataFrame(columns=OHLC)
        df = self._frame(symbol, tf)
        cutoff = pd.Timestamp(now) - pd.Timedelta(tfs.duration(tf))
        end = int(df.index.searchsorted(cutoff, side="right"))
        return df.iloc[max(0, end - count): end]

    def base_between(self, symbol: str, after: datetime, now: datetime) -> pd.DataFrame:
        """Base bars that completed in (after, now]."""
        self.ensure(now)
        df = self._data.get(symbol)
        if df is None:
            return pd.DataFrame(columns=OHLC)
        lo = int(df.index.searchsorted(pd.Timestamp(after) - pd.Timedelta(self._base_dur), side="right"))
        hi = int(df.index.searchsorted(pd.Timestamp(now) - pd.Timedelta(self._base_dur), side="right"))
        return df.iloc[lo:hi]

    def last_bar(self, symbol: str, now: datetime) -> tuple[datetime, pd.Series] | None:
        bars = self.completed(symbol, self.base_tf, now, 1)
        if bars.empty:
            return None
        return bars.index[-1].to_pydatetime() + self._base_dur, bars.iloc[-1]


def _ar1(eps: np.ndarray, phi: float, x0: float) -> np.ndarray:
    """x_t = phi*x_{t-1} + eps_t, vectorised in blocks to stay numerically stable."""
    out = np.empty_like(eps)
    block = 1000
    for s in range(0, len(eps), block):
        e = eps[s: s + block]
        k = np.arange(1, len(e) + 1)
        powers = phi ** k
        out[s: s + len(e)] = powers * (x0 + np.cumsum(e / powers))
        x0 = out[s + len(e) - 1]
    return out


class SyntheticFeed(BarStore):
    """Deterministic synthetic M5 bars with volatility clustering and trending regimes.

    Good for exercising the plumbing; strategy results on synthetic data mean nothing.
    """

    CHUNK = timedelta(days=7)

    def __init__(self, start: datetime, symbols: list[str], seed: int = 7,
                 catalog: dict[str, PaperSymbol] = CATALOG):
        super().__init__("M5")
        self._start = pd.Timestamp(start).tz_convert("UTC").floor("5min")
        self._until = self._start
        self._state: dict[str, tuple[float, float, float]] = {}
        self._rngs: dict[str, np.random.Generator] = {}
        self._catalog = catalog
        for s in symbols:
            if s not in catalog:
                continue  # unknown to the paper broker == "not offered by broker"
            self._rngs[s] = np.random.default_rng(seed + zlib.crc32(s.encode()))
            self._state[s] = (catalog[s].price, 0.0, 0.0)
            self._data[s] = pd.DataFrame(columns=OHLC, index=pd.DatetimeIndex([], tz="UTC"), dtype=float)

    def ensure(self, now: datetime) -> None:
        target = pd.Timestamp(now).tz_convert("UTC") + pd.Timedelta(days=1)
        while self._until < target:
            self._extend(self._until, self._until + self.CHUNK)
            self._until += self.CHUNK

    def _extend(self, t0: pd.Timestamp, t1: pd.Timestamp) -> None:
        n5 = int((t1 - t0) / pd.Timedelta(minutes=5))
        n1 = n5 * 5
        index = pd.date_range(t0, periods=n5, freq="5min", tz="UTC")
        for sym, rng in self._rngs.items():
            p = self._catalog[sym]
            price0, vol_x, drift_x = self._state[sym]
            sigma = p.annual_vol / np.sqrt(365 * 1440)
            tau_v, tau_d = 600.0, 240.0
            vol = _ar1(rng.normal(0, 0.45 * np.sqrt(2 / tau_v), n1), 1 - 1 / tau_v, vol_x)
            drift = _ar1(rng.normal(0, 0.12 * sigma * np.sqrt(2 / tau_d), n1), 1 - 1 / tau_d, drift_x)
            r = drift + sigma * np.exp(vol - 0.1) * rng.standard_normal(n1)
            closes1 = price0 * np.exp(np.cumsum(r))
            opens1 = np.concatenate([[price0], closes1[:-1]])
            c = closes1.reshape(n5, 5)
            o = opens1.reshape(n5, 5)
            wick = np.abs(rng.standard_normal((n5, 2))) * sigma * 0.6 * c[:, -1:].repeat(2, axis=1)
            high = np.maximum(c.max(axis=1), o[:, 0]) + wick[:, 0]
            low = np.minimum(c.min(axis=1), o[:, 0]) - wick[:, 1]
            chunk = pd.DataFrame({"open": o[:, 0], "high": high, "low": low, "close": c[:, -1]}, index=index)
            self._state[sym] = (float(closes1[-1]), float(vol[-1]), float(drift[-1]))
            existing = self._data[sym]
            self.set_bars(sym, chunk if existing.empty else pd.concat([existing, chunk]))


def load_csv_bars(path: str | Path) -> pd.DataFrame:
    """CSV with time,open,high,low,close (UTC). Validates OHLC consistency."""
    df = pd.read_csv(path)
    missing = {"time", *OHLC} - set(df.columns)
    if missing:
        raise ValueError(f"{path}: missing columns {sorted(missing)}")
    df["time"] = pd.to_datetime(df["time"], utc=True)
    df = df.sort_values("time").drop_duplicates("time").set_index("time")[OHLC].astype(float)
    if df.empty or df.isna().any().any():
        raise ValueError(f"{path}: empty or NaN OHLC data")
    bad = (df["high"] < df[["open", "close", "low"]].max(axis=1)) | (df["low"] > df[["open", "close"]].min(axis=1))
    if bad.any() or (df["low"] <= 0).any():
        raise ValueError(f"{path}: inconsistent OHLC bars")
    return df


class CsvFeed(BarStore):
    """Replays MT5-exported bars. Files: <data_dir>/<SYMBOL>*.csv, one timeframe for all files."""

    def __init__(self, data_dir: str | Path, symbols: list[str]):
        frames: dict[str, pd.DataFrame] = {}
        for sym in symbols:
            files = sorted(Path(data_dir).glob(f"{sym}*.csv")) + sorted(Path(data_dir).glob(f"{sym.lower()}*.csv"))
            if files:
                frames[sym] = load_csv_bars(files[0])
        if not frames:
            raise ValueError(f"no CSV files for {symbols} in {data_dir}")
        step = min(int(df.index.to_series().diff().median().total_seconds() // 60) for df in frames.values())
        base = next((name for name, m in tfs.MINUTES.items() if m == step), None)
        if base is None:
            raise ValueError(f"unsupported bar interval: {step} minutes")
        super().__init__(base)
        for sym, df in frames.items():
            self.set_bars(sym, df)

    def span(self) -> tuple[datetime, datetime]:
        starts = [df.index[0] for df in self._data.values()]
        ends = [df.index[-1] for df in self._data.values()]
        return max(starts).to_pydatetime(), min(ends).to_pydatetime().astimezone(timezone.utc)
