# SPDX-License-Identifier: MIT
# Copyright (c) 2026 SA
"""Learns which strategies work per asset class and re-weights them over time.

Each closed trade is scored in R-multiples (P&L / money risked). A strategy's weight is
1 + shrink * EWMA(R), where shrink = n / (n + prior) so a few lucky trades don't dominate.
EWMA(R) decays toward 0 with a half-life, so a strategy that was switched off by bad results
gradually gets another chance (exploration) instead of being banned forever.
"""
from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path


@dataclass
class StrategyStats:
    trades: int = 0
    wins: int = 0
    total_r: float = 0.0
    ewma_r: float = 0.0
    total_pnl: float = 0.0
    updated: str = ""

    @property
    def win_rate(self) -> float:
        return self.wins / self.trades if self.trades else 0.0

    @property
    def avg_r(self) -> float:
        return self.total_r / self.trades if self.trades else 0.0


class StrategyTracker:
    def __init__(self, path: str | Path | None, alpha: float = 0.15, prior_trades: int = 10,
                 half_life_days: float = 14.0, min_weight: float = 0.3, max_weight: float = 1.5):
        self.path = Path(path) if path else None
        self.alpha, self.prior, self.half_life = alpha, prior_trades, half_life_days
        self.min_w, self.max_w = min_weight, max_weight
        self.stats: dict[str, StrategyStats] = {}
        if self.path and self.path.exists():
            raw = json.loads(self.path.read_text())
            self.stats = {k: StrategyStats(**v) for k, v in raw.items()}

    @staticmethod
    def key(asset_class: str, strategy: str) -> str:
        return f"{asset_class}/{strategy}"

    def record(self, asset_class: str, strategy: str, r_multiple: float, pnl: float, when: datetime) -> None:
        st = self.stats.setdefault(self.key(asset_class, strategy), StrategyStats())
        decayed = self._decayed_ewma(st, when)
        st.trades += 1
        st.wins += int(pnl > 0)
        st.total_r += r_multiple
        st.total_pnl += pnl
        st.ewma_r = (1 - self.alpha) * decayed + self.alpha * r_multiple
        st.updated = when.astimezone(timezone.utc).isoformat()
        self.save()

    def _decayed_ewma(self, st: StrategyStats, now: datetime) -> float:
        if not st.updated:
            return st.ewma_r
        days = (now - datetime.fromisoformat(st.updated)).total_seconds() / 86400
        return st.ewma_r * 0.5 ** (max(days, 0.0) / self.half_life)

    def weight(self, asset_class: str, strategy: str, now: datetime) -> float:
        st = self.stats.get(self.key(asset_class, strategy))
        if st is None or st.trades == 0:
            return 1.0
        shrink = st.trades / (st.trades + self.prior)
        w = 1.0 + shrink * self._decayed_ewma(st, now)
        return min(self.max_w, max(self.min_w, w))

    def save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        with os.fdopen(fd, "w") as f:
            json.dump({k: asdict(v) for k, v in self.stats.items()}, f, indent=2, sort_keys=True)
        os.replace(tmp, self.path)
