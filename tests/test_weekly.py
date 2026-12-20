"""Sunday email sections and the weekday "bigger than usual" check. No network: prices are made up here.

Run: venv/bin/python -m unittest discover tests
"""
import datetime
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import _env  # noqa: F401  (must come before project imports)

import email_system as em
import plain_summary as ps
import weekly_summary as ws
from database import state_set

TODAY = datetime.date(2026, 11, 29)
DAYS = pd.bdate_range(end="2026-11-27", periods=2600)


def walk(seed, drift=0.0004, vol=0.02, end_fall=0.0):
    rng = np.random.default_rng(seed)
    r = rng.normal(drift, vol, len(DAYS))
    s = pd.Series(100 * np.cumprod(1 + r), index=DAYS)
    if end_fall:   # a fall at the end deeper than anything before
        s.iloc[-60:] = s.iloc[-61] * np.linspace(1, 1 - end_fall, 60)
    return pd.DataFrame({"close": s, "open": s, "high": s, "low": s, "volume": 1.0})


PRICES = {"QQQ": walk(1), "QQQM": walk(1), "NVDA": walk(2, vol=0.03), "GC=F": walk(3, vol=0.01, end_fall=0.6),
          "CAD=X": walk(4, drift=0, vol=0.002)}
POS = [
    {"ticker": "QQQM", "currency": "USD", "value": 3000.0, "book": 2800.0, "gain": 200.0, "gain_pct": 7.1},
    {"ticker": "NVDA", "currency": "USD", "value": 2000.0, "book": 2500.0, "gain": -500.0, "gain_pct": -20.0},
    {"ticker": "GLD", "currency": "CAD", "value": 1500.0, "book": 1900.0, "gain": -400.0, "gain_pct": -21.1},
]
RECS = [SimpleNamespace(ticker=t, is_holding=True, action="HOLD") for t in ("QQQM", "NVDA", "GLD")] + [
    SimpleNamespace(ticker="NFLX", is_holding=False, action="WAIT")]
RESULTS = [SimpleNamespace(ticker=t, is_holding=t != "NFLX", earnings_date=None,
                           signals=SimpleNamespace(price=60.0, high_52w=100.0)) for t in ("QQQM", "NVDA", "GLD", "NFLX")]


