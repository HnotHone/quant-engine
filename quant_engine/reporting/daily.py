# SPDX-License-Identifier: MIT
# Copyright (c) 2026 SA
"""End-of-day report: P&L and ROI by asset class and hour, plus per-strategy stats."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pandas as pd


@dataclass
class DailyReport:
    trading_day: str
    by_hour: pd.DataFrame  # rows = hour, cols = asset class, values = mark-to-market hour P&L
    by_asset: pd.DataFrame
    by_strategy: pd.DataFrame
    trades: pd.DataFrame
    start_equity: float | None
    end_equity: float | None

    def to_markdown(self) -> str:
        lines = [f"# Daily report — trading day {self.trading_day}", ""]
        if self.start_equity is not None and self.end_equity is not None:
            chg = self.end_equity - self.start_equity
            pct = 100 * chg / self.start_equity if self.start_equity else 0.0
            lines += [f"Equity {self.start_equity:,.2f} -> {self.end_equity:,.2f} ({chg:+,.2f}, {pct:+.2f}%)", ""]
        for title, df in (("By asset class", self.by_asset), ("P&L by hour x asset class", self.by_hour),
                          ("By strategy", self.by_strategy)):
            lines += [f"## {title}", "", _md(df), ""]
        return "\n".join(lines)

    def write(self, out_dir: str | Path) -> Path:
        out = Path(out_dir) / self.trading_day
        out.mkdir(parents=True, exist_ok=True)
        (out / "report.md").write_text(self.to_markdown())
        self.by_hour.to_csv(out / "pnl_by_hour.csv")
        self.by_asset.to_csv(out / "by_asset.csv")
        self.by_strategy.to_csv(out / "by_strategy.csv")
        self.trades.to_csv(out / "trades.csv", index=False)
        return out


def _md(df: pd.DataFrame) -> str:
    if df.empty:
        return "_no data_"
    d = df.reset_index()
    cols = [str(c) for c in d.columns]
    rows = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for _, r in d.iterrows():
        rows.append("| " + " | ".join(f"{v:,.2f}" if isinstance(v, float) else str(v) for v in r) + " |")
    return "\n".join(rows)


def build_daily_report(ledger_dir: str | Path, trading_day: str, start_equity: float | None = None,
                       end_equity: float | None = None) -> DailyReport:
    ledger_dir = Path(ledger_dir)
    trades = pd.read_csv(ledger_dir / "trades.csv") if (ledger_dir / "trades.csv").exists() else pd.DataFrame()
    hours = pd.read_csv(ledger_dir / "hours.csv") if (ledger_dir / "hours.csv").exists() else pd.DataFrame()
    if not trades.empty:
        trades = trades[trades["trading_day"].astype(str) == trading_day]
    if not hours.empty:
        hours = hours[hours["trading_day"].astype(str) == trading_day]

    if hours.empty:
        by_hour = pd.DataFrame()
        by_asset = pd.DataFrame()
    else:
        by_hour = hours.pivot_table(index="hour", columns="asset_class", values="pnl", aggfunc="sum", fill_value=0.0)
        by_hour = by_hour.reindex(list(dict.fromkeys(hours["hour"])))  # session order, not text order
        by_hour["TOTAL"] = by_hour.sum(axis=1)
        by_asset = hours.groupby("asset_class").agg(
            pnl=("pnl", "sum"), trades=("trades", "sum"), wins=("wins", "sum"),
            carried=("carried", "sum"),
            hours_run=("hour", "count"),
            target_hours=("status", lambda s: int((s == "target").sum())),
            hll_hours=("status", lambda s: int((s == "hll").sum())),
            positive_hours=("pnl", lambda s: int((s > 0).sum())),
        )
        by_asset["win_rate"] = (by_asset["wins"] / by_asset["trades"].where(by_asset["trades"] > 0)).fillna(0.0)

    if trades.empty:
        by_strategy = pd.DataFrame()
    else:
        by_strategy = trades.groupby(["asset_class", "strategy"]).agg(
            trades=("pnl", "size"), pnl=("pnl", "sum"), avg_r=("r_multiple", "mean"),
            win_rate=("pnl", lambda s: float((s > 0).mean())),
        )
    return DailyReport(trading_day, by_hour, by_asset, by_strategy, trades, start_equity, end_equity)
