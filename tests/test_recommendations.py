"""Label logic tests: BUY/SELL must require evidence. Run: venv/bin/python -m unittest discover tests"""
import datetime
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import _env  # noqa: F401  (must come before project imports)

import data_fetcher
import news
import recommendations as rc
from database import state_set

_RULE = "exit_20pct_off_high"


def exit_ev(protects):
    """GLD's real December 2026 figures: worst drop cut from 34.9% to 25.0% for 0.1 points a year."""
    return {"exit_risk_by_ticker": {"GLD": {_RULE: {
        "protects": protects, "hold_annual_pct": 12.1, "hold_worst_drop_pct": 34.9,
        "rule_annual_pct": 12.2, "rule_worst_drop_pct": 25.0,
        "years": 10.0, "exits": 4, "pct_time_out": 18.0}}}}


def result(ticker="T", holding=False, signal=None, conf=None):
    return mock.Mock(ticker=ticker, is_holding=holding, signal_type=signal, confidence=conf)


def evidence(high="supported", protects=False):
    return {"rules": {"bullish_High": {"evidence": high}, "bearish_High": {"evidence": high}},
            "exit_risk_by_ticker": {"T": {"exit_trailing_3atr": {"protects": protects}}}}


class Labels(unittest.TestCase):
    def test_nothing_triggered(self):
        self.assertEqual(rc.recommend(result(), [], evidence()).action, "WAIT")
        self.assertEqual(rc.recommend(result(holding=True), [], evidence()).action, "HOLD")

    def test_proven_bullish_is_buy(self):
        self.assertEqual(rc.recommend(result(signal="bullish", conf="High"), [], evidence()).action, "BUY")

    def test_unproven_signal_cannot_be_buy_or_sell(self):
        for ev in ("not_supported", "insufficient"):
            self.assertEqual(rc.recommend(result(signal="bullish", conf="High"), [], evidence(ev)).action, "WAIT")
            self.assertEqual(rc.recommend(result(holding=True, signal="bearish", conf="High"), [], evidence(ev)).action, "HOLD")

    def test_medium_signal_never_acts(self):
        self.assertEqual(rc.recommend(result(signal="bullish", conf="Medium"), [], evidence()).action, "WAIT")

    def test_no_evidence_blocks_everything(self):
        self.assertEqual(rc.recommend(result(signal="bullish", conf="High"), [], {}).action, "WAIT")
        self.assertEqual(rc.recommend(result(holding=True), ["exit_trailing_3atr"], {}).action, "HOLD")

    def test_exit_rule_needs_protection_result(self):
        r = result(holding=True)
        self.assertEqual(rc.recommend(r, ["exit_trailing_3atr"], evidence(protects=False)).action, "HOLD")
        self.assertEqual(rc.recommend(r, ["exit_trailing_3atr"], evidence(protects=True)).action, "SELL")

    def test_untested_holding_says_so_and_never_sells(self):
        rec = rc.recommend(result(ticker="NEW", holding=True), ["exit_trailing_3atr"], evidence(protects=True))
        self.assertEqual(rec.action, "HOLD")
        self.assertIn("not tested", rec.reason)

    def test_exit_rule_ignored_for_non_holding(self):
        self.assertEqual(rc.recommend(result(), ["exit_trailing_3atr"], evidence(protects=True)).action, "WAIT")

    def test_stale_results_count_as_none(self):
        old = (datetime.datetime.now() - datetime.timedelta(days=60)).isoformat()
        with mock.patch.object(rc, "load_results", return_value={"generated": old, "rules": {}}):
            self.assertEqual(rc.current_evidence(), {})
        with mock.patch.object(rc, "load_results", return_value={}):
            self.assertEqual(rc.current_evidence(), {})


class Parsing(unittest.TestCase):
    def test_fomc(self):
        text = ("2026 FOMC Meetings January 27-28 Statement March 17-18* Minutes August 25 (notation vote) "
                "October 27-28 Apr/May 30-1 2027 FOMC Meetings January 26-27 Press Conference")
        got = news.parse_fomc_dates(text)
        self.assertIn(datetime.date(2026, 3, 18), got)
        self.assertIn(datetime.date(2026, 5, 1), got)
        self.assertIn(datetime.date(2027, 1, 27), got)
        self.assertNotIn(datetime.date(2026, 8, 25), got)

    def test_earnings_handles_plain_dates(self):
        soon = datetime.date.today() + datetime.timedelta(days=9)
        past = datetime.date.today() - datetime.timedelta(days=9)
        fake = mock.Mock(calendar={"Earnings Date": [past, soon]})
        with mock.patch.object(data_fetcher.yf, "Ticker", return_value=fake):
            self.assertEqual(data_fetcher.fetch_earnings_date("T"), soon)

class ExitAlerts(unittest.TestCase):
    """GLD, Sep to Dec 2026: a rule on since September became a SELL at the December backtest
    refresh and nothing alerted, because only the rule turning on could fire an alert."""

    def setUp(self):
        for key in (f"exit_alert:GLD:{_RULE}", f"exit_sell:GLD:{_RULE}"):
            state_set(key, None)

    def check(self, fired, protects):
        with mock.patch.object(rc, "HOLDING_TICKERS", ["GLD"]), \
                mock.patch.object(rc, "current_evidence", return_value=exit_ev(protects)), \
                mock.patch.object(rc, "exit_alert_body", return_value="<p>the case</p>"), \
                mock.patch.object(rc, "active_exit_rules",
                                  return_value=([_RULE], [_RULE] if fired else [],
                                                datetime.date(2026, 12, 18), 300.0,
                                                {_RULE: datetime.date(2026, 9, 22)})):
            return rc.check_exit_rules()

    def test_a_rule_already_on_alerts_once_it_becomes_a_sell(self):
        alerts = self.check(fired=False, protects=True)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["reason"], "now_protects")

    def test_that_sell_is_told_only_once(self):
        rc.mark_exit_alerted(self.check(fired=False, protects=True)[0])
        self.assertEqual(self.check(fired=False, protects=True), [])

    def test_a_rule_already_on_that_fails_the_test_stays_quiet(self):
        self.assertEqual(self.check(fired=False, protects=False), [])

    def test_a_rule_turning_on_still_alerts(self):
        alerts = self.check(fired=True, protects=False)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["reason"], "turned_on")

    def test_the_same_turn_on_is_not_repeated_on_a_rerun(self):
        rc.mark_exit_alerted(self.check(fired=True, protects=False)[0])
        self.assertEqual(self.check(fired=True, protects=False), [])

    def test_a_hold_that_later_becomes_a_sell_alerts_again(self):
        rc.mark_exit_alerted(self.check(fired=True, protects=False)[0])
        alerts = self.check(fired=False, protects=True)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["reason"], "now_protects")

    def test_the_case_says_how_long_the_rule_has_been_on(self):
        with mock.patch.object(rc, "position_line", return_value=""), \
                mock.patch.object(rc, "_headlines_html", return_value=""):
            body = rc.exit_alert_body("GLD", _RULE, exit_ev(True), datetime.date(2026, 9, 22))
        self.assertIn("on since Sep 22, 2026", body)
        self.assertIn("Rule output: SELL", body)
        self.assertIn("25.0%", body)


if __name__ == "__main__":
    unittest.main()