class Weekly(unittest.TestCase):
    def setUp(self):
        self.calls = []

        def history(t):
            self.calls.append(t)
            return PRICES[t]

        self.patches = [
            mock.patch.object(ws, "positions", return_value=[dict(p) for p in POS]),
            mock.patch.object(ws, "fetch_latest_price", return_value=1.4),
            mock.patch.object(ws, "_history", side_effect=history),
            mock.patch.object(ws, "top_holdings", side_effect=lambda t: {"NVDA": 0.09, "MU": 0.02, "MSFT": 0.08} if t == "QQQM" else {}),
            mock.patch.object(ws, "_sector_tech", return_value=0.6),
            mock.patch.object(ws, "fetch_earnings_date", side_effect=lambda t: datetime.date(2026, 12, 17) if t == "MU" else None),
            mock.patch.object(ws, "next_fomc", return_value=datetime.date(2026, 12, 9)),
            mock.patch.object(ws, "next_cpi", return_value=datetime.date(2026, 12, 10)),
            mock.patch.object(ws, "average_buy_dates", return_value={"QQQM": datetime.date(2026, 2, 1),
                                                                     "NVDA": datetime.date(2026, 9, 20),
                                                                     "GLD": datetime.date(2026, 1, 15)}),
            mock.patch.object(ws, "HOLDING_TICKERS", ["QQQM", "NVDA", "GLD"]),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        mock.patch.stopall()

    def build(self):
        body, tail = ws.weekly_html(RESULTS, RECS, TODAY)
        return body + tail

    def test_sections_in_order(self):
        text = self.build()
        heads = ["Your portfolio: about CA$", "Nothing needs a decision", "Your holdings", "20% a year goal",
                 "Is this drop unusual?", "How spread out you are", "Dates ahead", "Watchlist"]
        found = [text.index(h) for h in heads]
        self.assertEqual(found, sorted(found))
        self.assertNotIn("Tracking", text)
        self.assertNotIn("too early to judge", text)

    def test_a_sell_points_at_the_table_not_at_a_missing_alert(self):
        recs = [SimpleNamespace(ticker=t, is_holding=True, action="SELL" if t == "GLD" else "HOLD")
                for t in ("QQQM", "NVDA", "GLD")] + [
            SimpleNamespace(ticker="NFLX", is_holding=False, action="WAIT")]
        body, tail = ws.weekly_html(RESULTS, recs, TODAY)
        text = body + tail
        self.assertIn("A tested rule is on:", text)
        self.assertNotIn("See the alert above", text)
        self.assertIn("in the table below", text)

    def test_history_is_fetched_once_per_ticker(self):
        self.build()
        self.assertEqual(len(self.calls), len(set(self.calls)))

    def test_deepest_fall_has_no_past_example(self):
        self.assertIn("deepest fall in the last", self.build())
        self.assertIn("not a forecast", self.build())

    def test_every_drop_says_how_many_months_were_that_bad(self):
        text = self.build()
        self.assertIn("months ended that far down or further", text)
        self.assertRegex(text, r"\d+ of the last \d+ months ended that far down")
        self.assertNotIn("trading days ended", text)      # months: a denominator the reader can hold

    def test_look_through_and_dates(self):
        text = self.build()
        self.assertIn("NVIDIA alone is about", text)
        self.assertIn("Micron results (in your Nasdaq 100 fund)", text)
        self.assertIn("NVIDIA: next results date not announced yet", text)
        self.assertNotIn("Gold: next results", text)

    def test_no_look_through_when_fund_data_missing(self):
        with mock.patch.object(ws, "top_holdings", return_value={}):
            text = self.build()
        self.assertNotIn("alone is about", text)
        self.assertIn("only direct holdings are counted", text)

    def test_one_failing_section_drops_only_itself(self):
        with mock.patch.object(ws, "next_fomc", side_effect=RuntimeError("Fed down")), \
                mock.patch.object(ws, "_together", side_effect=RuntimeError("x")), \
                mock.patch.object(ws, "_worst_fall", side_effect=RuntimeError("x")):
            text = self.build()
        self.assertNotIn("interest rate decision", text)
        self.assertNotIn("Is this drop unusual?", text)
        for still in ("Your holdings", "20% a year goal", "Dates ahead", "chip makers"):
            self.assertIn(still, text)

    def test_yahoo_outage_keeps_the_email(self):
        with mock.patch.object(ws, "_history", side_effect=ConnectionError("down")):
            text = self.build()
        self.assertIn("Your holdings", text)
        self.assertIn("Nothing needs a decision", text)
        self.assertNotIn("Is this drop unusual?", text)

    def test_sell_label_replaces_nothing_needs_a_decision(self):
        recs = [SimpleNamespace(ticker="NVDA", is_holding=True, action="SELL")] + RECS[2:]
        body, _ = ws.weekly_html(RESULTS, recs, TODAY)
        self.assertIn("A tested rule is on:</strong> NVIDIA SELL", body)
        self.assertNotIn("Nothing needs a decision", body)

    def test_no_advice_words(self):
        text = self.build().lower()
        for word in ("consider", "opportunity", "cheap", "rebalance", "you should"):
            self.assertNotIn(word, text)

    def test_portfolio_figures_never_reach_the_ai(self):
        state_set(em._QUEUE_KEY, [{"section": "news", "line": "NVDA: x", "ticker": "NVDA", "title": "Chip news",
                                   "holding": True}])
        state_set(em._LAST_SENT_KEY, None)
        body, tail = ws.weekly_html(RESULTS, RECS, TODAY)
        with mock.patch("ai_engine.ai_engine.ask", return_value="Brief.") as ask, \
                mock.patch.object(em, "_send", return_value=True) as send:
            em.send_weekly_summary(body, tail)
        prompt = " ".join(str(a) for a in ask.call_args[0])
        self.assertNotIn("CA$", prompt)
        for figure in ("portfolio", "Share", "since you bought", "chip makers"):
            self.assertNotIn(figure, prompt)
        self.assertIn("Chip news", prompt)
        html = send.call_args[0][1]
        self.assertLess(html.index("Dates ahead"), html.index("News in brief"))
        self.assertLess(html.index("News in brief"), html.index("Watchlist"))


    def test_dates_are_not_repeated(self):
        with mock.patch.object(ws, "top_holdings", side_effect=lambda t: {"GOOG": 0.04, "GOOGL": 0.04} if t == "QQQM" else {}), \
                mock.patch.object(ws, "fetch_earnings_date", side_effect=lambda t: datetime.date(2026, 12, 20) if "GOOG" in t else None):
            text = self.build()
        self.assertEqual(text.count("Google results"), 1)

    def test_recovery_is_measured_from_the_high(self):
        text = self.build()
        self.assertIn("From that high, it took", text)

    def test_short_history_shows_a_dash_not_a_missing_table(self):
        short = {k: v.tail(3) for k, v in PRICES.items()}
        with mock.patch.object(ws, "_history", side_effect=lambda t: short[t]):
            text = self.build()
        self.assertIn("Your holdings", text)
        self.assertIn("<td>—</td>", text)

    def test_together_groups_only_pairwise_close_holdings(self):
        # A and B move together, B and C move together, but A and C don't
        rng = np.random.default_rng(9)
        x, y = rng.normal(0, 0.02, len(DAYS)), rng.normal(0, 0.02, len(DAYS))
        rets = {"QQQM": x, "NVDA": (x + y) / np.sqrt(2), "GLD": y}   # A-B and B-C about 0.7, A-C about 0
        series = {t: pd.Series(100 * np.cumprod(1 + r), index=DAYS) for t, r in rets.items()}
        d = SimpleNamespace(pos=POS, series=lambda r, long=False: series[r["ticker"]])
        lines = ws._together(d)
        self.assertFalse(any("Nasdaq 100 fund (QQQM), NVIDIA and Gold" in x for x in lines))
        self.assertTrue(any("also move closely together" in x for x in lines), lines)
        self.assertFalse(any("Gold moves" in x for x in lines))


class SundayShowsMoves(unittest.TestCase):
    def test_friday_move_appears_in_the_sunday_email(self):
        state_set(em._QUEUE_KEY, [])
        state_set(em._LAST_SENT_KEY, None)
        state_set(em._STATUS_SENT_KEY, None)
        em.save_status("2026-11-27", ["<strong>NVIDIA</strong> -6.0% on Fri Nov 27, a bigger day than usual"])
        with mock.patch.object(em, "_send", return_value=True) as send:
            em.send_weekly_summary("<h2>Your holdings</h2>")
        html = send.call_args[0][1]
        self.assertIn("NVIDIA</strong> -6.0%", html)
        self.assertLess(html.index("Bigger moves than usual"), html.index("Your holdings"))
        state_set(em._LAST_SENT_KEY, None)
        with mock.patch.object(em, "_send") as send:
            self.assertFalse(em.send_daily_email())   # already shown, not sent again Monday


class BiggerThanUsual(unittest.TestCase):
    def test_holiday_bar_is_not_reported_again(self):
        fetch = lambda t, period: self.frame(-0.05)   # latest bar is Fri Nov 27
        self.assertEqual(len(ps.move_lines(["NVDA"], fetch, datetime.date(2026, 11, 27))), 1)
        self.assertEqual(ps.move_lines(["NVDA"], fetch, datetime.date(2026, 11, 30)), [])

    def frame(self, last_move):
        rng = np.random.default_rng(5)
        r = list(rng.normal(0, 0.01, 300)) + [last_move]
        close = 100 * np.cumprod(1 + np.array(r))
        return pd.DataFrame({"close": close}, index=pd.bdate_range(end="2026-11-27", periods=len(r)))

    def test_twice_usual_is_flagged(self):
        move, usual, day = ps.bigger_than_usual(self.frame(-0.05))
        self.assertAlmostEqual(move, -5.0, places=1)
        self.assertTrue(0.8 <= usual <= 1.2)
        self.assertEqual(day, datetime.date(2026, 11, 27))

    def test_normal_day_is_not(self):
        self.assertIsNone(ps.bigger_than_usual(self.frame(0.012)))

    def test_short_history_is_not_judged(self):
        self.assertIsNone(ps.bigger_than_usual(self.frame(-0.05).tail(100)))

    def test_move_lines_skip_failures(self):
        def fetch(t, period):
            if t == "TSM":
                raise ConnectionError("down")
            return self.frame(-0.05 if t == "NVDA" else 0.001)
        lines = ps.move_lines(["NVDA", "TSM", "QQQM"], fetch)
        self.assertEqual(len(lines), 1)
        self.assertIn("NVIDIA</strong> -5.0% on Fri Nov 27, a bigger day than usual", lines[0])
        self.assertNotIn("sell", lines[0].lower())

    def test_a_quiet_year_says_no_day_moved_that_much(self):
        line = ps.move_lines(["NVDA"], lambda t, period: self.frame(-0.05))[0]
        self.assertIn("In the year before, no day moved that much.", line)
        self.assertNotIn("usual daily move is about", line)   # the old bare standard deviation

    def test_the_move_line_counts_the_days_that_moved_as_much(self):
        line = ps.move_lines(["NVDA"], lambda t, period: self.busy_frame())[0]
        self.assertIn("In the year before, 4 of 252 trading days moved 5.0% or more.", line)

    def busy_frame(self):
        """Same as frame(-0.05), but four earlier days in the window fell 6%."""
        rng = np.random.default_rng(5)
        r = list(rng.normal(0, 0.01, 300)) + [-0.05]
        for i in (50, 120, 200, 260):
            r[i] = -0.06
        close = 100 * np.cumprod(1 + np.array(r))
        return pd.DataFrame({"close": close}, index=pd.bdate_range(end="2026-11-27", periods=len(r)))


class HowOften(unittest.TestCase):
    """Every percentage in the emails is paired with a count, so the owner can judge it himself."""

    def test_counts_moves_either_way(self):
        changes = pd.Series([5.0, -5.0, 1.0, -1.0, 6.0])
        self.assertEqual(ps.how_often(changes, 5.0), (3, 5))

    def test_falls_only_ignores_rises(self):
        changes = pd.Series([5.0, -5.0, 1.0, -1.0, 6.0])
        self.assertEqual(ps.how_often(changes, 5.0, falls_only=True), (1, 5))

    def test_smaller_moves_do_not_count(self):
        self.assertEqual(ps.how_often(pd.Series([1.0, -2.0, 0.5]), 5.0), (0, 3))

    def test_no_data_counts_nothing(self):
        self.assertEqual(ps.how_often(pd.Series([], dtype=float), 3.0), (0, 0))
        self.assertEqual(ps.how_often(pd.Series([np.nan, np.nan]), 3.0), (0, 0))


class DrawdownCount(unittest.TestCase):
    """The drawdown alert has to carry how many days in the same year fell as far."""

    def frame(self):
        rng = np.random.default_rng(7)
        r = list(rng.normal(0, 0.005, 250)) + [-0.04]
        for i in (40, 90, 150):
            r[i] = -0.08
        close = 100 * np.cumprod(1 + np.array(r))
        return pd.DataFrame({"close": close, "open": close, "high": close, "low": close, "volume": 1.0},
                            index=pd.bdate_range(end="2026-11-27", periods=len(r)))

    def test_the_monitor_counts_the_year(self):
        import drawdown_monitor as dm
        df = self.frame()
        price = float(df["close"].iloc[-1])
        sig = SimpleNamespace(price=price, atr_50=0.5, sma_50=price + 1, sma_200=price,
                              rsi_21=25.0, volume_ratio=2.0)
        with mock.patch.object(dm, "fetch_daily", return_value=df), \
                mock.patch.object(dm, "compute_positional_signals", return_value=sig):
            alerts = dm.check_holdings_drawdown(["GLD"])
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0].days_seen, 250)          # a year of daily changes, today included
        self.assertGreaterEqual(alerts[0].days_this_bad, 3)  # the three 8% falls, at least


