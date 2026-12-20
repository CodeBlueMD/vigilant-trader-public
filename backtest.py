"""Historical test of the signal gates and exit rules. Run: venv/bin/python backtest.py

Replays the live gate code day by day using only data available on each day. Entry is the next
day's open. A rule counts as supported only if, at the pre-chosen 42-trading-day horizon:
  - it has at least 30 independent events
  - the stock beat (buy) or lagged (sell) its OWN normal return, with the 95% range excluding zero
  - the effect has the same sign in the earlier and later halves of the period

Known limits: the ticker list is today's (survivorship bias), the earnings gate is skipped
(no reliable past dates), and costs and taxes are ignored.
"""
from __future__ import annotations

import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf

from config import PROJECT_ROOT, TICKERS, log
from exit_rules import EXIT_RULES, exit_fired, exit_states
from positional_analyst import evaluate_gates
from technical_analysis import compute_positional_signals

RESULTS_PATH = Path(PROJECT_ROOT) / "backtest_results.json"
EVENTS_PATH = Path(PROJECT_ROOT) / "backtest_events.csv"
HORIZONS = (21, 42, 63)   # trading days: about 1, 2 and 3 months
PRIMARY_HORIZON = 42
MIN_EVENTS = 30
DEDUPE_DAYS = 30
DRAWDOWN_MIN_CUT = 0.25
ANNUAL_COST_LIMIT = 1.0
MIN_ROWS = 300            # a year of warm-up plus some days to test; newer funds are skipped
MIN_YEARS_PROTECT = 5     # added after seeing IBIT pass on under 2 years; only makes the test stricter
SIDES = {"bullish_High": "buy", "bullish_Medium": "buy", "bearish_High": "sell", "bearish_Medium": "sell"}
SIDES.update({rule: "sell" for rule in EXIT_RULES})


def _history(ticker: str) -> pd.DataFrame:
    df = yf.Ticker(ticker).history(period="11y", interval="1d", auto_adjust=True)
    df = df.rename(columns=str.lower)[["open", "high", "low", "close", "volume"]].dropna()
    df.index = pd.to_datetime(df.index).tz_localize(None).normalize()
    return df


def weekly_from_daily(df: pd.DataFrame) -> pd.DataFrame:
    return df.resample("W-FRI").agg({"close": "last"}).dropna()


def signals_at(ticker: str, df: pd.DataFrame, spy: pd.DataFrame, i: int):
    """Gate result for day i, using only rows up to and including i."""
    day = df.index[i]
    daily = df.iloc[max(0, i - 251): i + 1]
    weekly = weekly_from_daily(df.iloc[max(0, i - 503): i + 1])
    spy_w = spy[spy.index <= day].tail(252)
    sig = compute_positional_signals(daily, weekly, spy_w, ticker=ticker)
    return evaluate_gates(ticker, sig, spy_w, lambda _: None)


def _dedupe(rows: list[dict]) -> list[dict]:
    """Keep one event per ticker and rule within DEDUPE_DAYS, so one idea counts once."""
    kept, last = [], {}
    for r in sorted(rows, key=lambda x: x["date"]):
        k = (r["ticker"], r["rule"])
        if k not in last or (r["date"] - last[k]).days > DEDUPE_DAYS:
            kept.append(r)
            last[k] = r["date"]
    return kept


def _forward(df: pd.DataFrame, i: int, h: int) -> float | None:
    """Return from the open after day i to the close h trading days later."""
    if i + 1 + h >= len(df):
        return None
    return float(df["close"].iloc[i + 1 + h] / df["open"].iloc[i + 1] - 1) * 100


