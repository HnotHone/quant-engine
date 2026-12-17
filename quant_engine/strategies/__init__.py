# SPDX-License-Identifier: MIT
# Copyright (c) 2026 SA
"""Strategy registry. Add a new strategy by subclassing Strategy and listing it here."""
from __future__ import annotations

from quant_engine.strategies.base import REQUIRED_BARS, MarketContext, Signal, Strategy
from quant_engine.strategies.price_action import OrderBlockRetest, SRBreakRetest
from quant_engine.strategies.quant import DonchianBreakout, HourOpeningRange, ZScoreReversion
from quant_engine.strategies.trend import MAPullback, MASpreadMomentum, MTFConfluence

ALL_STRATEGIES: tuple[type[Strategy], ...] = (
    MAPullback,
    MTFConfluence,
    MASpreadMomentum,
    OrderBlockRetest,
    SRBreakRetest,
    DonchianBreakout,
    ZScoreReversion,
    HourOpeningRange,
)


def build_strategies(names: list[str] | None = None) -> list[Strategy]:
    by_name = {cls.name: cls for cls in ALL_STRATEGIES}
    if names is None:
        return [cls() for cls in ALL_STRATEGIES]
    unknown = set(names) - set(by_name)
    if unknown:
        raise ValueError(f"unknown strategies: {sorted(unknown)}; available: {sorted(by_name)}")
    return [by_name[n]() for n in names]


__all__ = ["ALL_STRATEGIES", "REQUIRED_BARS", "MarketContext", "Signal", "Strategy", "build_strategies"]
