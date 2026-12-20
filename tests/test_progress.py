"""Purchase-price progress tests. Run: venv/bin/python -m unittest discover tests"""
import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import _env  # noqa: F401  (must come before project imports)

import plain_summary as ps
import trade_journal as tj
from database import get_conn


def trade(day, side, shares, price, ticker="QQQM", n=[0]):
    n[0] += 1
    with get_conn() as conn:
        conn.execute("INSERT INTO trades (message_key, trade_date, ticker, side, shares, price, currency) VALUES (?,?,?,?,?,?,?)",
                     (f"k{n[0]}", day, ticker, side, shares, price, "USD"))


class BuyDates(unittest.TestCase):
    def setUp(self):
        with get_conn() as conn:
            conn.execute("DELETE FROM trades")

    def test_cost_weighted_average_date(self):
        trade("2024-01-01", "buy", 10, 100)
        trade("2025-01-01", "buy", 10, 100)
        got = tj.average_buy_dates({"QQQM": {"shares": 20}})["QQQM"]
        self.assertEqual(got, datetime.date(2024, 7, 2))

    def test_sells_remove_oldest_shares_first(self):
        trade("2024-01-01", "buy", 10, 100)
        trade("2025-01-01", "buy", 10, 100)
        trade("2025-02-01", "sell", 10, 120)
        self.assertEqual(tj.average_buy_dates({"QQQM": {"shares": 10}})["QQQM"], datetime.date(2025, 1, 1))

    def test_own_date_wins(self):
        trade("2024-01-01", "buy", 10, 100)
        got = tj.average_buy_dates({"QQQM": {"shares": 25, "bought": "2023-05-01"}, "GLD": {"oz": 2, "bought": "x"}})
        self.assertEqual(got, {"QQQM": datetime.date(2023, 5, 1), "GLD": None})

    def test_no_date_when_emails_dont_explain_the_shares(self):
        trade("2024-01-01", "buy", 10, 100)
        got = tj.average_buy_dates({"QQQM": {"shares": 25}, "GLD": {"oz": 2}, "NVDA": {"shares": 3}})
        self.assertEqual(got, {"QQQM": None, "GLD": None, "NVDA": None})


if __name__ == "__main__":
    unittest.main()