def scan_ticker(args: tuple[str, pd.DataFrame, pd.DataFrame]) -> tuple[list[dict], dict, dict]:
    ticker, df, spy = args
    raw = []
    for i in range(252, len(df) - 1):
        r = signals_at(ticker, df, spy, i)
        if r.signal_type and r.confidence:
            raw.append({"ticker": ticker, "date": df.index[i], "i": i, "rule": f"{r.signal_type}_{r.confidence}"})

    states = exit_states(df)
    fired = exit_fired(states)
    for rule in EXIT_RULES:
        for i in np.flatnonzero(fired[rule].values):
            if 252 <= i < len(df) - 1:
                raw.append({"ticker": ticker, "date": df.index[i], "i": int(i), "rule": rule})

    baseline = {}
    for h in HORIZONS:
        vals = [_forward(df, i, h) for i in range(252, len(df) - 1)]
        vals = [v for v in vals if v is not None]
        baseline[h] = float(np.mean(vals)) if vals else 0.0

    events = []
    for e in _dedupe(raw):
        row = {k: e[k] for k in ("ticker", "date", "rule")}
        for h in HORIZONS:
            ret = _forward(df, e["i"], h)
            row[f"ret_{h}"] = ret
            row[f"own_{h}"] = None if ret is None else ret - baseline[h]
            spy_ret = None
            j = spy.index.searchsorted(e["date"])
            if j < len(spy) and spy.index[j] == e["date"]:
                spy_ret = _forward(spy, int(j), h)
            row[f"spy_{h}"] = None if ret is None or spy_ret is None else ret - spy_ret
        events.append(row)
    risk = {rule: risk_compare(df, states[rule]) for rule in EXIT_RULES}
    return events, baseline, risk


def risk_compare(df: pd.DataFrame, state: pd.Series, start: int = 252, min_years: float = MIN_YEARS_PROTECT) -> dict:
    """Buy-and-hold vs stepping aside while an exit rule is on (trade at next open, re-enter when off).

    Cash earns nothing and taxes/costs are ignored. Passes only if the worst drop shrinks by at
    least DRAWDOWN_MIN_CUT and yearly return falls by at most ANNUAL_COST_LIMIT percentage points,
    over at least min_years of history.
    """
    o, c = df["open"].to_numpy(float), df["close"].to_numpy(float)
    on = state.to_numpy(bool)
    hold, rule = [], []
    for d in range(start, len(df)):
        overnight, intraday = o[d] / c[d - 1], c[d] / o[d]
        hold.append(overnight * intraday)
        rule.append((1.0 if on[d - 2] else overnight) * (1.0 if on[d - 1] else intraday))

    def stats(daily: list[float]) -> tuple[float, float]:
        curve = np.cumprod(daily)
        years = len(daily) / 252
        return (curve[-1] ** (1 / years) - 1) * 100, (1 - curve / np.maximum.accumulate(curve)).max() * 100

    hold_ret, hold_dd = stats(hold)
    rule_ret, rule_dd = stats(rule)
    active = on[start:]
    return {
        "hold_annual_pct": round(hold_ret, 1), "rule_annual_pct": round(rule_ret, 1),
        "hold_worst_drop_pct": round(hold_dd, 1), "rule_worst_drop_pct": round(rule_dd, 1),
        "pct_time_out": round(float(active.mean()) * 100, 1),
        "exits": int((active[1:] & ~active[:-1]).sum()),
        "years": round(len(hold) / 252, 1),
        "protects": bool(
            len(hold) / 252 >= min_years
            and rule_dd <= hold_dd * (1 - DRAWDOWN_MIN_CUT)
            and hold_ret - rule_ret <= ANNUAL_COST_LIMIT
        ),
    }


