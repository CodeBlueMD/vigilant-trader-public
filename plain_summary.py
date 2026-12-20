"""The plain-English top of the Sunday email, written for someone who isn't a market expert.

Facts only: how far a stock has fallen, what analysts predict, and what followed similar falls.
It never says to buy or sell; that wording stays with the tested rule labels.
"""
from __future__ import annotations

import datetime
import html
import statistics

import pandas as pd
import yfinance as yf

from backtest import _forward, _history
from config import log

_DOWN_PCT = 10            # a watchlist stock counts as "down" at this far below its 1-year high
_HORIZON_DAYS = 42        # about 2 months of trading days
_MIN_CASES = 5
_SEPARATE_DAYS = 30

NAMES = {
    "IBIT": "Bitcoin (IBIT)", "QQQM": "Nasdaq 100 fund (QQQM)", "IQQ": "Nasdaq 100 fund (IQQ)", "GLD": "Gold",
    "VFV.TO": "S&P 500 fund (VFV)", "SPY": "S&P 500 (SPY)", "AAPL": "Apple", "TSLA": "Tesla", "NVDA": "NVIDIA",
    "TSM": "TSMC", "CRWD": "CrowdStrike", "NFLX": "Netflix", "AMZN": "Amazon", "GOOGL": "Google",
}


def drop_from_high(sig) -> float | None:
    """Percent below the 1-year high."""
    if not sig or not sig.price or not sig.high_52w:
        return None
    return (sig.high_52w - sig.price) / sig.high_52w * 100


def past_drops(df: pd.DataFrame, drop_pct: float, horizon: int = _HORIZON_DAYS) -> dict | None:
    """Earlier times this stock first fell at least drop_pct below its 1-year high, and what came next.

    Each return starts at the next day's open, so nothing uses hindsight.
    """
    close = df["close"].astype(float)
    peak = close.rolling(252, min_periods=126).max()
    below = (peak - close) / peak * 100 >= drop_pct
    started = below & ~below.shift(1, fill_value=False).astype(bool)
    returns, last = [], None
    for i in started.to_numpy().nonzero()[0]:
        day = df.index[i]
        if last is not None and (day - last).days <= _SEPARATE_DAYS:
            continue
        ret = _forward(df, int(i), horizon)
        if ret is not None:
            returns.append(ret)
            last = day
    if len(returns) < _MIN_CASES:
        return None
    every_day = [r for i in range(126, len(df)) if (r := _forward(df, i, horizon)) is not None]
    return {
        "cases": len(returns),
        "higher": sum(r > 0 for r in returns),
        "typical_pct": round(statistics.median(returns), 1),
        "normal_pct": round(statistics.median(every_day), 1),
    }


def analyst_targets(ticker: str) -> dict | None:
    """Analysts' price targets from Yahoo. None for funds and anything without coverage."""
    try:
        t = yf.Ticker(ticker).analyst_price_targets
        if t and t.get("mean") and t.get("low") and t.get("high"):
            return {"mean": float(t["mean"]), "low": float(t["low"]), "high": float(t["high"])}
    except Exception as e:
        log.info("No analyst targets for %s: %s", ticker, e)
    return None


def _money(value: float, currency: str = "USD") -> str:
    return f"{'CA$' if currency == 'CAD' else '$'}{value:,.0f}"


