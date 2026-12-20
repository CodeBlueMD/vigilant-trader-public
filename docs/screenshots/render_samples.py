"""Render sample emails to HTML for the README. All data here is invented — no real holdings."""
import datetime, os, sys
from types import SimpleNamespace
from unittest import mock

PROJ = os.getcwd()          # run from the project directory
sys.path.insert(0, PROJ)
sys.path.insert(0, os.path.join(PROJ, "tests"))
import _env  # noqa: F401

import numpy as np, pandas as pd
import email_system as em
import weekly_summary as ws

TODAY = datetime.date(2026, 11, 29)
DAYS = pd.bdate_range(end="2026-11-27", periods=2600)


def walk(seed, drift=0.0004, vol=0.02, end_fall=0.0):
    rng = np.random.default_rng(seed)
    s = pd.Series(100 * np.cumprod(1 + rng.normal(drift, vol, len(DAYS))), index=DAYS)
    if end_fall:
        s.iloc[-60:] = s.iloc[-61] * np.linspace(1, 1 - end_fall, 60)
    return pd.DataFrame({"close": s, "open": s, "high": s, "low": s, "volume": 1.0})


PRICES = {"QQQ": walk(1), "QQQM": walk(1), "NVDA": walk(2, vol=0.03),
          "GC=F": walk(3, vol=0.01, end_fall=0.6), "CAD=X": walk(4, drift=0, vol=0.002),
          "SPY": walk(5, drift=0.0005, vol=0.015), "GLD": walk(3, vol=0.01, end_fall=0.6)}
POS = [{"ticker": "QQQM", "currency": "USD", "value": 3000.0, "book": 2800.0, "gain": 200.0, "gain_pct": 7.1},
       {"ticker": "NVDA", "currency": "USD", "value": 2000.0, "book": 2500.0, "gain": -500.0, "gain_pct": -20.0},
       {"ticker": "GLD", "currency": "CAD", "value": 1500.0, "book": 1900.0, "gain": -400.0, "gain_pct": -21.1}]
RECS = [SimpleNamespace(ticker=t, is_holding=True, action="SELL" if t == "GLD" else "HOLD")
        for t in ("QQQM", "NVDA", "GLD")] + [SimpleNamespace(ticker="NFLX", is_holding=False, action="WAIT")]
STOPS = {"QQQM": 5.2, "NVDA": 13.4, "GLD": 4.5}
RESULTS = [SimpleNamespace(ticker=t, is_holding=t != "NFLX", earnings_date=None,
                           signals=SimpleNamespace(price=60.0, high_52w=100.0,
                                                   stop_distance_pct=STOPS.get(t)))
           for t in ("QQQM", "NVDA", "GLD", "NFLX")]

patches = [
    mock.patch.object(ws, "positions", return_value=[dict(p) for p in POS]),
    mock.patch.object(ws, "fetch_latest_price", return_value=1.4),
    mock.patch.object(ws, "_history", side_effect=lambda t: PRICES[t]),
    mock.patch.object(ws, "top_holdings", side_effect=lambda t: {"NVDA": 0.09, "MU": 0.02, "MSFT": 0.08} if t == "QQQM" else {}),
    mock.patch.object(ws, "_sector_tech", return_value=0.6),
    mock.patch.object(ws, "fetch_earnings_date", side_effect=lambda t: datetime.date(2026, 12, 17) if t == "MU" else None),
    mock.patch.object(ws, "next_fomc", return_value=datetime.date(2026, 12, 9)),
    mock.patch.object(ws, "next_cpi", return_value=datetime.date(2026, 12, 10)),
    mock.patch.object(ws, "average_buy_dates", return_value={"QQQM": datetime.date(2026, 2, 1),
                                                             "NVDA": datetime.date(2026, 9, 20),
                                                             "GLD": datetime.date(2026, 1, 15)}),
    mock.patch.object(ws, "HOLDING_TICKERS", ["QQQM", "NVDA", "GLD"]),
    mock.patch.object(ws, "TICKERS", ["QQQM", "NVDA", "GLD", "SPY"]),
]
for p in patches:
    p.start()

body, tail = ws.weekly_html(RESULTS, RECS, TODAY)
doc = f'<html><head>{em._CSS}</head><body><div class="wrap">{body}{tail}</div></body></html>'
open("docs/screenshots/sunday-email.html", "w").write(doc)
print("wrote docs/screenshots/sunday-email.html  (%d chars)" % len(doc))
for h in ("Your holdings", "How much room each holding needs", "Trend so far", "Is this drop unusual?"):
    print("   contains %-34s %s" % (h, h in doc))

# --- a weekday email carrying the exit alert ---
alert_body = (
    '<div class="row">This rule has been on since Sep 22, 2026.</div>'
    '<div class="row">Gold is 33% below its 1-year high. 25 of the last 120 months ended that far down '
    'or further.</div>'
    '<table><tr><th>Rule</th><th>Worst drop</th><th>Return a year</th><th>Verdict</th></tr>'
    '<tr><td>20% or more below 1-year high</td><td>34.9% &rarr; 25.0%</td><td>&minus;0.1 points</td>'
    '<td><strong>Passes</strong></td></tr>'
    '<tr><td>Weekly close below 30-week average</td><td>35.0% &rarr; 24.2%</td><td>&minus;3.2 points</td>'
    '<td>Costs too much</td></tr></table>'
    '<div class="row" style="font-size:12px;color:#64748b">A rule passes only if it cuts the worst drop by '
    'at least 25% while giving up no more than 1 point of yearly return, over at least 5 years.</div>')
items = [{"section": "rule", "line": "<strong>Gold</strong>: an exit rule that was already on now passes "
          "the protection test. <strong>SELL</strong> at $312.40.", "detail": alert_body}]
day = em._alerts_html(items)
doc2 = f'<html><head>{em._CSS}</head><body><div class="wrap">{day}</div></body></html>'
open("docs/screenshots/weekday-alert.html", "w").write(doc2)
print("wrote docs/screenshots/weekday-alert.html (%d chars)" % len(doc2))


# --- short per-section pages, so each screenshots at natural size ---
d = ws._Data(RESULTS, RECS, TODAY)
def page(name, html):
    open(f"docs/screenshots/{name}.html", "w").write(
        f'<html><head>{em._CSS}</head><body><div class="wrap">{html}</div></body></html>')
    print(f"  wrote {name}.html")

page("01-portfolio", ws._safe(ws._headline, d) + ws._safe(ws._holdings, d))
page("02-drop-context", ws._safe(ws._drops, d))
page("03-room-and-trend", ws._safe(ws._room, d) + ws._safe(ws._trend, d))

mock.patch.stopall()
