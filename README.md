# VigilantTrader — Positional Edition

A headless market monitor that runs on your own Mac and sends one plain-English email a day about the
stocks you hold and watch. It is written for an owner who is not a developer or a market expert.

**It is a monitor, not a stock picker.** It has no screener and no valuation model, so it cannot tell you
what to buy. What it does is watch what you already own, and refuse to claim anything it has not tested.

**Nothing becomes a BUY or SELL without passing a backtest with a hold-out period.** About 60 rule variants
have been tried and 60 failed, which is recorded as "no edge" rather than tuned until something passed. One
exit rule has ever passed, in December 2026. Expect quiet months — that is the system working, not breaking.

---

## What the emails look like

Every figure in these screenshots is invented — the prices, totals and percentages come from a random walk,
not from anyone's account. The ticker names are the same examples the docs use. Regenerate them with
`venv/bin/python docs/screenshots/render_samples.py`.

A weekday alert, sent only when something actually changed:

![A weekday rule alert](docs/screenshots/01-weekday-alert.png)

The Sunday email opens with where you stand:

![The Sunday portfolio summary](docs/screenshots/02-sunday-portfolio.png)

...and describes how each holding behaves, without telling you what to do about it:

![Room and trend sections](docs/screenshots/03-sunday-room-and-trend.png)

Notice what every section does: it puts a **count** beside each percentage. "2 of 252 days" is a fact you
can check; "unusual" is not.

---

## How It Works

| When | What |
|---|---|
| Weekdays 8:00 AM | One email: anything that happened, plus a news brief. Nothing to say means no email |
| Weekdays 4:15 PM | Runs every ticker through 7 gates; checks exit rules and drawdowns on holdings |
| Weekdays 6:30 AM | Reads any new quarterly results filed at the SEC and rewrites them in plain English |
| Daily 7:30 AM | Company headlines, filtered by keyword |
| Daily 5:00 AM | Scores how past signals actually turned out at 30 and 60 days |
| Sundays 8:00 AM | The full review: holdings, goal pace, drops in context, concentration, room, trend, dates ahead |
| First Sunday monthly | Re-runs the backtest over about 10 years and refreshes every verdict |

---

## The 7 Gates

These decide whether a signal is logged. **No combination of them has passed a backtest**, so a signal has
never set a BUY label, and a High-confidence signal has fired about twice in ten simulated years. They are
documented because they run, not because they are known to work — see `docs/evidence.md` for what the live
record says about them.

| Gate | Rule |
|---|---|
| Market Regime | SPY above 200-day SMA (bull market active) |
| Weekly Trend | Stock above 30-week SMA (directional bias confirmed) |
| MA Stack | Price > 50-SMA > 200-SMA (healthy trend structure) |
| Confluence | ≥2 of: S/R touch, Volume spike >150%, RSI(21) divergence, 52w high breakout |
| Persistence | 2 consecutive daily closes confirming the direction |
| Earnings Blackout | No earnings within 10 trading days |
| Relative Strength | Outperforming SPY on 63-day basis |

**High Confidence** = all 7 pass  
**Medium Confidence** = 5-6 pass (flagged as such)  
**Not Confirmed** = fewer than 5 (no email sent)

---

## Setup

