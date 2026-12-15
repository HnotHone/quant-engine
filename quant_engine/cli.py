"""Command line: check-rules | run | simulate | report.

    python -m quant_engine check-rules --rules configs/rules.txt
    python -m quant_engine run --rules configs/rules.txt --broker paper
    python -m quant_engine run --rules configs/rules.txt --broker mt5          # Windows + MT5 terminal
    python -m quant_engine simulate --rules configs/rules.txt --days 2
    python -m quant_engine simulate --rules configs/rules.txt --data-dir data/ --start 2026-11-03 --days 5
    python -m quant_engine report --day 2026-12-15
"""
from __future__ import annotations

import argparse
import logging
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


def cmd_run(args) -> int:
    rules = load_rules(args.rules)
    base = Path(args.home)
    for w in rules.warnings:
        log.warning("rules: %s", w)
    clock = RealClock()
    setup_logging(base / "logs", args.log_level, clock=clock)
    if args.broker == "mt5":
        from quant_engine.broker.mt5 import MT5Broker
        broker = MT5Broker()
        creds_provider = Credentials.from_env
    else:
        feed = SyntheticFeed(clock.now() - timedelta(days=HISTORY_DAYS), _all_symbols(rules), seed=args.seed)
        broker = PaperBroker(clock, feed, balance=args.balance)
        creds_provider = lambda: None  # noqa: E731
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


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="quant_engine", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--log-level", default="INFO")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("check-rules", help="parse and validate a rules file")
    p.add_argument("--rules", required=True)
    p.set_defaults(func=cmd_check_rules)

    p = sub.add_parser("run", help="run the engine 24/7 (live loop)")
    p.add_argument("--rules", required=True)
    p.add_argument("--broker", choices=["paper", "mt5"], default="paper")
    p.add_argument("--allow-real", action="store_true", help="permit trading a REAL-money MT5 account")
    p.add_argument("--home", default="var", help="folder for state/, logs/, reports/")
    p.add_argument("--balance", type=float, default=10_000.0, help="paper account balance")
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--webhook", help="optional webhook URL for alerts")
    p.set_defaults(func=cmd_run)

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
