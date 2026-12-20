"""Positional signal accuracy tracking.

Records every confirmed signal and evaluates outcomes at 30 and 60 days.
Monthly report aggregates win rates by confidence level and ticker.
"""
from __future__ import annotations

import datetime
import time
from typing import Any

from config import log
from data_fetcher import fetch_close_on_or_after, fetch_split_factor
from database import (
    get_conn,
    open_positional_signals,
    record_positional_signal,
    signals_missing_spy_return,
    update_signal_evaluation,
    update_signal_spy_return,
)


def log_signal(
    ticker: str,
    signal_type: str,
    confidence: str,
    entry_price: float,
    gates: list,
    atr_stop: float | None,
    suggested_position_usd: float | None,
    ai_narrative: str,
    entry_range_high: float | None = None,
    entry_range_low: float | None = None,
    volatility_tier: str = "",
) -> int:
    signal_id = record_positional_signal(
        ticker=ticker,
        signal_type=signal_type,
        confidence=confidence,
        entry_price=entry_price,
        gates_fired=[g.name for g in gates if g.passed],
        atr_stop=atr_stop,
        suggested_position_usd=suggested_position_usd,
        ai_narrative=ai_narrative,
        entry_range_high=entry_range_high,
        entry_range_low=entry_range_low,
        volatility_tier=volatility_tier,
    )
    log.info("Logged signal #%d: %s %s (%s)", signal_id, ticker, signal_type, confidence)
    return signal_id


def evaluate_open_signals() -> int:
    """Evaluate 30d and 60d outcomes using the close on day 30 / day 60 after the signal.

    Returns count updated.
    """
    signals = open_positional_signals()
    updated = 0
    today = datetime.date.today()

    for s in signals:
        ticker = s["ticker"]
        entry_price = s.get("entry_price") or 0
        signal_ts = s.get("signal_ts") or 0
        signal_id = s["id"]
        signal_type = s.get("signal_type") or "bullish"
        if entry_price == 0:
            continue
        signal_date = datetime.date.fromtimestamp(signal_ts)

        for days in (30, 60):
            period = f"{days}d"
            if s.get(f"eval_{period}_ts") is not None:
                continue
            target = signal_date + datetime.timedelta(days=days)
            if target > today:
                continue
            price = fetch_close_on_or_after(ticker, target)
            if price is None:
                continue
            adj_entry = entry_price / fetch_split_factor(ticker, signal_date, today)
            return_pct = (price - adj_entry) / adj_entry * 100
            outcome = "win" if (
                (signal_type == "bullish" and return_pct > 0) or
                (signal_type == "bearish" and return_pct < 0)
            ) else "loss"
            update_signal_evaluation(signal_id, period, price, round(return_pct, 2), outcome)
            log.info("%s eval %s #%d: %+.1f%% (%s)", period, ticker, signal_id, return_pct, outcome)
            updated += 1

    return updated


def update_spy_comparisons() -> int:
    """Store SPY's return over the same dates as each evaluated signal. Retries on later runs if Yahoo fails."""
    closes: dict[datetime.date, float | None] = {}

    def spy_close(day: datetime.date) -> float | None:
        if day not in closes:
            closes[day] = fetch_close_on_or_after("SPY", day)
        return closes[day]

    updated = 0
    for s in signals_missing_spy_return():
        signal_date = datetime.date.fromtimestamp(s["signal_ts"])
        for days in (30, 60):
            period = f"{days}d"
            if s.get(f"eval_{period}_ts") is None or s.get(f"eval_{period}_spy_return_pct") is not None:
                continue
            start = spy_close(signal_date)
            end = spy_close(signal_date + datetime.timedelta(days=days))
            if start and end:
                update_signal_spy_return(s["id"], period, round((end - start) / start * 100, 2))
                updated += 1
    return updated


def _vs_spy(rows: list[dict], period: str) -> dict:
    """Average gap to SPY, signed so positive always means the signal's call beat SPY."""
    gaps = []
    for r in rows:
        ret, spy = r.get(f"eval_{period}_return_pct"), r.get(f"eval_{period}_spy_return_pct")
        if ret is not None and spy is not None:
            gaps.append((ret - spy) * (-1 if r.get("signal_type") == "bearish" else 1))
    if not gaps:
        return {"n": 0, "avg_pct": None, "beat_rate_pct": None}
    return {
        "n": len(gaps),
        "avg_pct": round(sum(gaps) / len(gaps), 2),
        "beat_rate_pct": round(sum(g > 0 for g in gaps) / len(gaps) * 100, 1),
    }


def monthly_report_data(months_back: int = 1) -> dict[str, Any]:
    """Aggregate accuracy stats for the past N months."""
    cutoff = time.time() - months_back * 30 * 86400
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM positional_signals WHERE signal_ts >= ? ORDER BY signal_ts DESC",
            (cutoff,),
        ).fetchall()
    rows = [dict(r) for r in rows]

    if not rows:
        return {"total_signals": 0}

    evaluated_30d = [r for r in rows if r.get("eval_30d_outcome")]
    wins_30d = [r for r in evaluated_30d if r.get("eval_30d_outcome") == "win"]
    evaluated_60d = [r for r in rows if r.get("eval_60d_outcome")]
    wins_60d = [r for r in evaluated_60d if r.get("eval_60d_outcome") == "win"]

    by_confidence: dict[str, dict] = {}
    for r in evaluated_30d:
        conf = r.get("confidence") or "Unknown"
        by_confidence.setdefault(conf, {"total": 0, "wins": 0})
        by_confidence[conf]["total"] += 1
        if r.get("eval_30d_outcome") == "win":
            by_confidence[conf]["wins"] += 1
    for conf, d in by_confidence.items():
        d["vs_spy_30d"] = _vs_spy([r for r in evaluated_30d if (r.get("confidence") or "Unknown") == conf], "30d")

    by_ticker: dict[str, dict] = {}
    for r in evaluated_30d:
        t = r["ticker"]
        by_ticker.setdefault(t, {"total": 0, "wins": 0, "returns": []})
        by_ticker[t]["total"] += 1
        by_ticker[t]["returns"].append(r.get("eval_30d_return_pct") or 0)
        if r.get("eval_30d_outcome") == "win":
            by_ticker[t]["wins"] += 1

    ticker_summary = sorted(
        [
            {
                "ticker": t,
                "total": d["total"],
                "wins": d["wins"],
                "win_rate_pct": round(d["wins"] / d["total"] * 100, 1),
                "avg_return_pct": round(sum(d["returns"]) / len(d["returns"]), 2),
            }
            for t, d in by_ticker.items()
        ],
        key=lambda x: x["avg_return_pct"],
        reverse=True,
    )

    return {
        "total_signals": len(rows),
        "evaluated_30d": len(evaluated_30d),
        "win_rate_30d_pct": round(len(wins_30d) / len(evaluated_30d) * 100, 1) if evaluated_30d else None,
        "evaluated_60d": len(evaluated_60d),
        "win_rate_60d_pct": round(len(wins_60d) / len(evaluated_60d) * 100, 1) if evaluated_60d else None,
        "vs_spy_30d": _vs_spy(evaluated_30d, "30d"),
        "vs_spy_60d": _vs_spy(evaluated_60d, "60d"),
        "by_confidence": by_confidence,
        "by_ticker": ticker_summary,
        "pending_evaluation": len(rows) - len(evaluated_30d),
    }
