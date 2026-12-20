# System: jobs, holdings and files

| When (Toronto time) | Job | What happens |
|---|---|---|
| Daily 5:00 AM | Evaluations | Scores tracked signals at day 30 and day 60, and compares them with SPY. Also measures news scores and trades |
| Daily 7:30 AM | News check | Queues up to 5 new company-specific headlines for the next email |
| Daily 7:45 AM | News scores | AI scores up to 3 new headlines per ticker from -2 to +2. Stored only, and never affects a label |
| Weekdays 6:30 AM | Company results | For each company holding (Yahoo type EQUITY; funds and gold skipped), finds its newest quarterly results filing at the SEC: an 8-K with item 2.02, or a 6-K whose press release says it reports quarterly results (last 120 days). If not yet summarized, Claude reads the press release plus CFO commentary or slides (trimmed to about 18,000 characters, keeping the headline and outlook sections and cutting tables and legal boilerplate first) and writes 4-6 plain lines: the quarter vs a year ago, next quarter's outlook, any new risk the document states. Thrown away if it has advice words (buy, sell, hold, should, recommend, likely...) or any number not in the document (retried up to 3 days). Goes in that morning's email under "Company results (AI summary of the official report, unverified)"; the Sunday email repeats the latest one per company if filed in the last 14 days. If Claude fails, one line says results came out and it will try again tomorrow. Skipped with one log warning if `SEC_CONTACT_EMAIL` is blank. Took about 3-4 seconds per company on 2026-11-29 |
| Weekdays 8:00 AM | Daily email | Sent only when something happened: a queued alert (drawdown, exit rule, signal), a holding that had a bigger day than usual, or news about a holding (3-6 sentence AI summary, no links; plain titles and the AI failure note if Claude fails). "Bigger than usual" = the latest close-to-close move is at least 2x that holding's usual daily move, where usual is the standard deviation of its daily % changes over the previous 252 trading days (fixed in advance, not tuned; about 1 day in 20 per holding). No daily rule labels or warning-sign counts. No email on a quiet day, unless the last weekday's analysis didn't finish, which adds a warning |
| Weekdays 4:05 PM | Trade journal | Reads new "order has been filled" emails from Gmail, read-only |
| Weekdays 4:15 PM | Analysis | Checks the 7 gates, drawdowns and exit rules. Anything that fires goes in the next morning's email |
| Sundays 8:00 AM | Weekly summary | One short email: anything queued, then total value in CAD and the week's change ("Nothing needs a decision" unless a tested rule is on); a holdings table (share, week, since bought with months held, % below 1-year high, exchange-rate note); pace against `YEARLY_GAIN_GOAL_PCT`; "Is this drop unusual?" (each holding's fall against its worst in about 10 years and recovery time, and a mix like yours; history, not a forecast); how spread out the money is (chip makers, tech, look-through into the fund's top 10, which holdings move together); "How much room each holding needs", the typical day and two of them against where that sits below the latest price, with how many of the last 252 days fell further (description, never a stop recommendation); "Trend so far", every ticker but SPY ordered by its 6-month difference from the index with a count of months it beat the index and whether it is above its own 200-day average (description, never a signal, and it cannot change a label); dates ahead (Fed, inflation, results); the AI news brief; and the watchlist's 3 biggest drops. Each section is built separately, so a failure drops only that section. All computed locally; portfolio figures never go to the AI. Trade journal and news score jobs still run but aren't in the email. On the first Sunday of the month, also refreshes the backtest and adds a line on signal accuracy |

If the Mac was asleep at job time, the job runs on wake, up to 6 hours late.

**Current list.** Holdings: QQQM, TSM, NVDA and GLD (a stand-in for physical gold). Watchlist: IBIT, VFV.TO, AAPL, TSLA, SPY, CRWD, NFLX, AMZN, GOOGL. PEPE is left out on purpose because the position is tiny.

### New files

| File | Role |
|---|---|
| `backtest.py` | Replays the gates and exit rules over about 10 years, and writes `backtest_results.json` |
| `exit_rules.py` | The three exit rules, shared by the live check and the backtest |
| `recommendations.py` | Sets BUY, SELL, HOLD and WAIT labels, and builds the exit alerts and weekly brief |
| `plain_summary.py` | Plain-English wording helpers, the weekday "bigger than usual" move check, and `how_often`, which pairs a percentage with the count behind it |
| `news.py` | Headlines, Fed and inflation dates, and fund holdings. Owns all Google News rate limiting: 30-minute cache per search term, 1.5s spacing, retry on a throttle. Callers add no spacing of their own |
| `portfolio.py` | Position values and gains. These figures never go to the AI |
| `news_scores.py` | Stores AI headline scores and checks them against later prices at about 1 week, 1 month and 2 months |
| `earnings_reports.py` | Finds each company holding's quarterly results at the SEC and has Claude summarize them in plain English, with number and advice-word checks |
| `trade_journal.py` | Records filled orders from Gmail and compares them with SPY at 30 and 60 days. Only trusts emails that pass Gmail's sender checks, skips crypto, and doesn't change holdings |
| `tests/` | Run with `venv/bin/python -m unittest discover tests`. Tests use a temporary log and database |

## Architecture

```
main.py          → starts scheduler, keeps process alive
scheduler.py     → APScheduler: analysis weekdays 4:15 PM ET, evals 5 AM, news 7:30 AM, Sunday 8 AM
positional_analyst.py → 7-gate signal engine (core logic)
technical_analysis.py → D1/W1 indicators (SMA, RSI, ATR, divergence)
data_fetcher.py  → yfinance daily/weekly/earnings
ai_engine.py     → Claude Code only (explains rule outputs and sorts headlines, never overrides gates)
accuracy_tracker.py → logs signals, evaluates 30d/60d outcomes
email_system.py  → SMTP send, positional alert + weekly summary + monthly report templates
database.py      → SQLite: positional_signals, consecutive_closes tables
backtest.py      → 10-year replay of gates and exit rules, sets the evidence for labels
exit_rules.py    → exit rules shared by the live check and the backtest
recommendations.py → BUY/SELL/HOLD/WAIT labels (rules only), exit alerts, weekly brief
plain_summary.py → plain-English helpers, weekday "bigger than usual" move check
weekly_summary.py → the Sunday email's sections (headline, holdings, goal, drops, spread, room, trend, dates, results)
news.py          → headlines, Fed and inflation dates, fund holdings
earnings_reports.py → SEC results filings → short AI summary (numbers checked against the filing)
portfolio.py     → position values and gains (never sent to AI)
config.py        → all env vars loaded here
```

## Holdings and watchlist (set in .env)

**Holdings (position management alerts):** QQQM, TSM, NVDA, GLD (proxy for physical gold)  
**Watchlist (entry opportunity alerts):** IBIT, VFV.TO, AAPL, TSLA, SPY, CRWD, NFLX, AMZN, GOOGL
