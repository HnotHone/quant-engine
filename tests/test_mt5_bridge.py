"""End-to-end over a real TCP socket: MT5Broker -> MT5BridgeClient -> BridgeServer -> fake MetaTrader5."""
import threading
from types import SimpleNamespace as NS

import numpy as np
import pytest

from quant_engine.broker.base import AuthError, BrokerError
from quant_engine.broker.bridge_server import BridgeServer, jsonable
from quant_engine.broker.mt5 import MT5Broker
from quant_engine.broker.mt5_bridge import MT5BridgeClient
from quant_engine.models import Side
from tests.test_mt5_adapter import CREDS, FakeMT5


@pytest.fixture
def bridge():
    servers = []

    def start(fake=None, token=None):
        fake = fake or FakeMT5()
        srv = BridgeServer(fake, "127.0.0.1", 0, token)  # port 0 = any free port
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
        return fake, srv.server_address[1]

    yield start
    for s in servers:
        s.shutdown()
        s.server_close()


def test_full_round_trip_through_bridge(bridge):
    fake, port = bridge()
    broker = MT5Broker(mt5_module=MT5BridgeClient("127.0.0.1", port), server_utc_offset_hours=2)
    broker.connect(CREDS)
    assert fake.init_kwargs["password"] == "secret"  # credentials reached the terminal side
    assert broker.is_connected()
    assert broker.symbols() == ["XAUUSD.m"]
    assert broker.symbol_spec("XAUUSD.m").contract_size == 100.0
    assert broker.tick("XAUUSD.m").ask == 2000.3
    bars = broker.bars("XAUUSD.m", "M5", 10)
    assert list(bars.columns) == ["open", "high", "low", "close"] and bars.index[0].timestamp() == 1_765_000_000
    res = broker.market_order("XAUUSD.m", Side.BUY, 0.1, 1990, 2020, 7, "qe:test")
    assert res.ok and res.ticket == 555 and fake.sent[-1]["type_filling"] == fake.ORDER_FILLING_IOC
    assert broker.positions(magic=7)[0].profit == -3.0
    assert broker.closed_trade(555).reason == "sl"
    assert broker.modify_position(555, 2001, 0).ok


def test_auth_failure_crosses_the_bridge(bridge):
    _, port = bridge(FakeMT5(init_ok=False))
    broker = MT5Broker(mt5_module=MT5BridgeClient("127.0.0.1", port), server_utc_offset_hours=0)
    with pytest.raises(AuthError):
        broker.connect(CREDS)


def test_only_whitelisted_functions(bridge):
    _, port = bridge()
    client = MT5BridgeClient("127.0.0.1", port)
    with pytest.raises(BrokerError, match="not allowed"):
        client._call("__import__", "os")  # raw request, bypassing client-side checks
    with pytest.raises(BrokerError, match="not allowed"):
        client.eval("1+1")
    with pytest.raises(AttributeError):
        client.__class__.__getattr__(client, "_secret")  # private names never go remote


def test_token_is_enforced(bridge):
    _, port = bridge(token="s3cret")
    with pytest.raises(BrokerError, match="refused"):
        MT5BridgeClient("127.0.0.1", port, token="wrong").version()
    assert MT5BridgeClient("127.0.0.1", port, token="s3cret").TRADE_RETCODE_DONE == 10009


def test_server_refuses_public_interface_without_token():
    with pytest.raises(ValueError):
        BridgeServer(FakeMT5(), "0.0.0.0", 0, None)


def test_bridge_down_is_a_broker_error_not_a_crash():
    broker = MT5Broker(mt5_module=MT5BridgeClient("127.0.0.1", 1), server_utc_offset_hours=0)  # nothing listens
    assert not broker.is_connected()
    with pytest.raises(BrokerError, match="not reachable"):
        broker.connect(CREDS)


def test_jsonable_handles_mt5_shapes():
    from collections import namedtuple
    Acc = namedtuple("AccountInfo", "login balance")
    rates = np.array([(1, 2.5)], dtype=[("time", "i8"), ("close", "f8")])
    out = jsonable({"a": Acc(1, 2.0), "r": rates, "s": np.float64(1.5), "t": (NS(x=1),)})
    assert out == {"a": {"__obj__": "AccountInfo", "login": 1, "balance": 2.0},
                   "r": [{"time": 1, "close": 2.5}], "s": 1.5, "t": [{"__obj__": "SimpleNamespace", "x": 1}]}
