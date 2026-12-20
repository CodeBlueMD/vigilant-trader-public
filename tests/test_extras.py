"""SPY tracking, portfolio, calendar and news-filter tests. Run: venv/bin/python -m unittest discover tests"""
import datetime
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import _env  # noqa: F401  (must come before project imports)

import accuracy_tracker as at
import news
import portfolio as pf
import recommendations as rc


class VsSpy(unittest.TestCase):
    def test_bullish_and_bearish_signs(self):
        rows = [
            {"signal_type": "bullish", "eval_30d_return_pct": 10.0, "eval_30d_spy_return_pct": 4.0},
            {"signal_type": "bearish", "eval_30d_return_pct": -5.0, "eval_30d_spy_return_pct": 3.0},
            {"signal_type": "bearish", "eval_30d_return_pct": 8.0, "eval_30d_spy_return_pct": 3.0},
        ]
        got = at._vs_spy(rows, "30d")
        self.assertEqual(got["n"], 3)
        self.assertEqual(got["avg_pct"], 3.0)         # (+6, +8, -5) / 3
        self.assertEqual(got["beat_rate_pct"], 66.7)

    def test_missing_spy_is_pending(self):
        rows = [{"signal_type": "bullish", "eval_30d_return_pct": 1.0, "eval_30d_spy_return_pct": None}]
        self.assertIsNone(at._vs_spy(rows, "30d")["avg_pct"])

    def test_comparison_uses_same_dates_and_retries_failures(self):
        ts = datetime.datetime(2026, 5, 1, 16, 15).timestamp()
        row = {"id": 1, "signal_ts": ts, "eval_30d_ts": 1.0, "eval_30d_spy_return_pct": None,
               "eval_60d_ts": None, "eval_60d_spy_return_pct": None}
        prices = {datetime.date(2026, 5, 1): 100.0, datetime.date(2026, 5, 31): 110.0}
        with mock.patch.object(at, "signals_missing_spy_return", return_value=[row]), \
             mock.patch.object(at, "fetch_close_on_or_after", side_effect=lambda t, d: prices.get(d)), \
             mock.patch.object(at, "update_signal_spy_return") as save:
            self.assertEqual(at.update_spy_comparisons(), 1)
            save.assert_called_once_with(1, "30d", 10.0)
            prices.clear()
            save.reset_mock()
            self.assertEqual(at.update_spy_comparisons(), 0)
            save.assert_not_called()


class Portfolio(unittest.TestCase):
    HOLD = {"QQQM": {"shares": 10, "book_value_usd": 2000.0},
            "GLD": {"oz": 2.0, "book_value_cad": 5000.0, "currency": "CAD"},
            "BAD": {"weird": 1}}
    PRICES = {"QQQM": 250.0, "GC=F": 2000.0, "CAD=X": 1.5}

    def rows(self):
        return pf.positions(self.HOLD, price_fn=self.PRICES.get)

    def test_values_and_gains(self):
        qqqm, gold = self.rows()
        self.assertEqual((qqqm["value"], qqqm["gain"], qqqm["gain_pct"]), (2500.0, 500.0, 25.0))
        self.assertEqual((gold["currency"], gold["value"], gold["gain"]), ("CAD", 6000.0, 1000.0))

    def test_totals_convert_to_cad(self):
        t = pf.totals(self.rows(), 1.5)
        self.assertEqual((t["value_cad"], t["gain_cad"]), (9750.0, 1750.0))
        self.assertEqual(t["value_usd"], 6500.0)

    def test_tax(self):
        self.assertEqual(pf.tax_estimate(1000.0, 25.0), 250.0)
        self.assertEqual(pf.tax_estimate(-1000.0, 25.0), 0.0)
        self.assertIsNone(pf.tax_estimate(1000.0, None))

    def test_no_tax_line_without_a_rate(self):
        with mock.patch.object(pf, "CAPITAL_GAINS_TAX_RATE_PCT", None):
            self.assertNotIn("Rough tax", pf.portfolio_html(self.rows(), 1.5))

    def test_unpriceable_holding_skipped(self):
        self.assertEqual(pf.positions({"QQQM": self.HOLD["QQQM"]}, price_fn=lambda t: None), [])


