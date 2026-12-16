#!/usr/bin/env python
"""Quant Engine MT5 bridge server.

Runs next to the MetaTrader 5 terminal (Windows, or Windows-Python under Wine on macOS/Linux) and
exposes a WHITELIST of `MetaTrader5` functions over newline-delimited JSON on a TCP socket.
The engine connects with `--broker mt5-bridge`.

STANDALONE: depends only on the standard library + the `MetaTrader5` package, so this one file can
be copied into the Wine/Windows environment:

    python bridge_server.py                       # 127.0.0.1:18812
    python bridge_server.py --port 18812 --token-env QE_BRIDGE_TOKEN

Security:
  * only whitelisted MT5 functions can be called (no eval, no arbitrary code)
  * binds to 127.0.0.1 by default; refuses other interfaces unless a token is configured
  * request arguments are never logged (initialize/login carry the account password)
  * one client at a time (the MT5 API is not thread-safe)
"""
from __future__ import annotations

import argparse
import hmac
import json
import logging
import os
import socketserver
import sys

PROTOCOL_VERSION = 1

ALLOWED = frozenset({
    "initialize", "login", "shutdown", "version", "last_error", "account_info", "terminal_info",
    "symbols_total", "symbols_get", "symbol_info", "symbol_info_tick", "symbol_select",
    "copy_rates_from_pos", "copy_rates_from", "copy_rates_range", "copy_ticks_from", "copy_ticks_range",
    "order_calc_margin", "order_calc_profit", "order_check", "order_send",
    "positions_total", "positions_get", "orders_total", "orders_get",
    "history_orders_total", "history_orders_get", "history_deals_total", "history_deals_get",
})

log = logging.getLogger("qe.bridge")


def jsonable(x):
    """Convert MT5 results (named tuples, numpy arrays/scalars) into plain JSON types."""
    if x is None or isinstance(x, (bool, int, float, str)):
        return x
    if hasattr(x, "_asdict"):  # MT5 structs (AccountInfo, TradePosition, ...) are named tuples
        return {"__obj__": type(x).__name__, **{k: jsonable(v) for k, v in x._asdict().items()}}
    dtype = getattr(x, "dtype", None)
    if dtype is not None:  # numpy
        if getattr(x, "ndim", 0) == 0:
            return x.item()
        if dtype.names:  # structured array, e.g. copy_rates_* -> list of row dicts
            return [{n: row[n].item() for n in dtype.names} for row in x]
        return [jsonable(v) for v in x.tolist()]
    if isinstance(x, dict):
        return {str(k): jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [jsonable(v) for v in x]
    if hasattr(x, "__dict__"):
        return {"__obj__": type(x).__name__, **{k: jsonable(v) for k, v in vars(x).items() if not k.startswith("_")}}
    return str(x)


def constants(mt5) -> dict:
    return {k: getattr(mt5, k) for k in dir(mt5) if k.isupper() and isinstance(getattr(mt5, k), int)}


class _Handler(socketserver.StreamRequestHandler):
    def _send(self, payload: dict) -> None:
        self.wfile.write((json.dumps(payload) + "\n").encode())
        self.wfile.flush()

    def handle(self) -> None:
        srv: BridgeServer = self.server  # type: ignore[assignment]
        peer = self.client_address[0]
        log.info("client connected from %s", peer)
        hello = json.loads(self.rfile.readline() or b"{}")
        if srv.token and not hmac.compare_digest(str(hello.get("token", "")), srv.token):
            log.warning("rejected client %s: bad token", peer)
            self._send({"ok": False, "error": "unauthorized"})
            return
        self._send({"ok": True, "result": {"protocol": PROTOCOL_VERSION}})
        for line in self.rfile:
            try:
                req = json.loads(line)
                fn = req.get("fn", "")
                if fn == "__constants__":
                    result = constants(srv.mt5)
                elif fn == "symbol_names":
                    result = [s.name for s in (srv.mt5.symbols_get() or ())]
                elif fn in ALLOWED:
                    log.debug("call %s", fn)  # never log args: they may contain the password
                    result = jsonable(getattr(srv.mt5, fn)(*req.get("args", []), **req.get("kwargs", {})))
                else:
                    raise PermissionError(f"function {fn!r} is not allowed")
                self._send({"ok": True, "result": result})
            except Exception as exc:  # report, keep serving
                self._send({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        log.info("client %s disconnected", peer)


class BridgeServer(socketserver.TCPServer):
    allow_reuse_address = True

    def __init__(self, mt5_module, host: str = "127.0.0.1", port: int = 18812, token: str | None = None):
        if host not in ("127.0.0.1", "localhost", "::1") and not token:
            raise ValueError("refusing to listen on a non-local interface without a token")
        self.mt5, self.token = mt5_module, token
        super().__init__((host, port), _Handler)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Quant Engine MT5 bridge server")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=18812)
    ap.add_argument("--token-env", default="QE_BRIDGE_TOKEN", help="env var holding the shared token (optional)")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s | %(message)s")
    try:
        import MetaTrader5 as mt5  # noqa: N813
    except ImportError:
        log.error("MetaTrader5 package not found. In this (Windows/Wine) Python run: python -m pip install MetaTrader5")
        return 1
    token = os.environ.get(args.token_env) or None
    server = BridgeServer(mt5, args.host, args.port, token)
    log.info("MT5 bridge listening on %s:%d (MetaTrader5 %s, token %s)", args.host, args.port,
             getattr(mt5, "__version__", "?"), "on" if token else "off")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        mt5.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
