"""Client side of the MT5 bridge: a drop-in stand-in for the `MetaTrader5` module.

    from quant_engine.broker.mt5 import MT5Broker
    from quant_engine.broker.mt5_bridge import MT5BridgeClient
    broker = MT5Broker(mt5_module=MT5BridgeClient("127.0.0.1", 18812))

Every `client.some_function(*args, **kwargs)` is sent to `bridge_server.py`, which calls the real
`MetaTrader5.some_function` next to the terminal. MT5 structs come back as attribute objects and
rate arrays as lists of row dicts, so MT5Broker works unchanged.
"""
from __future__ import annotations

import json
import logging
import socket
from types import SimpleNamespace

from quant_engine.broker.base import BrokerError
log = logging.getLogger("qe.mt5bridge")

def _decode(x):
    if isinstance(x, dict):
        if "__obj__" in x:
            return SimpleNamespace(**{k: _decode(v) for k, v in x.items() if k != "__obj__"})
        return {k: _decode(v) for k, v in x.items()}
    if isinstance(x, list):
        return [_decode(v) for v in x]
    return x

class MT5BridgeClient:
    def __init__(self, host: str = "127.0.0.1", port: int = 18812, token: str | None = None,
                 timeout: float = 120.0):
        self.host, self.port, self.token, self.timeout = host, port, token, timeout
        self._sock: socket.socket | None = None
        self._file = None
        self._constants_loaded = False  # connect lazily: the bridge may come up after the engine

    def _load_constants(self) -> None:
        if not self._constants_loaded:
            for name, value in self._call("__constants__").items():
                setattr(self, name, value)
            self._constants_loaded = True

    def _connect(self) -> None:
        try:
            self._sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        except OSError as exc:
            raise BrokerError(f"MT5 bridge not reachable at {self.host}:{self.port} ({exc}). "
                              f"Is bridge_server.py running next to the MT5 terminal?") from exc
        self._file = self._sock.makefile("rwb")
        hello = self._roundtrip({"token": self.token or ""})
        if not hello.get("ok"):
            self.close()
            raise BrokerError(f"MT5 bridge refused the connection: {hello.get('error')}")
        log.info("connected to MT5 bridge %s:%d (protocol %s)", self.host, self.port, hello["result"].get("protocol"))

    def _roundtrip(self, payload: dict) -> dict:
        self._file.write((json.dumps(payload) + "\n").encode())
        self._file.flush()
        line = self._file.readline()
        if not line:
            raise ConnectionError("bridge closed the connection")
        return json.loads(line)

    def _call(self, fn: str, *args, **kwargs):
        payload = {"fn": fn, "args": list(args), "kwargs": kwargs}
        for attempt in (1, 2):  # one transparent reconnect (e.g. bridge restarted)
            try:
                if self._file is None:
                    self._connect()
                resp = self._roundtrip(payload)
                break
            except (OSError, ConnectionError, ValueError) as exc:
                self.close()
                if attempt == 2:
                    raise BrokerError(f"MT5 bridge call {fn} failed: {exc}") from exc
        if not resp.get("ok"):
            raise BrokerError(f"MT5 bridge: {fn} -> {resp.get('error')}")
        return _decode(resp.get("result"))

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)
        if name.isupper():  # MT5 constant, e.g. TIMEFRAME_M5 / TRADE_RETCODE_DONE
            if not self._constants_loaded:
                self._load_constants()
                return getattr(self, name)
            raise AttributeError(f"MT5 has no constant {name}")
        return lambda *args, **kwargs: self._call(name, *args, **kwargs)

    def close(self) -> None:
        for obj in (self._file, self._sock):
            try:
                if obj is not None:
                    obj.close()
            except OSError:
                pass
        self._file = self._sock = None
