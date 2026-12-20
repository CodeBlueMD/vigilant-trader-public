"""Rule-logic tests. Run: venv/bin/python -m unittest discover tests"""
import os
import sys
import time
import unittest
from unittest import mock

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import _env  # noqa: F401  (must come before project imports)

import positional_analyst as pa
import scheduler as sc
from technical_analysis import PositionalSignals


def spy(bull: bool) -> pd.DataFrame:
    vals = [100.0] * 250 + [120.0 if bull else 80.0]
    return pd.DataFrame({"close": vals})


def bull_sig(**kw) -> PositionalSignals:
    base = dict(
        ticker="T", price=110.0, sma_50=100.0, sma_200=90.0, ma_stack_bullish=True,
        weekly_trend="up", sma_30w=95.0, rsi_21=60.0, near_52w_high=True, breakout_52w_high=True,
        near_200sma=True, volume_spike=True, volume_ratio=2.0, return_63d=20.0, spy_return_63d=5.0,
        outperforming_spy=True, consecutive_direction="up", consecutive_streak=3, atr_14=2.0,
    )
    base.update(kw)
    return PositionalSignals(**base)


def bear_sig(**kw) -> PositionalSignals:
    base = dict(
        ticker="T", price=70.0, sma_50=80.0, sma_200=90.0, ma_stack_bearish=True,
        weekly_trend="down", sma_30w=85.0, rsi_21=40.0, near_200sma=True, volume_spike=True,
        volume_ratio=2.0, return_63d=-20.0, spy_return_63d=-5.0, outperforming_spy=False,
        consecutive_direction="down", consecutive_streak=2, atr_14=2.0,
    )
    base.update(kw)
    return PositionalSignals(**base)


def run(sig, bull=True):
    return pa.evaluate_gates("T", sig, spy(bull), lambda t: None)


class Gates(unittest.TestCase):
    def test_bullish_all_gates_is_high(self):
        self.assertEqual(run(bull_sig()).confidence, "High")

    def test_persistence_rejects_wrong_way_closes(self):
        r = run(bull_sig(consecutive_direction="down"))
        self.assertEqual(r.confidence, "Medium")
        self.assertFalse(next(g for g in r.gates if g.name == "persistence").passed)

    def test_persistence_needs_two_closes(self):
        self.assertEqual(run(bull_sig(consecutive_streak=1)).confidence, "Medium")

    def test_bearish_can_be_high_in_bear_market(self):
        self.assertEqual(run(bear_sig(), bull=False).confidence, "High")

    def test_bearish_not_high_in_bull_market(self):
        self.assertEqual(run(bear_sig(), bull=True).confidence, "Medium")

    def test_bullish_suppressed_in_bear_market(self):
        self.assertIsNone(run(bull_sig(), bull=False).signal_type)

    def test_bullish_reversal_can_be_high(self):
        s = bear_sig(rsi_divergence="bullish", near_52w_low=True, outperforming_spy=True,
                     consecutive_direction="up")
        r = run(s, bull=True)
        self.assertEqual((r.signal_type, r.confidence), ("bullish", "High"))


class Cooldown(unittest.TestCase):
    def setUp(self):
        self.state = {}
        for name, fn in {"state_get": lambda k, d=None: self.state.get(k, d),
                         "state_set": lambda k, v: self.state.__setitem__(k, v)}.items():
            p = mock.patch.object(sc, name, fn)
            p.start()
            self.addCleanup(p.stop)
        self.result = mock.Mock(ticker="T", signal_type="bullish")

    def fire(self, ok=True):
        with mock.patch.object(sc, "send_positional_alert", return_value=ok) as m:
            sc._alert_once(self.result)
        return m.call_count

    def test_repeat_suppressed(self):
        self.assertEqual(self.fire(), 1)
        self.assertEqual(self.fire(), 0)

    def test_failed_send_retries(self):
        self.assertEqual(self.fire(ok=False), 1)
        self.assertEqual(self.fire(), 1)

    def test_direction_flip_realerts(self):
        self.fire()
        self.result.signal_type = "bearish"
        self.assertEqual(self.fire(), 1)

    def test_gap_realerts(self):
        self.fire()
        k = "alert_cooldown:T"
        self.state[k]["seen_ts"] = time.time() - 6 * 86400
        self.assertEqual(self.fire(), 1)


if __name__ == "__main__":
    unittest.main()
