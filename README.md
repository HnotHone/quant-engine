# Quant Engine — hourly-cycle trade bot for MetaTrader 5

> Resuming work? Start with [docs/PROJECT_NOTES.md](docs/PROJECT_NOTES.md): status, decisions log, model notes, roadmap.

A background engine that trades user-defined groups of MT5 symbols in **hourly windows**,
19:00 → 15:00 US Central, Sunday evening to Friday afternoon. It runs one trade bot per asset
class, enforces per-trade, per-hour and per-day loss limits, learns which strategies work per
asset class, and writes a daily report by asset class and hour.

> **Risk warning.** Nothing here guarantees profit in any hour or on any day. Run in `paper` mode
> or on an MT5 **demo** account first. The engine refuses real-money accounts unless you pass
> `--allow-real`. The sample risk settings (TLL 5%, HLL 10%, DLL 20%) are what the
> requirements asked for and are **very aggressive**; `check-rules` prints warnings about them.

## Quick start (macOS / Linux / Windows)

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt pytest

python -m pytest                                                          # 71 tests, ~5 s
python -m quant_engine check-rules --rules configs/rules.txt              # validate the rules file
python -m quant_engine simulate --rules configs/rules.txt --days 1        # 1 trading day in ~30 s
python -m quant_engine run --rules configs/rules.txt --broker paper       # 24/7 loop, paper account
```

### Live with MT5 (Windows, MT5 terminal installed and logged in once)

```powershell
pip install -r requirements.txt          # installs MetaTrader5 on Windows only
$env:MT5_LOGIN="12345678"; $env:MT5_PASSWORD="..."; $env:MT5_SERVER="Broker-Demo"
# optional: $env:MT5_TERMINAL_PATH="C:\Program Files\MetaTrader 5\terminal64.exe"
python -m quant_engine run --rules configs/rules.txt --broker mt5
```

Turn on **Algo Trading** in the terminal.

### Live with MT5 from a Mac (Wine + bridge)

Run the MT5 terminal and `quant_engine/broker/bridge_server.py` under Wine, then use
`--broker mt5-bridge`. Step-by-step guide: [docs/MT5_BRIDGE_SETUP.md](docs/MT5_BRIDGE_SETUP.md).

```bash
python -m quant_engine mt5-check --rules configs/rules_demo.txt                # read-only check, no orders
python -m quant_engine run --rules configs/rules_demo.txt --broker mt5-bridge
``` Credentials come only from environment variables;
they are never read from the rules file or written to logs.

### Backtest on your own MT5 data

Export bars per symbol to `data/<SYMBOL>*.csv` (`time,open,high,low,close`, UTC; M1 or M5).
Include at least 160 days of history before the start date. The live engine then replays them on a
simulated clock:

```bash
python -m quant_engine simulate --rules configs/rules.txt --data-dir data --start 2026-11-03 --days 5
```

Synthetic data (the default) only exercises the plumbing. **Its P&L means nothing.**

## How the requirements map to the code

| Requirement | Where |
|---|---|
| Sessions 7 PM–3 PM CT, Sun–Fri; hourly windows | `trading_calendar.py` (DST-safe, trading day = date the session ends) |
| Runs 24/7 in the background | `Engine.run()` loop; errors are logged and alerted, never fatal |
| Step 1: wake 15 min before the hour | `prep_lead_minutes` (default 15) |
| Step 2: connect, 2 retries, alert, skip the hour | `engine/prep.py` `connect_with_retries`; after 3 failed hours, logins pause to avoid lockout |
| Step 2: are the symbols offered by the broker? | `engine/prep.py` `resolve_symbol` (handles `XAUUSD.m`, `#BTCUSD`, `USTEC`=NAS100, `GER40`=GER30 …) |
| Step 3: one trade bot per asset class | `bot/tradebot.py`, created per window by the engine |
| Step 4: own log per bot | `logs/tradebot_<class>_<YYYYMMDD_HHMM>.log` |
| Plan / setups / highest probability | `strategies/` (8 strategies) + scoring + learned weights |
| One order per asset; TLL closes it, then re-scan | `TradeBot._scan/_enter`, TLL backstop in `step()` |
| HLL → stop for the hour; REWARD → done; per asset **or** whole account | `risk.HourRiskPool` (`risk_scope`), `TradeBot.step()` |
| Start fresh every hour **or** carry winners with a trailing stop | `end_of_hour`, `TradeBot._try_carry/_trail/adopt`, `Engine._end_window` |
| Step 5: daily loss limit (DLL) stops the day | `risk.DailyGuard`, `Engine._step_active()` |
| Step 7: daily report by asset and hour | `reporting/daily.py` → `reports/<day>/report.md` + CSVs |
| Learn what works and evolve | `learning/tracker.py` (per class × strategy R-multiples, shrinkage, decay) |