def _holding_html(rec, sig, position: dict | None, warnings: int, tested: bool = True) -> str:
    name = NAMES.get(rec.ticker, rec.ticker)
    lines = []
    if position:
        word = "up" if position["gain"] >= 0 else "down"
        pct = f' ({abs(position["gain_pct"]):.0f}%)' if position["gain_pct"] is not None else ""
        lines.append(f'Worth about {_money(position["value"], position["currency"])}. '
                     f'That is {word} {_money(abs(position["gain"]), position["currency"])}{pct} from what you paid.')
    drop = drop_from_high(sig)
    if drop is not None:
        lines.append("At its 1-year high." if drop < 1 else f"{drop:.0f}% below its 1-year high.")
    if rec.action == "SELL":
        lines.append("<strong>SELL signal:</strong> a warning rule is on, and it passed the 10-year test for this holding.")
    elif warnings and not tested:
        lines.append(f"<strong>HOLD:</strong> {warnings} warning rule{'s are' if warnings > 1 else ' is'} on, "
                     "but this fund is too new to test, so there is no sell signal.")
    elif warnings:
        lines.append(f"<strong>HOLD:</strong> {warnings} warning rule{'s are' if warnings > 1 else ' is'} on, "
                     "but none passed the 10-year test, so there is no sell signal.")
    else:
        lines.append("<strong>HOLD:</strong> no warning rules are on.")
    return f'<div class="row"><strong>{html.escape(name)}</strong><br>{" ".join(lines)}</div>'


def _down_stock_html(ticker: str, sig, drop: float, action: str, history: dict | None, target: dict | None) -> str:
    name = html.escape(NAMES.get(ticker, ticker))
    currency = sig.currency
    parts = [f"Now {_money(sig.price, currency)}, down {drop:.0f}% from its 1-year high of {_money(sig.high_52w, currency)}."]
    if target:
        gap = (target["mean"] - sig.price) / sig.price * 100
        where = f"{gap:.0f}% above today" if gap >= 0 else f"{-gap:.0f}% below today"
        parts.append(f"<strong>Analysts' average price target: {_money(target['mean'], currency)}</strong> ({where}). "
                     f"Their guesses range from {_money(target['low'], currency)} to {_money(target['high'], currency)}.")
    if history:
        parts.append(f"<strong>After similar drops in the past 10 years:</strong> higher about 2 months later in "
                     f"{history['higher']} of {history['cases']} cases. Typical change {history['typical_pct']:+.0f}%, "
                     f"compared with {history['normal_pct']:+.0f}% for any 2-month period.")
    else:
        parts.append("Too few similar drops in the past to compare.")
    if action == "BUY":
        parts.append("<strong>BUY signal:</strong> a rule that passed the 10-year test is on.")
    else:
        parts.append("<strong>WAIT:</strong> no tested rule gives a buy signal.")
    return f'<div class="row" style="margin-bottom:10px"><strong>{name}</strong><br>{" ".join(parts)}</div>'


_BIG_MOVE_TIMES = 2       # a day counts as "bigger than usual" at this many times the holding's usual daily move
_USUAL_MOVE_DAYS = 252    # usual move = standard deviation of daily % changes over the year before


def bigger_than_usual(df: pd.DataFrame) -> tuple[float, float, datetime.date] | None:
    """(latest day's % move, usual daily move %, its date) when the move is at least 2x usual, else None.

    Usual means one standard deviation of the daily closes' % changes over the previous year, not counting
    the latest day. Fixed in advance, not tuned. It flags roughly 1 trading day in 20 per holding. Not a signal.
    """
    close = df["close"].astype(float)
    changes = close.pct_change().dropna() * 100
    if len(changes) < _USUAL_MOVE_DAYS + 1:
        return None
    move, usual = float(changes.iloc[-1]), float(changes.iloc[-_USUAL_MOVE_DAYS - 1:-1].std())
    if not usual or abs(move) < _BIG_MOVE_TIMES * usual:
        return None
    return round(move, 1), round(usual, 1), df.index[-1].date()


def how_often(changes, size: float, falls_only: bool = False) -> tuple[int, int]:
    """(days that moved at least `size` percent, days looked at).

    A count the owner can check himself, rather than a percentage he has to take on trust. With
    falls_only, only down days count; otherwise a move of that size counts either way.
    """
    moves = pd.Series(changes).dropna()
    if moves.empty:
        return 0, 0
    hits = (-moves >= abs(size)) if falls_only else (moves.abs() >= abs(size))
    return int(hits.sum()), int(len(moves))


