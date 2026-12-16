# Project notes: status, decisions, model notes

Last updated 2026-12-16 (branch `labelbox`). Read this first when resuming. Companion docs:
- `docs/PROPOSAL.md`: the re-scoped project (option C: Rust simulator + cross-check + fuzzer).
- `docs/DEVIATION.md`: how far that is from the original idea.
- `README.md`: how to run, architecture, rules format, strategy table.
- `docs/ProjNotes.txt`, `docs/MonkeyMaker_Requirements.*`: original requirements (yours).

## 0. Re-scope (2026-12-16)

The project must run on an offline Linux desktop (no internet, no Windows, no Docker). On branch
`labelbox` the MT5 adapter, Mac bridge, `mt5-check`, `--allow-real`, credentials and
`rules_demo.txt` were removed; the paper broker is the only broker. That code is still on
`phase1` / in git history. New core (option C, chosen 2026-12-16): a deterministic Rust simulation kernel, a Rust-vs-Python
cross-check with the Python engine as reference, and a coverage-guided fuzzer that hunts
loss-limit breaches (see `docs/PROPOSAL.md`).
First known target: `daily_remaining()` (engine.py) ignores other bots' open risk, so in
`per_asset` mode 4 bots can together risk more than the DLL budget.

## 1. Where we paused (phase1, before the re-scope)

| Piece | State |
|---|---|
| Phase 1 engine (hourly cycle, bots per asset class, TLL/HLL/DLL, REWARD, reports, learning) | Done; 57 tests pass on `labelbox` (`python -m pytest -q`, ~4 s) |
| `end_of_hour: close_all / carry_winners` | Done, tested |
| `risk_scope: per_asset / account` | Done, tested |
| MT5 direct adapter / Mac bridge | Removed on `labelbox`; kept on `phase1` |
| Simulation | Works end to end on synthetic prices. **Its P&L is meaningless** (proves plumbing only). |

**Next step:** sessions 1–2 of `docs/PROPOSAL.md`: JSON scenario format, Python scenario
executor with P1–P5 checked every step, canonical trace + hash, DLL overshoot as a failing scenario.

## 2. Decisions log

| # | Topic | Decision | Who |
|---|---|---|---|
| 1 | End of hour | Configurable: `close_all` (flat every hour) or `carry_winners` (winners ≥ `carry_min_r`·R keep running with breakeven + ATR trailing stop; TP removed) | You chose configurable |
| 2 | HLL / REWARD scope | Configurable: `per_asset` (each bot) or `account` (one shared pool; all bots stop together) | You chose configurable |
| 3 | Daily limit | Trades sized to remaining DLL budget so it never overshoots; day halts when < 5% of budget left | Agreed |
| 4 | Churn cap | Max 3 trades per symbol per hour (`max_trades_per_symbol_hour`) | Agreed |
| 5 | Auth | 1 try + 2 retries per window, 20 s apart; skip the hour and alert; pause logins after 3 failed windows (avoid broker lock-out) | From spec |
| 6 | Real money | Refused unless `--allow-real`; credentials only from env vars, never in files/logs | Safety default |
| 7 | Orphans | Positions with our magic (770077) left from a crash are closed at next window start (carried ones excepted) | Default |
| 8 | Entry cut-off | No new entries in the last 10 min of an hour; positions closed ~60 s before hour end (`close_all`) | Default |
| 9 | Mac integration | Own whitelisted JSON bridge instead of `mt5linux`/rpyc (rpyc classic allows remote code execution on the machine holding your MT5 login) | Security choice |
| 10 | Mac for live money | Works technically, but not recommended unattended (sleep, Wi-Fi, Wine crashes). Use VPS + EA guard for real money | Advice |

## 3. Model notes

### 3.1 Time model
- Timezone America/Chicago (DST-safe). Trading day = Sun 19:00 → Fri 15:00, labelled by the
  date the session **ends**. 20 hourly windows per day (19:00 … 14:00).
- Engine wakes `prep_lead_minutes` (15) before each window: connect, verify account, resolve
  symbols (suffixes like `XAUUSD.m`, aliases like `NAS100→USTEC/US100`, `GER30→GER40`).
- One process, single-threaded; bots stepped every `poll_seconds` (15). The same code runs
  live (`RealClock`) and in simulation (`SimClock`).

### 3.2 Risk model (all % of equity)
- **TLL** per trade, measured at window start equity. Stop-loss is placed at entry; a
  software backstop also closes a trade if its loss reaches TLL.
- **HLL / REWARD** per hour, per pool (one pool per bot, or one `ACCOUNT` pool).
  Hour status: `target` when P&L ≥ REWARD; `hll` when P&L ≤ −95% of HLL.
- **DLL** per trading day, whole account, from day-start equity (default 20%).
- **Size** = largest lot (rounded down to lot step) whose stop-out loses
  ≤ min(TLL, HLL left in the pool, DLL left today). Pool HLL left =
  HLL + min(realized, 0) − risk of open trades to their current stops.
