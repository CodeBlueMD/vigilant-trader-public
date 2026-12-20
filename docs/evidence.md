# Labels and backtest evidence

Read before changing gates, rules or labels.

## How labels work

- **BUY or SELL** needs a triggered rule that passed the backtest. None has so far, so labels are HOLD or WAIT.
- **HOLD** means the owner holds it and no tested rule gives a sell signal. It doesn't mean it's safe.
- **WAIT** means it's on the watchlist and no tested rule gives a buy signal.
- If backtest results are missing or over 45 days old, every BUY and SELL is blocked.
- A drop alone never triggers a buy label, and the emails never say "consider buying". They show the drop, analysts' price targets (labelled as opinions) and what followed similar drops.

## What the backtest found

Period 2016-11-01 to 2026-10-30. Entry is the next day's open, so nothing uses hindsight. The main test is the return about 2 months later (42 trading days) compared with that stock's normal return.

| Rule | Events | Compared with normal | Verdict |
|---|---|---|---|
| High bullish | 1 | +10.1% | Too few to judge |
| High bearish | 1 | -0.5% | Too few to judge |
| Medium bullish | 814 | +0.0% | No edge |
| Medium bearish | 359 | -0.1% | No edge |
| Sharp fall from recent high | 540 | +0.2% | No edge |
| Weekly close below 30-week average | 191 | -0.2% | No edge |
| 20% or more below 1-year high | 137 | +0.2% | No edge |

**What this means:**
- High signals are extremely rare, about two in 10 years. Expect the earnings gate to make them rarer, because the backtest skips it.
- Exit rules can shrink the worst drop, but they cost return. Example, QQQM with the weekly rule: 11.6% a year with a 24.2% worst drop, against 14.8% and 35.0% for holding.
- The protection test needs the worst drop cut by at least 25%, at most 1 point of yearly return given up, and at least 5 years of data. The 6 December 2026 refresh is the first time a holding has passed: GLD with the 20%-off-high rule, worst drop 34.9% down to 25.0% for 0.1 points of yearly return, over 10 years of data. Mechanically that makes Gold's label SELL for as long as that rule is on. IQQ has too little history to test, and it's skipped.
- The 5-year minimum was added after seeing IBIT pass on under 2 years of data. It only makes the test stricter.
- NFLX passed on 2 rules, but that's 2 of 39 combinations, and it isn't a holding. It isn't treated as evidence.

**Limits:** uses today's watchlist, which flatters past winners. Ignores taxes and trading costs, and skips the earnings gate.

Don't keep adjusting rules until something passes. That would fit the past rather than find a real edge.

**Hold-out rule (added 2026-11-29):** before any new rule can set a label, choose its settings using only data up to a cut-off date, then it must also pass on the later period it was never tuned on. Keep a running count of every rule tried (about 60 so far, 0 real passes), so a lucky winner can be judged against how many tries it took.

## Extra test, 2026-11-29: trend rules and rebalancing

Owner asked. One-off scratch test, 2016-11-29 to 2026-11-27, same pass test as above. QQQ stands in for QQQM (same index, longer history) and GLD for physical gold. Not wired into the app.

- 10-month average rule (step aside when a month ends below it): failed on all four. Smaller worst drops, but 3.6 to 8.6 points a year given up.
- 200-day average rule: passed only on NVDA (55.0% vs 52.0% a year, worst drop 48.5% vs 66.3%). That's 1 of 8 tries, on a stock chosen because it's held now, so it's not treated as evidence. Same reasoning as NFLX above.
- Rebalancing the four back to 25% each (yearly, quarterly, or on 10-point drift): failed. Worst drop fell from 54% to about 42% (just under the 25% cut needed) and cost about 5 points a year, because NVDA rose far more than the rest. With no rebalancing NVDA would have ended at 73% of the four.
- Candlestick patterns, tested the same day on the 13 app tickers (2,986 events): bullish and bearish engulfing, hammer, shooting star, morning and evening star, each after a short trend, on daily and weekly bars. Returns checked at 1 week, 1, 2 and 3 months against each stock's normal return. 0 of 12 passed, and no holding period showed a consistent edge. Candles are not in the app. Don't re-test with tweaked settings or holding periods until one passes; that would be fitting the past.

## Live signal record, checked 2026-12-20

The backtest above simulates. This is what the app actually logged in production, in `positional_signals`,
and then graded itself.

34 signals, all Medium (28 bullish, 6 bearish), from four days: 25, 28 May and 1, 2 June 2026. Each was
graded at a true 30 and 60 days later, against SPY over the same days.

| Horizon | Beat SPY | Average signal | Average SPY | Difference |
|---|---|---|---|---|
| 30 days | 10 of 34 | -5.4% | -1.9% | **-3.5 points** |
| 60 days | 10 of 34 | -5.3% | -1.3% | **-4.0 points** |

Outcome labels at 30 days: 22 loss, 12 win.

**The grading is honest.** The evaluation ran about 155 days late, in one batch, because the daemon was not
running through that period — so it would have been easy for it to record the price on the day it ran instead
of the price at the 30-day mark. It did not. QQQM signalled on 25 May at 295.44 and the app recorded
`eval_30d_price` 292.63; the real close 30 days later was 292.32, while the close on the evaluation day was
284.34. It fetched the historical price, as intended.

**What this means:**
- The app's own signal engine did not merely fail to beat the index, it did 3.5 points worse over 30 days and
  beat it in under a third of cases. This agrees with the backtest finding of no edge, from live data instead
  of simulation.
- **Not one of these 34 reached the owner.** All were Medium, and only High confidence is emailed. The
  confidence gate is load-bearing: it is what stopped these from becoming advice. Do not lower it to make the
  emails feel busier.
- Taken with the roughly 60 rule variants that have failed, the case against the signal side of this app is now
  two independent kinds of evidence, not one.

**Limits:** 34 signals from a four-day window in one market period is suggestive, not conclusive. It excludes
dividends, taxes and trading costs. It says nothing about the exit rules, which are tested separately above.

**If you run this yourself,** the `trades` table records your own trades against SPY over the same 30 and
60 days, so you can make the same comparison for your own decisions. Expect it to be noisy: trade-level
returns are not portfolio returns, and trades backfilled from email are a record rather than a live log.

Re-run it with:

```sql
select count(*),
       sum(eval_30d_return_pct > eval_30d_spy_return_pct),
       round(avg(eval_30d_return_pct), 1),
       round(avg(eval_30d_spy_return_pct), 1)
from positional_signals
where eval_30d_return_pct is not null and eval_30d_spy_return_pct is not null;
```
