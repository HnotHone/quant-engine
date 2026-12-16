# Proposal: a deterministic market-fuzzing system for a multi-bot trading engine

Revised 2026-12-16 (option C: simulator + cross-check + fuzzer). Branch `labelbox`.

## In one paragraph

We already have a Python trading engine whose safety depends on its loss limits (per trade,
per hour, per day). This project builds, from scratch, the system that **tries to break those
limits**. It has three parts:
1. **Simulator:** a fast, perfectly repeatable market in Rust.
2. **Cross-check:** every scenario runs in both Rust and the existing Python engine, and the two
   must agree on every trade and every cent.
3. **Fuzzer:** a coverage-guided search that steers toward near-failures, keeps only price moves a
   real market could produce, and shrinks every failure to a minimal, replayable test.

Everything runs offline on the desktop, on paper, with recorded or generated price data.

## Eligible project

- Runs entirely on the offline Linux desktop: Rust (cargo, std-first), Python 3.12, numpy, pandas,
  pytest. No internet, no Docker, no Windows, no GPU.
- Paper broker only. No live broker, no MetaTrader 5, no credentials, no real or funded money,
  no commercial-product framing. (The MT5 code exists only in old git history and isn't part of this.)
- Data: generated price paths (seeded), plus optional recorded bar files packed into the upload.
- No AI model development. The engine's "learning" is hand-written statistics (an EWMA of each
  strategy's results); there's no PyTorch, scikit-learn or trained model, and none is planned.

## Languages and stack

| Part | Today | Planned in this project |
|---|---|---|
| Trading engine (calendar, bots, 8 rule-based strategies, risk limits, reports) | Python, numpy, pandas; 57 tests | Becomes the **reference implementation** |
| Paper broker + simulator | Python | Extended with scripted scenarios and failure injection |
| Simulation kernel | none | **Rust**, standard library first; any crates only if on the mirror |
| Fuzzer, shrinker | none | **Rust** |
| Cross-check harness | none | Python + Rust; they exchange JSON-lines traces through files and pipes (no FFI build tooling needed) |

## The scope boundary (what is compared)

Strategies stay in Python. The fuzzer doesn't generate strategy signals; it generates
**scenarios**:
- price events per symbol (moves, gaps, spread widening);
- **order intents** ("bot FX wants to go long EURUSD with a stop 20 pips away", at a given time);
- **failures** (partial fill, rejected close, delayed close, login failure for an hour).

Both implementations execute the same scenario through the same rules: fills, stop-loss and
take-profit, position sizing, per-hour pools (`per_asset` and `account`), the daily guard, the
end-of-hour `close_all` / `carry_winners` handover, and the halts. Each writes a canonical trace.

## Correctness claims (the invariants)

| Id | Claim |
|---|---|
| P1 | Per trade: realized loss ≤ TLL + gap allowance |
| P2 | Per pool per hour: loss ≤ HLL + gap allowance |
| P3 | Per day: equity stays above the DLL floor except by the gap allowance |
| P4 | Accounting: a carried trade's P&L is split across hours with nothing counted twice or lost |
| P5 | After a halt (HLL hit, day halted), no new entry is ever opened |

The **gap allowance** is the only permitted overshoot: Σ volume × (price gap beyond the stop).
It's caused by the market and stated explicitly; anything beyond it is a bug.
Known violation today: in `per_asset` mode the daily guard ignores other bots' open risk, so 4 bots
can together risk about 2× the daily budget (P3).

## The three hard problems

1. **Deterministic, fast simulation.** An event-driven kernel where the same seed produces the
   same trace byte for byte, across runs and across thread counts, at the scale below. Money and
   prices use integer units (ticks, minor currency units) so nothing depends on float ordering.
2. **Exact agreement with a reference.** The Python engine uses floats, Rust uses integers. They
   must agree on every event, fill and halt, with P&L equal after rounding to the cent. Any
   disagreement is shrunk automatically to a minimal reproduction.
3. **Finding rare failures with realistic markets.** Coverage-guided search over risk-state
   features (pool nearly exhausted, halt firing with trades open, carry handover with a gap…), with
   a corpus, mutation operators and delta-debugging shrinking. Every counterexample must be
   **realizable**: gaps come from a simple order-book depletion model with bounded jumps, not
   arbitrary prices.

## Scale targets (stated up front, measured in the write-up)

- Replay: 40 symbols × 5 years of 1-minute bars (≈ 75 million bars) through the Rust kernel in
  ≤ 2 minutes on 4 cores.
- Fuzzer: ≥ 50,000 scenarios per second on 4 cores (one scenario = one trading day, 4 bots).
- Cross-check: ≥ 1 million scenarios run through both implementations with zero mismatches.

These are targets; the write-up reports measured numbers either way.

## Success bar (checkable)

1. **Planted bugs:** 15 deliberate bugs in the risk/broker logic (e.g. drop the open-risk term,
   round lot sizes up, `<` vs `<=` at the halt threshold, forget a carried trade's baseline,
   size against start-of-day equity). The fuzzer finds **all 15**, each shrunk to ≤ 10 events, and
   finds them faster than a plain random search baseline (median time-to-find reported per bug).
2. **Cross-check:** zero Rust/Python mismatches over ≥ 1 million scenarios on the fixed code.
3. **Real bug:** the multi-bot daily-limit overshoot is found automatically, fixed in both
   implementations, and locked in by a generated regression test.
4. **No false alarms:** zero invariant violations on the fixed code over the full fuzzing budget.
5. **Determinism:** the same seed gives an identical trace hash on 1, 2 and 4 threads.
6. **Scale:** the targets above measured and reported.
7. Everything runs with `cargo test`, `python -m pytest` and one `fuzz` command, offline.

## Sessions

| # | Work | Done when |
|---|---|---|
| 1 | Scenario format (JSON): price events, order intents, failures. Python executor drives the paper broker + risk layer from a scenario; P1–P5 checked after every step | Hand-written scenarios run; invariants report pass/fail |
| 2 | Reproduce the daily-limit overshoot as a scenario; canonical trace format + trace hash | Failing scenario committed as an (expected-fail) test |
| 3 | Rust kernel: deterministic event queue, integer money/prices, clock, calendar | Same seed → same trace hash, tested |
| 4 | Rust broker model: fills, SL/TP, gaps, slippage, partial fills, rejects, delays | Unit tests mirror the Python paper broker's |
| 5 | Rust risk layer: sizing, per-hour pools (both scopes), daily guard, carry handover | Rust passes the session-1 scenarios |
| 6 | Cross-check harness: run both, diff traces, report first divergence | 100k scenarios, mismatches triaged |
| 7 | Shrinker (delta debugging) + pytest/cargo test generator | Any failure → minimal saved test |
| 8 | Coverage-guided fuzzer: risk-state features, corpus, mutations; random baseline | Finds the real overshoot unaided |
| 9 | Realizability: order-book depletion gap model, bounded jumps | Counterexamples pass the realizability check |
| 10 | Planted-bug suite (15) in both implementations + benchmark runner | All 15 found; guided vs random table |
| 11 | Scale + multi-core + determinism across thread counts; fix the engine's real bugs | Targets measured; 1M cross-check clean |
| 12 | Write-up: claims, what's verified within which bounds, what isn't, measured numbers | Report in `docs/` |
