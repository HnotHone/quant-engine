# SPDX-License-Identifier: MIT
# Copyright (c) 2026 SA
"""Illustrative symbol specs for the paper broker. NOT broker quotes: verify against MT5."""
from __future__ import annotations

from dataclasses import dataclass

from quant_engine.models import SymbolSpec


@dataclass(frozen=True)
class PaperSymbol:
    spec: SymbolSpec
    price: float  # starting price for synthetic data
    annual_vol: float
    spread: float  # full bid/ask spread, price units
    profit_ccy: str = "USD"  # currency P&L is denominated in


def _s(name, digits, cs, price, vol, spread, ccy="USD", desc=""):
    spec = SymbolSpec(name, digits, 10.0 ** -digits, cs, 0.01, 100.0, 0.01, True, desc)
    return PaperSymbol(spec, price, vol, spread, ccy)


CATALOG: dict[str, PaperSymbol] = {p.spec.name: p for p in [
    _s("XAUUSD", 2, 100, 2650, 0.15, 0.25, desc="Gold"),
    _s("XAGUSD", 3, 5000, 31.0, 0.25, 0.03, desc="Silver"),
    _s("EURUSD", 5, 100_000, 1.05, 0.07, 0.00012),
    _s("GBPUSD", 5, 100_000, 1.27, 0.08, 0.00015),
    _s("AUDUSD", 5, 100_000, 0.64, 0.10, 0.00015),
    _s("NZDUSD", 5, 100_000, 0.58, 0.10, 0.0002),
    _s("USDJPY", 3, 100_000, 152.0, 0.09, 0.015, "JPY"),
    _s("EURJPY", 3, 100_000, 160.0, 0.10, 0.02, "JPY"),
    _s("GBPJPY", 3, 100_000, 193.0, 0.11, 0.03, "JPY"),
    _s("AUDJPY", 3, 100_000, 97.0, 0.13, 0.02, "JPY"),
    _s("NAS100", 2, 1, 21000, 0.20, 1.5, desc="Nasdaq 100 CFD"),
    _s("US30", 2, 1, 43000, 0.15, 2.5, desc="Dow 30 CFD"),
    _s("SPX500", 2, 1, 6000, 0.16, 0.5, desc="S&P 500 CFD"),
    _s("GER30", 2, 1, 20000, 0.17, 1.5, "EUR", desc="DAX CFD"),
    _s("BTCUSD", 2, 1, 100_000, 0.55, 20.0),
    _s("ETHUSD", 2, 1, 3800, 0.70, 2.0),
    _s("SOLUSD", 3, 1, 220, 0.90, 0.15),
    _s("XRPUSD", 5, 1, 2.3, 0.95, 0.003),
]}

# Fallback FX rates for converting P&L to USD when the cross is not in the feed.
FALLBACK_USD_PER = {"USD": 1.0, "JPY": 1 / 150.0, "EUR": 1.05}
