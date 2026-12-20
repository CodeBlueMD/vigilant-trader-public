"""Free context for alerts: headlines, Fed meeting dates, ETF top holdings.

Context only: nothing here ever changes a gate, a rule or an action label.
"""
from __future__ import annotations

import datetime
import email.utils
import re
import threading
import time
import xml.etree.ElementTree as ET
from urllib.parse import quote_plus

import requests
import yfinance as yf

from config import log

_HEADERS = {"User-Agent": "Mozilla/5.0 VigilantTrader"}
_TIMEOUT = 15
_CACHE_TTL = 1800         # 30 minutes. "when:7d" headlines don't change faster than that
_MIN_GAP = 1.5            # seconds between requests: Google News throttles hard and without warning
_MAX_WAIT = 20            # cap on a Retry-After, so a long one can't stall the daemon
_MAX_TRIES = 3
_RETRY_STATUSES = (429, 500, 502, 503, 504)
_cache: dict[str, dict] = {}      # search term -> {"at", "items", "ok"}
_fetch_lock = threading.Lock()    # one request at a time, so the spacing above actually holds
_last_request = 0.0
# ETFs whose ticker alone finds little useful news
_NEWS_QUERY = {"GLD": "gold price", "IBIT": "bitcoin ETF", "QQQM": "Nasdaq 100", "IQQ": "Nasdaq 100", "VFV.TO": "S&P 500", "SPY": "S&P 500"}
# Company-specific events only: market-wide words like "sell-off" matched nearly everything in testing
_MATERIAL = re.compile(
    r"\b(hack(?:ed)?|lawsuits?|sued|probes?|investigations?|sec charges|bankrupt\w*|downgrade[sd]?|"
    r"guidance cut|cuts? guidance|recalls?|halted|fraud|antitrust|layoffs?|delist\w*|outflows?|"
    r"ceo (?:resign\w*|steps? down|ousted|fired))\b",
    re.I,
)
# Single stocks must be named in the headline; ETF searches are already topic-specific
_NAMES = {
    "AAPL": r"apple|aapl", "TSLA": r"tesla|tsla", "NVDA": r"nvidia|nvda", "TSM": r"tsmc|taiwan semiconductor",
    "CRWD": r"crowdstrike|crwd", "NFLX": r"netflix|nflx", "AMZN": r"amazon|amzn", "GOOGL": r"google|alphabet|googl",
}
# bls.gov/schedule/news_release/cpi.htm, read Oct 31 2026. The site refuses automated requests, so
# these are stored by hand; BLS can reschedule releases, and the list needs extending after Dec 2027.
_CPI_RELEASES = [datetime.date(*d) for d in (
    (2026, 11, 10), (2026, 12, 10), (2027, 1, 13), (2027, 2, 11), (2027, 3, 10), (2027, 4, 13), (2027, 5, 12),
    (2027, 6, 10), (2027, 7, 14), (2027, 8, 11), (2027, 9, 14), (2027, 10, 14), (2027, 11, 10), (2027, 12, 10),
)]
_MONTHS = {m: i + 1 for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"])}


def search_term(ticker: str) -> str:
    return _NEWS_QUERY.get(ticker, f"{ticker} stock")


def fetch_headlines(ticker: str, limit: int = 3) -> list[dict]:
    """Newest headlines from the past 7 days, or an empty list.

    Empty means either no news or a fetch that failed; `headlines_unavailable` tells those apart.
    Cached for 30 minutes per search term, not per ticker, so tickers that search the same thing
    (VFV.TO and SPY both search "S&P 500") and jobs 15 minutes apart share one request. Requests are
    spaced and retried here, so callers must not add their own spacing.
    """
    return _headlines(ticker)["items"][:limit]


def headlines_unavailable(ticker: str) -> bool:
    """True when the last attempt failed and left nothing to show, as opposed to finding no news."""
    entry = _cache.get(search_term(ticker))
    return bool(entry) and not entry["ok"] and not entry["items"]


def _headlines(ticker: str) -> dict:
    query = search_term(ticker)
    with _fetch_lock:
        entry = _cache.get(query)
        if entry and time.time() - entry["at"] < _CACHE_TTL:
            return entry
        try:
            items, ok = _parse(_get(query)), True
        except Exception as e:
            log.warning("Headlines failed for %s (%r): %s", ticker, query, e)
            items, ok = (entry or {}).get("items", []), False
            if items:
                log.info("Showing the headlines last fetched for %r instead", query)
        _cache[query] = {"at": time.time(), "items": items, "ok": ok}
        return _cache[query]


def _get(query: str) -> bytes:
    """One RSS fetch, spaced from the last one and retried on a throttle or a server error."""
    global _last_request
    url = f"https://news.google.com/rss/search?q={quote_plus(query)}+when:7d&hl=en-US&gl=US&ceid=US:en"
    for attempt in range(1, _MAX_TRIES + 1):
        gap = _MIN_GAP - (time.time() - _last_request)
        if gap > 0:
            time.sleep(gap)
        _last_request = time.time()
        r = requests.get(url, headers=_HEADERS, timeout=_TIMEOUT)
        if r.status_code in _RETRY_STATUSES and attempt < _MAX_TRIES:
            wait = min(_retry_after(r) or _MIN_GAP * 2 ** attempt, _MAX_WAIT)
            log.info("Google News answered %s for %r; waiting %.0fs (try %d of %d)",
                     r.status_code, query, wait, attempt, _MAX_TRIES)
            time.sleep(wait)
            continue
        r.raise_for_status()
        return r.content
    raise RuntimeError("retries exhausted")      # the last attempt returns or raises above


def _retry_after(r) -> float | None:
    try:
        return float(r.headers.get("Retry-After", ""))
    except (TypeError, ValueError):
        return None


def _parse(content: bytes) -> list[dict]:
    items = []
    for item in ET.fromstring(content).findall(".//item"):
        published = email.utils.parsedate_to_datetime(item.findtext("pubDate"))
        items.append({
            "title": (item.findtext("title") or "").strip(),
            "link": link if (link := item.findtext("link") or "").startswith("http") else "",
            "date": published.date().isoformat(),
            "_sort": published.timestamp(),
        })
    items.sort(key=lambda x: x["_sort"], reverse=True)
    return items


def is_material(ticker: str, title: str) -> bool:
    name = _NAMES.get(ticker)
    if name and not re.search(name, title, re.I):
        return False
    return bool(_MATERIAL.search(title))


def next_cpi(today: datetime.date | None = None) -> datetime.date | None:
    today = today or datetime.date.today()
    future = [d for d in _CPI_RELEASES if d >= today]
    if not future:
        log.warning("CPI release dates in news.py have run out; add the new schedule from bls.gov")
    return future[0] if future else None


def parse_fomc_dates(page_text: str) -> list[datetime.date]:
    """Decision days (last day of each scheduled meeting) from the Fed calendar page's text."""
    sections = re.split(r"(\d{4}) FOMC Meetings", page_text)
    dates = []
    for year, body in zip(sections[1::2], sections[2::2]):
        pattern = r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*(?:/(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*)?\s+(\d{1,2})(?:-(\d{1,2}))?\*?(\s*\(notation vote\))?"
        for first, second, start, end, notation in re.findall(pattern, body):
            if notation:
                continue
            try:
                dates.append(datetime.date(int(year), _MONTHS[second or first], int(end or start)))
            except ValueError:
                continue
    return sorted(set(dates))


def next_fomc(today: datetime.date | None = None) -> datetime.date | None:
    today = today or datetime.date.today()
    try:
        r = requests.get("https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",
                         headers=_HEADERS, timeout=_TIMEOUT)
        r.raise_for_status()
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", r.text))
        future = [d for d in parse_fomc_dates(text) if d >= today]
        return future[0] if future else None
    except Exception as e:
        log.warning("Fed calendar failed: %s", e)
        return None


def top_holdings(etf: str) -> dict[str, float]:
    """{ticker: weight} for an ETF's largest positions. Empty if Yahoo has none (e.g. GLD, IBIT)."""
    try:
        df = yf.Ticker(etf).funds_data.top_holdings
        return {str(k): float(v) for k, v in df["Holding Percent"].items()}
    except Exception as e:
        log.info("No holdings data for %s: %s", etf, e)
        return {}
