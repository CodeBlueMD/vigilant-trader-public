"""Sunday's email: the whole portfolio in CAD, each holding, goal pace, how unusual today's drop is,
how spread out the money is, dates ahead, the news brief, and the watchlist's biggest drops.

Every figure here is a fact about the past, computed locally. Portfolio figures never go to the AI.
Each section is built on its own: if one fails (a Yahoo outage, say), only that section is left out.
"""
from __future__ import annotations

import datetime
import html
from itertools import combinations

import numpy as np
import pandas as pd

from backtest import _history
from config import HOLDING_TICKERS, PORTFOLIO_HOLDINGS, TICKERS, YEARLY_GAIN_GOAL_PCT, log
from data_fetcher import fetch_earnings_date, fetch_latest_price
from email_system import send_weekly_summary
from news import next_cpi, next_fomc, top_holdings
from plain_summary import NAMES, drop_from_high, how_often
from portfolio import positions, totals
from positional_analyst import run_analysis_cycle
from recommendations import recommend_all
from trade_journal import average_buy_dates

_GOLD, _FX = "GC=F", "CAD=X"
_PROXY = {"QQQM": "QQQ"}          # same index, longer history, for the "worst fall" and swing figures
_NOT_COMPANIES = {"GLD", "IBIT", "QQQM", "IQQ", "VFV.TO", "SPY", "QQQ"}   # funds and gold: no results dates
_SEMIS = {"NVDA", "TSM", "AMD", "MU", "AVGO", "INTC", "QCOM", "ASML", "AMAT", "LRCX", "KLAC", "ADI", "MRVL",
          "TXN", "NXPI", "ARM"}
_FUND_NAMES = {"MSFT": "Microsoft", "AAPL": "Apple", "AVGO": "Broadcom", "META": "Meta", "GOOG": "Google",
               "COST": "Costco", "MU": "Micron", "AMD": "AMD", "PLTR": "Palantir", "ASML": "ASML", "NFLX": "Netflix",
               "TSLA": "Tesla", "AMZN": "Amazon", "GOOGL": "Google", "NVDA": "NVIDIA"}
_DATES_DAYS = 42                  # about 6 weeks ahead
_OWN_RESULTS_DAYS = 100           # a holding's own results date is shown this far ahead
_BENCHMARK = "SPY"
_TREND_MONTHS = 12        # month-ends compared with the index. A count, not a tuned threshold
_TREND_DAYS = 126         # about 6 months of trading days
_TREND_MIN_DAYS = 300     # below this there isn't enough history to compare
_WATCH_DOWN_PCT = 10
_WATCH_MAX = 3
_NOTE = 'font-size:12px;color:#64748b'


def _name(t: str) -> str:
    return NAMES.get(t, _FUND_NAMES.get(t, t))


def _row(text: str, style: str = "") -> str:
    return f'<div class="row"{f" style={chr(34)}{style}{chr(34)}" if style else ""}>{text}</div>'


def _box(title: str, body: str, note: str = "") -> str:
    return f"<h2>{html.escape(title)}</h2>{body}" + (_row(note, _NOTE) if note else "")


