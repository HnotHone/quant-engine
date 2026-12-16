"""MetaTrader 5 broker.

Talks to the `MetaTrader5` Python package directly (Windows, next to the terminal) or, through
`MT5BridgeClient`, to a bridge server running next to the terminal (macOS/Linux via Wine).

Notes
-----
* MT5 bar/tick times are in *server* time. We convert to UTC with ``server_utc_offset_hours``
  (auto-detected at connect from the newest tick when not given).
* All calls are made from one thread (the engine is single-threaded by design).
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import pandas as pd

from quant_engine.broker.base import AuthError, Broker, BrokerError, Credentials
from quant_engine.models import AccountInfo, ClosedTrade, OrderResult, Position, Side, SymbolSpec, Tick

log = logging.getLogger("qe.mt5")

# MT5 deal reasons -> our close reasons
_DEAL_REASON = {3: "client", 4: "sl", 5: "tp", 6: "stop_out"}


class MT5Broker(Broker):
    def __init__(self, mt5_module=None, server_utc_offset_hours: float | None = None, deviation_points: int = 20):
        if mt5_module is None:
            try:
                import MetaTrader5 as mt5_module  # type: ignore
            except ImportError as exc:  # pragma: no cover - platform dependent
                raise BrokerError("MetaTrader5 package not installed (Windows only: pip install MetaTrader5)") from exc
        self.mt5 = mt5_module
        self._offset = timedelta(hours=server_utc_offset_hours) if server_utc_offset_hours is not None else None
        self.deviation = deviation_points
        self._connected = False
        self._tf_map: dict | None = None

    @property
    def _tf(self) -> dict:
        if self._tf_map is None:  # lazy: a bridged module only knows its constants once connected
            self._tf_map = {n: getattr(self.mt5, f"TIMEFRAME_{n}") for n in ("M1", "M5", "M15", "M30", "H1", "H4", "D1", "W1")}
        return self._tf_map

    # -- session -------------------------------------------------------------
    def connect(self, credentials: Credentials | None) -> None:
        if credentials is None:
            raise AuthError("MT5 needs credentials")
        kwargs = dict(login=credentials.login, password=credentials.password, server=credentials.server, timeout=30_000)
        if credentials.terminal_path:
            kwargs["path"] = credentials.terminal_path
        if not self.mt5.initialize(**kwargs):
            code, msg = self.mt5.last_error()
            self.mt5.shutdown()
            # -6 = authorization failed; anything else is terminal/network trouble
            if code == -6 or "auth" in str(msg).lower():
                raise AuthError(f"MT5 authorization failed ({code}): {msg}")
            raise BrokerError(f"MT5 initialize failed ({code}): {msg}")
        info = self.mt5.terminal_info()
        if info is not None and not getattr(info, "trade_allowed", True):
            log.warning("AutoTrading is disabled in the MT5 terminal; orders will be rejected")
        self._connected = True
        if self._offset is None:
            self._offset = self._detect_offset()

    def _detect_offset(self) -> timedelta:
        newest = None
        for name in (self.symbols() or [])[:50]:
            t = self.mt5.symbol_info_tick(name)
            if t is not None and t.time:
                newest = max(newest or 0, t.time)
        if not newest:
            log.warning("could not detect MT5 server time offset; assuming UTC")
            return timedelta(0)
        diff_h = round((newest - datetime.now(timezone.utc).timestamp()) / 3600)
        log.info("MT5 server time offset detected: UTC%+d", diff_h)
        return timedelta(hours=diff_h)

    def disconnect(self) -> None:
        self.mt5.shutdown()
        self._connected = False

    def is_connected(self) -> bool:
        if not self._connected:
            return False
        try:
            info = self.mt5.terminal_info()
        except Exception:  # bridge down, terminal gone, ...
            self._connected = False
            return False
        return info is not None and getattr(info, "connected", True)

    def _utc(self, server_ts: float) -> datetime:
        return datetime.fromtimestamp(server_ts, timezone.utc) - (self._offset or timedelta(0))

    # -- account / symbols ---------------------------------------------------
    def account(self) -> AccountInfo:
        a = self.mt5.account_info()
        if a is None:
            raise BrokerError(f"account_info failed: {self.mt5.last_error()}")
        return AccountInfo(a.login, a.balance, a.equity, a.currency,
                           a.trade_mode == self.mt5.ACCOUNT_TRADE_MODE_DEMO, a.leverage)

    def symbols(self) -> list[str]:
        names = getattr(self.mt5, "symbol_names", None)  # bridge fast path: names only, not full structs
        if callable(names):
            return list(names())
        return [s.name for s in (self.mt5.symbols_get() or [])]

    def symbol_spec(self, symbol: str) -> SymbolSpec | None:
        info = self.mt5.symbol_info(symbol)
        if info is None:
            return None
        if not info.visible:
            self.mt5.symbol_select(symbol, True)
        allowed = info.trade_mode == self.mt5.SYMBOL_TRADE_MODE_FULL
        return SymbolSpec(info.name, info.digits, info.point, info.trade_contract_size, info.volume_min,
                          info.volume_max, info.volume_step, allowed, info.description)

    def tick(self, symbol: str) -> Tick | None:
        t = self.mt5.symbol_info_tick(symbol)
        if t is None or not t.bid or not t.ask:
            return None
        return Tick(symbol, self._utc(t.time), t.bid, t.ask)

    def bars(self, symbol: str, timeframe: str, count: int) -> pd.DataFrame:
        # start_pos=1 skips the bar that is still forming -> completed bars only
        rates = self.mt5.copy_rates_from_pos(symbol, self._tf[timeframe], 1, count)
        if rates is None or len(rates) == 0:
            return pd.DataFrame(columns=["open", "high", "low", "close"])
        df = pd.DataFrame(rates)
        idx = pd.to_datetime(df["time"], unit="s", utc=True) - pd.Timedelta(self._offset or timedelta(0))
        return df[["open", "high", "low", "close"]].set_index(pd.DatetimeIndex(idx, name="time")).astype(float)

    def calc_profit(self, symbol: str, side: Side, volume: float, open_price: float, close_price: float) -> float:
        kind = self.mt5.ORDER_TYPE_BUY if side is Side.BUY else self.mt5.ORDER_TYPE_SELL
        v = self.mt5.order_calc_profit(kind, symbol, volume, open_price, close_price)
        if v is None:
            raise BrokerError(f"order_calc_profit failed for {symbol}: {self.mt5.last_error()}")
        return float(v)

    # -- trading -------------------------------------------------------------
    def _filling(self, symbol: str):
        info = self.mt5.symbol_info(symbol)
        mode = getattr(info, "filling_mode", 0) if info else 0
        if mode & 1:
            return self.mt5.ORDER_FILLING_FOK
        if mode & 2:
            return self.mt5.ORDER_FILLING_IOC
        return self.mt5.ORDER_FILLING_RETURN

    def _send(self, request: dict) -> OrderResult:
        res = self.mt5.order_send(request)
        if res is None:
            return OrderResult(False, message=f"order_send failed: {self.mt5.last_error()}")
        if res.retcode != self.mt5.TRADE_RETCODE_DONE:
            return OrderResult(False, message=f"retcode {res.retcode}: {res.comment}")
        return OrderResult(True, res.order or request.get("position", 0), res.price, res.comment)

    def market_order(self, symbol: str, side: Side, volume: float, sl: float, tp: float,
                     magic: int, comment: str) -> OrderResult:
        tick = self.tick(symbol)
        if tick is None:
            return OrderResult(False, message=f"no price for {symbol}")
        spec = self.symbol_spec(symbol)
        digits = spec.digits if spec else 5
        return self._send({
            "action": self.mt5.TRADE_ACTION_DEAL,
            "symbol": symbol,
            "volume": float(volume),
            "type": self.mt5.ORDER_TYPE_BUY if side is Side.BUY else self.mt5.ORDER_TYPE_SELL,
            "price": tick.price_for(side),
            "sl": round(sl, digits),
            "tp": round(tp, digits),
            "deviation": self.deviation,
            "magic": magic,
            "comment": comment[:31],
            "type_time": self.mt5.ORDER_TIME_GTC,
            "type_filling": self._filling(symbol),
        })

    def close_position(self, ticket: int, reason: str = "manual") -> OrderResult:
        found = self.mt5.positions_get(ticket=ticket)
        if not found:
            return OrderResult(False, ticket, message="position not open")
        p = found[0]
        side = Side.BUY if p.type == self.mt5.POSITION_TYPE_BUY else Side.SELL
        tick = self.tick(p.symbol)
        if tick is None:
            return OrderResult(False, ticket, message="no price")
        return self._send({
            "action": self.mt5.TRADE_ACTION_DEAL,
            "symbol": p.symbol,
            "volume": p.volume,
            "type": self.mt5.ORDER_TYPE_SELL if side is Side.BUY else self.mt5.ORDER_TYPE_BUY,
            "position": ticket,
            "price": tick.price_for(side, closing=True),
            "deviation": self.deviation,
            "magic": p.magic,
            "comment": f"qe:{reason}"[:31],
            "type_time": self.mt5.ORDER_TIME_GTC,
            "type_filling": self._filling(p.symbol),
        })

    def modify_position(self, ticket: int, sl: float, tp: float) -> OrderResult:
        found = self.mt5.positions_get(ticket=ticket)
        if not found:
            return OrderResult(False, ticket, message="position not open")
        p = found[0]
        info = self.mt5.symbol_info(p.symbol)
        digits = info.digits if info else 5
        res = self._send({
            "action": self.mt5.TRADE_ACTION_SLTP,
            "symbol": p.symbol,
            "position": ticket,
            "sl": round(sl, digits),
            "tp": round(tp, digits) if tp else 0.0,
            "magic": p.magic,
        })
        return OrderResult(res.ok, ticket, res.price, res.message)

    def positions(self, magic: int | None = None) -> list[Position]:
        out = []
        for p in self.mt5.positions_get() or []:
            if magic is not None and p.magic != magic:
                continue
            side = Side.BUY if p.type == self.mt5.POSITION_TYPE_BUY else Side.SELL
            out.append(Position(p.ticket, p.symbol, side, p.volume, p.price_open, self._utc(p.time),
                                p.sl, p.tp, p.profit + getattr(p, "swap", 0.0), p.magic, p.comment))
        return out

    def closed_trade(self, ticket: int) -> ClosedTrade | None:
        deals = self.mt5.history_deals_get(position=ticket)
        if not deals:
            return None
        entries = [d for d in deals if d.entry == self.mt5.DEAL_ENTRY_IN]
        exits = [d for d in deals if d.entry in (self.mt5.DEAL_ENTRY_OUT, self.mt5.DEAL_ENTRY_OUT_BY)]
        if not entries or not exits:
            return None
        first, last = entries[0], exits[-1]
        net = sum(d.profit + d.commission + d.swap + getattr(d, "fee", 0.0) for d in deals)
        side = Side.BUY if first.type == self.mt5.DEAL_TYPE_BUY else Side.SELL
        return ClosedTrade(ticket, first.symbol, side, first.volume, first.price, last.price,
                           self._utc(first.time), self._utc(last.time), net, _DEAL_REASON.get(last.reason, "other"))
