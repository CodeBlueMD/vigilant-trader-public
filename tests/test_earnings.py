"""Company results summaries from SEC filings. No network: SEC requests and Claude are mocked."""
import datetime
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import _env  # noqa: F401  (must come before project imports)

import earnings_reports as er
import email_system as em
from ai_engine import ai_engine
from database import state_get, state_set

TODAY = datetime.date(2026, 11, 29)
NV, TS, GL = 1045810, 1046179, 1222333
TICKERS = {"0": {"cik_str": NV, "ticker": "NVDA", "title": "NVIDIA"},
           "1": {"cik_str": TS, "ticker": "TSM", "title": "TSMC"},
           "2": {"cik_str": GL, "ticker": "GLD", "title": "SPDR Gold"}}

NV_PR = ("<html><body><p>EX-99.1</p><p>2</p><p>pr.htm</p><p>EX-99.1</p>"
         "<p>NVIDIA Announces Financial Results for Third Quarter Fiscal 2027</p>"
         "<p>Revenue of $115.8 billion, up 103% from a year ago</p>"
         "<table><tr><td>Revenue</td><td>$115,800</td></tr></table>"
         "<p>Outlook</p><p>Revenue is expected to be $130.0 billion, plus or minus 3%.</p></body></html>")
NV_CFO = "<p>CFO Commentary on Third Quarter Fiscal 2027 Results</p><p>Gross margin was 73.6%.</p>"
TSM_PR = "<p>TSMC Reports Third Quarter EPS of NT$29.43</p><p>Revenue rose 40.8% from a year ago.</p>"
TSM_MONTHLY = "<p>TSMC October 2026 Revenue Report</p><p>Revenue for October 2026 was NT$367.47 billion.</p>"
GOOD = "- Revenue was $115.8 billion, up 103% from a year ago.\n- Next quarter revenue is expected to be $130.0 billion."


def _headers(files: dict) -> str:
    return "".join(f"&lt;TYPE&gt;{k}\n&lt;FILENAME&gt;{v}\n" for k, v in files.items())


def _recent(rows):
    return {"filings": {"recent": {
        "form": [r[0] for r in rows], "items": [r[1] for r in rows], "filingDate": [r[2] for r in rows],
        "accessionNumber": [r[3] for r in rows], "primaryDocument": ["x.htm" for _ in rows]}}}


def _arch(cik, acc, name):
    return f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/{name}"


SEC = {
    er._TICKERS_URL: TICKERS,
    er._SUBMISSIONS_URL.format(cik=NV): _recent([
        ("8-K", "5.02", "2026-11-25", "0001045810-26-000090"),        # board change: not results
        ("8-K", "2.02,9.01", "2026-11-17", "0001045810-26-000088"),
        ("10-Q", "", "2026-11-18", "0001045810-26-000089")]),
    _arch(NV, "0001045810-26-000088", "0001045810-26-000088-index-headers.html"):
        _headers({"8-K": "nvda.htm", "EX-99.1": "pr.htm", "EX-99.2": "cfo.htm", "EX-101.SCH": "x.xsd"}),
    _arch(NV, "0001045810-26-000088", "pr.htm"): NV_PR,
    _arch(NV, "0001045810-26-000088", "cfo.htm"): NV_CFO,
    er._SUBMISSIONS_URL.format(cik=TS): _recent([
        ("6-K", "", "2026-11-10", "0001046179-26-000800"),            # monthly revenue: ignore
        ("6-K", "", "2026-10-15", "0001046179-26-000726")]),
    _arch(TS, "0001046179-26-000800", "0001046179-26-000800-index-headers.html"): _headers({"EX-99.1": "rev.htm"}),
    _arch(TS, "0001046179-26-000800", "rev.htm"): TSM_MONTHLY,
    _arch(TS, "0001046179-26-000726", "0001046179-26-000726-index-headers.html"): _headers({"EX-99.1": "q3.htm"}),
    _arch(TS, "0001046179-26-000726", "q3.htm"): TSM_PR,
}