class _Data:
    """Everything the sections share. Each price history is fetched at most once per run."""

    def __init__(self, results: list, recs: list, today: datetime.date):
        self.results, self.recs, self.today = results, recs, today
        self._hist: dict[str, pd.Series | None] = {}
        self._funds: dict[str, dict] = {}
        self.pos = positions()
        self.usd_cad = fetch_latest_price(_FX)
        self.tot = totals(self.pos, self.usd_cad)
        try:
            self.bought = average_buy_dates(PORTFOLIO_HOLDINGS)
        except Exception as e:
            log.warning("Purchase dates unavailable: %s", type(e).__name__)
            self.bought = {}

    def close(self, ticker: str) -> pd.Series | None:
        """Daily closes over about 11 years, or None if Yahoo fails."""
        if ticker not in self._hist:
            try:
                s = _history(ticker)["close"].astype(float)
                self._hist[ticker] = s if len(s) else None
            except Exception as e:
                log.warning("Price history unavailable for %s: %s", ticker, type(e).__name__)
                self._hist[ticker] = None
        return self._hist[ticker]

    def series(self, row: dict, long: bool = False) -> pd.Series | None:
        """Prices in the holding's own currency. Gold (recorded in CAD) is the gold price in CAD."""
        if row["currency"] == "CAD":
            gold, fx = self.close(_GOLD), self.close(_FX)
            if gold is None or fx is None:
                return None
            return (gold * fx.reindex(gold.index).ffill()).dropna()
        return self.close(_PROXY.get(row["ticker"], row["ticker"]) if long else row["ticker"])

    def funds(self, ticker: str) -> dict:
        if ticker not in self._funds:
            self._funds[ticker] = top_holdings(ticker) if ticker not in _SEMIS else {}
        return self._funds[ticker]

    def cad(self, row: dict, key: str = "value") -> float:
        return row[key] * (self.usd_cad if row["currency"] == "USD" else 1.0)

    def weights(self) -> dict[str, float]:
        return {r["ticker"]: self.cad(r) / self.tot["value_cad"] for r in self.pos}


def _week_ago(s: pd.Series | None) -> tuple[float, float] | None:
    """(latest close, last close at least a week before it), or None without a week of history."""
    if s is None or s.empty:
        return None
    then = s[s.index <= s.index[-1] - pd.Timedelta(days=7)]
    return (float(s.iloc[-1]), float(then.iloc[-1])) if len(then) else None


def _below_high(s: pd.Series) -> float:
    year = s.tail(252)
    return (1 - year.iloc[-1] / year.max()) * 100


def _worst_fall(s: pd.Series):
    """(worst fall %, peak date, trough date, recovery date or None, % below the period's high now)."""
    peak = s.cummax()
    dd = s / peak - 1
    trough = dd.idxmin()
    pk = s[:trough].idxmax()
    after = s[trough:]
    rec = after[after >= s[pk]]
    return -dd.min() * 100, pk, trough, (rec.index[0] if len(rec) else None), -dd.iloc[-1] * 100


_DROP_MONTHS = 120        # 10 years of month-ends, the same span as the backtest


def _mix(d: _Data) -> pd.Series:
    """A mix held at today's shares of each holding, rebalanced daily. An approximation."""
    w = d.weights()
    close = pd.DataFrame({r["ticker"]: d.series(r, long=True) for r in d.pos}).dropna()
    if close.empty or close.shape[1] != len(w):
        raise ValueError("history missing for a holding")
    rets = close.pct_change().dropna()
    return (1 + (rets * pd.Series(w)).sum(axis=1)).cumprod()


# ---------- sections ----------

def _headline(d: _Data) -> str:
    held = [x for x in d.recs if x.is_holding]
    acting = [x for x in d.recs if x.action in ("BUY", "SELL")]
    out = ""
    if d.tot:
        week = ""
        try:
            now = then = 0.0
            fx_now, fx_then = _week_ago(d.close(_FX))
            for r in d.pos:
                p_now, p_then = _week_ago(d.series(r))
                v = d.cad(r)
                now += v
                then += v * p_then / p_now * (fx_then / fx_now if r["currency"] == "USD" else 1.0)
            week = f", {(now / then - 1) * 100:+.1f}% this week"
        except Exception as e:
            log.warning("Week change unavailable: %s", type(e).__name__)
        out += _row(f'<strong>Your portfolio: about CA${d.tot["value_cad"]:,.0f}{week}.</strong>', "font-size:17px")
    if acting:
        out += _row("<strong>A tested rule is on:</strong> " + ", ".join(
            f"{html.escape(_name(x.ticker))} {x.action}" for x in acting)
            + ". The rule and what the backtest says about it are in the table below.")
    elif held:
        out += _row("Nothing needs a decision. No tested rule is on, so every holding is HOLD.")
    return out