def move_lines(tickers: list[str], fetch, day: datetime.date | None = None) -> list[str]:
    """One line per holding that had a bigger day than usual. Empty on a normal day. For the weekday email.

    With day set, only a price bar dated that day counts, so a holiday or a late Yahoo bar can't repeat
    the previous day's move under a new date.
    """
    lines = []
    for t in tickers:
        try:
            df = fetch(t, period="2y")
            big = bigger_than_usual(df)
        except Exception as e:
            log.warning("Daily move check failed for %s: %s", t, type(e).__name__)
            continue
        if big and day and big[2] != day:
            log.info("Move check %s: latest bar is %s, not %s, so not reported again", t, big[2], day)
            continue
        if big:
            move, _, bar = big
            lines.append(f"<strong>{html.escape(NAMES.get(t, t))}</strong> {move:+.1f}% on {bar:%a %b %-d}, "
                         f"a bigger day than usual.{_how_often_words(df, move)}")
    return lines


def _how_often_words(df: pd.DataFrame, move: float) -> str:
    """How many of the year's other days moved this much. The percentage alone says nothing about that."""
    try:
        changes = df["close"].astype(float).pct_change().dropna() * 100
        count, seen = how_often(changes.iloc[-_USUAL_MOVE_DAYS - 1:-1], move)
    except Exception as e:
        log.warning("Move count unavailable: %s", type(e).__name__)
        return ""
    if not seen:
        return ""
    if not count:
        return " In the year before, no day moved that much."
    return f" In the year before, {count} of {seen} trading days moved {abs(move):.1f}% or more."


def plain_html(results: list, recs: list, active: dict, positions: list[dict], evidence: dict) -> str:
    by_ticker = {r.ticker: r for r in results}
    held = {p["ticker"]: p for p in positions}
    tested = evidence.get("exit_risk_by_ticker", {})

    holdings = "".join(
        _holding_html(x, by_ticker[x.ticker].signals, held.get(x.ticker), len(active.get(x.ticker, [])),
                      x.ticker in tested or not evidence)
        for x in recs if x.is_holding
    )

    down = []
    for x in recs:
        sig = by_ticker[x.ticker].signals
        drop = drop_from_high(sig)
        if not x.is_holding and drop is not None and drop >= _DOWN_PCT:
            down.append((drop, x, sig))
    cards = ""
    for drop, x, sig in sorted(down, key=lambda d: d[0], reverse=True):
        history = None
        try:
            history = past_drops(_history(x.ticker), drop)
        except Exception as e:
            log.warning("Drop history failed for %s: %s", x.ticker, e)
        cards += _down_stock_html(x.ticker, sig, drop, x.action, history, analyst_targets(x.ticker))
    if not cards:
        cards = f'<div class="row">Nothing on your watchlist is down {_DOWN_PCT}% or more from its 1-year high.</div>'

    drop_rule = evidence.get("rules", {}).get("exit_20pct_off_high", {}).get("horizons", {}).get("42")
    drop_note = ""
    if drop_rule:
        drop_note = (f"Across your whole list, stocks 20% or more below their high did about the same afterward as they "
                     f"normally do ({drop_rule['vs_own_normal_pct']:+.1f}% compared with normal, about 2 months later), "
                     "so a drop alone has not been a proven reason to buy. ")

    return f"""
<div class="box"><h2>Your holdings</h2>{holdings}</div>
<div class="box"><h2>Watchlist stocks that are down</h2>{cards}
  <div class="row" style="font-size:12px;color:#475569">{drop_note}Analyst targets are opinions and are often wrong.
  Past results do not predict the future, and these stocks are on your list partly because they did well, which flatters
  the history. This is information to help you decide, not advice to buy or sell.</div></div>
<div class="box"><h2>What the words mean</h2>
  <div class="row" style="font-size:13px"><strong>BUY or SELL:</strong> a rule that passed the 10-year test is on. So far, none has.<br>
  <strong>HOLD:</strong> you own it, and no tested rule gives a sell signal. It does not mean it is safe.<br>
  <strong>WAIT:</strong> you don't own it, and no tested rule gives a buy signal.</div></div>
"""
