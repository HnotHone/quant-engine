# Running against MetaTrader 5 from a Mac (mt5-bridge)

MetaQuotes' `MetaTrader5` Python package only runs on **Windows**, next to an MT5 terminal. On a Mac
we run the terminal plus a Windows Python under **Wine**, and a small bridge server inside that Python.
The engine runs natively on macOS and calls MT5 through the bridge.

```
 macOS (native Python)                       Wine (Windows environment)
┌──────────────────────────┐   JSON / TCP   ┌──────────────────────────────────────────┐
│ quant_engine             │  127.0.0.1     │ bridge_server.py ──► MetaTrader5 package │
│  --broker mt5-bridge     │ ◄────────────► │                         │ (IPC)          │
│  MT5Broker → BridgeClient│     :18812     │                  MT5 terminal ──► broker │
└──────────────────────────┘                └──────────────────────────────────────────┘
```

The bridge only accepts a whitelist of MT5 functions (no arbitrary code). It listens on localhost
only and never logs arguments, because the login call carries your password.

> Start with a **demo account** and `configs/rules_demo.txt`. The engine refuses real-money accounts
> unless you add `--allow-real`.

---

## 1. Install MT5 under Wine

You need a Wine environment ("prefix") that holds both the MT5 terminal and a Windows Python.
Pick **one** option.

### Option A: Homebrew Wine (recommended: full control over the prefix)

```bash
# Apple Silicon only: Wine runs through Rosetta 2
softwareupdate --install-rosetta --agree-to-license

brew install --cask --no-quarantine wine-stable
export WINEPREFIX="$HOME/.mt5wine"          # put this in ~/.zshrc too
wineboot -u                                  # creates the prefix (first run takes a minute)
```

Download `mt5setup.exe` from metatrader5.com, or your broker's MT5 installer (it comes preconfigured
with the broker's servers), then:

```bash
wine ~/Downloads/mt5setup.exe
```

### Option B: reuse MetaQuotes' official "MetaTrader 5.app" for Mac

The Mac app is MT5 bundled with its own Wine. If it's already installed and logged in, you can
install Python into **its** prefix. Paths vary between app versions, so locate them first:

```bash
find "/Applications/MetaTrader 5.app" -type f -name "wine*" -path "*bin*" 2>/dev/null   # its wine binary
ls -d "$HOME/Library/Application Support/"*metaquotes* 2>/dev/null                       # its prefix
```

Then use those paths in place of `wine` and `WINEPREFIX` below, e.g.

```bash
export WINEPREFIX="$HOME/Library/Application Support/net.metaquotes.wine.metatrader5"
alias wine="'/Applications/MetaTrader 5.app/Contents/SharedSupport/wine/bin/wine64'"
```

If anything misbehaves, fall back to Option A.

## 2. First login in the terminal (once)

1. Start the terminal: `wine "C:\\Program Files\\MetaTrader 5\\terminal64.exe" &`
   (Option B: just open the MetaTrader 5 app.)
2. **File → Open an Account** → your broker → log in to a **demo** account. Tick "save password".
3. Toolbar: switch **Algo Trading** on (green). Under **Tools → Options → Expert Advisors**,
   tick **Allow algorithmic trading**.
4. In **Market Watch**, right-click → **Show All**, and note how your broker names the symbols
   (e.g. `XAUUSD.m`, `USTEC`). The engine maps common variants automatically.

Leave the terminal running.

## 3. Install Windows Python + the MetaTrader5 package (inside Wine)

Download the **Windows installer (64-bit)** for Python 3.11 from python.org
(e.g. `python-3.11.9-amd64.exe`). 3.11 is the safest choice for the `MetaTrader5` package. Then:

```bash
wine ~/Downloads/python-3.11.9-amd64.exe /quiet InstallAllUsers=0 PrependPath=1 Include_test=0

ls "$WINEPREFIX/drive_c/users/"                       # your Wine user name, usually your mac user
export WPY="C:\\users\\$USER\\AppData\\Local\\Programs\\Python\\Python311\\python.exe"
wine "$WPY" --version                                 # -> Python 3.11.x
wine "$WPY" -m pip install MetaTrader5
```

