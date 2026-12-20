"""News score log and trade journal tests. Run: venv/bin/python -m unittest discover tests"""
import datetime
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import _env  # noqa: F401  (must come before project imports)

import numpy as np
import pandas as pd

import ai_engine as ae
import news_scores as ns
import trade_journal as tj
from database import get_conn, state_get, state_set

GENUINE = "mx.google.com; dkim=pass header.i=@o.wealthsimple.com; dmarc=pass (p=REJECT) header.from=wealthsimple.com"
BODY = ("Your order has been filled\nAccount: RRSP\nType: Market Buy\nSymbol: NVDA\nShares: 1\n"
        "Average price: US$204.6161\nTotal cost: US$204.62\nTime: October 30, 2026 12:27 EDT\n")


def mail(body=BODY, auth=GENUINE, sender="Wealthsimple <notifications@o.wealthsimple.com>", mid="<a@x>"):
    return (f"Authentication-Results: {auth}\nFrom: {sender}\nMessage-ID: {mid}\n"
            f"Subject: Your order has been filled\nContent-Type: text/plain\n\n{body}").encode()


def clear():
    with get_conn() as conn:
        conn.execute("DELETE FROM trades")
        conn.execute("DELETE FROM news_scores")


class ParseFill(unittest.TestCase):
    def test_reads_real_layout(self):
        f = tj.parse_fill(mail())
        self.assertEqual((f["ticker"], f["side"], f["shares"], f["price"], f["currency"], f["trade_date"]),
                         ("NVDA", "buy", 1.0, 204.6161, "USD", "2026-10-30"))

    def test_sell_and_total_value(self):
        body = BODY.replace("Market Buy", "Limit Sell").replace("Total cost", "Total value")
        self.assertEqual(tj.parse_fill(mail(body))["side"], "sell")

    def test_reads_older_layout_with_account_last(self):
        body = ("Your order has been filled\nType: Market Sell\nSymbol: GOOGL\nShares: 12\nAverage price: US$150.50\n"
                "Total value: US$1,806.00\nTime: March 12, 2024 10:01 AM EDT\nAccount: TFSA\n")
        f = tj.parse_fill(mail(body))
        self.assertEqual((f["side"], f["account"], f["shares"], f["price"], f["trade_date"]),
                         ("sell", "TFSA", 12.0, 150.5, "2024-03-12"))

    def test_reads_older_layout_with_bold_markers(self):
        body = ("Your order has been filled\nAccount: *TFSA*\nType: *Market* *Sell*\nSymbol: *TSLA*\nShares: *9*\n"
                "Average price: *US$100.25*\nTotal value: *US$902.25*\nTime: *April 9, 2024 10:01 AM EDT*\n")
        f = tj.parse_fill(mail(body))
        self.assertEqual((f["account"], f["order_type"], f["ticker"], f["shares"], f["price"]),
                         ("TFSA", "Market Sell", "TSLA", 9.0, 100.25))

    def test_rejects_forged_sender_and_failed_checks(self):
        self.assertIsNone(tj.parse_fill(mail(sender="x@evil.example")))
        self.assertIsNone(tj.parse_fill(mail(auth=GENUINE.replace("dmarc=pass", "dmarc=fail"))))
        self.assertIsNone(tj.parse_fill(mail(auth=GENUINE.replace("header.from=wealthsimple.com", "header.from=wealthsimple.com.evil.example"))))
        self.assertIsNone(tj.parse_fill(mail(auth="attacker.example; dmarc=pass header.from=wealthsimple.com")))

    def test_rejects_lookalike_domains_and_injected_clauses(self):
        evil = "x@evil-wealthsimple.com"
        self.assertIsNone(tj.parse_fill(mail(sender=evil)))
        injected = ("mx.google.com; spf=pass smtp.mailfrom=dmarc=pass.header.from=wealthsimple.com@evil-wealthsimple.com; "
                    "dmarc=pass header.from=evil-wealthsimple.com")
        self.assertIsNone(tj.parse_fill(mail(auth=injected)))
        quoted = 'mx.google.com; spf=pass smtp.mailfrom="a;dmarc=pass header.from=wealthsimple.com"; dmarc=fail header.from=evil.example'
        self.assertIsNone(tj.parse_fill(mail(auth=quoted)))
        comment = "mx.google.com; dmarc=fail (dmarc=pass header.from=wealthsimple.com) header.from=wealthsimple.com"
        self.assertIsNone(tj.parse_fill(mail(auth=comment)))
        self.assertIsNone(tj.parse_fill(mail(auth=GENUINE.replace("mx.google.com", "mx.google.com.evil.example"))))

    def test_accepts_real_header_with_comments_and_quotes(self):
        real = ('mx.google.com; dkim=pass header.i=@o.wealthsimple.com header.s=x header.b=y; '
                'spf=pass (google.com: domain of a@o.wealthsimple.com designates 1.2.3.4 as permitted sender) '
                'smtp.mailfrom="a=b@o.wealthsimple.com"; dmarc=pass (p=REJECT sp=REJECT dis=NONE) header.from=wealthsimple.com')
        self.assertEqual(tj.parse_fill(mail(auth=real))["ticker"], "NVDA")

    def test_rejects_future_dates_and_missing_ids(self):
        self.assertIsNone(tj.parse_fill(mail(BODY.replace("October 30, 2026", "December 31, 2099"))))
        raw = mail().replace(b"Message-ID: <a@x>\n", b"")
        self.assertIsNone(tj.parse_fill(raw))

    def test_reads_table_style_layout(self):
        body = BODY.replace(": ", ":\n")
        self.assertEqual(tj.parse_fill(mail(body))["ticker"], "NVDA")

    def test_rejects_unreadable_body(self):
        self.assertIsNone(tj.parse_fill(mail("Something else entirely")))

    def test_canadian_symbol_maps_to_yahoo(self):
        body = BODY.replace("NVDA", "ABC").replace("US$204.6161", "$20.50")
        f = tj.parse_fill(mail(body))
        self.assertEqual((f["ticker"], f["currency"]), ("ABC.TO", "CAD"))

    def test_us_name_in_cad_is_never_priced_as_the_us_stock(self):
        with mock.patch.object(tj, "TICKERS", ["AAPL"]):
            self.assertEqual(tj._yahoo_symbol("AAPL", "CAD"), "AAPL.NE")
            self.assertEqual(tj._yahoo_symbol("AAPL", "USD"), "AAPL")
        self.assertEqual(tj._yahoo_symbol("BRK.B", "USD"), "BRK-B")
        self.assertEqual(tj._yahoo_symbol("RCI.B", "CAD"), "RCI-B.TO")

    def test_imap_verifies_gmail_certificate(self):
        with mock.patch.object(tj.imaplib, "IMAP4_SSL") as imap:
            imap.return_value.select.return_value = ("OK", [b"0"])
            imap.return_value.search.return_value = ("OK", [b""])
            tj.fetch_fill_emails()
        context = imap.call_args.kwargs["ssl_context"]
        self.assertEqual(context.verify_mode, tj.ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)

    def test_failed_fetch_is_an_error_not_a_quiet_gap(self):
        with mock.patch.object(tj.imaplib, "IMAP4_SSL") as imap:
            imap.return_value.select.return_value = ("OK", [b"1"])
            imap.return_value.search.return_value = ("OK", [b"1"])
            imap.return_value.fetch.return_value = ("NO", [None])
            with self.assertRaises(tj.imaplib.IMAP4.error):
                tj.fetch_fill_emails()


