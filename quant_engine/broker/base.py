"""Broker interface. Engine, bots and strategies only ever talk to this."""
from __future__ import annotations

import os
from abc import ABC, abstractmethod
from dataclasses import dataclass

import pandas as pd

from quant_engine.models import AccountInfo, ClosedTrade, OrderResult, Position, Side, SymbolSpec, Tick


class BrokerError(RuntimeError):
    pass


class AuthError(BrokerError):
    pass


@dataclass(frozen=True)
class Credentials:
    login: int
    password: str
    server: str
    terminal_path: str | None = None

    @classmethod
    def from_env(cls) -> "Credentials":
        """Reads MT5_LOGIN, MT5_PASSWORD, MT5_SERVER and optional MT5_TERMINAL_PATH."""
        missing = [k for k in ("MT5_LOGIN", "MT5_PASSWORD", "MT5_SERVER") if not os.environ.get(k)]
        if missing:
            raise AuthError(f"missing environment variables: {', '.join(missing)}")
        try:
            login = int(os.environ["MT5_LOGIN"])
        except ValueError:
            raise AuthError("MT5_LOGIN must be the numeric account number") from None
        return cls(login, os.environ["MT5_PASSWORD"], os.environ["MT5_SERVER"], os.environ.get("MT5_TERMINAL_PATH"))

    def __repr__(self) -> str:  # never leak the password into logs
        return f"Credentials(login={self.login}, server={self.server!r})"


class Broker(ABC):
    @abstractmethod
    def connect(self, credentials: Credentials | None) -> None:
        """Log in. Raises AuthError on bad credentials, BrokerError on other failures."""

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