def _cluster_ci(values: np.ndarray, months: np.ndarray, n_boot: int = 2000) -> tuple[float, float]:
    """95% range for the mean, resampling calendar months because same-month signals are correlated."""
    groups = [values[months == m] for m in np.unique(months)]
    rng = np.random.default_rng(42)
    means = []
    for _ in range(n_boot):
        picks = rng.integers(0, len(groups), len(groups))
        means.append(np.concatenate([groups[p] for p in picks]).mean())
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def summarize(events: pd.DataFrame) -> dict:
    out = {}
    for rule, side in SIDES.items():
        rows = events[events["rule"] == rule]
        entry = {"side": side, "description": EXIT_RULES.get(rule, rule.replace("_", " ")), "n": 0, "horizons": {}}
        for h in HORIZONS:
            d = rows.dropna(subset=[f"ret_{h}", f"own_{h}"])
            if d.empty:
                continue
            own = d[f"own_{h}"].to_numpy(float)
            lo, hi = _cluster_ci(own, d["date"].dt.to_period("M").astype(str).to_numpy())
            spy = d[f"spy_{h}"].dropna()
            entry["horizons"][str(h)] = {
                "n": int(len(d)),
                "mean_return_pct": round(float(d[f"ret_{h}"].mean()), 2),
                "pct_positive": round(float((d[f"ret_{h}"] > 0).mean() * 100), 1),
                "vs_own_normal_pct": round(float(own.mean()), 2),
                "vs_own_ci_95": [round(lo, 2), round(hi, 2)],
                "vs_spy_pct": round(float(spy.mean()), 2) if len(spy) else None,
            }
        entry["n"] = int(len(rows))
        entry["evidence"] = _verdict(rows, side, entry["horizons"].get(str(PRIMARY_HORIZON)))
        out[rule] = entry
    return out


def _verdict(rows: pd.DataFrame, side: str, stats: dict | None) -> str:
    if not stats or stats["n"] < MIN_EVENTS:
        return "insufficient"
    lo, hi = stats["vs_own_ci_95"]
    if not (lo > 0 if side == "buy" else hi < 0):
        return "not_supported"
    d = rows.dropna(subset=[f"own_{PRIMARY_HORIZON}"]).sort_values("date")
    half = len(d) // 2
    first = d[f"own_{PRIMARY_HORIZON}"].iloc[:half].mean()
    second = d[f"own_{PRIMARY_HORIZON}"].iloc[half:].mean()
    same_sign = (first > 0 and second > 0) if side == "buy" else (first < 0 and second < 0)
    return "supported" if same_sign else "not_supported"


def run_backtest(tickers: list[str] | None = None) -> dict:
    t0 = time.time()
    tickers = tickers or TICKERS
    spy = _history("SPY")
    jobs = []
    for t in tickers:
        df = _history(t)
        if len(df) < MIN_ROWS:
            log.info("Backtest skipped %s: only %d days of history", t, len(df))
            continue
        jobs.append((t, df, spy))
    all_events, baselines, risk = [], {}, {}
    with ProcessPoolExecutor() as pool:
        for job, (events, baseline, ticker_risk) in zip(jobs, pool.map(scan_ticker, jobs)):
            all_events += events
            baselines[job[0]] = {str(h): round(v, 2) for h, v in baseline.items()}
            risk[job[0]] = ticker_risk
            log.info("Backtest %s: %d events, %d rows", job[0], len(events), len(job[1]))
    events = pd.DataFrame(all_events)
    events.to_csv(EVENTS_PATH, index=False)
    results = {
        "generated": pd.Timestamp.now().isoformat(timespec="seconds"),
        "period": [str(spy.index[252].date()), str(spy.index[-1].date())],
        "tickers": tickers,
        "primary_horizon_trading_days": PRIMARY_HORIZON,
        "normal_return_by_ticker": baselines,
        "rules": summarize(events),
        "exit_risk_by_ticker": risk,
    }
    RESULTS_PATH.write_text(json.dumps(results, indent=2))
    log.info("Backtest finished in %.0fs", time.time() - t0)
    return results


def load_results() -> dict:
    try:
        return json.loads(RESULTS_PATH.read_text())
    except Exception:
        return {}


if __name__ == "__main__":
    res = run_backtest(sys.argv[1:] or None)
    print(json.dumps(res["rules"], indent=1))