class TrendSection(unittest.TestCase):
    """Descriptive only: it orders what has already happened and can never produce a BUY."""

    IDX = pd.bdate_range(end="2026-11-27", periods=520)

    def flat_monthly(self, gain_pct):
        """Daily closes flat inside each month, so each month-end return is exactly gain_pct."""
        months = sorted({(d.year, d.month) for d in self.IDX})
        level, levels = 100.0, {}
        for i, m in enumerate(months):
            if i:
                level *= 1 + gain_pct / 100
            levels[m] = level
        return pd.Series([levels[(d.year, d.month)] for d in self.IDX], index=self.IDX, dtype=float)

    def render(self, **by_ticker):
        class Prices:                       # only what _trend reads
            def close(self, t):
                return by_ticker.get(t)
        with mock.patch.object(ws, "TICKERS", list(by_ticker)), \
                mock.patch.object(ws, "HOLDING_TICKERS", ["NVDA"]):
            return ws._trend(Prices())

    def test_ordered_by_where_it_stands_against_the_index(self):
        out = self.render(SPY=self.flat_monthly(1), NVDA=self.flat_monthly(3), TSLA=self.flat_monthly(0.5))
        self.assertLess(out.index("NVIDIA"), out.index("Tesla"))

    def test_the_index_is_not_ranked_against_itself(self):
        out = self.render(SPY=self.flat_monthly(1), NVDA=self.flat_monthly(3))
        self.assertNotIn("(SPY)", out)

    def test_holdings_are_marked(self):
        out = self.render(SPY=self.flat_monthly(1), NVDA=self.flat_monthly(3), TSLA=self.flat_monthly(2))
        self.assertIn("NVIDIA*", out)
        self.assertNotIn("Tesla*", out)

    def test_the_consistency_column_is_a_count_of_months(self):
        out = self.render(SPY=self.flat_monthly(1), NVDA=self.flat_monthly(3))
        self.assertIn("12 of 12", out)

    def test_it_says_plainly_that_it_is_not_a_signal(self):
        out = self.render(SPY=self.flat_monthly(1), NVDA=self.flat_monthly(3))
        self.assertIn("not a signal", out)
        self.assertIn("nothing here can produce a BUY", out)
        self.assertIn("best-documented ways private investors lose money", out)

    def test_no_index_history_means_no_section(self):
        self.assertEqual(self.render(SPY=None, NVDA=self.flat_monthly(3)), "")

    def test_a_stock_without_enough_history_is_left_out(self):
        out = self.render(SPY=self.flat_monthly(1), NVDA=self.flat_monthly(3),
                          TSLA=self.flat_monthly(5).tail(100))
        self.assertIn("NVIDIA", out)
        self.assertNotIn("Tesla", out)

    def test_a_failed_section_does_not_take_the_email_with_it(self):
        with mock.patch.object(ws, "_monthly_returns", side_effect=RuntimeError("yahoo down")):
            self.assertEqual(ws._safe(ws._trend, None), "")