### Requirements
- Python 3.9+
- macOS (or any Linux/Windows machine that runs continuously)
- Gmail account with an [App Password](https://support.google.com/accounts/answer/185833)

### Install

```bash
git clone https://github.com/CodeBlueMD/vigilant-trader.git
cd vigilant-trader
bash setup.sh
```

### Configure

Edit `.env`:

```env
SMTP_USER=your@gmail.com
SMTP_PASSWORD=your_app_password
ALERT_RECIPIENT=your@gmail.com
GROQ_API_KEY=gsk_...

HOLDING_TICKERS=IBIT,QQQM,GLD
WATCHLIST_TICKERS=VFV.TO,AAPL,TSLA,SPY,NVDA,TSM,CRWD,NFLX,AMZN,GOOGL
AVAILABLE_CAPITAL_USD=5000
```

### Run

```bash
source venv/bin/activate
python main.py
```

On macOS, double-click `VigilantTrader.command` for a one-click start.

---

## AI Stack

- **Primary:** Claude Code on this Mac, using your Claude plan login (`claude auth login`), with tools off and no API key
- **No backup model.** If Claude fails, the email says "AI analysis failed" and why

The AI explains confirmed signals only. It never overrides the quantitative gates.

---

## Key Constraints (Never Break)

- Zero AI API cost — Claude plan login only
- AI is advisory only — every output includes a disclaimer
- App keeps running on quant-only signals if AI is offline
- 30-second AI timeout
- No trade execution — monitor and alert only

---

## Recommendations and Evidence

The Sunday email labels every ticker BUY, SELL, HOLD or WAIT. Labels are mechanical:

- BUY or SELL needs a triggered rule that passed the backtest. Anything unproven is shown as a fact but cannot change the label.
- Missing or out-of-date backtest results (older than 45 days) block every BUY and SELL.
- AI only writes a summary of these outputs. It never sets a label, and headlines never affect one.

`backtest.py` replays the gates and exit rules over about 10 years (next-day entry, no hindsight) and refreshes on the first Sunday of each month. Run it by hand with `venv/bin/python backtest.py`. It ignores taxes and costs, skips the earnings gate, and uses today's watchlist, so past winners flatter raw returns.

Holdings also get an email the day an exit rule turns on, with that rule's tested trade-off for that ticker.

A daily 7:30 AM check emails company-specific headlines (lawsuits, downgrades, hacks and similar) from the last day, if there are new ones. The keyword filter is untested and never changes a label.

The Sunday email also shows your positions from `PORTFOLIO_HOLDINGS_JSON`. To add a rough tax line, set `CAPITAL_GAINS_TAX_RATE_PCT` in `.env` to your own all-in rate on a realized gain. Portfolio figures are never sent to the AI service.

Tests: `venv/bin/python -m unittest discover tests`

---

## Accuracy Tracking

Every alert is logged to `vigilant.db`. The system automatically evaluates outcomes at 30 and 60 days. The monthly report shows:

- Win rate by confidence level (High vs Medium)
- Average return per signal
- Best and worst performing tickers

**This is for honesty, not tuning.** `docs/evidence.md` records what the live log actually shows: the 34
signals logged in mid-2026 beat the S&P 500 in only 10 of 34, averaging 3.5 points worse over 30 days. None
reached the inbox, because all were Medium and only High is emailed. Do not adjust rules until one passes —
that fits the past instead of finding an edge.

---

## Run as a Background Daemon (macOS)

To run VigilantTrader automatically on login and keep it alive without a Terminal window:

```bash
bash install_daemon.sh
```

This installs a launchd agent that:
- Starts automatically when you log in
- Restarts within 30 seconds if it crashes
- Runs silently in the background — no Terminal window needed
- Lock your screen and walk away — it keeps running

**Energy settings** — System Settings → Energy → Power Adapter:
- ✓ Prevent automatic sleeping when display is off
- ✓ Enable Power Nap
- ✓ Wake for network access

**If your project is in `~/Desktop` or `~/Documents`** — System Settings → Privacy & Security → Full Disk Access → add `/bin/bash` (press `Cmd+Shift+G` in the file picker and type `/bin`).

To manage the daemon:
```bash
# Check status (should show a PID, not -)
launchctl list | grep vigilanttrader

# Watch logs live
tail -f vigilant.log

# Stop
launchctl bootout gui/$(id -u)/com.codebluemd.vigilanttrader

# Restart
launchctl kickstart gui/$(id -u)/com.codebluemd.vigilanttrader
```

### Common macOS launchd Issues

**Daemon shows `EX_CONFIG (78)` and never starts**

Three possible causes, check in order:

1. **TCC blocks log file** — launchd opens `StandardOutPath`/`StandardErrorPath` before exec-ing your program. Files in `~/Desktop`, `~/Documents`, `~/Downloads` are TCC-protected. The install script already handles this by pointing stdout/stderr to `/dev/null` (the app writes its own log via Python's `FileHandler`).

2. **Gatekeeper rejects Homebrew Python** — launchd can't exec non-system Python binaries directly. The install script handles this with a `/bin/bash` wrapper (`run_daemon.sh`).

3. **Poisoned label** — after repeated crashes, launchd's persistent state database throttles the label indefinitely. `bootout`/`bootstrap` doesn't clear it. Fix: run `install_daemon.sh` again (uses a clean label) or reboot.

**Diagnosis:**
```bash
# See actual state and last exit code
launchctl print gui/$(id -u)/com.codebluemd.vigilanttrader

# Test if launchd can access your project directory
# (create a one-shot plist that runs: ls ~/Desktop > /tmp/test.txt)
# If /tmp/test.txt is empty after loading → TCC is blocking
```

---

## Could you run this yourself?

Yes, with real work. Nothing here is locked to one machine — `run_daemon.sh` and `install_daemon.sh` derive
their own paths, `.env.example` covers every setting the app reads, and all modules compile on Python 3.9
through 3.14. But be clear about what you are adopting.

**You will need**

- A Mac or Linux box that stays on. The daemon install is macOS `launchd`; on Linux write a systemd unit.
- A Gmail account with an [App Password](https://support.google.com/accounts/answer/185833).
- The Claude Code CLI, signed in with a Claude plan, for the plain-English parts. Without it the app still
  runs and simply says the AI was unavailable. There is no paid API anywhere, by design.
- Your own `.env`: tickers, holdings, recipient. Then run `venv/bin/python backtest.py` once, or every BUY
  and SELL stays blocked.

**What will not transfer**

- **The verdicts.** Exit rules are backtested against *your* tickers. The one rule that passed here passed
  for gold, over this history. On your holdings, most likely nothing passes — and the honest answer is then
  to hold, not to loosen the test until something passes.
- **Canadian dollars are baked in.** Portfolio totals, the `CAD=X` conversion and the `.TO` suffix rule are
  hardcoded, not configurable. Outside Canada you would see "CA$" totals and a pointless FX step. Fixing it
  means a base-currency setting in `config.py` and the places listed in `docs/system.md`.
- **The dependency pins.** `requirements.txt` is unpinned, and yfinance already emits deprecation warnings
  against newer pandas. Pin versions before relying on it.
- **The tested verdicts in `docs/evidence.md`** were produced against one particular set of tickers. They
  are kept because the method and the failures are the useful part, not because the conclusions are yours.

**What you would actually be getting:** a careful monitor with an unusually strict evidence rule, which has
so far concluded that it has no edge and says so. That is worth having if you want to be talked out of bad
decisions. It is not worth having if you want to be told what to buy.

---

## Disclaimer

This tool is for informational purposes only. It is NOT financial advice. Always do your own research before making any investment decision.
