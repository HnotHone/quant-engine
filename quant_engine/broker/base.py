# SPDX-License-Identifier: MIT
# Copyright (c) 2026 SA
"""Broker interface. Engine, bots and strategies only ever talk to this."""
from __future__ import annotations

from abc import ABC, abstractmethod

import pandas as pd

from quant_engine.models import AccountInfo, ClosedTrade, OrderResult, Position, Side, SymbolSpec, Tick


class BrokerError(RuntimeError):
    pass


class AuthError(BrokerError):
    pass


class Broker(ABC):
    @abstractmethod
    def connect(self) -> None:
        """Open the session. Raises AuthError on a refused login, BrokerError on other failures."""

    @abstractmethod
    def disconnect(self) -> None: ...

    @abstractmethod
    def is_connected(self) -> bool: ...

    @abstractmethod
    def account(self) -> AccountInfo: ...

    @abstractmethod
    def symbols(self) -> list[str]:
        """All symbol names the broker offers."""

    @abstractmethod
    def symbol_spec(self, symbol: str) -> SymbolSpec | None: ...

    @abstractmethod
    def tick(self, symbol: str) -> Tick | None: ...

    @abstractmethod
    def bars(self, symbol: str, timeframe: str, count: int) -> pd.DataFrame:
        """Last `count` COMPLETED bars: DatetimeIndex (UTC bar open) + open/high/low/close."""

    @abstractmethod
    def calc_profit(self, symbol: str, side: Side, volume: float, open_price: float, close_price: float) -> float:
        """P&L in account currency for a hypothetical trade."""

    @abstractmethod
    def market_order(self, symbol: str, side: Side, volume: float, sl: float, tp: float,
                     magic: int, comment: str) -> OrderResult: ...

    @abstractmethod
    def close_position(self, ticket: int, reason: str = "manual") -> OrderResult: ...

    @abstractmethod
    def modify_position(self, ticket: int, sl: float, tp: float) -> OrderResult:
        """Change SL/TP of an open position. tp=0 removes the take-profit."""

    @abstractmethod
    def positions(self, magic: int | None = None) -> list[Position]: ...

    @abstractmethod
    def closed_trade(self, ticket: int) -> ClosedTrade | None:
        """Final result of a position that is no longer open (None if unknown / still open)."""
