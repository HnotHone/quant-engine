# Application answers (2026-12-16)

These match `docs/PROPOSAL.md` and the code on branch `labelbox`. Paste each section into its form field.

---

## Project explanation

I'm building a deterministic market simulator and fuzzer that tries to break the loss limits of
a multi-bot trading engine, and proves it found every planted bug. Everything runs offline, on
paper, with made-up or recorded price data. There's no live broker, no credentials and no real money.

**What exists today:** a Python paper-trading engine (about 3,000 lines, 57 tests). It runs
hourly trading windows on a simulated clock, with one bot per asset class (metals, FX, indices,
crypto), 8 rule-based strategies, and three layers of loss limits: per trade, per hour per pool,
and per day. A paper broker fills orders on synthetic or recorded bars.

**What I'll build:**
1. **A Rust simulation kernel.** It's event-driven and deterministic, with integer prices and
   money, and models fills, stop-loss and take-profit, gaps, slippage, partial fills, rejected
   orders, position sizing, the hourly pools and the daily halt. Scale: 40 symbols × 5 years of
   1-minute bars (about 75 million bars) replayed in 2 minutes or less on 4 cores.
2. **A cross-check against a reference.** The existing Python engine is the reference
   implementation. Every scenario runs through both, and they must agree on every fill, halt and
   P&L figure to the cent. Any disagreement is shrunk automatically to a minimal reproduction.
3. **A coverage-guided fuzzer.** It generates scenarios (price moves and gaps, bots' order
   requests, broker failures) and steers toward near-failures of the loss rules. Counterexamples
   must be realistic: gaps come from a simple order-book model, not arbitrary prices. Each failure
   is shrunk to a short test.

**The hard problem:** exact agreement between a float-based Python reference and an
integer-based Rust kernel over millions of scenarios, while staying byte-for-byte deterministic
and finding rare multi-bot failures. One real failure is already known: with 4 bots, each sizes
trades against the daily limit without counting the others' open risk, so together they can risk
about twice the daily budget. The fuzzer must find this on its own.

---

## Success

Success means all of these pass offline on the desktop, with `cargo test`, `python -m pytest`
and one `fuzz` command:

1. **Planted bugs:** I plant 15 bugs in the risk and broker logic (for example: drop the
   open-risk term, round lot sizes up, `<` instead of `<=` at the halt threshold, forget a carried
   trade's earlier P&L). The fuzzer finds all 15, each shrunk to 10 events or fewer, and faster
   than a plain random search (median time-to-find reported per bug).
2. **Cross-check:** zero Rust-vs-Python mismatches over at least 1 million scenarios.
3. **Real bug:** the multi-bot daily-limit overshoot is found automatically, fixed in both
   implementations, and kept as a regression test.
4. **No false alarms:** zero rule violations on the fixed code over the full fuzzing budget.
   The only overshoot allowed is a price gap past a stop, and that amount is computed and stated.
5. **Determinism:** the same seed gives the same trace hash on 1, 2 and 4 threads.
6. **Scale:** 75 million bars replayed in 2 minutes or less on 4 cores, and at least 50,000
   fuzzing scenarios per second. Measured numbers are reported either way.

**Sessions (about 12):**
1. Scenario file format, and a Python runner that checks the five loss rules after every step.
2. Trace format and hash; the daily-limit overshoot as a failing test.
3. Rust kernel: event queue, integer money, clock, trading calendar.
4. Rust broker model: fills, gaps, slippage, partial fills, rejects.
5. Rust risk layer: sizing, hourly pools, daily guard, carrying winners into the next hour.
6. Cross-check harness: run both, report the first divergence.
7. Shrinker and automatic test generation.
8. Coverage-guided fuzzer plus a random-search baseline.
9. Order-book gap model so counterexamples are realistic.
10. The 15 planted bugs and the benchmark runner.
11. Scale, multi-core and determinism measurements; fix the real bugs.
12. Write-up: what's verified, within which bounds, and the measured numbers.

---

## Languages and stack

**Today (in the repo):** Python 3.12, numpy, pandas, pytest. Engine, strategies, risk limits,
paper broker, simulator, reports. The strategy "learning" is hand-written statistics (a moving
average of each strategy's results); it isn't machine learning.

**Will add:** Rust with cargo, standard library first; any crates only if the mirror has them.
Rust and Python exchange JSON-lines trace files and pipes, so no Python–Rust binding tools are
needed. Optional: SQLite (Python standard library) to store found counterexamples.

**Data:** generated price paths from fixed seeds, plus optional recorded bar files packed into
the upload. No internet is needed.

**Not used:** MetaTrader 5, Windows, Docker, GPU, PyTorch or any ML library, web services,
PostgreSQL, Redis, or any live broker, credentials or real money. MT5 code existed in earlier
history and has been removed.

Everything fits the desktop: 4 cores, 16 GB of memory, offline.
