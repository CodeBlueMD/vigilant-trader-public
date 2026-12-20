"""Your position values, gains and currency mix, from PORTFOLIO_HOLDINGS_JSON in .env.

These figures only go into emails to you. They are never sent to the AI service.
"""
from __future__ import annotations

import html

from config import CAPITAL_GAINS_TAX_RATE_PCT, PORTFOLIO_HOLDINGS, log
from data_fetcher import fetch_latest_price

_GOLD_USD_PER_OZ = "GC=F"
_USD_CAD = "CAD=X"


def positions(holdings: dict | None = None, price_fn=fetch_latest_price) -> list[dict]:
    """Value and gain per holding, in the currency its cost was recorded in. Skips what can't be priced."""
    holdings = PORTFOLIO_HOLDINGS if holdings is None else holdings
    usd_cad = price_fn(_USD_CAD)
    rows = []
    for ticker, h in holdings.items():
        try:
            if "shares" in h and "book_value_usd" in h:
                price = price_fn(ticker)
                if not price:
                    continue
                value, book, currency = price * h["shares"], h["book_value_usd"], "USD"
            elif "oz" in h and "book_value_cad" in h:
                # Physical gold, valued at the gold price rather than the GLD share price
                price = price_fn(_GOLD_USD_PER_OZ)
                if not price or not usd_cad:
                    continue
                value, book, currency = price * usd_cad * h["oz"], h["book_value_cad"], "CAD"
            else:
                log.warning("Portfolio entry for %s has an unknown format", ticker)
                continue
        except (TypeError, KeyError) as e:
            log.warning("Portfolio entry for %s is invalid: %s", ticker, e)
            continue
        rows.append({
            "ticker": ticker, "currency": currency, "value": round(value, 2), "book": round(book, 2),
            "gain": round(value - book, 2),
            "gain_pct": round((value - book) / book * 100, 1) if book else None,
            "priced_in": "USD",
        })
    return rows


def totals(rows: list[dict], usd_cad: float | None) -> dict | None:
    """Combined value and gain in CAD and USD at today's rate."""
    if not rows or not usd_cad:
        return None
    to_cad = lambda r, k: r[k] * (usd_cad if r["currency"] == "USD" else 1.0)
    value = sum(to_cad(r, "value") for r in rows)
    gain = sum(to_cad(r, "gain") for r in rows)
    return {
        "value_cad": round(value, 2), "value_usd": round(value / usd_cad, 2),
        "gain_cad": round(gain, 2), "usd_cad": round(usd_cad, 4),
    }


def tax_estimate(gain: float, rate_pct: float | None = CAPITAL_GAINS_TAX_RATE_PCT) -> float | None:
    """Tax if a gain were realized at the rate you set. None if unset; losses give zero."""
    if rate_pct is None:
        return None
    return round(max(gain, 0.0) * rate_pct / 100, 2)


def portfolio_html(rows: list[dict] | None = None, usd_cad: float | None = None) -> str:
    if rows is None:
        rows = positions()
        usd_cad = fetch_latest_price(_USD_CAD)
    if not rows:
        return ""
    body = "".join(
        f'<tr><td><strong>{html.escape(r["ticker"])}</strong></td>'
        f'<td>{r["currency"]} {r["value"]:,.0f}</td><td>{r["currency"]} {r["book"]:,.0f}</td>'
        f'<td class="{"up" if r["gain"] >= 0 else "down"}">{r["gain"]:+,.0f}'
        + (f' ({r["gain_pct"]:+.1f}%)' if r["gain_pct"] is not None else "")
        + "</td></tr>"
        for r in rows
    )
    total = totals(rows, usd_cad)
    summary = ""
    if total:
        summary = (
            f'<div class="row" style="font-size:13px">Total about CAD {total["value_cad"]:,.0f} '
            f'(USD {total["value_usd"]:,.0f}) at USD/CAD {total["usd_cad"]:.4f}. Unrealized gain about CAD {total["gain_cad"]:+,.0f}.</div>'
            '<div class="row" style="font-size:13px">Currency: all three holdings are priced in USD, so a falling US dollar lowers their CAD value.</div>'
        )
        tax = tax_estimate(total["gain_cad"])
        if tax is not None:
            summary += f'<div class="row" style="font-size:13px">Rough tax if all sold today at your {CAPITAL_GAINS_TAX_RATE_PCT:g}% rate: about CAD {tax:,.0f}.</div>'
    return (
        '<div class="box"><h2>Your positions</h2>'
        f'<table><tr><th>Holding</th><th>Value</th><th>Cost</th><th>Gain</th></tr>{body}</table>{summary}'
        '<div class="row" style="font-size:12px;color:#475569">Gains are in the currency your cost was recorded in. '
        'USD gains ignore exchange-rate changes since purchase. Taxes are not included.</div></div>'
    )


def position_line(ticker: str) -> str:
    """One line for an alert about a holding."""
    for r in positions({ticker: PORTFOLIO_HOLDINGS[ticker]} if ticker in PORTFOLIO_HOLDINGS else {}):
        pct = f' ({r["gain_pct"]:+.1f}%)' if r["gain_pct"] is not None else ""
        return (f'<div class="row" style="font-size:13px">Your position: {r["currency"]} {r["value"]:,.0f}, '
                f'gain {r["gain"]:+,.0f}{pct} against recorded cost. Taxes not included.</div>')
    return ""
