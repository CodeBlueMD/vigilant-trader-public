"""Plain-English email tests. Run: venv/bin/python -m unittest discover tests"""
import os
import sys
import unittest
from unittest import mock

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import _env  # noqa: F401  (must come before project imports)

import plain_summary as ps


def frame(close) -> pd.DataFrame:
    return pd.DataFrame({"open": close, "close": close}, index=pd.bdate_range("2015-01-01", periods=len(close)))


def repeated_drops(cycles: int, recover: float) -> list:
    """Long flat stretches at 100, each with a sudden fall to 70 and then a level `recover` afterward."""
    prices = [100.0] * 300
    for _ in range(cycles):
        prices += [70.0] * 2 + [recover] * 60 + [100.0] * 300
    return prices


class PastDrops(unittest.TestCase):
    def test_counts_each_fall_once_and_measures_after(self):
        got = ps.past_drops(frame(repeated_drops(6, 90.0)), 20)
        self.assertEqual(got["cases"], 6)
        self.assertEqual(got["higher"], 6)
        self.assertAlmostEqual(got["typical_pct"], 28.6, places=1)   # in at 70, 42 trading days later at 90

    def test_failed_recoveries_count_as_not_higher(self):
        prices = [100.0] * 300
        for _ in range(6):
            prices += [70.0] * 120 + [100.0] * 300
        got = ps.past_drops(frame(prices), 20)
        self.assertEqual((got["cases"], got["higher"]), (6, 0))

    def test_too_few_cases_gives_none(self):
        self.assertIsNone(ps.past_drops(frame(repeated_drops(2, 90.0)), 20))

    def test_no_hindsight(self):
        # Data ending soon after the last fall: that fall has no 2-month result yet, so it can't count
        df = frame(repeated_drops(6, 90.0))
        earlier = ps.past_drops(df.iloc[:-345], 20)
        self.assertEqual(earlier["cases"], 5)
        self.assertAlmostEqual(earlier["typical_pct"], 28.6, places=1)


class Wording(unittest.TestCase):
    def sig(self):
        return mock.Mock(price=200.0, high_52w=250.0, currency="USD")

    def card(self, action="WAIT", history=None, target=None):
        return ps._down_stock_html("NVDA", self.sig(), 20.0, action, history, target)

    def test_never_says_consider_buying(self):
        text = self.card(history={"cases": 9, "higher": 7, "typical_pct": 12.0, "normal_pct": 9.0},
                         target={"mean": 300.0, "low": 180.0, "high": 500.0})
        self.assertNotIn("consider", text.lower())
        self.assertIn("NVIDIA", text)
        self.assertIn("$300", text)
        self.assertIn("50% above today", text)
        self.assertIn("7 of 9", text)
        self.assertIn("WAIT", text)

    def test_target_below_price_reads_correctly(self):
        self.assertIn("10% below today", self.card(target={"mean": 180.0, "low": 150.0, "high": 220.0}))

    def test_missing_data_stays_readable(self):
        self.assertIn("Too few similar drops", self.card())

    def test_buy_needs_the_label(self):
        self.assertIn("BUY signal", self.card(action="BUY"))
        self.assertNotIn("BUY signal", self.card(action="WAIT"))

    def test_holding_hold_with_warnings(self):
        rec = mock.Mock(ticker="GLD", action="HOLD")
        pos = {"value": 6000.0, "gain": -1000.0, "gain_pct": -14.3, "currency": "CAD"}
        text = ps._holding_html(rec, self.sig(), pos, 2)
        self.assertIn("<strong>Gold</strong>", text)
        self.assertIn("down CA$1,000 (14%)", text)
        self.assertIn("2 warning rules are on", text)
        self.assertIn("no sell signal", text)


if __name__ == "__main__":
    unittest.main()