class Journal(unittest.TestCase):
    def setUp(self):
        clear()
        state_set(tj._FAILED_KEY, False)
        state_set(tj._UNREADABLE_KEY, False)

    def test_one_broken_email_cannot_lose_the_batch(self):
        real = tj.parse_fill
        with mock.patch.object(tj, "parse_fill", side_effect=[IndexError("x"), real(mail())]):
            self.assertEqual(tj.add_fills([b"bad", mail()], backfill=True), (1, 0))

    def test_forged_mail_cannot_raise_the_layout_alarm(self):
        self.assertEqual(tj.add_fills([mail("New layout", sender="x@evil.example")], backfill=True), (0, 0))

    def test_blank_symbol_does_not_read_the_next_line(self):
        self.assertIsNone(tj.parse_fill(mail(BODY.replace("Symbol: NVDA", "Symbol:"))))

    def test_todays_bar_is_ignored_on_weekend_targets(self):
        monday = datetime.date(2026, 11, 2)
        import data_fetcher as df
        with mock.patch.object(df.yf, "Ticker") as ticker:
            self.assertIsNone(df.fetch_close_on_or_after("SPY", monday, before=monday))
            ticker.assert_not_called()
            df.fetch_close_on_or_after("SPY", datetime.date(2026, 10, 31), before=monday)
        self.assertEqual(ticker.return_value.history.call_args.kwargs["end"], "2026-11-02")

    def test_crypto_and_gold_are_skipped_not_unreadable(self):
        crypto = mail("Your order has been filled\nAccount: Crypto\nType: Market Buy\nCryptocurrency: XRP\nQuantity: 9\n")
        gold = mail("Your order has been filled\nAccount: RRSP\nType: Market Buy\nSymbol: GOLD\nOunces: 0.5\n"
                    "Average price: $6,545.68\nTotal cost: $3,272.84\nTime: February 02, 2026 19:04 EST\n", mid="<g@x>")
        self.assertEqual(tj.add_fills([crypto, gold], backfill=True), (0, 0))

    def test_new_layout_alerts_once(self):
        tj.add_fills([mail()], backfill=True)
        with mock.patch.object(tj, "fetch_fill_emails", return_value=[mail("New layout")]), \
                mock.patch("email_system.send_health_alert", return_value=True) as alert:
            tj.update_journal()
            tj.update_journal()
        self.assertEqual(alert.call_count, 1)

    def test_future_row_cannot_stall_the_search(self):
        tj.add_fills([mail()], backfill=True)
        with get_conn() as conn:
            conn.execute("UPDATE trades SET trade_date='2099-12-31'")
        with mock.patch.object(tj, "fetch_fill_emails", return_value=[]) as fetch:
            tj.update_journal()
        self.assertIsNone(fetch.call_args[0][0])

    def test_catch_up_run_records_no_state(self):
        with mock.patch.object(tj, "_state_at_trade") as state:
            tj.add_fills([mail()], backfill=False)
        state.assert_not_called()

    def test_failed_split_lookup_stores_nothing(self):
        tj.add_fills([mail()], backfill=True)
        with mock.patch.object(tj, "fetch_close_on_or_after", return_value=100.0), \
                mock.patch.object(tj, "fetch_split_factor", return_value=None):
            self.assertEqual(tj.evaluate_trades(datetime.date(2026, 12, 1)), 0)

    def test_due_today_waits_until_tomorrow(self):
        tj.add_fills([mail()], backfill=True)
        with mock.patch.object(tj, "fetch_close_on_or_after") as close:
            tj.evaluate_trades(datetime.date(2026, 11, 29))
        close.assert_not_called()

    def test_same_email_is_stored_once(self):
        added, bad = tj.add_fills([mail(), mail(), mail("nope")], backfill=True)
        self.assertEqual((added, bad), (1, 1))

    def test_backfill_has_no_state_but_new_trades_do(self):
        tj.add_fills([mail()], backfill=True)
        today = datetime.date.today().strftime("%B %d, %Y")
        with mock.patch.object(tj, "_state_at_trade", return_value=("none", "[]")):
            tj.add_fills([mail(BODY.replace("October 30, 2026", today), mid="<b@x>")], backfill=False)
        with get_conn() as conn:
            rows = conn.execute("SELECT backfilled, signal_at_trade FROM trades ORDER BY id").fetchall()
        self.assertEqual([tuple(r) for r in rows], [(1, None), (0, "none")])

    def test_email_failure_alerts_once_and_keeps_secrets_out(self):
        with mock.patch.object(tj, "fetch_fill_emails", side_effect=OSError("password=hunter2")), \
                mock.patch("email_system.send_health_alert", return_value=True) as alert, \
                self.assertLogs("vigilant", "WARNING") as logs:
            tj.update_journal()
            tj.update_journal()
        self.assertEqual(alert.call_count, 1)
        self.assertNotIn("hunter2", "".join(logs.output))
        self.assertNotIn("hunter2", alert.call_args[0][0])

    def test_log_has_no_trade_details(self):
        with mock.patch.object(tj, "fetch_fill_emails", return_value=[mail()]), \
                self.assertLogs("vigilant", "INFO") as logs:
            tj.update_journal()
        self.assertNotIn("204", "".join(logs.output))
        self.assertNotIn("NVDA", "".join(logs.output))

    def test_gap_sign(self):
        self.assertEqual(tj._gap({"side": "buy", "ret_30d": 5.0, "spy_30d": 2.0}, 30), 3.0)
        self.assertEqual(tj._gap({"side": "sell", "ret_30d": 5.0, "spy_30d": 2.0}, 30), -3.0)
        self.assertIsNone(tj._gap({"side": "buy", "ret_30d": None, "spy_30d": 2.0}, 30))

    def test_evaluation_waits_until_due_and_adjusts_splits(self):
        tj.add_fills([mail()], backfill=True)
        today = datetime.date(2026, 11, 15)
        with mock.patch.object(tj, "fetch_close_on_or_after") as close:
            self.assertEqual(tj.evaluate_trades(today), 0)
            close.assert_not_called()
        with mock.patch.object(tj, "fetch_close_on_or_after", side_effect=[120.0, 100.0, 110.0]), \
                mock.patch.object(tj, "fetch_split_factor", return_value=2.0):
            self.assertEqual(tj.evaluate_trades(datetime.date(2026, 12, 1)), 1)
        with get_conn() as conn:
            row = conn.execute("SELECT ret_30d, spy_30d, ret_60d FROM trades").fetchone()
        self.assertAlmostEqual(row["ret_30d"], 17.29, places=1)
        self.assertEqual(row["spy_30d"], 10.0)
        self.assertIsNone(row["ret_60d"])

    def test_unpriceable_trades_cannot_block_the_backlog(self):
        state_set(tj._EVAL_CURSOR_KEY, 0)
        tj.add_fills([mail(mid=f"<{n}@x>") for n in range(3)], backfill=True)
        with get_conn() as conn:
            ids = [r["id"] for r in conn.execute("SELECT id FROM trades ORDER BY id")]
        seen = []
        real = tj.get_conn

        def run():
            with real() as conn:
                conn.execute("UPDATE trades SET ret_30d=NULL")
            with mock.patch.object(tj, "fetch_close_on_or_after", return_value=None) as close:
                tj.evaluate_trades(datetime.date(2026, 12, 1))
            return close.call_count > 0

        with mock.patch.object(tj, "_EVAL_LIMIT", 2):
            self.assertTrue(run())
            self.assertEqual(state_get(tj._EVAL_CURSOR_KEY), ids[1])
            run()
            self.assertEqual(state_get(tj._EVAL_CURSOR_KEY), 0)

    def test_small_samples_say_too_early(self):
        tj.add_fills([mail()], backfill=True)
        self.assertIn("too early", tj.journal_html())