class Calendar(unittest.TestCase):
    def test_next_cpi(self):
        self.assertEqual(news.next_cpi(datetime.date(2026, 11, 1)), datetime.date(2026, 11, 10))
        self.assertEqual(news.next_cpi(datetime.date(2026, 11, 10)), datetime.date(2026, 11, 10))
        self.assertEqual(news.next_cpi(datetime.date(2026, 11, 11)), datetime.date(2026, 12, 10))

    def test_cpi_list_exhausted_is_none(self):
        self.assertIsNone(news.next_cpi(datetime.date(2028, 1, 1)))


class NewsFilter(unittest.TestCase):
    def test_stock_must_be_named(self):
        self.assertTrue(news.is_material("NVDA", "Nvidia hit with antitrust probe"))
        self.assertFalse(news.is_material("NVDA", "Intel hit with antitrust probe"))

    def test_market_noise_rejected(self):
        self.assertFalse(news.is_material("AAPL", "Apple falls in brutal tech sell-off"))
        self.assertFalse(news.is_material("QQQM", "Nasdaq 100 plunges in worst month"))

    def test_etf_needs_no_name(self):
        self.assertTrue(news.is_material("IBIT", "Investors pull $643 million after biggest crypto hack"))

    def test_only_new_recent_items_and_holdings_first(self):
        today = datetime.date(2026, 11, 2)
        def fake(ticker, limit=3):
            return {"IBIT": [
                        {"title": "ETF outflows hit record", "link": "", "date": "2026-11-02", "_sort": 1},
                        {"title": "Old hack story", "link": "", "date": "2026-10-20", "_sort": 0}],
                    "AAPL": [
                        {"title": "Apple sued over app store", "link": "", "date": "2026-11-02", "_sort": 9},
                        {"title": "Apple downgraded twice", "link": "", "date": "2026-11-01", "_sort": 8}]}.get(ticker, [])
        seen = {"news_seen": ["AAPL:apple downgraded twice"]}
        with mock.patch.object(rc, "fetch_headlines", fake), mock.patch.object(rc, "TICKERS", ["AAPL", "IBIT"]), \
             mock.patch.object(rc, "HOLDING_TICKERS", ["IBIT"]), mock.patch.object(rc.time, "sleep"), \
             mock.patch.object(rc, "state_get", lambda k, d=None: seen.get(k, d)), \
             mock.patch.object(rc.ai_engine, "triage_headlines", return_value=None):
            shown, matched, _ = rc.check_material_news(today)
        self.assertEqual([i["title"] for i in shown], ["ETF outflows hit record", "Apple sued over app store"])
        self.assertEqual(len(matched), 2)

    def test_one_story_cannot_fill_the_email(self):
        items = [{"title": f"ETF outflows day {i}", "link": "", "date": "2026-11-02", "_sort": i} for i in range(9)]
        with mock.patch.object(rc, "fetch_headlines", lambda t, limit=3: items), mock.patch.object(rc, "TICKERS", ["IBIT"]), \
             mock.patch.object(rc, "HOLDING_TICKERS", ["IBIT"]), mock.patch.object(rc.time, "sleep"), \
             mock.patch.object(rc, "state_get", lambda k, d=None: d), \
             mock.patch.object(rc.ai_engine, "triage_headlines", return_value=None):
            shown, matched, _ = rc.check_material_news(datetime.date(2026, 11, 2))
        self.assertEqual((len(shown), len(matched)), (3, 9))


class FakeResponse:
    def __init__(self, status=200, content=b"", headers=None):
        self.status_code, self.content, self.headers = status, content, headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"{self.status_code} Client Error")


def rss(*titles):
    items = "".join(f"<item><title>{t}</title><link>https://example.com/{i}</link>"
                    f"<pubDate>Fri, 18 Dec 2026 10:00:00 GMT</pubDate></item>"
                    for i, t in enumerate(titles))
    return f"<rss><channel>{items}</channel></rss>".encode()


