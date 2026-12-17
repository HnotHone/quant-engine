# SPDX-License-Identifier: MIT
# Copyright (c) 2026 SA
"""Parser for the user's plain-text rules file.

Example::

    ASSETS :
    Metals : XAUUSD, XAGUSD : TLL 2%, HLL 4%     # optional per-class overrides
    FX     : EURUSD, GBPUSD, AUDUSD, NZDUSD
    INDX   : NAS100, US30, SPX500, GER30
    CRYPTO : BTCUSD, ETHUSD, SOLUSD, XRPUSD

    # All % are of equity, per hour
    RISK
    TLL : 5% , HLL : 10%
    DLL : 20%
    REWARD: 20%

    SETTINGS
    POLL_SECONDS : 15

TLL = trade loss limit, HLL = hourly loss limit (per asset-class bot, per hour),
REWARD = hourly profit target (per bot), DLL = daily loss limit (whole account).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, fields, replace
from pathlib import Path

RISK_KEYS = ("TLL", "HLL", "REWARD", "DLL")
_PCT = re.compile(r"\b(TLL|HLL|REWARD|DLL)\b\s*[:=]?\s*(\d+(?:\.\d+)?)\s*%", re.I)
_SECTION = re.compile(r"^\s*(ASSETS|RISK|SETTINGS)\b", re.I)
_SYMBOL = re.compile(r"[A-Za-z0-9._#]+")


class RulesError(ValueError):
    pass


@dataclass(frozen=True)
class RiskRules:
    tll_pct: float  # max loss of a single trade, % of hour-start equity
    hll_pct: float  # max loss of one bot within one hour
    reward_pct: float  # hourly profit target of one bot
    dll_pct: float = 20.0  # account-wide daily loss limit, % of day-start equity


@dataclass(frozen=True)
class AssetClassRules:
    name: str
    symbols: tuple[str, ...]
    risk: RiskRules

    @property
    def slug(self) -> str:
        return re.sub(r"[^a-z0-9]+", "_", self.name.lower()).strip("_")


END_OF_HOUR_MODES = ("close_all", "carry_winners")
RISK_SCOPES = ("per_asset", "account")
TIMEFRAMES = ("M1", "M5", "M15", "M30", "H1", "H4")


@dataclass(frozen=True)
class Settings:
    # --- hourly flow -------------------------------------------------------
    # close_all: every hour starts flat. carry_winners: trades in profit by >= carry_min_r R
    # stay open into the next hour with SL at breakeven or better, trailing, TP removed.
    end_of_hour: str = "close_all"
    carry_min_r: float = 0.5
    trail_atr_tf: str = "M5"
    trail_atr_mult: float = 3.0
    # per_asset: HLL/REWARD per asset-class bot. account: one HLL/REWARD shared by all bots.
    risk_scope: str = "per_asset"
    # --- engine ------------------------------------------------------------
    poll_seconds: int = 15
    prep_lead_minutes: int = 15
    close_buffer_seconds: int = 60  # flatten this many seconds before the hour ends
    no_entry_last_minutes: int = 10  # no new entries this close to the hour end
    min_window_minutes: int = 20  # skip a window if starting with less time left
    max_trades_per_symbol_hour: int = 3
    min_score: float = 0.55
    min_reward_risk: float = 1.0
    max_spread_atr: float = 0.35  # skip if spread > this fraction of M5 ATR
    auth_retries: int = 2
    auth_retry_wait_seconds: int = 20
    max_failed_auth_windows: int = 3  # then stop trying until restart (avoid lockout)
    timezone: str = "America/Chicago"
    session_start_hour: int = 19
    session_end_hour: int = 15
    magic: int = 770077


@dataclass(frozen=True)
class Rules:
    asset_classes: tuple[AssetClassRules, ...]
    risk: RiskRules
    settings: Settings
    warnings: tuple[str, ...] = field(default=())


def load_rules(path: str | Path) -> Rules:
    return parse_rules(Path(path).read_text(encoding="utf-8"))


def _pcts(text: str) -> dict[str, float]:
    return {k.upper(): float(v) for k, v in _PCT.findall(text)}


def _risk_from(values: dict[str, float], base: RiskRules | None) -> RiskRules:
    if base is None:
        missing = [k for k in ("TLL", "HLL", "REWARD") if k not in values]
        if missing:
            raise RulesError(f"RISK is missing: {', '.join(missing)}")
        return RiskRules(values["TLL"], values["HLL"], values["REWARD"], values.get("DLL", 20.0))
    return replace(
        base,
        tll_pct=values.get("TLL", base.tll_pct),
        hll_pct=values.get("HLL", base.hll_pct),
        reward_pct=values.get("REWARD", base.reward_pct),
        dll_pct=values.get("DLL", base.dll_pct),
    )


def _coerce(name: str, raw: str):
    types = {f.name: f.type for f in fields(Settings)}
    t = types[name]
    raw = raw.strip()
    if t in ("int", int):
        return int(float(raw))
    if t in ("float", float):
        return float(raw.rstrip("%"))
    if name in ("end_of_hour", "risk_scope"):
        return raw.lower()
    if name == "trail_atr_tf":
        return raw.upper()
    return raw


def parse_rules(text: str) -> Rules:
    section = None
    global_pcts: dict[str, float] = {}
    raw_classes: list[tuple[str, list[str], dict[str, float]]] = []
    settings_kv: dict[str, str] = {}
    warnings: list[str] = []
    setting_names = {f.name for f in fields(Settings)}

    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        m = _SECTION.match(line)
        if m and "%" not in line:
            section = m.group(1).upper()
            continue
        first = line.split(":", 1)[0].strip().upper()

        if section == "ASSETS" and first not in RISK_KEYS and ":" in line:
            name, rest = (s.strip() for s in line.split(":", 1))
            km = re.search(r"\b(TLL|HLL|REWARD|DLL)\b", rest, re.I)
            sym_text, ovr_text = (rest[: km.start()], rest[km.start():]) if km else (rest, "")
            symbols = [s.upper() for s in _SYMBOL.findall(sym_text)]
            overrides = _pcts(ovr_text)
            if "DLL" in overrides:
                raise RulesError(f"line {lineno}: DLL is account-wide, not per asset class")
            if not symbols:
                warnings.append(f"line {lineno}: asset class '{name}' has no symbols; skipped")
                continue
            raw_classes.append((name, symbols, overrides))
            continue
        if section == "ASSETS" and ":" not in line and first not in RISK_KEYS:
            warnings.append(f"line {lineno}: ignored '{line}' (expected 'Name : SYM1, SYM2')")
            continue

        if section == "SETTINGS" and ":" in line and first not in RISK_KEYS:
            key, val = (s.strip() for s in line.split(":", 1))
            k = key.lower()
            if k not in setting_names:
                raise RulesError(f"line {lineno}: unknown setting '{key}'")
            settings_kv[k] = val
            continue

        found = _pcts(line)
        if not found:
            raise RulesError(f"line {lineno}: cannot parse '{line}'")
        global_pcts.update(found)

    risk = _risk_from(global_pcts, None)
    classes, seen = [], set()
    for name, symbols, overrides in raw_classes:
        dupes = seen.intersection(symbols)
        if dupes:
            raise RulesError(f"symbol(s) listed in more than one class: {sorted(dupes)}")
        seen.update(symbols)
        classes.append(AssetClassRules(name, tuple(dict.fromkeys(symbols)), _risk_from(overrides, risk)))
    if not classes:
        raise RulesError("no asset classes defined under ASSETS")

    try:
        settings = Settings(**{k: _coerce(k, v) for k, v in settings_kv.items()})
    except ValueError as exc:
        raise RulesError(f"bad SETTINGS value: {exc}") from exc

    warnings += _validate(risk, classes, settings)
    return Rules(tuple(classes), risk, settings, tuple(warnings))


def _validate(risk: RiskRules, classes: list[AssetClassRules], s: Settings) -> list[str]:
    w = []
    if s.end_of_hour not in END_OF_HOUR_MODES:
        raise RulesError(f"end_of_hour must be one of {END_OF_HOUR_MODES}")
    if s.risk_scope not in RISK_SCOPES:
        raise RulesError(f"risk_scope must be one of {RISK_SCOPES}")
    if s.trail_atr_tf not in TIMEFRAMES:
        raise RulesError(f"trail_atr_tf must be one of {TIMEFRAMES}")
    if s.trail_atr_mult <= 0 or s.carry_min_r < 0:
        raise RulesError("trail_atr_mult must be > 0 and carry_min_r >= 0")
    if s.risk_scope == "account":
        if any((c.risk.hll_pct, c.risk.reward_pct) != (risk.hll_pct, risk.reward_pct) for c in classes):
            w.append("risk_scope=account: per-class HLL/REWARD overrides are ignored (TLL overrides still apply)")
        if risk.tll_pct > risk.hll_pct:
            raise RulesError("TLL cannot exceed HLL")
    for c in classes:
        r = c.risk
        for label, v in (("TLL", r.tll_pct), ("HLL", r.hll_pct), ("REWARD", r.reward_pct)):
            if not 0 < v <= 100:
                raise RulesError(f"{c.name}: {label} must be between 0 and 100%")
        if r.tll_pct > r.hll_pct:
            raise RulesError(f"{c.name}: TLL ({r.tll_pct}%) cannot exceed HLL ({r.hll_pct}%)")
        if r.tll_pct > 2:
            w.append(f"{c.name}: TLL {r.tll_pct}% per trade is very aggressive (pros risk 0.25-1%)")
    if not 0 < risk.dll_pct <= 100:
        raise RulesError("DLL must be between 0 and 100%")
    if risk.dll_pct > 10:
        w.append(f"DLL {risk.dll_pct}%: five bad days could cost ~{100 - 100 * (1 - risk.dll_pct / 100) ** 5:.0f}% of the account")
    total_hll = sum(c.risk.hll_pct for c in classes) if s.risk_scope == "per_asset" else risk.hll_pct
    if total_hll > risk.dll_pct:
        w.append(f"sum of HLL across classes ({total_hll}%) exceeds DLL ({risk.dll_pct}%): one bad hour can end the day")
    if s.poll_seconds < 1:
        raise RulesError("POLL_SECONDS must be >= 1")
    return w