def _holdings(d: _Data) -> str:
    total = d.tot["value_cad"]
    sigs = {r.ticker: r.signals for r in d.results}
    rows, fx_effects = "", []
    fx = d.close(_FX)
    for r in sorted(d.pos, key=lambda r: -d.cad(r)):
        t = r["ticker"]
        s = d.series(r)
        week = below = "—"
        if s is not None and len(s):
            wk = _week_ago(s)
            if wk:
                week = f"{(wk[0] / wk[1] - 1) * 100:+.1f}%"
            below = f"{_below_high(s):.0f}%"
        elif drop_from_high(sigs.get(t)) is not None:
            below = f"{drop_from_high(sigs.get(t)):.0f}%"
        since = f'{r["gain_pct"]:+.0f}%' if r["gain_pct"] is not None else "—"
        b = d.bought.get(t)
        if b:
            since += f" ({max(1, round((d.today - b).days / 30.44))} mo)"
            if r["currency"] == "USD" and fx is not None:
                at_buy = fx[fx.index >= pd.Timestamp(b)]
                if len(at_buy):
                    fx_effects.append((float(fx.iloc[-1]) / float(at_buy.iloc[0]) - 1) * 100)
        rows += (f'<tr><td><strong>{html.escape(_name(t))}</strong></td><td>{d.cad(r) / total * 100:.0f}%</td>'
                 f"<td>{week}</td><td>{since}</td><td>{below}</td></tr>")
    note = "Share is of the total in CAD. Week is the latest close against the close a week before. Below high is from the 1-year high."
    if any(r["currency"] == "USD" for r in d.pos):
        note += " USD holdings are shown in US dollars, before the exchange rate."
        if fx_effects:
            lo, hi = min(fx_effects), max(fx_effects)
            word = "added" if lo >= 0 else "taken off" if hi <= 0 else "changed"
            rng = f"{abs(lo):.0f}%" if round(lo) == round(hi) else f"{abs(lo):.0f}-{abs(hi):.0f}%"
            if word == "changed":
                rng = f"{lo:+.0f}% to {hi:+.0f}%"
            note += f" Since you bought, the US dollar's move against the Canadian dollar has {word} about {rng} in CAD."
    return _box("Your holdings",
                "<table><tr><th>Holding</th><th>Share</th><th>Week</th><th>Since bought</th><th>Below high</th></tr>"
                f"{rows}</table>", note)


def _goal(d: _Data) -> str:
    goal = YEARLY_GAIN_GOAL_PCT
    if goal is None:
        return ""
    book = value = pace = 0.0
    young = dated = 0
    for r in d.pos:
        b = d.bought.get(r["ticker"])
        if not b or not r["book"]:
            continue
        years = (d.today - b).days / 365.25
        dated += 1
        young += years < 1
        bc = d.cad(r, "book")
        book += bc
        value += d.cad(r)
        pace += bc * (1 + goal / 100) ** years
    if not book:
        return ""
    gain, at_pace = (value / book - 1) * 100, (pace / book - 1) * 100
    who = "Whole portfolio" if dated == len(d.pos) else "Holdings with a known purchase date"
    side = "ahead of" if gain >= at_pace else "behind"
    text = (f"{who}: <strong>{gain:+.0f}%</strong> since you bought. A {goal:g}%-a-year pace would be about "
            f"<strong>{at_pace:+.0f}%</strong> by now, so you are {side} that pace.")
    note = "USD and CAD costs are combined at today's exchange rate."
    if young:
        note = ("Every holding is" if young == dated else "Some holdings are") + \
               " under a year old, so these are short periods that swing a lot. " + note
    return _box(f"Progress against your {goal:g}% a year goal", _row(text), note)


