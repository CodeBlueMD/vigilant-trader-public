"""Market data adapters for positional analysis.

All analysis uses D1 (daily) and W1 (weekly) timeframes only.
yfinance is the sole data source — always free.
"""
from __future__ import annotations

import datetime
import time
import warnings
from typing import Any

import pandas as pd
import yfinance as yf

from config import log

# yfinance triggers a harmless pandas deprecation warning on every call; keep the log readable
warnings.filterwarnings("ignore", message=".*inplace.*")


def _history_with_retry(ticker: str, retries: int = 1, delay: float = 3.0, **kwargs) -> pd.DataFrame:
    """yf history() with one retry when Yahoo returns nothing or errors (transient blips)."""
    last_err: Exception | None = None
    for attempt in range(retries + 1):
        try:
            df = yf.Ticker(ticker).history(**kwargs)
            if df is not None and not df.empty:
                return df
        except Exception as e:
            last_err = e
        if attempt < retries:
            time.sleep(delay)
    if last_err:
        raise last_err
    return pd.DataFrame()


def fetch_daily(ticker: str, period: str = "1y") -> pd.DataFrame:
    """1-year daily OHLCV — primary data source for all positional signals."""
    try:
        df = _history_with_retry(ticker, period=period, interval="1d", auto_adjust=True)
        if df is None or df.empty:
            return pd.DataFrame()
        df = df.rename(columns=str.lower)
        df.index = pd.to_datetime(df.index)
        return df
    except Exception as e:
        log.warning("Daily fetch failed for %s: %s", ticker, e)
        return pd.DataFrame()


def fetch_weekly(ticker: str, period: str = "2y") -> pd.DataFrame:
    """2-year weekly OHLCV — used for W1 trend direction."""
    try:
        df = _history_with_retry(ticker, period=period, interval="1wk", auto_adjust=True)
        if df is None or df.empty:
            return pd.DataFrame()
        df = df.rename(columns=str.lower)
        df.index = pd.to_datetime(df.index)
        return df
    except Exception as e:
        log.warning("Weekly fetch failed for %s: %s", ticker, e)
        return pd.DataFrame()


def fetch_latest_price(ticker: str) -> float | None:
    """Last close price."""
    df = fetch_daily(ticker, period="5d")
    if df.empty or "close" not in df.columns:
        return None
    return float(df["close"].iloc[-1])


def fetch_close_on_or_after(ticker: str, target: datetime.date, before: datetime.date | None = None) -> float | None:
    """Raw close on the first trading day on/after target (None if not yet available).

    auto_adjust=False keeps the price comparable to the entry price stored at signal time.
    Pass today as `before` to ignore today's bar, which may be unfinished.
    """
    end = target + datetime.timedelta(days=10)
    if before and before < end:
        end = before
    if end <= target:
        return None
    try:
        df = yf.Ticker(ticker).history(
            start=target.isoformat(),
            end=end.isoformat(),
            interval="1d", auto_adjust=False,
        )
        if df is None or df.empty:
            return None
        return float(df["Close"].iloc[0])
    except Exception as e:
        log.warning("Close lookup failed for %s on %s: %s", ticker, target, e)
        return None


def fetch_split_factor(ticker: str, after: datetime.date, through: datetime.date, strict: bool = False) -> float | None:
    """Product of stock-split ratios dated after `after` up to `through` (1.0 if none).
    Pass today as `through`: Yahoo adjusts ALL history for any later split.

    Yahoo reports prices adjusted for later splits, but entry prices are stored as seen at
    signal time, so entry must be divided by this factor before comparing.
    If the lookup fails it returns 1.0, or None when strict.
    """
    try:
        sp = yf.Ticker(ticker).splits
        factor = 1.0
        for ts, ratio in sp.items():
            d = ts.date()
            if after < d <= through and ratio:
                factor *= float(ratio)
        return factor
    except Exception as e:
        log.warning("Split lookup failed for %s: %s", ticker, e)
        return None if strict else 1.0


def fetch_earnings_date(ticker: str) -> datetime.date | None:
    """Next earnings date from yfinance calendar. Returns None if unavailable."""
    try:
        t = yf.Ticker(ticker)
        cal = t.calendar
        if cal is None:
            return None
        if isinstance(cal, dict):
            # yfinance returns plain dates here; older versions returned datetimes
            dates = [
                d.date() if isinstance(d, datetime.datetime) else d
                for d in cal.get("Earnings Date") or []
            ]
            future = sorted(
                d for d in dates
                if isinstance(d, datetime.date) and d >= datetime.date.today()
            )
            return future[0] if future else None
        if hasattr(cal, "loc"):
            try:
                dates = cal.loc["Earnings Date"]
                if hasattr(dates, "__iter__"):
                    future = [
                        d for d in dates
                        if hasattr(d, "date") and d.date() >= datetime.date.today()
                    ]
                    return future[0].date() if future else None
            except Exception:
                pass
        return None
    except Exception as e:
        log.debug("Earnings date fetch failed for %s: %s", ticker, e)
        return None


def trading_days_until(target: datetime.date) -> int:
    """Approximate trading days between today and target date."""
    today = datetime.date.today()
    if target <= today:
        return 0
    delta = (target - today).days
    return max(0, int(delta * 5 / 7))
