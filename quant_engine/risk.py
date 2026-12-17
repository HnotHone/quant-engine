# SPDX-License-Identifier: MIT
# Copyright (c) 2026 SA
"""Risk rules: TLL (per trade), HLL + REWARD (per bot per hour), DLL (account per day), sizing."""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Protocol

from quant_engine.broker.base import Broker
from quant_engine.models import Side, SymbolSpec
from quant_engine.rules import RiskRules


BUDGET_EXHAUSTED_PCT = 5.0


@dataclass(frozen=True)
class HourlyBudget:
    """Money amounts for one bot in one hour, fixed from equity at the start of the hour."""

    tll: float
    hll: float
    reward: float

    @classmethod
    def from_rules(cls, rules: RiskRules, hour_start_equity: float) -> "HourlyBudget":
        e = hour_start_equity
        return cls(e * rules.tll_pct / 100, e * rules.hll_pct / 100, e * rules.reward_pct / 100)

    def status(self, hour_pnl: float) -> str:
        """'target' | 'hll' | 'ok' for the pool's mark-to-market P&L this hour.

        Trades are sized to fit the HLL left, so losses approach -HLL without crossing it; the hour
        counts as HLL once less than BUDGET_EXHAUSTED_PCT % of it is left.
        """
        if hour_pnl >= self.reward:
            return "target"
        if hour_pnl <= -self.hll * (1 - BUDGET_EXHAUSTED_PCT / 100):
            return "hll"
        return "ok"

    def trade_risk_allowed(self, realized: float, open_risk: float) -> float:
        """Money a new trade may risk: min(TLL, what is left of HLL after losses + risk already open)."""
        remaining = self.hll + min(realized, 0.0) - open_risk
        return max(0.0, min(self.tll, remaining))


class PoolMember(Protocol):
    realized: float

    def hour_pnl(self) -> float: ...

    def open_risk(self) -> float: ...


class HourRiskPool:
    """HLL + REWARD budget for one hour, shared by its member bots.

    risk_scope=per_asset -> one pool per asset-class bot; risk_scope=account -> one pool for all.
    """

    def __init__(self, name: str, budget: HourlyBudget):
        self.name, self.budget = name, budget
        self.members: list[PoolMember] = []

    def join(self, member: PoolMember) -> None:
        self.members.append(member)

    def pnl(self) -> float:
        return sum(m.hour_pnl() for m in self.members)

    def status(self) -> str:
        return self.budget.status(self.pnl())

    def risk_allowed(self, tll: float) -> float:
        """What a new trade may risk: min(its TLL, the pool's HLL left after losses and open risk)."""
        realized = sum(m.realized for m in self.members)
        open_risk = sum(m.open_risk() for m in self.members)
        return max(0.0, min(tll, self.budget.hll + min(realized, 0.0) - open_risk))


@dataclass
class DailyGuard:
    """Daily loss limit. New trades are sized to fit the remaining daily budget, so equity
    approaches the floor without crossing it; the day is halted once less than
    `exhausted_pct` % of the DLL budget is left (or the floor is breached by slippage/gaps)."""

    start_equity: float
    dll_pct: float
    halted: bool = False
    exhausted_pct: float = BUDGET_EXHAUSTED_PCT

    @property
    def floor(self) -> float:
        return self.start_equity * (1 - self.dll_pct / 100)

    def check(self, equity: float) -> bool:
        """True (and latches halted) once the daily loss budget is used up."""
        budget = self.start_equity - self.floor
        if equity <= self.floor + budget * self.exhausted_pct / 100:
            self.halted = True
        return self.halted

    def remaining(self, equity: float) -> float:
        return max(0.0, equity - self.floor)


def position_size(broker: Broker, spec: SymbolSpec, side: Side, entry: float, stop: float, risk_money: float) -> float:
    """Largest volume (rounded DOWN to the lot step) whose stop-out loss <= risk_money. 0 = can't trade."""
    if risk_money <= 0 or entry == stop:
        return 0.0
    loss_per_lot = abs(broker.calc_profit(spec.name, side, 1.0, entry, stop))
    if not loss_per_lot > 0:
        return 0.0
    raw = risk_money / loss_per_lot
    steps = math.floor(raw / spec.volume_step + 1e-9)
    vol = min(steps * spec.volume_step, spec.volume_max)
    vol = round(vol, 8)
    return vol if vol >= spec.volume_min else 0.0