def _drops(d: _Data) -> str:
    lines = []
    for r in sorted(d.pos, key=lambda r: -d.cad(r)):
        t = r["ticker"]
        s = d.series(r, long=True)
        if s is None or len(s) < 504:
            continue
        worst, pk, trough, rec, now = _worst_fall(s)
        years = round((s.index[-1] - s.index[0]).days / 365.25)
        name = f"<strong>{html.escape(_name(t))}</strong>" + (
            f" ({_PROXY[t]}, same index, used for its longer history)" if t in _PROXY else "")
        if now < 1:
            lines.append(f"{name} is at its high for the last {years} years.")
        elif rec is None:
            lines.append(f"{name} is {now:.0f}% below its high.{_time_this_far_down(s, now)} "
                         f"<strong>This is its deepest fall in the last {years} "
                         f"years</strong> (at worst {worst:.0f}%), so there is no past example to compare with.")
        else:
            months = round((rec - pk).days / 30.44)
            lines.append(f"{name} is {now:.0f}% below its high.{_time_this_far_down(s, now)} "
                         f"Its worst fall in the last {years} years was "
                         f"{worst:.0f}% ({pk:%Y}" + (f"-{trough:%y}" if trough.year != pk.year else "") + f"). From that high, it took {months} months to get back to it.")
    try:
        mix = _mix(d)
        worst, pk, trough, _, _ = _worst_fall(mix)
        monthly = mix.resample("ME").last().pct_change().dropna().tail(120) * 100
        bad = float(np.percentile(monthly, 5))
        text = (f"A mix weighted like yours fell at worst <strong>{worst:.0f}%</strong> ({pk:%b %Y} to {trough:%b %Y}). "
                f"A typical month moves about ±{monthly.abs().median():.0f}%")
        if bad < 0:
            text += (f"; about 1 month in 20 it fell {abs(bad):.0f}% or more "
                     f"(about CA${d.tot['value_cad'] * abs(bad) / 100:,.0f} on today's total)")
        lines.append(text + ".")
    except Exception as e:
        log.warning("Portfolio mix history unavailable: %s", type(e).__name__)
    if not lines:
        return ""
    return _box("Is this drop unusual?", "".join(_row(x) for x in lines),
                "What already happened, not a forecast. Future falls can be deeper. "
                "The mix uses today's shares of each holding and each holding's own currency.")


def _time_this_far_down(s: pd.Series, now: float) -> str:
    """How many of the last 10 years' month-ends were at least this far below the high at the time.

    Counted in months, not trading days: a count only helps if the reader can hold the denominator,
    and "41 of 120 months" is checkable in a way that "3,247 of 7,021 trading days" is not. It measures
    time spent, not separate falls — one long slide covers many months in a row.
    """
    try:
        ends = s.resample("ME").last()
        peak = s.cummax().resample("ME").last()
        below = ((peak - ends) / peak * 100).dropna().tail(_DROP_MONTHS)
        if below.empty:
            return ""
        spent = int((below >= now).sum())
    except Exception as e:
        log.warning("Months-below-high count unavailable: %s", type(e).__name__)
        return ""
    return f" {spent} of the last {len(below)} months ended that far down or further."


def _sector_tech(fund: str) -> float | None:
    try:
        import yfinance as yf
        v = yf.Ticker(fund).funds_data.sector_weightings.get("technology")
        return float(v) if v is not None else None
    except Exception as e:
        log.info("No sector data for %s: %s", fund, type(e).__name__)
        return None