class NewsFetching(unittest.TestCase):
    """December's 429s came from ~34 Google News requests a day, several of them identical."""

    def setUp(self):
        news._cache.clear()
        news._last_request = 0.0

    def ok(self, *titles):
        return mock.patch.object(news.requests, "get", return_value=FakeResponse(200, rss(*titles)))

    def test_tickers_that_search_the_same_thing_share_one_request(self):
        with self.ok("A") as get, mock.patch.object(news.time, "sleep"):
            news.fetch_headlines("VFV.TO")
            news.fetch_headlines("SPY")              # both search "S&P 500"
        self.assertEqual(get.call_count, 1)

    def test_a_repeat_within_the_window_is_not_fetched_again(self):
        with self.ok("A") as get, mock.patch.object(news.time, "sleep"):
            news.fetch_headlines("AAPL")
            news.fetch_headlines("AAPL")
        self.assertEqual(get.call_count, 1)

    def test_the_cache_keeps_every_item_not_only_the_first_few(self):
        with self.ok(*"ABCDE") as get, mock.patch.object(news.time, "sleep"):
            self.assertEqual(len(news.fetch_headlines("AAPL", limit=2)), 2)
            self.assertEqual(len(news.fetch_headlines("AAPL", limit=100)), 5)
        self.assertEqual(get.call_count, 1)

    def test_a_throttle_is_retried_and_then_works(self):
        answers = [FakeResponse(429, b"", {"Retry-After": "1"}), FakeResponse(200, rss("A"))]
        with mock.patch.object(news.requests, "get", side_effect=answers) as get, \
                mock.patch.object(news.time, "sleep"):
            self.assertEqual(len(news.fetch_headlines("AAPL")), 1)
        self.assertEqual(get.call_count, 2)
        self.assertFalse(news.headlines_unavailable("AAPL"))

    def test_a_long_retry_after_is_capped(self):
        answers = [FakeResponse(429, b"", {"Retry-After": "3600"}), FakeResponse(200, rss("A"))]
        with mock.patch.object(news.requests, "get", side_effect=answers), \
                mock.patch.object(news.time, "sleep") as slept:
            news.fetch_headlines("AAPL")
        waits = [c.args[0] for c in slept.call_args_list if c.args]
        self.assertTrue(waits and max(waits) <= news._MAX_WAIT)

    def test_requests_are_spaced_apart(self):
        with self.ok("A"), mock.patch.object(news.time, "sleep") as slept:
            news.fetch_headlines("AAPL")
            news.fetch_headlines("TSLA")
        waits = [c.args[0] for c in slept.call_args_list if c.args]
        self.assertTrue(any(0 < w <= news._MIN_GAP for w in waits), waits)

    def test_a_failed_fetch_is_not_the_same_as_quiet_news(self):
        with mock.patch.object(news.requests, "get", return_value=FakeResponse(429)), \
                mock.patch.object(news.time, "sleep"):
            self.assertEqual(news.fetch_headlines("AAPL"), [])
        self.assertTrue(news.headlines_unavailable("AAPL"))

    def test_genuinely_no_news_is_not_a_failure(self):
        with self.ok(), mock.patch.object(news.time, "sleep"):
            self.assertEqual(news.fetch_headlines("AAPL"), [])
        self.assertFalse(news.headlines_unavailable("AAPL"))

    def test_a_later_failure_falls_back_to_what_was_last_read(self):
        with self.ok("Old news"), mock.patch.object(news.time, "sleep"):
            news.fetch_headlines("AAPL")
        news._cache[news.search_term("AAPL")]["at"] = 0          # force it past the window
        with mock.patch.object(news.requests, "get", return_value=FakeResponse(429)), \
                mock.patch.object(news.time, "sleep"):
            items = news.fetch_headlines("AAPL")
        self.assertEqual(items[0]["title"], "Old news")
        self.assertFalse(news.headlines_unavailable("AAPL"))     # something was shown

    def test_the_email_says_so_when_headlines_could_not_be_read(self):
        with mock.patch.object(rc, "fetch_headlines", return_value=[]), \
                mock.patch.object(rc, "headlines_unavailable", return_value=True):
            out = rc._headlines_html("AAPL")
        self.assertIn("did not answer", out)
        self.assertIn("this is a gap", out.lower())

    def test_quiet_news_adds_nothing_to_the_email(self):
        with mock.patch.object(rc, "fetch_headlines", return_value=[]), \
                mock.patch.object(rc, "headlines_unavailable", return_value=False):
            self.assertEqual(rc._headlines_html("AAPL"), "")


if __name__ == "__main__":
    unittest.main()