- **Hour P&L is mark-to-market**: closed trades + change in value of open trades. A carried
  trade keeps a `baseline` (P&L already credited to earlier hours), so each dollar counts in
  exactly one hour (test asserts hour1 + hour2 = trade total).

### 3.3 Signal model
- 8 strategies, evaluated once per completed M5 bar, using M5/H1/H4/D1/W1 bars
  (needs ~160 days history for W1 indicators):
  - From your ideas: `ma_pullback`, `mtf_ma_confluence`, `ma_spread_momentum`,
    `order_block`, `sr_break_retest`.
  - Quant-style additions: `donchian_breakout` (CTA trend), `zscore_reversion` (stat mean
    reversion in ranging H1), `hour_orb` (first-15-min range breakout of each hour).
- Market structure: swing points (strict left / ≥ right), HH/HL trend, S/R by clustering
  swings, unmitigated order blocks (impulse ≥ 1.5·ATR within 3 bars).
- **Selection:** if strategies disagree on direction → stand aside. Else
  score = confidence × learned weight, + 0.05 per extra agreeing strategy (cap 0.95);
  must be ≥ `min_score` (0.55).
- **Filters:** spread ≤ 0.35 × ATR(M5); reward:risk ≥ 1; stop ≥ 2 × spread.

### 3.4 Learning model (`state/strategy_stats.json`)
- Key = (asset class, strategy). Each closed trade adds its R-multiple (P&L ÷ initial risk).
- EWMA of R with α = 0.15; shrinkage n/(n+10) so a few trades can't swing it.
- weight = 1 + shrink × EWMA(R), clamped to [0.3, 1.5].
- Time decay with 14-day half-life pulls weights back toward 1, so a losing strategy
  is retried later (exploration) instead of banned forever.
- It is deliberately simple and robust; it adapts strategy *choice*, not strategy *parameters*.

### 3.5 Known weaknesses of the model (be honest with yourself here)
- Strategy parameters are hypotheses, never validated on real data.
- No correlation limit inside a class (e.g. several USD-short FX trades at once).
- No news filter yet (Phase 2).
- Your production numbers (TLL 5%, HLL 10%, DLL 20%) are extreme: 4 classes × 10% HLL
  = 40% possible loss in one hour in `per_asset` mode. `check-rules` warns.
- "Positive ROI every hour" is a target, not something any strategy can guarantee;
  measure expected value over hundreds of trades.

## 4. Roadmap (in suggested order)

1. Demo test via Mac bridge (fix any broker-specific issues: fill mode, stops level, symbols).
2. Walk-forward backtests on real MT5 CSV exports (`simulate --data-dir`), with doubled
   spread / slippage stress; per-hour and per-session edge report.
3. MQL5 EA guard inside MT5: enforces TLL/HLL/DLL and a dead-man switch even if Python dies.
4. Phase 2: economic-news blackout around :00 / :30 events.
5. Correlated-exposure limit per class.
6. 24/7 hosting: Windows VPS, or Docker (Wine + MT5 + bridge) on Linux VPS; later a cloud
   API (e.g. MetaApi) or other brokers (cTrader, OANDA, IB, ccxt) via new `Broker` adapters.
7. Product layer: per-user settings, kill switch, audit log; get a regulatory opinion before
   onboarding other users' money.

## 5. Command cheat sheet

```bash
source .venv/bin/activate
python -m pytest -q
python -m quant_engine check-rules --rules configs/rules.txt
python -m quant_engine simulate --rules configs/rules.txt --days 2
python -m quant_engine simulate --rules configs/rules.txt --data-dir <csv folder> --start 2026-11-03
python -m quant_engine report --day 2026-12-15 --home var
# MT5 (env: MT5_LOGIN, MT5_PASSWORD, MT5_SERVER; optional QE_BRIDGE_TOKEN)
python -m quant_engine mt5-check --rules configs/rules_demo.txt                 # read-only
caffeinate -dimsu python -m quant_engine run --rules configs/rules_demo.txt --broker mt5-bridge
```

## 6. Code map (short)

```
quant_engine/
  rules.py              rules file parser + Settings (all tunables)
  trading_calendar.py   sessions / hourly windows (Chicago time)
  engine/engine.py      hourly loop, pools, carry hand-over, daily halt, reports
  engine/prep.py        login with retries, account checks, symbol resolution
  bot/tradebot.py       one bot per asset class per hour: scan, select, size, manage, carry
  strategies/           8 strategies (trend.py, price_action.py, quant.py)
  market/               indicators, structure (swings, S/R, order blocks), resampling
  risk.py               HourlyBudget, HourRiskPool, DailyGuard, position_size
  learning/tracker.py   strategy weights
  reporting/            ledger CSVs, daily report
  broker/               base, paper, mt5, mt5_bridge (client), bridge_server (runs in Wine)
```
