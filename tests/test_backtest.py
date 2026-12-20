"""No-hindsight and exit-rule tests. Run: venv/bin/python -m unittest discover tests"""
import os
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import _env  # noqa: F401  (must come before project imports)

import backtest as bt
from exit_rules import exit_fired, exit_states


def prices(n=900, seed=1) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(0.0005, 0.015, n)))
    idx = pd.bdate_range("2020-01-01", periods=n)
    return pd.DataFrame({"open": close, "high": close * 1.01, "low": close * 0.99,
                         "close": close, "volume": rng.integers(1e6, 3e6, n).astype(float)}, index=idx)


class NoHindsight(unittest.TestCase):
    def test_future_rows_do_not_change_past_signals(self):
        df, spy = prices(), prices(seed=2)
        for i in (300, 500, 700):
            full = bt.signals_at("T", df, spy, i)
            cut = bt.signals_at("T", df.iloc[: i + 1], spy.iloc[: i + 1], i)
            self.assertEqual((full.signal_type, full.confidence), (cut.signal_type, cut.confidence))

    def test_exit_states_ignore_future(self):
        df = prices()
        full = exit_states(df)
        daily_rules = ["exit_trailing_3atr", "exit_20pct_off_high"]
        for i in range(300, 700, 37):
            cut = exit_states(df.iloc[: i + 1]).iloc[-1]
            self.assertEqual(full.iloc[i][daily_rules].to_dict(), cut[daily_rules].to_dict())
        fridays = [i for i in range(300, 700) if df.index[i].weekday() == 4]
        for i in fridays[::9]:
            cut = exit_states(df.iloc[: i + 1]).iloc[-1]
            self.assertEqual(full.iloc[i]["exit_weekly_below_30w"], cut["exit_weekly_below_30w"])


class RiskCompare(unittest.TestCase):
    def frame(self):
        close = np.concatenate([np.full(300, 100.0), np.full(100, 50.0), np.full(100, 100.0)])
        return pd.DataFrame({"open": close, "close": close}, index=pd.bdate_range("2020-01-01", periods=500))

    def test_stepping_aside_avoids_crash(self):
        df = self.frame()
        state = pd.Series(False, index=df.index)
        state.iloc[290:390] = True      # out before the 50% drop, back in before the recovery
        r = bt.risk_compare(df, state, min_years=0)
        self.assertFalse(bt.risk_compare(df, state)["protects"])   # under 5 years of history
        self.assertEqual(r["hold_worst_drop_pct"], 50.0)
        self.assertEqual(r["rule_worst_drop_pct"], 0.0)
        self.assertTrue(r["protects"])

    def test_decision_acts_only_after_the_signal_day(self):
        df = self.frame()
        state = pd.Series(False, index=df.index)
        state.iloc[300:] = True         # rule turns on the day of the drop: too late to avoid it
        self.assertEqual(bt.risk_compare(df, state)["rule_worst_drop_pct"], 50.0)

    def test_always_out_fails_on_cost(self):
        df = self.frame()
        df["close"] = df["open"] = 100 * 1.001 ** np.arange(500)
        self.assertFalse(bt.risk_compare(df, pd.Series(True, index=df.index))["protects"])


class ShortHistory(unittest.TestCase):
    def test_new_fund_is_skipped_not_fatal(self):
        spy, new = prices(), prices(n=80)
        with mock.patch.object(bt, "_history", side_effect=lambda t: new if t == "NEW" else spy), \
             mock.patch.object(bt, "ProcessPoolExecutor", ThreadPoolExecutor), \
             mock.patch.object(bt, "RESULTS_PATH", mock.Mock()), mock.patch.object(bt, "EVENTS_PATH", os.devnull):
            res = bt.run_backtest(["SPY", "NEW"])
        self.assertIn("SPY", res["exit_risk_by_ticker"])
        self.assertNotIn("NEW", res["exit_risk_by_ticker"])


class ExitRules(unittest.TestCase):
    def test_crash_fires_each_rule_once_at_onset(self):
        # Steady uptrend first, so every rule starts switched off before the crash
        close = 100 * 1.001 ** np.arange(900)
        close[600:] *= 0.6
        df = pd.DataFrame({"high": close * 1.005, "low": close * 0.995, "close": close},
                          index=pd.bdate_range("2020-01-01", periods=900))
        states = exit_states(df)
        self.assertFalse(states.iloc[300:600].any().any())
        fired = exit_fired(states)
        for rule in ("exit_trailing_3atr", "exit_20pct_off_high"):
            self.assertEqual(fired[rule].iloc[600:].sum(), 1, rule)
            self.assertTrue(fired[rule].iloc[600], rule)
        self.assertEqual(fired["exit_weekly_below_30w"].iloc[600:610].sum(), 1)

    def test_dedupe_keeps_one_per_window(self):
        d = pd.Timestamp("2024-01-01")
        rows = [{"ticker": "T", "rule": "r", "date": d + pd.Timedelta(days=k)} for k in (0, 5, 29, 31, 40)]
        self.assertEqual([r["date"] for r in bt._dedupe(rows)], [d, d + pd.Timedelta(days=31)])

    def test_forward_uses_next_open(self):
        df = pd.DataFrame({"open": [10.0, 20.0, 30.0], "close": [11.0, 21.0, 40.0]})
        self.assertEqual(bt._forward(df, 0, 1), 100.0)
        self.assertIsNone(bt._forward(df, 1, 5))


if __name__ == "__main__":
    unittest.main()
