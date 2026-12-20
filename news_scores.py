"""Tracks AI headline scores against later prices, to learn whether they predict anything.

Tracking only: nothing here ever changes a gate, a rule or an action label. Each score is measured from
the next open after scoring, against that stock's own normal return. One ticker on one day counts once,
because many outlets repeat one story.
"""
from __future__ import annotations

import datetime
import sqlite3
import time

import numpy as np
import pandas as pd
import pytz

from ai_engine import ai_engine
from config import TICKERS, TIMEZONE, log
from data_fetcher import fetch_daily
from database import get_conn
from news import fetch_headlines

HORIZONS = (5, 21, 42)    # trading days: about 1 week, 1 month and 2 months
MIN_DAYS = 30             # below this many ticker-days a result is too thin to mean anything
_PER_TICKER = 3
_BATCH = 20
_MARKET_OPEN_HOUR = 9     # scored at or after this hour, the first fair price is the next day's open


def new_headlines(today: datetime.date | None = None) -> list[dict]:
    """Newest unscored headlines per ticker, with no keyword filter so good news is measured too."""
    today = today or datetime.date.today()
    since = (today - datetime.timedelta(days=1)).isoformat()
    with get_conn() as conn:
        seen = {(r["ticker"], r["title"]) for r in conn.execute("SELECT ticker, title FROM news_scores")}
    found = []
    for ticker in TICKERS:
        fresh = [i for i in fetch_headlines(ticker, limit=100)
                 if i["date"] >= since and i["title"] and (ticker, i["title"]) not in seen]
        found += [{"ticker": ticker, "title": i["title"], "published": i["date"]} for i in fresh[:_PER_TICKER]]
    return found


def score_new_headlines() -> int:
    """Score and store today's headlines. Returns how many were stored. If AI is offline, tries again tomorrow."""
    items = new_headlines()
    stored = 0
    for start in range(0, len(items), _BATCH):
        batch = items[start: start + _BATCH]
        scores = ai_engine.score_headlines(batch)
        if not scores:
            continue
        now = time.time()
        with get_conn() as conn:
            for n, score in scores.items():
                try:
                    conn.execute(
                        "INSERT INTO news_scores (scored_ts, ticker, title, published, score, backend) VALUES (?,?,?,?,?,?)",
                        (now, batch[n]["ticker"], batch[n]["title"], batch[n]["published"], score, ai_engine.status.backend),
                    )
                    stored += 1
                except sqlite3.IntegrityError:
                    pass  # Already scored
    return stored


def _entry_position(df: pd.DataFrame, scored: datetime.datetime) -> int | None:
    day = scored.date() if scored.hour < _MARKET_OPEN_HOUR else scored.date() + datetime.timedelta(days=1)
    dates = pd.to_datetime(df.index).tz_localize(None).date
    later = np.flatnonzero(dates >= day)
    return int(later[0]) if len(later) else None


def _forward(df: pd.DataFrame, entry: int, h: int) -> float | None:
    if entry + h >= len(df):
        return None
    return float(df["close"].iloc[entry + h] / df["open"].iloc[entry] - 1) * 100


def _normal(df: pd.DataFrame, h: int) -> float:
    return float((df["close"].shift(-h) / df["open"] - 1).dropna().mean()) * 100


def evaluate_scores() -> int:
    """Fill in returns for scores old enough to measure. Returns how many rows changed."""
    with get_conn() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM news_scores WHERE ret_5 IS NULL OR ret_21 IS NULL OR ret_42 IS NULL")]
    updated = 0
    tz = pytz.timezone(TIMEZONE)
    today = datetime.datetime.now(tz).date()
    for ticker in {r["ticker"] for r in rows}:
        df = fetch_daily(ticker, period="5y")
        if df.empty:
            continue
        # Today's bar may be unfinished, and a stored return is never recomputed
        df = df[pd.to_datetime(df.index).tz_localize(None).date < today]
        if df.empty:
            continue
        normal = {h: _normal(df, h) for h in HORIZONS}
        for r in (x for x in rows if x["ticker"] == ticker):
            entry = _entry_position(df, datetime.datetime.fromtimestamp(r["scored_ts"], tz))
            if entry is None:
                continue
            values = {}
            for h in HORIZONS:
                ret = _forward(df, entry, h)
                if r[f"ret_{h}"] is None and ret is not None:
                    values[f"ret_{h}"], values[f"own_{h}"] = round(ret, 3), round(ret - normal[h], 3)
            if values:
                cols = ", ".join(f"{k}=?" for k in values)
                with get_conn() as conn:
                    conn.execute(f"UPDATE news_scores SET {cols} WHERE id=?", (*values.values(), r["id"]))
                updated += 1
    return updated


def scorecard() -> dict:
    """Average gap to normal for good-news and bad-news ticker-days at each horizon."""
    with get_conn() as conn:
        df = pd.read_sql_query("SELECT * FROM news_scores", conn)
    out = {"scored": len(df), "by_horizon": {}}
    if df.empty:
        return out
    df["day"] = pd.to_datetime(df["scored_ts"], unit="s").dt.date
    for h in HORIZONS:
        done = df.dropna(subset=[f"own_{h}"])
        days = done.groupby(["ticker", "day"]).agg(score=("score", "mean"), own=(f"own_{h}", "first"))
        good, bad = days[days.score > 0]["own"], days[days.score < 0]["own"]
        out["by_horizon"][h] = {
            "good_days": len(good), "bad_days": len(bad),
            "good_avg": round(float(good.mean()), 2) if len(good) else None,
            "bad_avg": round(float(bad.mean()), 2) if len(bad) else None,
            "enough": len(good) >= MIN_DAYS and len(bad) >= MIN_DAYS,
        }
    return out


def scorecard_html(card: dict | None = None) -> str:
    card = card or scorecard()
    c = card["by_horizon"].get(21)
    result = (f"after about a month, good news {c['good_avg']:+.1f}% and bad news {c['bad_avg']:+.1f}% against normal"
              if c and c["enough"] else "too early to judge")
    return f'<div class="row">News scores (test only): {card["scored"]} headlines, {result}.</div>'


def run_scoring() -> None:
    try:
        log.info("News scores stored: %d", score_new_headlines())
    except Exception as e:
        log.warning("News scoring failed: %s", type(e).__name__)