def _spread(d: _Data) -> str:
    w = d.weights()
    funds = {t: d.funds(t) for t in w}
    funds = {t: h for t, h in funds.items() if h}
    direct_chips = sum(v for t, v in w.items() if t in _SEMIS)
    via = sum(w[f] * sum(p for k, p in h.items() if k in _SEMIS) for f, h in funds.items())
    lines = []
    if direct_chips or via:
        text = f"About <strong>{(direct_chips + via) * 100:.0f}%</strong> of your money is in chip makers"
        if via:
            text += (f" ({direct_chips * 100:.0f}% directly, plus about {via * 100:.0f}% through the top 10 stocks "
                     "of your fund, so this is a minimum)")
        tech_parts = [_sector_tech(f) for f in funds]
        if funds and all(x is not None for x in tech_parts):
            tech = direct_chips + sum(w[f] * x for f, x in zip(funds, tech_parts))
            text += f", and about <strong>{tech * 100:.0f}%</strong> is in technology"
        lines.append(text + ".")
    for t in [t for t in w if t not in funds and t not in _NOT_COMPANIES]:
        inside = sum(w[f] * h.get(t, 0) for f, h in funds.items())
        if inside:
            lines.append(f"{html.escape(_name(t))} alone is about {(w[t] + inside) * 100:.0f}% once its share "
                         "of your fund is counted.")
    if not funds and any(t in _NOT_COMPANIES for t in w):
        lines.append("Fund contents weren't available this week, so only direct holdings are counted.")
    try:
        lines += _together(d)
    except Exception as e:
        log.warning("Correlation unavailable: %s", type(e).__name__)
    if not lines:
        return ""
    return _box("How spread out you are", "".join(_row(x) for x in lines),
                "A fact about what you own, not a sign that anything needs to change.")


def _together(d: _Data) -> list[str]:
    """Which holdings tend to move together, from weekly moves over the last 3 years."""
    close = pd.DataFrame({r["ticker"]: d.series(r, long=True) for r in d.pos}).dropna()
    if close.shape[1] < 2:
        return []
    cm = close.resample("W-FRI").last().pct_change().dropna().tail(156).corr()
    ts = list(cm.columns)
    near = lambda a, b: cm.loc[a, b] >= 0.6
    # The largest group in which every pair moves closely together
    group = []
    for n in range(len(ts), 1, -1):
        group = next((list(c) for c in combinations(ts, n) if all(near(a, b) for a, b in combinations(c, 2))), [])
        if group:
            break
    out = []
    if group:
        pairs = [cm.loc[a, b] for a, b in combinations(group, 2)]
        names = [html.escape(_name(t)) for t in group]
        who = ", ".join(names[:-1]) + " and " + names[-1]
        rng = f"{min(pairs):.2f}" if len(pairs) == 1 else f"{min(pairs):.2f} to {max(pairs):.2f}"
        out.append(f"{who} move closely together ({rng} on a 0-1 scale), so they have tended to fall together.")
    for a, b in combinations(ts, 2):
        if near(a, b) and not (a in group and b in group):
            out.append(f"{html.escape(_name(a))} and {html.escape(_name(b))} also move closely together ({cm.loc[a, b]:.2f}).")
    for t in ts:
        if any(near(t, o) for o in ts if o != t):
            continue
        avg = float(np.mean([cm.loc[t, o] for o in ts if o != t]))
        word = "mostly on its own" if avg < 0.35 else "partly with the others"
        out.append(f"{html.escape(_name(t))} moves {word} (about {avg:.1f}).")
    return out


def _dates(d: _Data) -> str:
    today = d.today
    items = []
    for fn, label in ((next_fomc, "US interest rate decision"), (next_cpi, "US inflation report")):
        try:
            day = fn(today)
            if day:
                items.append((day, label))
        except Exception as e:
            log.warning("%s date unavailable: %s", label, type(e).__name__)
    own = {r.ticker: r.earnings_date for r in d.results if r.is_holding and getattr(r, "earnings_date", None)}
    missing = []
    for t in HOLDING_TICKERS:
        if t in _NOT_COMPANIES:
            continue
        day = own.get(t) or fetch_earnings_date(t)
        if day and 0 <= (day - today).days <= _OWN_RESULTS_DAYS:
            items.append((day, f"{_name(t)} results"))
        elif not day:
            missing.append(_name(t))
    for f in HOLDING_TICKERS:
        for t in d.funds(f):
            if t in HOLDING_TICKERS:
                continue
            day = fetch_earnings_date(t)
            if day and 0 <= (day - today).days <= _DATES_DAYS:
                items.append((day, f"{_name(t)} results (in your {_name(f).split(' (')[0]})"))
    if not items and not missing:
        return ""
    text = " · ".join(f"{day:%a %b %-d}: {html.escape(label)}" for day, label in sorted(set(items)))
    body = _row(text) if text else ""
    if missing:
        body += _row(f"{html.escape(', '.join(missing))}: next results date not announced yet.")
    return _box("Dates ahead", body, "Prices often jump on these days, in either direction.")


