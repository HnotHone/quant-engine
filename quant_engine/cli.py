"""Command line: check-rules | run | simulate | report.

    python -m quant_engine check-rules --rules configs/rules.txt
    python -m quant_engine run --rules configs/rules.txt --broker paper
    python -m quant_engine run --rules configs/rules.txt --broker mt5          # Windows + MT5 terminal
    python -m quant_engine mt5-check --rules configs/rules.txt                 # test the MT5 bridge (no orders)
    python -m quant_engine run --rules configs/rules.txt --broker mt5-bridge   # macOS/Linux via bridge
    python -m quant_engine simulate --rules configs/rules.txt --days 2
    python -m quant_engine simulate --rules configs/rules.txt --data-dir data/ --start 2026-11-03 --days 5
    python -m quant_engine report --day 2026-12-15
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from quant_engine.broker.base import Credentials
from quant_engine.broker.feeds import CsvFeed, SyntheticFeed
from quant_engine.broker.paper import PaperBroker
from quant_engine.clock import RealClock, SimClock
from quant_engine.engine import Engine
from quant_engine.logs import setup_logging
from quant_engine.notify import Notifier
from quant_engine.reporting import build_daily_report
from quant_engine.rules import Rules, RulesError, load_rules
from quant_engine.trading_calendar import TradingCalendar

log = logging.getLogger("qe.cli")
HISTORY_DAYS = 160  # warm-up history the strategies need (D1 x 60+, W1 x 20)


def _all_symbols(rules: Rules) -> list[str]:
    return [s for ac in rules.asset_classes for s in ac.symbols]


def _print_rules(rules: Rules) -> None:
    r = rules.risk
    print(f"Default risk: TLL {r.tll_pct}%  HLL {r.hll_pct}%  REWARD {r.reward_pct}%  DLL {r.dll_pct}%")
    for ac in rules.asset_classes:
        k = ac.risk
        print(f"  {ac.name:<8} [{ac.slug}] {', '.join(ac.symbols)}  (TLL {k.tll_pct}% HLL {k.hll_pct}% REWARD {k.reward_pct}%)")
    for w in rules.warnings:
        print(f"WARNING: {w}")


def _session(cal: TradingCalendar, day: str):
    session = cal.session_ending(date.fromisoformat(day))
    if session is None:
        raise SystemExit(f"{day} is not a trading day (sessions end Mon-Fri)")
    return session


def cmd_check_rules(args) -> int:
    _print_rules(load_rules(args.rules))
    return 0


def _mt5_broker(args):
    from quant_engine.broker.mt5 import MT5Broker
    if args.broker == "mt5-bridge":
        from quant_engine.broker.mt5_bridge import MT5BridgeClient
        client = MT5BridgeClient(args.bridge_host, args.bridge_port, os.environ.get("QE_BRIDGE_TOKEN"))
        return MT5Broker(mt5_module=client, server_utc_offset_hours=args.server_utc_offset)
    return MT5Broker(server_utc_offset_hours=args.server_utc_offset)


def cmd_mt5_check(args) -> int:
    """Read-only connectivity check: login, account, terminal, symbols, prices. Places NO orders."""
    from quant_engine.broker.base import AuthError, BrokerError
    logging.basicConfig(level=logging.INFO, format="  %(message)s")
    rules = load_rules(args.rules)
    try:
        creds = Credentials.from_env()
    except AuthError as exc:
        print(f"FAIL credentials: {exc}")
        return 1
    where = f"bridge {args.bridge_host}:{args.bridge_port}" if args.broker == "mt5-bridge" else "local MetaTrader5 package"
    print(f"1. Connecting to MT5 via {where} as {creds.login} @ {creds.server} ...")
    try:
        broker = _mt5_broker(args)
        broker.connect(creds)
    except (AuthError, BrokerError) as exc:
        print(f"   FAIL: {exc}")
        return 1
    print("   OK")
    try:
        return _mt5_report(broker, rules)
    except BrokerError as exc:
        print(f"   FAIL: {exc}")
        return 1


def _mt5_report(broker, rules) -> int:
    from quant_engine.engine.prep import validate_assets
    ti = broker.mt5.terminal_info()
    acct = broker.account()
    print(f"2. Terminal: build {getattr(ti, 'build', '?')}, connected={getattr(ti, 'connected', '?')}, "
          f"algo trading allowed={getattr(ti, 'trade_allowed', '?')}")
    if not getattr(ti, "trade_allowed", True):
        print("   WARNING: enable the 'Algo Trading' button in the MT5 toolbar or orders will be rejected")
    kind = "DEMO" if acct.is_demo else "REAL MONEY"
    print(f"3. Account {acct.login}: {kind}, balance {acct.balance:,.2f} {acct.currency}, equity {acct.equity:,.2f}, "
          f"leverage 1:{acct.leverage}")
    if not acct.is_demo:
        print("   NOTE: the engine refuses to trade this account unless started with --allow-real")
    offset = broker._offset.total_seconds() / 3600 if broker._offset is not None else 0
    print(f"4. Server time: UTC{offset:+.0f} (override with --server-utc-offset if wrong, e.g. on weekends)")
    print("5. Symbols from your rules:")
    classes, missing = validate_assets(broker, rules.asset_classes)
    now = datetime.now(timezone.utc)
    for ac in rules.asset_classes:
        for name, spec in classes.get(ac.name, {}).items():
            tick = broker.tick(name)
            bars = broker.bars(name, "M5", 2)
            if tick is None or bars.empty:
                print(f"   {ac.name:<7} {name:<12} no price data (market closed?)")
                continue
            age = (now - (bars.index[-1].to_pydatetime() + timedelta(minutes=5))).total_seconds() / 60
            print(f"   {ac.name:<7} {name:<12} bid {tick.bid:<12g} spread {tick.spread:<9.5g} "
                  f"last M5 bar {age:5.0f} min ago | contract {spec.contract_size:g}, lots {spec.volume_min:g}"
                  f"..{spec.volume_max:g} step {spec.volume_step:g}")
        for sym in missing.get(ac.name, []):
            print(f"   {ac.name:<7} {sym:<12} NOT AVAILABLE at this broker (check the name in Market Watch)")
    broker.disconnect()
    print("Done. No orders were placed.")
    return 0


def cmd_run(args) -> int:
    rules = load_rules(args.rules)
    base = Path(args.home)
    for w in rules.warnings:
        log.warning("rules: %s", w)
    clock = RealClock()
    setup_logging(base / "logs", args.log_level, clock=clock)
    if args.broker == "paper":
        feed = SyntheticFeed(clock.now() - timedelta(days=HISTORY_DAYS), _all_symbols(rules), seed=args.seed)
        broker = PaperBroker(clock, feed, balance=args.balance)
        creds_provider = lambda: None  # noqa: E731
    else:
        broker = _mt5_broker(args)
        creds_provider = Credentials.from_env
    engine = Engine(rules, broker, clock, creds_provider=creds_provider, state_dir=base / "state",
                    log_dir=base / "logs", report_dir=base / "reports",
                    notifier=Notifier(base / "logs" / "alerts.log", args.webhook), allow_real=args.allow_real)
    try:
        engine.run()
    except KeyboardInterrupt:
        log.info("stopped by user")
    return 0


def cmd_simulate(args) -> int:
    rules = load_rules(args.rules)
    out = Path(args.out or f"runs/sim_{datetime.now():%Y%m%d_%H%M%S}")
    s = rules.settings
    cal = TradingCalendar(s.timezone, s.session_start_hour, s.session_end_hour)
    if args.data_dir:
        feed = CsvFeed(args.data_dir, _all_symbols(rules))
        data_start, data_end = feed.span()
        first = cal.next_trading_day(data_start + timedelta(days=HISTORY_DAYS))
        if args.start:
            first = _session(cal, args.start)
            if first.start < data_start + timedelta(days=60):
                print("WARNING: less than 60 days of history before the start; higher-timeframe strategies stay idle")
    else:
        first = _session(cal, args.start) if args.start else cal.next_trading_day(datetime.now(timezone.utc) - timedelta(days=7))
        feed = SyntheticFeed(first.start - timedelta(days=HISTORY_DAYS), _all_symbols(rules), seed=args.seed)
        data_end = None

    day, last = first, first
    for _ in range(args.days - 1):
        day = cal.next_trading_day(day.end + timedelta(seconds=1))
        last = day
    until = last.end + timedelta(minutes=1)
    if data_end and until > data_end:
        print(f"ERROR: data ends {data_end}, simulation needs data until {until}", file=sys.stderr)
        return 2

    clock = SimClock(first.start - timedelta(minutes=s.prep_lead_minutes + 5))
    setup_logging(out / "logs", args.log_level, console=args.verbose, clock=clock)
    broker = PaperBroker(clock, feed, balance=args.balance)
    engine = Engine(rules, broker, clock, creds_provider=lambda: None, state_dir=out / "state",
                    log_dir=out / "logs", report_dir=out / "reports", notifier=Notifier(out / "logs" / "alerts.log"),
                    idle_sleep_cap=3600)
    print(f"Simulating trading days {first.day} .. {last.day} ({'CSV' if args.data_dir else 'synthetic'} data) -> {out}")
    engine.run(until=until)
    for path in engine.reports:
        print(f"\n{(path / 'report.md').read_text()}")
    print(f"Logs: {out / 'logs'}   Reports: {out / 'reports'}")
    if not args.data_dir:
        print("NOTE: synthetic prices exercise the plumbing only; their P&L says nothing about real performance.")
    return 0


def cmd_report(args) -> int:
    rep = build_daily_report(Path(args.home) / "state" / "ledger", args.day)
    print(rep.to_markdown())
    path = rep.write(Path(args.home) / "reports")
    print(f"written to {path}")
    return 0


def _add_mt5_args(p) -> None:
    p.add_argument("--bridge-host", default="127.0.0.1", help="mt5-bridge: bridge server host")
    p.add_argument("--bridge-port", type=int, default=18812, help="mt5-bridge: bridge server port")
    p.add_argument("--server-utc-offset", type=float, default=None,
                   help="MT5 server time offset in hours (default: auto-detect)")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="quant_engine", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--log-level", default="INFO")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("check-rules", help="parse and validate a rules file")
    p.add_argument("--rules", required=True)
    p.set_defaults(func=cmd_check_rules)

    p = sub.add_parser("run", help="run the engine 24/7 (live loop)")
    p.add_argument("--rules", required=True)
    p.add_argument("--broker", choices=["paper", "mt5", "mt5-bridge"], default="paper")
    p.add_argument("--allow-real", action="store_true", help="permit trading a REAL-money MT5 account")
    p.add_argument("--home", default="var", help="folder for state/, logs/, reports/")
    p.add_argument("--balance", type=float, default=10_000.0, help="paper account balance")
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--webhook", help="optional webhook URL for alerts")
    p.set_defaults(func=cmd_run)

    _add_mt5_args(p)

    p = sub.add_parser("mt5-check", help="read-only MT5 connectivity check (no orders)")
    p.add_argument("--rules", required=True)
    p.add_argument("--broker", choices=["mt5", "mt5-bridge"], default="mt5-bridge")
    _add_mt5_args(p)
    p.set_defaults(func=cmd_mt5_check)

    p = sub.add_parser("simulate", help="run the live engine on a simulated clock (fast)")
    p.add_argument("--rules", required=True)
    p.add_argument("--days", type=int, default=1)
    p.add_argument("--start", help="first trading day (session END date, YYYY-MM-DD)")
    p.add_argument("--data-dir", help="folder of MT5 CSV exports (<SYMBOL>*.csv); default synthetic")
    p.add_argument("--balance", type=float, default=10_000.0)
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--out", help="output folder (default runs/sim_<timestamp>)")
    p.add_argument("--verbose", action="store_true", help="also log to console")
    p.set_defaults(func=cmd_simulate)

    p = sub.add_parser("report", help="(re)build the daily report from the ledger")
    p.add_argument("--day", required=True, help="trading day YYYY-MM-DD")
    p.add_argument("--home", default="var")
    p.set_defaults(func=cmd_report)

    args = ap.parse_args(argv)
    try:
        return args.func(args)
    except RulesError as exc:
        print(f"rules error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