class RoomSection(unittest.TestCase):
    """How much room each holding needs. Description only; it recommends no stop."""

    IDX = pd.bdate_range(end="2026-11-27", periods=300)

    def flat(self, last=100.0):
        return pd.Series([last] * len(self.IDX), index=self.IDX, dtype=float)

    def falling(self, drop_pct, every=50):
        """Mostly flat, with a hard single-day fall every `every` days."""
        v, out = 100.0, []
        for i in range(len(self.IDX)):
            if i and i % every == 0:
                v *= 1 - drop_pct / 100
            out.append(v)
        return pd.Series(out, index=self.IDX, dtype=float)

    def render(self, pos, sigs, prices):
        outer = self

        class D:
            def __init__(inner):
                inner.pos = pos
                inner.results = [SimpleNamespace(ticker=t, signals=s) for t, s in sigs.items()]

            def cad(inner, row, key="value"):
                return row[key]

            def series(inner, row, long=False):
                return prices.get(row["ticker"])

        del outer
        return ws._room(D())

    def one(self, pct=5.0, last=100.0, value=1000.0, prices=None):
        return self.render(
            [{"ticker": "QQQM", "currency": "USD", "value": value}],
            {"QQQM": SimpleNamespace(stop_distance_pct=pct)},
            prices if prices is not None else {"QQQM": self.flat(last)},
        )

    def test_a_typical_day_is_half_the_two_range_distance(self):
        out = self.one(pct=5.0)
        self.assertIn("<td>2.5%</td>", out)
        self.assertIn("<td>5.0%</td>", out)

    def test_the_level_is_that_far_below_the_latest_price(self):
        self.assertIn("95.00", self.one(pct=5.0, last=100.0))

    def test_the_count_is_out_of_the_days_it_had(self):
        out = self.one(pct=5.0, prices={"QQQM": self.falling(8.0, every=50)})
        self.assertRegex(out, r"<td>\d+ of 25[0-2]</td>")

    def test_only_days_that_fell_further_are_counted(self):
        # 8% falls clear a 5% distance; 3% falls do not
        self.assertNotIn("<td>0 of", self.one(pct=5.0, prices={"QQQM": self.falling(8.0, every=50)}))
        self.assertIn("<td>0 of", self.one(pct=5.0, prices={"QQQM": self.falling(3.0, every=50)}))

    def test_a_holding_without_a_stop_distance_is_left_out(self):
        self.assertEqual(self.one(pct=None), "")

    def test_a_holding_with_too_little_history_is_left_out(self):
        self.assertEqual(self.one(prices={"QQQM": self.flat().tail(10)}), "")

    def test_no_holdings_means_no_section(self):
        self.assertEqual(self.render([], {}, {}), "")

    def test_biggest_holding_comes_first(self):
        out = self.render(
            [{"ticker": "QQQM", "currency": "USD", "value": 100.0},
             {"ticker": "NVDA", "currency": "USD", "value": 900.0}],
            {"QQQM": SimpleNamespace(stop_distance_pct=4.0),
             "NVDA": SimpleNamespace(stop_distance_pct=9.0)},
            {"QQQM": self.flat(), "NVDA": self.flat()},
        )
        self.assertLess(out.index("NVIDIA"), out.index("QQQM"))

    def test_it_says_a_stop_is_neither_advice_nor_free_nor_certain(self):
        out = self.one()
        self.assertIn("not advice to set a stop", out)
        self.assertIn("exit rules cost return", out)
        self.assertIn("gap straight past it", out)

    def test_a_failure_does_not_take_the_email_with_it(self):
        with mock.patch.object(ws, "how_often", side_effect=RuntimeError("boom")):
            self.assertEqual(ws._safe(ws._room, None), "")


class NoPortfolioFiguresToAI(unittest.TestCase):
    """Hard constraint: portfolio figures never go to the AI."""

    def prompt(self, is_holding=False, **extra):
        import ai_engine as ai
        engine = ai.AIEngine()
        with mock.patch.object(engine, "ask", return_value="") as ask:
            engine.generate_positional_narrative(
                ticker="AAPL", signal_type="bullish", confidence="Medium",
                confluence_factors=["trend", "volume"], gates=[], price=200.0,
                currency="USD", rsi=55.0, atr_stop_pct=3.0, is_holding=is_holding, **extra)
        return ask.call_args[0][1]

    def test_no_position_size_in_dollars_reaches_the_ai(self):
        for is_holding in (False, True):
            p = self.prompt(is_holding=is_holding)
            self.assertNotIn("Suggested position", p)
            self.assertNotIn("$", p)

    def test_the_position_argument_cannot_be_passed_back_in(self):
        with self.assertRaises(TypeError):
            self.prompt(suggested_position_usd=10000.0)

    def test_the_atr_stop_distance_still_reaches_the_ai(self):
        self.assertIn("ATR stop distance: 3.0%", self.prompt())


if __name__ == "__main__":
    unittest.main()