def _watchlist(d: _Data) -> str:
    sigs = {r.ticker: r.signals for r in d.results}
    down = sorted(((drop_from_high(sigs.get(x.ticker)), x) for x in d.recs if not x.is_holding),
                  key=lambda p: -(p[0] or 0))
    down = [(p, x) for p, x in down if p is not None and p >= _WATCH_DOWN_PCT][:_WATCH_MAX]
    buys = [html.escape(_name(x.ticker)) for x in d.recs if not x.is_holding and x.action == "BUY"]
    if not down and not buys:
        return ""
    text = ""
    if down:
        text = "Biggest drops: " + ", ".join(f"{html.escape(_name(x.ticker))} {p:.0f}%" for p, x in down) + \
               " below their 1-year high. "
    text += (f"BUY signal on {', '.join(buys)}." if buys else "All WAIT (no tested rule gives a buy signal).")
    return _box("Watchlist", _row(text, _NOTE))


def _room(d: _Data) -> str:
    """How far a holding routinely travels, so a stop can be set outside the noise. Description only.

    Everything here comes from `stop_distance_pct`, which technical_analysis already computes as two
    ATR(14) ranges as a share of price. It is a percentage, so it holds whatever currency the holding
    is recorded in. Nothing new is invented and no stop is recommended: the project's own backtests
    found exit rules cost return, which the note says.
    """
    sigs = {r.ticker: r.signals for r in d.results}
    rows = ""
    for r in sorted(d.pos, key=lambda r: -d.cad(r)):
        t = r["ticker"]
        pct = getattr(sigs.get(t), "stop_distance_pct", None)
        s = d.series(r)
        if not pct or s is None or len(s) < 60:
            continue
        level = float(s.iloc[-1]) * (1 - pct / 100)
        fell, seen = how_often(s.pct_change().tail(252) * 100, pct, falls_only=True)
        rows += (f'<tr><td><strong>{html.escape(_name(t))}</strong></td>'
                 f'<td>{pct / 2:.1f}%</td><td>{pct:.1f}%</td>'
                 f'<td>{level:,.2f}</td><td>{fell} of {seen}</td></tr>')
    if not rows:
        return ""
    return _box("How much room each holding needs",
                '<table><tr><th>Holding</th><th>Typical day</th><th>Two days like that</th>'
                f'<th>That far below Friday</th><th>Single days that fell further</th></tr>{rows}</table>',
                "A description of how far each one usually travels, not advice to set a stop. The last "
                "column is how many of the last 252 days fell further than that distance on their own, so "
                "a small number means the distance absorbs most ordinary days. This project's own backtests "
                "found exit rules cost return — QQQM with the weekly rule returned 11.6% a year against "
                "14.8% for simply holding — so a stop buys a smaller worst case and is not free. A stop is "
                "also not a guarantee: price can gap straight past it overnight. The widest row needs more "
                "room than the narrowest for the same ordinary day, so the same number of shares in it puts "
                "more at risk. Gold is shown in Canadian dollars, like the rest of this email.")


def _monthly_returns(s: pd.Series) -> pd.Series:
    return s.resample("ME").last().pct_change().dropna()


def _change_pct(s: pd.Series, days: int) -> float | None:
    return None if len(s) <= days else (s.iloc[-1] / s.iloc[-1 - days] - 1) * 100


