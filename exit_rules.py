"""Exit rules for holdings — deterministic, shared by the live check and the backtest.

Each rule is a daily True/False state. A rule "fires" on the day its state turns True.
"""
from __future__ import annotations

import pandas as pd

from technical_analysis import atr

EXIT_RULES = {
    "exit_trailing_3atr": "Fell sharply from its recent high (3×ATR below its 22-day high)",
    "exit_weekly_below_30w": "Dropped below its long-term trend (weekly close under the 30-week average)",
    "exit_20pct_off_high": "20% or more below its 1-year high",
}


def exit_states(df: pd.DataFrame) -> pd.DataFrame:
    """One boolean column per rule, indexed like df (needs high/low/close)."""
    close = df["close"].astype(float)
    out = pd.DataFrame(index=df.index)

    out["exit_trailing_3atr"] = close < close.rolling(22, min_periods=22).max() - 3 * atr(df, length=14)
    out["exit_20pct_off_high"] = close <= 0.8 * close.rolling(252, min_periods=126).max()

    # Weekly closes only: an unfinished week must not count as a weekly close
    weeks = close.index.to_period("W-FRI")
    is_week_end = pd.Series(weeks, index=close.index).ne(pd.Series(weeks, index=close.index).shift(-1))
    if close.index[-1].weekday() < 4:
        is_week_end.iloc[-1] = False
    weekly = close[is_week_end]
    below = (weekly < weekly.rolling(30, min_periods=30).mean()).astype(float)
    out["exit_weekly_below_30w"] = below.reindex(close.index).ffill().fillna(0.0).astype(bool)

    return out.astype(bool)


def exit_fired(states: pd.DataFrame) -> pd.DataFrame:
    """True only on the day a rule's state turns on."""
    return states & ~states.shift(1, fill_value=False).astype(bool)