class _Resp:
    def __init__(self, body):
        self.text = body if isinstance(body, str) else json.dumps(body)
        self._body = body

    def json(self):
        return self._body


def fake_get(url):
    if url not in SEC:
        raise RuntimeError(f"unexpected URL {url}")
    return _Resp(SEC[url])


class Earnings(unittest.TestCase):
    def setUp(self):
        for key in (em._QUEUE_KEY, er._SUMMARIES_KEY, er._TICKERS_KEY):
            state_set(key, None)
        for t in ("NVDA", "TSM", "GLD"):
            for key in ("earnings_done", "earnings_seen_6k", "earnings_fail_noted", "earnings_attempts"):
                state_set(f"{key}:{t}", None)
        types = {"NVDA": "EQUITY", "TSM": "EQUITY", "GLD": "ETF"}
        self.patches = [mock.patch.object(er, "_get", side_effect=fake_get),
                        mock.patch.object(er, "_quote_type", side_effect=types.get),
                        mock.patch.object(er, "SEC_CONTACT_EMAIL", "test@example.invalid"),
                        mock.patch.object(er, "HOLDING_TICKERS", ["GLD", "NVDA", "TSM"])]
        self.get = self.patches[0].start()
        for p in self.patches[1:]:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def queue(self):
        return [i for i in (state_get(em._QUEUE_KEY) or []) if i["section"] == "earnings"]

    def test_8k_results_found_and_other_8k_ignored(self):
        f = er._results_filing("NVDA", NV, TODAY)
        self.assertEqual(f["accession"], "0001045810-26-000088")
        self.assertEqual(set(f["exhibits"]) >= {"EX-99.1", "EX-99.2"}, True)

    def test_6k_results_found_and_monthly_revenue_ignored(self):
        f = er._results_filing("TSM", TS, TODAY)
        self.assertEqual(f["accession"], "0001046179-26-000726")
        self.assertEqual(state_get("earnings_seen_6k:TSM"), ["0001046179-26-000800"])
        self.get.reset_mock()
        state_set("earnings_done:TSM", "0001046179-26-000726")
        self.assertIsNone(er._results_filing("TSM", TS, TODAY))
        # The monthly report is remembered, so the next day costs only the submissions request
        self.assertEqual(self.get.call_count, 1)

    def test_old_results_outside_window_ignored(self):
        self.assertIsNone(er._results_filing("NVDA", NV, TODAY + datetime.timedelta(days=200)))

    def test_funds_skipped_and_summaries_stored_once(self):
        with mock.patch.object(ai_engine, "ask", return_value=GOOD) as ask:
            er.run_earnings_reports(TODAY)
            self.assertEqual(ask.call_count, 2)       # NVDA and TSM; GLD is a fund, so never read
            self.assertNotIn("GLD", state_get(er._SUMMARIES_KEY))
            self.assertIn("NVDA", state_get(er._SUMMARIES_KEY))
            self.assertEqual(state_get("earnings_done:NVDA"), "0001045810-26-000088")
            prompt = ask.call_args_list[0][0][1]
            self.assertIn("115.8", prompt)
            self.assertIn("Gross margin was 73.6%", prompt)
            self.assertNotIn("\n2\npr.htm", prompt)    # EDGAR labels stripped
            ask.reset_mock()
            er.run_earnings_reports(TODAY)            # already summarized: no second call
            self.assertEqual(ask.call_count, 1)       # only TSM retries: NVDA's numbers aren't in TSMC's report
        self.assertEqual(len(self.queue()), 1)
        item = state_get(er._SUMMARIES_KEY)["NVDA"]
        self.assertEqual(item["quarter"], "Third quarter fiscal 2027")
        self.assertEqual(item["date"], "2026-11-17")

    def test_number_guardrail(self):
        src = "Revenue of $115,800 million, up 103%. EPS of NT$29.43. Margin 62.5%."
        self.assertEqual(er.check_summary("Revenue $115,800 million, up 103%, EPS NT$29.43.", src), "")
        self.assertIn("104", er.check_summary("Revenue was up 104%.", src))
        self.assertIn("62", er.check_summary("Margin was about 62%.", src))
        self.assertIn("29.4", er.check_summary("EPS NT$29.4.", src))

    def test_advice_guardrail(self):
        for text in ("Investors should watch margins.", "A good time to buy.", "Analysts recommend it.",
                     "Shares will likely rise.", "Hold for now."):
            self.assertIn("advice", er.check_summary(text, text), text)

    def test_rejected_summary_not_stored(self):
        with mock.patch.object(er, "HOLDING_TICKERS", ["NVDA"]), \
                mock.patch.object(ai_engine, "ask", return_value="- Revenue was $116 billion.\n- Up 103%."):
            er.run_earnings_reports(TODAY)
        self.assertFalse(state_get(er._SUMMARIES_KEY))
        self.assertIsNone(state_get("earnings_done:NVDA"))
        self.assertEqual(self.queue(), [])

    def test_failure_line_queued_once_and_retried(self):
        with mock.patch.object(er, "HOLDING_TICKERS", ["NVDA"]):
            with mock.patch.object(ai_engine, "ask", return_value=""):
                er.run_earnings_reports(TODAY)
                er.run_earnings_reports(TODAY)
            q = self.queue()
            self.assertEqual(len(q), 1)
            self.assertIn("NVIDIA released quarterly results on Nov 17.", q[0]["line"])
            self.assertIn("AI analysis failed", q[0]["line"])
            self.assertIn("Will try again tomorrow.", q[0]["line"])
            self.assertIsNone(state_get("earnings_done:NVDA"))
            with mock.patch.object(ai_engine, "ask", return_value=GOOD):
                er.run_earnings_reports(TODAY)
        self.assertEqual(state_get("earnings_done:NVDA"), "0001045810-26-000088")
        self.assertEqual(len(self.queue()), 2)

    def test_blank_contact_skips_everything(self):
        with mock.patch.object(er, "SEC_CONTACT_EMAIL", ""), mock.patch("requests.get") as get, \
                self.assertLogs("vigilant", "WARNING") as logs:
            er.run_earnings_reports(TODAY)
        self.get.assert_not_called()
        get.assert_not_called()
        self.assertEqual(len(logs.output), 1)

    def test_network_failure_only_logs(self):
        self.get.side_effect = RuntimeError("down")
        with self.assertLogs("vigilant", "WARNING"):
            er.run_earnings_reports(TODAY)

    def test_email_section_renders_and_escapes(self):
        item = {"company": "A&B <Co>", "quarter": "Third quarter", "date": "2026-11-17", "accession": "1",
                "lines": ["Revenue <b>rose</b> 5%."]}
        em.send_earnings_line(er.summary_line(item), accession="1")
        state_set(em._LAST_SENT_KEY, None)
        state_set(em._STATUS_KEY, None)
        with mock.patch.object(em, "_send", return_value=True) as send:
            self.assertTrue(em.send_daily_email())
        subject, html = send.call_args[0]
        self.assertNotIn("alert", subject)
        self.assertIn("Company results (AI summary of the official report, unverified)", html)
        self.assertIn("A&amp;B &lt;Co&gt;", html)
        self.assertIn("Revenue &lt;b&gt;rose&lt;/b&gt; 5%.", html)
        self.assertNotIn("<b>rose", html)

    def test_sunday_section_recent_only(self):
        state_set(er._SUMMARIES_KEY, {
            "NVDA": {"company": "NVIDIA", "quarter": "", "date": "2026-11-17", "accession": "a", "lines": ["x"]},
            "TSM": {"company": "TSMC", "quarter": "", "date": "2026-10-15", "accession": "b", "lines": ["y"]}})
        out = er.recent_html(TODAY)
        self.assertIn("NVIDIA", out)
        self.assertNotIn("TSMC", out)
        self.assertEqual(er.recent_html(TODAY, {"a"}), "")

    def test_requests_go_only_to_sec_with_contact(self):
        self.patches[0].stop()
        try:
            with mock.patch("requests.get") as get:
                get.return_value.raise_for_status.return_value = None
                get.return_value.is_redirect = False
                er._get("https://data.sec.gov/submissions/CIK0000000001.json")
                self.assertIs(get.call_args.kwargs["allow_redirects"], False)
                self.assertEqual(get.call_args.kwargs["headers"]["User-Agent"], "VigilantTrader test@example.invalid")
                self.assertNotIn("example", get.call_args[0][0])
                with self.assertRaises(ValueError):
                    er._get("https://example.com/")
                get.return_value.is_redirect = True        # e.g. a redirect to another host
                with self.assertRaises(ValueError):
                    er._get("https://www.sec.gov/files/company_tickers.json")
        finally:
            self.patches[0].start()

    def test_6k_title_check(self):
        self.assertTrue(er.is_results_title("TSMC Reports Third Quarter EPS of NT$29.43"))
        self.assertTrue(er.is_results_title("Company Announces Fourth Quarter and Full Year 2026 Results"))
        self.assertFalse(er.is_results_title("TSMC Announces Date for Fourth Quarter 2026 Earnings Conference Call"))
        self.assertFalse(er.is_results_title("TSMC Announces Results of Annual General Meeting"))
        self.assertFalse(er.is_results_title("TSMC October 2026 Revenue Report"))

    def test_exhibit_labels_normalized(self):
        acc = "0000000001-26-000001"
        for label in ("EX-99", "EX-99.01", "EX-99.(1)"):
            SEC[_arch(1, acc, f"{acc}-index-headers.html")] = _headers({label: "pr.htm", "EX-99.02": "cfo.htm"})
            ex = er._exhibits(1, acc)
            self.assertEqual(ex.get("EX-99.1"), _arch(1, acc, "pr.htm"), label)
            self.assertEqual(ex.get("EX-99.2"), _arch(1, acc, "cfo.htm"))

    def test_no_press_release_marked_done_once(self):
        filing = {"accession": "acc-x", "date": "2026-11-17", "exhibits": {"EX-101.SCH": "x"}}
        with mock.patch.object(ai_engine, "ask") as ask, self.assertLogs("vigilant", "WARNING") as logs:
            er._summarize("NVDA", filing, TODAY)
        ask.assert_not_called()
        self.assertEqual(len(logs.output), 1)
        self.assertEqual(state_get("earnings_done:NVDA"), "acc-x")

    def test_advice_words_not_too_strict(self):
        for text in ("Selling, general and administrative expenses rose.", "Revenue grew considerably.",
                     "The company cited growth opportunities in AI.", "It will consider new plants."):
            self.assertEqual(er.check_summary(text, text), "", text)
        self.assertIn("advice", er.check_summary("Investors should buy.", "Investors should buy."))
        self.assertIn("advice", er.check_summary("Time to sell shares.", "Time to sell shares."))

    def test_links_rejected(self):
        for text in ("See https://x.test/a.", "Visit www.nvidia.example.", "Details at investor.nvidia.com."):
            self.assertIn("link", er.check_summary(text, text), text)

    def test_cap_line_queued_once(self):
        bad = "- Revenue was $116 billion.\n- Up 103%."
        with mock.patch.object(er, "HOLDING_TICKERS", ["NVDA"]), mock.patch.object(ai_engine, "ask", return_value=bad):
            for _ in range(er._MAX_ATTEMPTS + 2):
                er.run_earnings_reports(TODAY)
        q = self.queue()
        self.assertEqual(len(q), 1)
        self.assertEqual(q[0]["line"], "NVIDIA released quarterly results on Nov 17. The AI summary didn't pass "
                                       "the accuracy check, so it isn't shown.")
        self.assertEqual(state_get("earnings_done:NVDA"), "0001045810-26-000088")
        self.assertFalse(state_get(er._SUMMARIES_KEY))


if __name__ == "__main__":
    unittest.main()