## Architecture

```
quant_engine/
├── cli.py               check-rules | run | simulate | report
├── rules.py             rules.txt parser and validation
├── trading_calendar.py  sessions and hourly windows (America/Chicago)
├── clock.py             RealClock / SimClock (same code live and simulated)
├── models.py            Side, Tick, Position, ClosedTrade, …
├── risk.py              TLL/HLL/REWARD budget, daily guard, position sizing
├── broker/
│   ├── base.py          Broker interface + Credentials (from env)
│   ├── mt5.py           MetaTrader5 adapter (direct on Windows, or via the bridge)
│   ├── mt5_bridge.py    bridge client (macOS/Linux side)
│   ├── bridge_server.py standalone bridge server (runs next to MT5, under Windows/Wine)
│   ├── paper.py         simulated account: fills at bid/ask, server-side SL/TP, equity
│   ├── feeds.py         SyntheticFeed, CsvFeed (MT5 exports), multi-timeframe resampling
│   └── catalog.py       illustrative symbol specs for paper trading
├── market/              indicators (EMA/ATR/RSI/z-score/efficiency ratio), structure
│                        (swings, HH/HL trend, S/R levels, order blocks), timeframes
├── strategies/          Strategy interface + 8 strategies (registry in __init__.py)
├── bot/tradebot.py      one asset class × one hour
├── engine/              prep (connect/validate) + the hourly orchestrator
├── learning/tracker.py  strategy performance memory → weights
├── reporting/           CSV ledgers (trades, hours) + daily report
├── notify.py            alerts: log, alerts.log, optional webhook
└── logs.py              engine log + per-bot log files, stamped with the engine's clock
```

The engine is **single-threaded and cooperative**: every `poll_seconds` it steps each bot. That
keeps all MT5 calls on one thread (the MT5 Python API is not thread-safe) and makes simulated runs
deterministic. Each bot is still its own instance with its own state and log file.

## Strategies

Each returns a `Signal` (side, entry, stop, target, confidence, reason) or nothing. They are
evaluated once per completed M5 bar.

| Name | Idea | Source |
|---|---|---|
| `ma_pullback` | H1 trend; price pulls back to M5 EMA20/50 and rejects it | your "wait for price to catch up with MAs" |
| `mtf_ma_confluence` | bounce off H4 EMA50 / D1 EMA20 / D1 SMA50 / W1 EMA20; more MAs = higher confidence | your weekly/daily/4h MA intersections |
| `ma_spread_momentum` | wide and widening H1 EMA20–EMA50 gap + M5 breakout | your "wide MAs = momentum" |
| `order_block` | retest of an unmitigated H1 demand/supply block | your order blocks |
| `sr_break_retest` | broken H1 S/R level retested from the other side | your support/resistance + structure |
| `donchian_breakout` | 20-bar H1 channel break with volatility expansion and efficiency filter | trend-following / time-series momentum (CTA style) |
| `zscore_reversion` | fade a ≥2.2σ M5 stretch in a ranging H1 regime, target the mean | statistical mean reversion |
| `hour_orb` | breakout of the first 15 minutes of the current hour | opening-range breakout, fits the hourly cycle |

**How a bot picks a trade.** If strategies disagree on direction, the bot stands aside. Otherwise
score = confidence × learned weight, plus a small bonus when several strategies agree, and the
score must be at least `min_score`. Then the trade must pass these filters: spread at most 35% of
M5 ATR, R:R at least 1, and stop at least 2× spread. Size = the largest lot where hitting the stop
loses ≤ min(TLL, what's left of HLL, what's left of DLL).

**Learning.** Every closed trade is recorded as an R-multiple under its (asset class, strategy) key.
weight = 1 + n/(n+10) × EWMA(R), clamped to 0.3–1.5. Strategies that lose get down-weighted until
they stop being chosen. The EWMA decays with a 14-day half-life, so they get re-tried later
instead of being banned forever. State: `state/strategy_stats.json`.

