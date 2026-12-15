"""Step 2 of every hour: connect (with lockout-safe retries) and validate the asset list."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Callable

from quant_engine.broker.base import AuthError, Broker, BrokerError, Credentials
from quant_engine.clock import Clock
from quant_engine.models import SymbolSpec
from quant_engine.rules import AssetClassRules, Rules

log = logging.getLogger("qe.prep")

# Common alternative names brokers use for the same instrument.
ALIASES = {
    "NAS100": ["USTEC", "NDX100", "US100", "NAS100USD"],
    "US30": ["DJ30", "WS30", "DOW30", "US30USD"],
    "SPX500": ["US500", "SP500", "SPX500USD"],
    "GER30": ["GER40", "DE30", "DE40", "DAX40"],
}


@dataclass
class PrepResult:
    ok: bool
    equity: float = 0.0
    classes: dict[str, dict[str, SymbolSpec]] = field(default_factory=dict)  # class name -> broker symbol -> spec
    missing: dict[str, list[str]] = field(default_factory=dict)
    error: str = ""


def connect_with_retries(broker: Broker, creds: Credentials | None, retries: int, wait_seconds: float,
                         clock: Clock) -> tuple[bool, str, bool]:
    """Returns (connected, error, auth_failure). Total attempts = 1 + retries."""
    if broker.is_connected():
        return True, "", False
    last, auth_fail = "", False
    for attempt in range(1, retries + 2):
        try:
            broker.connect(creds)
            log.info("connected to broker (attempt %d)", attempt)
            return True, "", False
        except AuthError as exc:
            last, auth_fail = str(exc), True
        except BrokerError as exc:
            last, auth_fail = str(exc), False
        log.warning("connect attempt %d/%d failed: %s", attempt, retries + 1, last)
        if attempt <= retries:
            clock.sleep(wait_seconds)
    return False, last, auth_fail


def resolve_symbol(wanted: str, available: list[str]) -> str | None:
    """Exact match, then broker suffix/prefix variants (XAUUSD.m, XAUUSDm, #XAUUSD), then aliases."""
    if wanted in available:
        return wanted
    norm = {re.sub(r"[^A-Z0-9]", "", s.upper()): s for s in available}
    for cand in [wanted, *ALIASES.get(wanted, [])]:
        key = re.sub(r"[^A-Z0-9]", "", cand.upper())
        if key in norm:
            return norm[key]
        hits = sorted(s for k, s in norm.items() if k.startswith(key) and len(k) - len(key) <= 3)
        if hits:
            return hits[0]
    return None


def validate_assets(broker: Broker, classes: tuple[AssetClassRules, ...]) -> tuple[dict, dict]:
    available = broker.symbols()
    resolved: dict[str, dict[str, SymbolSpec]] = {}
    missing: dict[str, list[str]] = {}
    for ac in classes:
        ok: dict[str, SymbolSpec] = {}
        for sym in ac.symbols:
            name = resolve_symbol(sym, available)
            spec = broker.symbol_spec(name) if name else None
            if spec is None or not spec.trade_allowed:
                missing.setdefault(ac.name, []).append(sym)
                continue
            if name != sym:
                log.info("%s: using broker symbol %s for %s", ac.name, name, sym)
            ok[name] = spec
        if ok:
            resolved[ac.name] = ok
    return resolved, missing


def prepare(broker: Broker, rules: Rules, creds_provider: Callable[[], Credentials | None], clock: Clock,
            allow_real: bool) -> tuple[PrepResult, bool]:
    """Returns (result, auth_failure)."""
    s = rules.settings
    try:
        creds = creds_provider()
    except AuthError as exc:
        return PrepResult(False, error=str(exc)), True
    connected, err, auth_fail = connect_with_retries(broker, creds, s.auth_retries, s.auth_retry_wait_seconds, clock)
    if not connected:
        return PrepResult(False, error=err), auth_fail
    try:
        acct = broker.account()
        if not acct.is_demo and not allow_real:
            broker.disconnect()
            return PrepResult(False, error="REAL-money account detected; refusing to trade without --allow-real"), False
        classes, missing = validate_assets(broker, rules.asset_classes)
    except BrokerError as exc:
        return PrepResult(False, error=f"prep failed: {exc}"), False
    if not classes:
        return PrepResult(False, acct.equity, {}, missing, "none of the configured symbols are tradable"), False
    return PrepResult(True, acct.equity, classes, missing), False
