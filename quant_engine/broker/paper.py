# SPDX-License-Identifier: MIT
# Copyright (c) 2026 SA
"""Paper broker: simulates a broker account (fills, server-side SL/TP, equity) on a price feed.

Conventions (MT5-style): bars are BID prices; ask = bid + spread. Longs close at bid,
shorts close at ask. If a bar touches both SL and TP, SL is assumed first (conservative).
"""
from __future__ import annotations

import itertools
from dataclasses import dataclass, replace
from datetime import datetime

import pandas as pd

from quant_engine.broker.base import AuthError, Broker, BrokerError
from quant_engine.broker.catalog import CATALOG, FALLBACK_USD_PER, PaperSymbol
from quant_engine.broker.feeds import BarStore
from quant_engine.clock import Clock
from quant_engine.models import AccountInfo, ClosedTrade, OrderResult, Position, Side, SymbolSpec, Tick


@dataclass
class _Open:
    pos: Position
    checked_until: datetime


class PaperBroker(Broker):
    def __init__(self, clock: Clock, feed: BarStore, balance: float = 10_000.0,
                 catalog: dict[str, PaperSymbol] = CATALOG, commission_per_lot: float = 0.0,
                 fail_logins: int = 0):
        self.clock = clock
        self.feed = feed
        self.balance = balance
        self.catalog = catalog
        self.commission_per_lot = commission_per_lot
        self._fail_logins = fail_logins  # test hook: reject this many logins
        self.login_attempts = 0
        self._connected = False
        self._open: dict[int, _Open] = {}
        self._closed: dict[int, ClosedTrade] = {}
        self._tickets = itertools.count(1001)

    # -- session -------------------------------------------------------------
    def connect(self) -> None:
        self.login_attempts += 1
        if self._fail_logins > 0:
            self._fail_logins -= 1
            raise AuthError("paper broker: simulated authorization failure")
        self._connected = True

    def disconnect(self) -> None:
        self._connected = False

    def is_connected(self) -> bool:
        return self._connected

    def _require(self) -> None:
        if not self._connected:
            raise BrokerError("not connected")

    # -- market data ---------------------------------------------------------
    def symbols(self) -> list[str]:
        return [s for s in self.feed.symbols() if s in self.catalog]

    def symbol_spec(self, symbol: str) -> SymbolSpec | None:
        return self.catalog[symbol].spec if symbol in self.symbols() else None

    def tick(self, symbol: str) -> Tick | None:
        last = self.feed.last_bar(symbol, self.clock.now())
        if last is None or symbol not in self.catalog:
            return None
        t, bar = last
        bid = float(bar["close"])
        return Tick(symbol, t, bid, bid + self.catalog[symbol].spread)

    def bars(self, symbol: str, timeframe: str, count: int) -> pd.DataFrame:
        return self.feed.completed(symbol, timeframe, self.clock.now(), count)

    def _usd_per(self, ccy: str) -> float:
        if ccy == "USD":
            return 1.0
        if ccy == "JPY":
            t = self.tick("USDJPY") if "USDJPY" in self.feed.symbols() else None
            return 1.0 / t.bid if t else FALLBACK_USD_PER["JPY"]
        t = self.tick(f"{ccy}USD") if f"{ccy}USD" in self.feed.symbols() else None
        return t.bid if t else FALLBACK_USD_PER.get(ccy, 1.0)

    def calc_profit(self, symbol: str, side: Side, volume: float, open_price: float, close_price: float) -> float:
        p = self.catalog[symbol]
        return (close_price - open_price) * side.sign * volume * p.spec.contract_size * self._usd_per(p.profit_ccy)

    # -- trading -------------------------------------------------------------
    def market_order(self, symbol: str, side: Side, volume: float, sl: float, tp: float,
                     magic: int, comment: str) -> OrderResult:
        self._require()
        self._sync()
        spec = self.symbol_spec(symbol)
        tick = self.tick(symbol)
        if spec is None or tick is None:
            return OrderResult(False, message=f"unknown symbol {symbol}")
        steps = round(volume / spec.volume_step, 6)
        if volume < spec.volume_min or volume > spec.volume_max or abs(steps - round(steps)) > 1e-6:
            return OrderResult(False, message=f"invalid volume {volume}")
        price = tick.price_for(side)
        if side is Side.BUY and not (sl < tick.bid and tp > price):
            return OrderResult(False, message="invalid stops for buy")
        if side is Side.SELL and not (sl > tick.ask and tp < price):
            return OrderResult(False, message="invalid stops for sell")
        ticket = next(self._tickets)
        pos = Position(ticket, symbol, side, volume, price, self.clock.now(), sl, tp, 0.0, magic, comment[:31])
        self._open[ticket] = _Open(pos, self.clock.now())
        return OrderResult(True, ticket, price, "filled")

    def close_position(self, ticket: int, reason: str = "manual") -> OrderResult:
        self._require()
        self._sync()
        o = self._open.get(ticket)
        if o is None:
            return OrderResult(False, ticket, message="position not open")
        tick = self.tick(o.pos.symbol)
        price = tick.price_for(o.pos.side, closing=True)
        self._finalize(o.pos, price, self.clock.now(), reason)
        return OrderResult(True, ticket, price, "closed")

    def modify_position(self, ticket: int, sl: float, tp: float) -> OrderResult:
        self._require()
        self._sync()
        o = self._open.get(ticket)
        if o is None:
            return OrderResult(False, ticket, message="position not open")
        tick = self.tick(o.pos.symbol)
        exit_px = tick.price_for(o.pos.side, closing=True)
        s = o.pos.side.sign
        if s * (exit_px - sl) <= 0:
            return OrderResult(False, ticket, message="stop on the wrong side of price")
        if tp and s * (tp - exit_px) <= 0:
            return OrderResult(False, ticket, message="take-profit on the wrong side of price")
        o.pos = replace(o.pos, sl=sl, tp=tp)
        return OrderResult(True, ticket, exit_px, "modified")

    def positions(self, magic: int | None = None) -> list[Position]:
        self._require()
        self._sync()
        out = []
        for o in self._open.values():
            if magic is not None and o.pos.magic != magic:
                continue
            tick = self.tick(o.pos.symbol)
            exit_px = tick.price_for(o.pos.side, closing=True)
            profit = self.calc_profit(o.pos.symbol, o.pos.side, o.pos.volume, o.pos.open_price, exit_px)
            out.append(replace(o.pos, profit=profit))
        return out

    def closed_trade(self, ticket: int) -> ClosedTrade | None:
        self._sync()
        return self._closed.get(ticket)

    def account(self) -> AccountInfo:
        self._require()
        floating = sum(p.profit for p in self.positions())
        return AccountInfo(1, self.balance, self.balance + floating, "USD", True, 100)

    # -- internals -----------------------------------------------------------
    def _finalize(self, pos: Position, price: float, when: datetime, reason: str) -> None:
        profit = self.calc_profit(pos.symbol, pos.side, pos.volume, pos.open_price, price)
        profit -= self.commission_per_lot * pos.volume
        self.balance += profit
        del self._open[pos.ticket]
        self._closed[pos.ticket] = ClosedTrade(pos.ticket, pos.symbol, pos.side, pos.volume, pos.open_price,
                                               price, pos.open_time, when, profit, reason)

    def _sync(self) -> None:
        """Apply server-side SL/TP to bars that completed since the last check."""
        now = self.clock.now()
        for o in list(self._open.values()):
            pos = o.pos
            spread = self.catalog[pos.symbol].spread
            bars = self.feed.base_between(pos.symbol, o.checked_until, now)
            for t, bar in bars.iterrows():
                # Prices at which the position would close: bid for longs, ask for shorts.
                adj = 0.0 if pos.side is Side.BUY else spread
                op, hi, lo = bar["open"] + adj, bar["high"] + adj, bar["low"] + adj
                if pos.side is Side.BUY:
                    sl_hit, tp_hit = lo <= pos.sl, bool(pos.tp) and hi >= pos.tp
                    sl_px = min(op, pos.sl)
                else:
                    sl_hit, tp_hit = hi >= pos.sl, bool(pos.tp) and lo <= pos.tp
                    sl_px = max(op, pos.sl)
                if sl_hit or tp_hit:
                    when = t.to_pydatetime()
                    self._finalize(pos, sl_px if sl_hit else pos.tp, when, "sl" if sl_hit else "tp")
                    break
            else:
                o.checked_until = now
