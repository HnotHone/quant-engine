# SPDX-License-Identifier: MIT
# Copyright (c) 2026 SA
"""Append-only CSV ledgers: every closed trade and every finished hourly bot run."""
from __future__ import annotations

import csv
from dataclasses import asdict, dataclass, fields
from pathlib import Path


@dataclass(frozen=True)
class TradeRecord:
    trading_day: str
    hour: str  # local window label, e.g. "19:00"
    asset_class: str
    symbol: str
    strategy: str
    side: str
    volume: float
    entry: float
    exit: float
    stop: float
    target: float
    open_time: str
    close_time: str
    risk_money: float
    pnl: float
    r_multiple: float
    reason: str
    ticket: int
    hours_carried: int = 0


@dataclass(frozen=True)
class HourRecord:
    trading_day: str
    hour: str
    asset_class: str
    start_equity: float
    pnl: float  # mark-to-market: realized_pnl + carried_value
    realized_pnl: float  # this hour's share of trades closed in this hour
    carried_value: float  # floating P&L of winners handed to the next hour
    carried: int  # number of positions handed to the next hour
    roi_pct: float
    trades: int
    wins: int
    status: str  # target | hll | window_end | daily_limit | ...
    risk_pool: str = ""  # asset class name (per_asset) or "ACCOUNT"


class Ledger:
    def __init__(self, directory: str | Path):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.trades_path = self.dir / "trades.csv"
        self.hours_path = self.dir / "hours.csv"

    @staticmethod
    def _append(path: Path, record) -> None:
        names = [f.name for f in fields(record)]
        new = not path.exists()
        with path.open("a", newline="") as f:
            w = csv.DictWriter(f, fieldnames=names)
            if new:
                w.writeheader()
            w.writerow(asdict(record))

    def add_trade(self, rec: TradeRecord) -> None:
        self._append(self.trades_path, rec)

    def add_hour(self, rec: HourRecord) -> None:
        self._append(self.hours_path, rec)
