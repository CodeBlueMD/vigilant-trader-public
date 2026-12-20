"""One-email-a-day tests. Run: venv/bin/python -m unittest discover tests"""
import datetime
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import _env  # noqa: F401  (must come before project imports)

import email_system as em
import scheduler as sc
from database import state_get, state_set


class OneEmail(unittest.TestCase):
    def setUp(self):
        state_set(em._QUEUE_KEY, [])
        state_set(em._LAST_SENT_KEY, None)
        state_set(em._STATUS_KEY, None)
        state_set(em._STATUS_SENT_KEY, None)

    def test_alerts_queue_instead_of_sending(self):
        with mock.patch.object(em, "_send") as send:
            self.assertTrue(em.send_health_alert("Broken"))
            self.assertTrue(em.send_exit_alert("QQQM", 100.0, "USD", "Rule output: HOLD"))
            send.assert_not_called()
        self.assertEqual(len(state_get(em._QUEUE_KEY)), 2)

    def test_the_exit_alert_carries_its_whole_case(self):
        case = ('<div class="box"><h2>Rule output: SELL</h2>'
                "<table><tr><td>Worst drop</td><td>-25.0%</td></tr></table></div>")
        em.send_exit_alert("GLD", 300.0, "USD", case)
        with mock.patch.object(em, "_send", return_value=True) as send:
            self.assertTrue(em.send_daily_email())
        html = send.call_args[0][1]
        self.assertIn("Rule output: SELL", html)
        self.assertIn("Worst drop", html)      # the trade-off table, not only the stripped label

    def test_a_changed_verdict_does_not_claim_the_rule_just_turned_on(self):
        em.send_exit_alert("GLD", 300.0, "USD", "Rule output: SELL", reason="now_protects")
        line = state_get(em._QUEUE_KEY)[0]["line"]
        self.assertIn("already on now passes the protection test", line)
        self.assertNotIn("turned on at", line)

    def test_everything_goes_in_one_email_once_a_day(self):
        em.send_health_alert("Broken")
        em.send_drawdown_alert(SimpleNamespace(ticker="GLD", drop_pct=3.2, price=200.0))
        with mock.patch.object(em, "_send", return_value=True) as send:
            self.assertTrue(em.send_daily_email())
            em.send_health_alert("Later problem")
            self.assertFalse(em.send_daily_email())
            self.assertFalse(em.send_weekly_summary("body"))
        self.assertEqual(send.call_count, 1)
        html = send.call_args[0][1]
        self.assertIn("Broken", html)
        self.assertIn("GLD", html)
        self.assertEqual([i["line"] for i in state_get(em._QUEUE_KEY)], ["Later problem"])

    def test_the_drawdown_alert_carries_the_count(self):
        em.send_drawdown_alert(SimpleNamespace(ticker="GLD", drop_pct=3.2, price=200.0,
                                               days_this_bad=7, days_seen=251))
        line = state_get(em._QUEUE_KEY)[0]["line"]
        self.assertIn("fell 3.2% today", line)
        self.assertIn("7 of the last 251 trading days fell 3.2% or more.", line)

    def test_the_drawdown_alert_still_sends_without_a_count(self):
        em.send_drawdown_alert(SimpleNamespace(ticker="GLD", drop_pct=3.2, price=200.0))
        line = state_get(em._QUEUE_KEY)[0]["line"]
        self.assertIn("fell 3.2% today", line)
        self.assertNotIn("trading days", line)

    def test_nothing_queued_means_no_email(self):
        with mock.patch.object(em, "_send") as send:
            self.assertFalse(em.send_daily_email())
        send.assert_not_called()

    def test_failed_send_keeps_the_queue_and_can_retry(self):
        em.send_health_alert("Broken")
        with mock.patch.object(em, "_send", return_value=False):
            self.assertFalse(em.send_daily_email())
        self.assertEqual(len(state_get(em._QUEUE_KEY)), 1)
        with mock.patch.object(em, "_send", return_value=True):
            self.assertTrue(em.send_daily_email())

    def test_sunday_email_includes_queued_items(self):
        em.send_positional_alert(SimpleNamespace(ticker="NFLX", signal_type="bullish", price=100.0, currency="USD"), "Rule output: WAIT")
        with mock.patch.object(em, "_send", return_value=True) as send:
            em.send_weekly_summary("<h2>Your holdings</h2>")
        html = send.call_args[0][1]
        self.assertIn("NFLX", html)
        self.assertIn("Your holdings", html)
        self.assertIn("Rule output: WAIT", html)

    def news(self, n=3):
        em.send_news_alert([{"ticker": "AAPL", "title": f"<b>Story {k}</b>", "link": "https://x.example",
                             "is_holding": True} for k in range(n)])

    def test_watchlist_news_is_left_out(self):
        em.send_news_alert([{"ticker": "IBIT", "title": "Bitcoin outflows", "link": "", "is_holding": False},
                            {"ticker": "QQQM", "title": "Nasdaq rises", "link": "", "is_holding": True}])
        self.assertEqual([i["ticker"] for i in state_get(em._QUEUE_KEY)], ["QQQM"])

    def test_news_becomes_a_summary_without_links(self):
        self.news()
        with mock.patch("ai_engine.ai_engine.ask", return_value="Apple <script> had news. See https://evil.example"), \
                mock.patch.object(em, "_send", return_value=True) as send:
            em.send_daily_email()
        html = send.call_args[0][1]
        self.assertIn("News in brief", html)
        self.assertNotIn("href", html)
        self.assertNotIn("evil.example", html)
        self.assertNotIn("<script>", html)

    def test_news_prompt_marks_holdings_and_untrusted_text(self):
        self.news()
        with mock.patch("ai_engine.ai_engine.ask", return_value="ok") as ask, \
                mock.patch.object(em, "_send", return_value=True):
            em.send_daily_email()
        prompt = ask.call_args[0][1]
        self.assertIn("untrusted", prompt)
        self.assertIn("you own this", prompt)
        self.assertIn("do not say whether to buy", prompt.lower())

    def test_ai_offline_falls_back_to_plain_titles(self):
        self.news(9)
        with mock.patch("ai_engine.ai_engine.ask", return_value=""), \
                mock.patch.object(em, "_send", return_value=True) as send:
            em.send_daily_email()
        html = send.call_args[0][1]
        self.assertEqual(html.count("AAPL:"), em._MAX_FALLBACK)
        self.assertNotIn("href", html)
        self.assertNotIn("<b>Story", html)
        self.assertIn("AI analysis failed", html)

    def test_limit_hit_is_said_in_the_email(self):
        self.news(3)
        import ai_engine as ae
        def fail(*a, **k):
            ae.ai_engine.status.failures = [("claude", "You've hit your 5-hour limit")]
            ae.ai_engine.status.backend = "offline"
            return ""
        with mock.patch("ai_engine.ai_engine.ask", side_effect=fail), \
                mock.patch.object(em, "_send", return_value=True) as send:
            em.send_daily_email()
        self.assertIn("AI analysis failed: Claude plan usage limit hit.", send.call_args[0][1])

    def test_holdings_status_is_sent_once(self):
        em.save_status("2026-11-02", ["<strong>NVIDIA</strong> -6.0% on Mon Nov 2, a bigger day than usual"])
        with mock.patch.object(em, "_send", return_value=True) as send:
            self.assertTrue(em.send_daily_email())
            state_set(em._LAST_SENT_KEY, None)
            self.assertFalse(em.send_daily_email())
        self.assertIn("NVIDIA</strong> -6.0%", send.call_args[0][1])
        self.assertIn("Bigger moves than usual", send.call_args[0][1])
        self.assertEqual(send.call_count, 1)

    def test_status_alone_sends_an_email(self):
        em.save_status("2026-11-03", ["<strong>NVIDIA</strong> -6.0% on Tue Nov 3, a bigger day than usual"])
        with mock.patch.object(em, "_send", return_value=True) as send:
            em.send_daily_email()
        self.assertEqual(send.call_count, 1)

    def test_quiet_day_sends_nothing(self):
        em.save_status("2026-11-03", [])   # analysis ran, no holding moved more than usual
        with mock.patch.object(em, "_send") as send:
            self.assertFalse(em.send_daily_email())
        send.assert_not_called()

    def test_daily_email_drops_label_and_warning_lines(self):
        em.send_health_alert("Broken")
        with mock.patch.object(em, "_send", return_value=True) as send:
            em.send_daily_email()
        body = send.call_args[0][1]
        for gone in ("HOLD", "all WAIT", "warning sign", "not reliable enough"):
            self.assertNotIn(gone, body)

    def test_repeated_alert_is_listed_once(self):
        em.send_health_alert("Broken")
        em.send_health_alert("Broken")
        self.assertEqual(len(state_get(em._QUEUE_KEY)), 1)

    def test_missed_analysis_adds_a_warning(self):
        state_set(sc._LAST_ANALYSIS_KEY, "2026-11-02")  # Monday
        sc._check_analysis_ran(datetime.date(2026, 11, 4))  # Wednesday: Tuesday's run is missing
        line = state_get(em._QUEUE_KEY)[0]
        self.assertEqual(line["section"], "problem")
        self.assertIn("Tuesday", line["line"])

    def test_no_warning_when_analysis_ran(self):
        state_set(sc._LAST_ANALYSIS_KEY, "2026-11-03")
        sc._check_analysis_ran(datetime.date(2026, 11, 4))
        self.assertEqual(state_get(em._QUEUE_KEY), [])

    def test_weekends_look_back_to_friday(self):
        state_set(sc._LAST_ANALYSIS_KEY, "2026-10-30")  # Friday
        sc._check_analysis_ran(datetime.date(2026, 11, 2))  # Monday
        sc._check_analysis_ran(datetime.date(2026, 11, 1))  # Sunday
        self.assertEqual(state_get(em._QUEUE_KEY), [])
        state_set(sc._LAST_ANALYSIS_KEY, "2026-10-29")
        sc._check_analysis_ran(datetime.date(2026, 11, 2))
        self.assertIn("Friday", state_get(em._QUEUE_KEY)[0]["line"])

    def test_missed_run_sends_an_email_on_an_otherwise_quiet_day(self):
        state_set(sc._LAST_ANALYSIS_KEY, "2020-01-01")
        with mock.patch.object(em, "_send", return_value=True) as send:
            sc._run_daily_email()
        self.assertEqual(send.call_count, 1)
        self.assertIn("market analysis didn", send.call_args[0][1])

    def test_finished_analysis_is_recorded_and_crash_is_not(self):
        state_set(sc._LAST_ANALYSIS_KEY, None)
        weekday = datetime.datetime(2026, 11, 2, 16, 15)
        with mock.patch.object(sc, "datetime") as dt:
            dt.datetime.now.return_value = weekday
            with mock.patch.object(sc, "run_analysis_cycle", side_effect=RuntimeError("x")), \
                    mock.patch.object(sc, "send_health_alert"):
                sc._run_analysis()
            self.assertIsNone(state_get(sc._LAST_ANALYSIS_KEY))
            with mock.patch.object(sc, "run_analysis_cycle", return_value=[]), \
                    mock.patch.object(sc, "TICKERS", []), mock.patch.object(sc, "_run_drawdown_check"), \
                    mock.patch.object(sc, "_run_exit_check"), mock.patch.object(sc, "move_lines", return_value=[]):
                sc._run_analysis()
        self.assertEqual(state_get(sc._LAST_ANALYSIS_KEY), "2026-11-02")

    def test_every_email_says_it_is_not_advice(self):
        em.send_health_alert("Broken")
        with mock.patch.object(em, "_send", return_value=True) as send:
            em.send_daily_email()
        self.assertIn(em.AI_DISCLAIMER, send.call_args[0][1])


if __name__ == "__main__":
    unittest.main()