**Adding a strategy:** subclass `Strategy` in `strategies/`, implement `_evaluate(ctx)`, add it to
`ALL_STRATEGIES`. The fuzz test in `tests/test_strategies.py` checks it only emits valid signals.

## Rules file

See `configs/rules.txt`. Format:

```
ASSETS :
Metals : XAUUSD, XAGUSD
CRYPTO : BTCUSD, ETHUSD : TLL 1%, HLL 2%      # optional per-class override
RISK
TLL : 5% , HLL : 10%     # per trade / per bot per hour, % of equity at hour start
DLL : 20%                # whole account per trading day, % of day-start equity (default 20)
REWARD: 20%              # per bot per hour profit target
SETTINGS                 # optional; any field of rules.Settings
end_of_hour : close_all  # or carry_winners
risk_scope  : per_asset  # or account
poll_seconds : 15
```

### Hourly flow: `end_of_hour`

| Value | At the end of each hour |
|---|---|
| `close_all` (default) | Every position is closed ~60 s before the hour ends. Each hour starts flat. |
| `carry_winners` | Positions in profit by ≥ `carry_min_r` × their initial risk stay open. The stop moves to breakeven or better, then trails `trail_atr_mult` × ATR(`trail_atr_tf`) behind price (only ever tightening). TP is removed so the winner can run. The next hour's bot of the same asset class adopts it. Losers and small winners are closed. If the stop can't be moved, the trade is closed instead of carried unprotected. Nothing is carried past the 3 PM session close, or into an hour that is skipped (login failure, daily limit). |

**Hour P&L is mark-to-market.** It counts closed trades plus the change in value of open trades
during that hour. A carried trade's profit is split across the hours it lived through, so an hour
can't hit REWARD on profit an earlier hour earned. `hours.csv` shows `pnl`, `realized_pnl`,
`carried` and `carried_value`; `trades.csv` shows `hours_carried`.

### Risk scope: `risk_scope`

| Value | HLL and REWARD |
|---|---|
| `per_asset` (default) | Each asset-class bot has its own HLL/REWARD; per-class overrides apply. One class hitting HLL doesn't stop the others. |
| `account` | One HLL and one REWARD (from `RISK`) shared by all bots in that hour. When the combined P&L hits either, **all** bots stop. New trades are sized to the account's remaining HLL. |

TLL is always per trade and DLL always per day for the whole account. A trade is sized to
risk at most min(TLL, HLL left in its pool, DLL left for the day). Because of that, losses approach
a limit without crossing it, so a limit counts as hit once less than 5% of its budget is left.

## Decisions made where the spec was open (easy to change)

1. **End of hour:** configurable, see `end_of_hour` above. No new entries in the last 10 min of an hour.
2. **Risk scope:** configurable, see `risk_scope` above. With `per_asset`, 4 classes × 10% HLL means one
   bad hour can use 40% of equity; `check-rules` warns about this.
3. **The daily limit never overshoots by design.** Trades are sized to fit the remaining daily
   budget, and the day halts when less than 5% of it is left.
4. **At most 3 trades per symbol per hour** (`max_trades_per_symbol_hour`) to stop churn after
   repeated TLL hits.
5. **Orphaned positions** carrying our magic number (e.g. after a crash) are closed at the next window start.

## Output folders

`run` writes to `var/` (`--home`); `simulate` writes to `runs/sim_<timestamp>/` (`--out`):
`state/ledger/{trades,hours}.csv`, `state/strategy_stats.json`, `logs/engine.log`,
`logs/alerts.log`, `logs/tradebot_*.log`, `reports/<trading-day>/report.md` (+ CSVs).

## Known limitations / roadmap

* **Phase 2:** economic-news blackout around high-impact events at :00/:30.
* Correlated exposure: no limit yet on several same-direction positions inside one class (e.g. 4 USD-short FX pairs).
* Paper broker: no swap/financing, slippage only via bar gaps, illustrative contract specs.
* MT5 adapter and bridge are tested end to end over a real socket, but against a fake MT5 module. Verify on a demo account before anything else (`mt5-check`).
* MT5 server-time offset is auto-detected from the latest tick at connect. Pass it explicitly if your broker's feed is stale on weekends.
* Strategy parameters are unvalidated hypotheses. Next: walk-forward tests on real MT5 exports, per-hour edge statistics.
