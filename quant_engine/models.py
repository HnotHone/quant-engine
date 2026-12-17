# SPDX-License-Identifier: MIT
# Copyright (c) 2026 SA
"""Core value objects shared by every module (broker-agnostic)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum


class Side(str, Enum):
    BUY = "buy"
    SELL = "sell"

    @property
    def sign(self) -> int:
        return 1 if self is Side.BUY else -1

    @property
    def opposite(self) -> "Side":
        return Side.SELL if self is Side.BUY else Side.BUY


@dataclass(frozen=True)
class SymbolSpec:
    """Broker contract specification for one tradable symbol."""

    name: str
    digits: int
    point: float
    contract_size: float
    volume_min: float
    volume_max: float
    volume_step: float
    trade_allowed: bool = True
    description: str = ""


@dataclass(frozen=True)
class Tick:
    symbol: str
    time: datetime
    bid: float
    ask: float

    @property
    def spread(self) -> float:
        return self.ask - self.bid

    @property
    def mid(self) -> float:
        return (self.ask + self.bid) / 2

    def price_for(self, side: Side, closing: bool = False) -> float:
        """Fill price: buys pay the ask, sells hit the bid (reversed when closing)."""
        buying = (side is Side.BUY) != closing
        return self.ask if buying else self.bid


@dataclass
class Position:
    ticket: int
    symbol: str
    side: Side
    volume: float
    open_price: float
    open_time: datetime
    sl: float
    tp: float
    profit: float = 0.0  # floating P&L in account currency
    magic: int = 0
    comment: str = ""


@dataclass(frozen=True)
class ClosedTrade:
    ticket: int
    symbol: str
    side: Side
    volume: float
    open_price: float
    close_price: float
    open_time: datetime
    close_time: datetime
    profit: float  # net, account currency (incl. commission/swap where known)
    reason: str  # sl | tp | manual | tll | hll | target | window_end | daily_limit ...


@dataclass(frozen=True)
class AccountInfo:
    login: int
    balance: float
    equity: float
    currency: str
    is_demo: bool
    leverage: int = 0


@dataclass(frozen=True)
class OrderResult:
    ok: bool
    ticket: int = 0
    price: float = 0.0
    message: str = ""
