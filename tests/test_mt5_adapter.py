"""MT5 adapter tests against a fake MetaTrader5 module (the real one is Windows-only)."""
from types import SimpleNamespace as NS

import numpy as np
import pytest

from quant_engine.broker.base import AuthError, BrokerError, Credentials
from quant_engine.broker.mt5 import MT5Broker
from quant_engine.models import Side

CREDS = Credentials(123, "secret", "Demo-Server")


class FakeMT5:
    TIMEFRAME_M1, TIMEFRAME_M5, TIMEFRAME_M15, TIMEFRAME_M30 = 1, 5, 15, 30
    TIMEFRAME_H1, TIMEFRAME_H4, TIMEFRAME_D1, TIMEFRAME_W1 = 16385, 16388, 16408, 32769
    ACCOUNT_TRADE_MODE_DEMO, SYMBOL_TRADE_MODE_FULL = 0, 4
    ORDER_TYPE_BUY, ORDER_TYPE_SELL, POSITION_TYPE_BUY = 0, 1, 0
    TRADE_ACTION_DEAL, TRADE_ACTION_SLTP, ORDER_TIME_GTC = 1, 6, 0
    ORDER_FILLING_FOK, ORDER_FILLING_IOC, ORDER_FILLING_RETURN = 0, 1, 2
    TRADE_RETCODE_DONE = 10009
    DEAL_ENTRY_IN, DEAL_ENTRY_OUT, DEAL_ENTRY_OUT_BY, DEAL_TYPE_BUY = 0, 1, 3, 0

    def __init__(self, init_ok=True, error=(-6, "Authorization failed")):
        self.init_ok, self.error, self.sent = init_ok, error, []

    def initialize(self, **kw):
        self.init_kwargs = kw
        return self.init_ok

    def last_error(self):
        return self.error

    def shutdown(self):
        pass

    def terminal_info(self):
        return NS(trade_allowed=True, connected=True, build=4755)

    def account_info(self):
        return NS(login=123, balance=10_000.0, equity=9_990.0, currency="USD", trade_mode=0, leverage=100)

    def symbols_get(self):
        return [NS(name="XAUUSD.m")]

    def symbol_info_tick(self, s):
        return NS(time=1_765_000_000 + 2 * 3600, bid=2000.0, ask=2000.3)

    def symbol_info(self, s):
        return NS(name=s, visible=True, trade_mode=4, digits=2, point=0.01, trade_contract_size=100.0,
                  volume_min=0.01, volume_max=50.0, volume_step=0.01, description="Gold", filling_mode=2)

    def order_send(self, req):
        self.sent.append(req)
        return NS(retcode=10009, order=555, price=req.get("price", 0.0), comment="done")

    def copy_rates_from_pos(self, symbol, tf, start, count):
        dt = np.dtype([("time", "i8"), ("open", "f8"), ("high", "f8"), ("low", "f8"), ("close", "f8")])
        return np.array([(1_765_000_000 + 2 * 3600, 1, 2, 0.5, 1.5)], dtype=dt)

    def positions_get(self, ticket=None):
        return [NS(ticket=555, symbol="XAUUSD.m", type=0, volume=0.1, price_open=2000.3, time=1_765_007_200,
                   sl=1990.0, tp=2020.0, profit=-3.0, swap=0.0, magic=7, comment="qe")]

    def history_deals_get(self, position=None):
        return [NS(entry=0, type=0, symbol="XAUUSD.m", volume=0.1, price=2000.3, time=1_765_007_200, profit=0.0,
                   commission=-0.35, swap=0.0, fee=0.0, reason=3),
                NS(entry=1, type=1, symbol="XAUUSD.m", volume=0.1, price=1990.0, time=1_765_008_000, profit=-103.0,
                   commission=-0.35, swap=0.0, fee=0.0, reason=4)]


def test_auth_failure_maps_to_auth_error():
    b = MT5Broker(FakeMT5(init_ok=False), server_utc_offset_hours=2)
    with pytest.raises(AuthError):
        b.connect(CREDS)
    b2 = MT5Broker(FakeMT5(init_ok=False, error=(-10003, "IPC timeout")), server_utc_offset_hours=2)
    with pytest.raises(BrokerError) as exc:
        b2.connect(CREDS)
    assert not isinstance(exc.value, AuthError)


def test_market_order_request_and_server_time_conversion():
    fake = FakeMT5()
    b = MT5Broker(fake, server_utc_offset_hours=2)
    b.connect(CREDS)
    assert fake.init_kwargs["login"] == 123 and fake.init_kwargs["server"] == "Demo-Server"
    res = b.market_order("XAUUSD.m", Side.BUY, 0.1, 1990.004, 2020.0, 7, "qe:metals:ma_pullback_extra_long_name")
    req = fake.sent[-1]
    assert res.ok and res.ticket == 555
    assert req["price"] == 2000.3 and req["sl"] == 1990.0 and req["type"] == fake.ORDER_TYPE_BUY
    assert req["type_filling"] == fake.ORDER_FILLING_IOC and len(req["comment"]) <= 31
    bars = b.bars("XAUUSD.m", "M5", 10)
    assert bars.index[0].timestamp() == 1_765_000_000  # server time (UTC+2) converted to UTC


def test_closed_trade_sums_profit_commission_and_reason():
    b = MT5Broker(FakeMT5(), server_utc_offset_hours=0)
    ct = b.closed_trade(555)
    assert ct.profit == pytest.approx(-103.7) and ct.reason == "sl" and ct.side is Side.BUY


def test_close_position_sends_opposite_deal():
    fake = FakeMT5()
    b = MT5Broker(fake, server_utc_offset_hours=0)
    b.close_position(555, "tll")
    req = fake.sent[-1]
    assert req["position"] == 555 and req["type"] == fake.ORDER_TYPE_SELL and req["price"] == 2000.0


def test_credentials_never_print_password(monkeypatch):
    monkeypatch.setenv("MT5_LOGIN", "42")
    monkeypatch.setenv("MT5_PASSWORD", "hunter2")
    monkeypatch.setenv("MT5_SERVER", "X")
    c = Credentials.from_env()
    assert "hunter2" not in repr(c) and c.login == 42
    monkeypatch.delenv("MT5_PASSWORD")
    with pytest.raises(AuthError):
        Credentials.from_env()


def test_modify_position_sends_sltp_request():
    fake = FakeMT5()
    b = MT5Broker(fake, server_utc_offset_hours=0)
    assert b.modify_position(555, 2000.004, 0).ok
    req = fake.sent[-1]
    assert req["action"] == fake.TRADE_ACTION_SLTP and req["position"] == 555
    assert req["sl"] == 2000.0 and req["tp"] == 0.0