## 4. Start the bridge (inside Wine)

The bridge is a single standalone file. Copy it into the Wine C: drive and run it:

```bash
mkdir -p "$WINEPREFIX/drive_c/qe"
cp quant_engine/broker/bridge_server.py "$WINEPREFIX/drive_c/qe/"
wine "$WPY" "C:\\qe\\bridge_server.py"                # -> "MT5 bridge listening on 127.0.0.1:18812"
```

Keep this terminal tab open. `--verbose` logs each call name; arguments are never logged.

## 5. Check the connection from macOS (read-only, places no orders)

In a second terminal tab, in this repo:

```bash
source .venv/bin/activate
export MT5_LOGIN=12345678          # demo account number
export MT5_PASSWORD='...'          # never put it in the rules file or in git
export MT5_SERVER='YourBroker-Demo'  # exactly as shown in the MT5 login dialog

python -m quant_engine mt5-check --rules configs/rules_demo.txt
```

Expected output:

```
1. Connecting to MT5 via bridge 127.0.0.1:18812 as 12345678 @ YourBroker-Demo ...
   OK
2. Terminal: build 4xxx, connected=True, algo trading allowed=True
3. Account 12345678: DEMO, balance 10,000.00 USD, ...
4. Server time: UTC+2
5. Symbols from your rules:
   Metals  XAUUSD       bid 2650.12  spread 0.2  last M5 bar 2 min ago | contract 100, lots 0.01..100 step 0.01
   FX      EURUSD       ...
Done. No orders were placed.
```

Fix anything marked FAIL / WARNING / NOT AVAILABLE before going further.

## 6. Run the engine on the demo account

```bash
caffeinate -dimsu python -m quant_engine run --rules configs/rules_demo.txt --broker mt5-bridge
```

`caffeinate` keeps the Mac awake. The engine waits for the next session hour (sessions run
Sun 19:00 to Fri 15:00 CT) and preps 15 minutes before it.

What to watch the first day:

| Where | What |
|---|---|
| MT5 terminal → Trade / History tabs | Orders with comments like `qe:metals:ma_pullback`, magic `770077` |
| `var/logs/tradebot_<class>_<time>.log` | Why each trade was taken or skipped |
| `var/logs/alerts.log` | Login failures, missing symbols, daily limit |
| `var/reports/<day>/report.md` | Daily report after 15:00 CT |

Check that every order in the terminal appears in the bot logs with the same lot size, SL and TP.

## Troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| `MT5 bridge not reachable` | Bridge not running, or a different port (`--bridge-port`). |
| `initialize failed (-10005 / IPC timeout)` | Terminal not running or not found. Start it, or set `MT5_TERMINAL_PATH="C:\Program Files\MetaTrader 5\terminal64.exe"`. |
| `authorization failed (-6)` | Wrong login/password/server. After 3 failed hours the engine stops trying to avoid a broker lockout; restart it once fixed. |
| `retcode 10027` on orders | Algo Trading is off in the terminal toolbar. |
| `retcode 10030` (unsupported filling) | Broker-specific filling mode; please send me the log line. |
| `retcode 10016` (invalid stops) | Stop too close for this symbol's minimum stop distance; the trade is skipped. |
| Symbol `NOT AVAILABLE` | Use the broker's exact name in the rules (see Market Watch → Show All). |
| Server time looks wrong at weekends | Pass `--server-utc-offset 2` (or 3 in summer for most EU-based brokers). |
| `pip install MetaTrader5` fails | Use 64-bit Windows Python 3.11 inside Wine, not macOS Python. |

## Remote bridge (optional)

To run the engine on a different machine from the terminal (e.g. MT5 on a Windows VPS), start the
bridge with a shared token and a non-local interface. Only do this over a VPN or SSH tunnel, never
the open internet:

```bash
QE_BRIDGE_TOKEN='long-random-string' python bridge_server.py --host 0.0.0.0     # VPS
QE_BRIDGE_TOKEN='long-random-string' python -m quant_engine run --broker mt5-bridge --bridge-host <vps-ip> ...
```

Simpler and safer: `ssh -L 18812:127.0.0.1:18812 user@vps` and keep the bridge on localhost.