def _trend(d: _Data) -> str:
    """How each stock has already done against the S&P 500. A description of the past, never a signal.

    Ordered by where each one stands now (its 6-month difference from the index), with a count beside it —
    months it rose more than the index, out of the last 12 — as the consistency check, because one gap day
    can carry a return figure on its own. The two disagree often and usefully. Nothing is weighted or tuned
    here: every column is a fact, and none of them can move a label.
    """
    bench = d.close(_BENCHMARK)
    if bench is None or len(bench) < _TREND_MIN_DAYS:
        return ""
    bench_months = _monthly_returns(bench).tail(_TREND_MONTHS)
    bench_6m = _change_pct(bench, _TREND_DAYS)
    if len(bench_months) < _TREND_MONTHS or bench_6m is None:
        return ""

    rows = []
    for t in (x for x in TICKERS if x != _BENCHMARK):
        s = d.close(t)
        if s is None or len(s) < _TREND_MIN_DAYS:
            continue
        months = _monthly_returns(s).reindex(bench_months.index).dropna()
        own_6m = _change_pct(s, _TREND_DAYS)
        if len(months) < _TREND_MONTHS or own_6m is None:
            continue
        rows.append({"ticker": t, "ahead": int((months > bench_months.reindex(months.index)).sum()),
                     "rel": own_6m - bench_6m, "above": bool(s.iloc[-1] > s.tail(200).mean())})
    if not rows:
        return ""
    rows.sort(key=lambda r: (-r["rel"], -r["ahead"]))

    held = set(HOLDING_TICKERS)
    body = "".join(
        f'<tr><td><strong>{html.escape(_name(r["ticker"]))}{"*" if r["ticker"] in held else ""}</strong></td>'
        f'<td>{r["ahead"]} of {len(bench_months)}</td><td>{r["rel"]:+.0f}%</td>'
        f'<td>{"yes" if r["above"] else "no"}</td></tr>'
        for r in rows
    )
    note = ("A description of what has already happened, not a signal. No rule in this table passed a "
            "backtest, so nothing here can produce a BUY or change a label. Buying what has already risen "
            "is one of the best-documented ways private investors lose money: a long run of months ahead "
            "of the index says the trend has been real up to now, not that it carries on. "
            "The two middle columns often disagree, and that is the useful part: a stock that rose more "
            "often than the index while sitting well behind it over 6 months had small winning months and "
            "large losing ones. ")
    if any(r["ticker"] == "VFV.TO" for r in rows):
        note += (f"{html.escape(_name('VFV.TO'))} holds the same index in Canadian dollars, so most of its "
                 "difference from the S&amp;P 500 is the exchange rate. ")
    note += "Excludes dividends, taxes and trading costs."
    return _box("Trend so far (* = holding)",
                '<table><tr><th>Stock</th><th>Months it rose more<br>than the S&amp;P 500</th>'
                '<th>6-month difference<br>from the S&amp;P 500</th>'
                f'<th>Above its own<br>200-day average</th></tr>{body}</table>',
                note)


def _results(d: _Data) -> str:
    """The latest AI summary of each company holding's official results filed in the last 2 weeks."""
    from earnings_reports import recent_html
    from email_system import queued_accessions
    return recent_html(d.today, queued_accessions())


_SECTIONS = (_headline, _holdings, _goal, _drops, _spread, _room, _trend, _dates, _results)


def _safe(section, d: _Data) -> str:
    try:
        return section(d)
    except Exception as e:
        log.warning("Weekly section %s left out: %s: %s", section.__name__, type(e).__name__, e)
        return ""


def weekly_html(results: list, recs: list, today: datetime.date | None = None) -> tuple[str, str]:
    """(main body, watchlist footer). The news brief goes between them, added when the email is sent."""
    try:
        d = _Data(results, recs, today or datetime.date.today())
    except Exception as e:
        log.warning("Weekly portfolio data unavailable: %s", type(e).__name__)
        return "", ""
    if not d.tot:
        # Without prices only the labels and watchlist can be shown
        return _safe(_headline, d), _safe(_watchlist, d)
    return "".join(_safe(s, d) for s in _SECTIONS), _safe(_watchlist, d)


def run_weekly_summary() -> None:
    log.info("Running weekly positional summary")
    results = run_analysis_cycle()
    recs, _ = recommend_all(results)
    body, tail = weekly_html(results, recs)
    sent = send_weekly_summary(body, tail)
    log.info("Weekly summary email %s", "sent" if sent else "not sent")
