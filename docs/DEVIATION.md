# How far the re-scoped project is from the original idea

Written 2026-12-16 when moving from branch `phase1` (live MT5 trade bot) to `labelbox`
(offline market-fuzzing system, option C). Original idea: `docs/ProjNotes.txt` and `docs/MonkeyMaker_Requirements.*`.

## Short answer

- **Code: small deviation.** About 14% of the package was removed (≈ 490 lines of MT5 adapter
  and bridge, plus ≈ 90 lines of CLI). The engine, bots, strategies, risk limits, learning,
  reports, calendar and rules format are unchanged. 57 of 71 tests remain; the other 14 covered
  removed MT5 code.
- **Purpose: large deviation.** The original goal was a live money machine ("positive ROI every
  hour", MT5, 24/7, later a retail product). The new goal is to **show the engine's loss limits
  can't be broken**, or to find the exact price path that breaks them, offline on paper. Success
  used to mean making money. Now it means a checkable correctness claim.
- **New code on top: large addition.** Option C adds three new parts built from scratch: a Rust
  simulation kernel, a Rust-vs-Python cross-check, and a coverage-guided fuzzer with a shrinker.
  The existing Python engine becomes the *reference* the Rust kernel must match. It's no longer
  the product. Expect the new code to be larger than the existing engine.
- **Language: new.** The project was pure Python; it becomes Python + Rust.
- **Spirit: partly kept.** The risk rules (TLL / HLL / DLL) were your own core safety idea. The
  new project is built on them rather than replacing them.

## Requirement by requirement

| Original requirement | Now | Deviation |
|---|---|---|
| Money machine for retail traders, later a product | Out of scope for this project | **Dropped** |
| Configurable positive ROI every hour | `REWARD` target kept in rules; it's no longer a success claim | Reframed |
| Intended for MT5 users | MT5 code removed (still on `phase1` and in history) | **Dropped** |
| "Not a backtesting environment, must run live" | Runs only on the paper broker, on recorded or synthetic bars | **Reversed** |
| Run in the background 24/7/365 | `run` still works (real-time clock, paper broker); not a deliverable | Kept in code, not in scope |
| Trading day 7 PM–3 PM CT, Sun–Fri, hourly windows | Unchanged | None |
| Step 1: wake 15 min before the hour | Unchanged | None |
| Step 2: log in to MT5, 2 retries, no lockout, alert | Retry/alert/pause logic kept against the paper broker's simulated failures; real login removed | Partial |
| Step 2: check the assets exist at the broker | Unchanged (checked against the paper symbol catalog) | None |
| Step 3: one trade bot per asset class | Unchanged | None |
| Step 4: own log file per bot | Unchanged | None |
| Strategies: price action, order blocks, structure, S/R, MAs, MTF MAs, wide-MA momentum, plus quant ideas | All 8 unchanged in Python; **not** ported to Rust and not fuzzed (the fuzzer generates order intents instead) | None in code; out of the new core |
| TLL per trade, HLL per hour | Unchanged in Python, re-implemented in Rust; **now the center of the project** (invariants P1, P2, P5) | Strengthened |
| Step 5: 20% daily loss limit | Unchanged; first fuzzer target (multi-bot DLL overshoot) | Strengthened |
| Step 7: daily report by asset and hour | Unchanged | None |
| Learn from what worked and evolve | Kept as hand-written statistics (EWMA weights); no AI/ML | None (wording only) |
| Rules as a static text file | Unchanged | None |
| Phase 2: news blackout, manual run per class | Still roadmap; offline would need a recorded news calendar | Unchanged (deferred) |
| New note: focus on a few fast-moving assets and ride momentum | Not part of this project; the Rust kernel can later replay years of bars fast enough to study it | Deferred |

Roughly: of the ~18 original points, **11 are unchanged**, 2 are strengthened, 2 are partial or
reframed, and 3 are dropped or reversed (live trading, MT5, product). The 3 dropped points are
exactly the ones that defined the business goal.

## What you give up

- Time: ~12 sessions, and part of it in a new language (Rust).

- No real trades, no real P&L, no demo-account validation in this project.
- No evidence the strategies make money. (Synthetic data never showed that anyway; only
  recorded-bar backtests can, and only with care.)

## What you gain, including for the original goal

- **The fuzzer protects the money machine.** If the loss limits can be broken on paper, they can
  be broken with real money. One real flaw is already known: with `risk_scope: per_asset` and
  your numbers (DLL 20%, HLL 10%, 4 bots), the bots can together risk ~2× the daily budget.
  That would matter on the first bad live day.
- **The way back is short.** The engine only talks to the `Broker` interface. Re-attaching the
  MT5 adapter from `phase1` is a small merge; the tested risk layer comes with it unchanged.
- Gap and slippage modelling from the fuzzer makes later backtests more honest.
- The Rust kernel is a fast backtester as a side effect: 40 symbols × 5 years of 1-minute bars
  in minutes is the target. That's what the momentum-shortlist idea needs.

## Suggested order to return to the original idea afterwards

1. Finish the fuzzer and fix every violation it finds (this project).
2. Backtest the fast-moving momentum shortlist on recorded bars, using the Rust kernel.
3. Bring back the MT5 adapter from `phase1`; run on a demo account.
4. Only then consider live money, with an in-terminal EA guard as a second safety net.