class ScoreParsing(unittest.TestCase):
    def setUp(self):
        self.items = [{"ticker": "AAPL", "title": "a"}, {"ticker": "TSLA", "title": "b"}]

    def scored(self, reply):
        with mock.patch.object(ae.ai_engine, "ask", return_value=reply):
            return ae.ai_engine.score_headlines(self.items)

    def test_valid(self):
        self.assertEqual(self.scored('{"scores":[{"n":0,"score":-2},{"n":1,"score":1}]}'), {0: -2, 1: 1})

    def test_rejects_bad_answers(self):
        for reply in ("", "no json", '{"scores":[{"n":9,"score":1}]}', '{"scores":[{"n":0,"score":5}]}', '{"x":1}',
                      '{"scores":[{"n":0,"score":"1"}]}'):
            self.assertIsNone(self.scored(reply), reply)

    def test_headlines_are_marked_untrusted(self):
        with mock.patch.object(ae.ai_engine, "ask", return_value="") as ask:
            ae.ai_engine.score_headlines(self.items)
        self.assertIn("untrusted", ask.call_args[0][1])


class Scores(unittest.TestCase):
    def setUp(self):
        clear()

    def frame(self):
        idx = pd.bdate_range("2026-01-01", periods=60)
        return pd.DataFrame({"open": np.arange(100.0, 160.0), "close": np.arange(101.0, 161.0)}, index=idx)

    def add(self, ts, score=1, ticker="AAPL", title="t"):
        with get_conn() as conn:
            conn.execute("INSERT INTO news_scores (scored_ts, ticker, title, score) VALUES (?,?,?,?)", (ts, ticker, title, score))

    def test_before_open_uses_same_day_and_after_open_uses_next(self):
        df = self.frame()
        self.assertEqual(ns._entry_position(df, datetime.datetime(2026, 1, 5, 7, 45)), 2)
        self.assertEqual(ns._entry_position(df, datetime.datetime(2026, 1, 5, 12, 0)), 3)

    def test_forward_uses_entry_open_and_waits_for_data(self):
        df = self.frame()
        self.assertAlmostEqual(ns._forward(df, 0, 5), 6.0)
        self.assertIsNone(ns._forward(df, 58, 5))

    def test_duplicate_headlines_are_scored_once(self):
        items = [{"ticker": "AAPL", "title": "same", "published": "2026-01-05"}]
        with mock.patch.object(ns, "new_headlines", return_value=items + items), \
                mock.patch.object(ns.ai_engine.status, "backend", "test"), \
                mock.patch.object(ns.ai_engine, "score_headlines", return_value={0: 1, 1: 1}):
            self.assertEqual(ns.score_new_headlines(), 1)

    def test_seen_headlines_are_not_sent_again(self):
        self.add(datetime.datetime(2026, 1, 5).timestamp(), title="old")
        today = datetime.date(2026, 1, 6)
        headlines = [{"title": "old", "date": "2026-01-06"}, {"title": "new", "date": "2026-01-06"}]
        with mock.patch.object(ns, "TICKERS", ["AAPL"]), mock.patch.object(ns, "fetch_headlines", return_value=headlines), \
                mock.patch.object(ns.time, "sleep"):
            self.assertEqual([i["title"] for i in ns.new_headlines(today)], ["new"])

    def test_one_ticker_day_counts_once(self):
        ts = datetime.datetime(2026, 1, 5, 7, 45).timestamp()
        for n in range(5):
            self.add(ts, title=f"t{n}")
        with get_conn() as conn:
            conn.execute("UPDATE news_scores SET own_5=1.0")
        self.assertEqual(ns.scorecard()["by_horizon"][5]["good_days"], 1)

    def test_too_little_data_says_too_early(self):
        self.assertIn("too early", ns.scorecard_html())

    def test_scores_never_reach_labels(self):
        import recommendations
        self.assertFalse(hasattr(recommendations, "news_scores"))
        source = open(recommendations.__file__).read()
        self.assertNotIn("news_scores", source)
        self.assertNotIn("trade_journal", source)


if __name__ == "__main__":
    unittest.main()
