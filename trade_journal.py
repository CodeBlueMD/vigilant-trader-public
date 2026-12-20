"""Trade journal built from Wealthsimple's "order has been filled" emails, read from your own Gmail.

It never connects to Wealthsimple, opens links or changes holdings. Mail is opened read-only, and an email
only counts if Gmail's checks show Wealthsimple really sent it. Share counts and prices stay in the local
database and your own emails, never the logs, and nothing here goes to the AI. CAD trades are measured in
CAD against SPY in USD, with no exchange-rate adjustment.
"""
from __future__ import annotations

import datetime
import email
import email.policy
import hashlib
import html
import imaplib
import json
import re
import sqlite3
import ssl
from email.utils import parseaddr

from config import HOLDING_TICKERS, SMTP_PASSWORD, SMTP_USER, TICKERS, log
from data_fetcher import fetch_close_on_or_after, fetch_split_factor
from database import get_conn, state_get, state_set

_IMAP_HOST = "imap.gmail.com"
_MAILBOX = '"[Gmail]/All Mail"'
_SEARCH = 'from:wealthsimple.com subject:"order has been filled"'
_TIMEOUT = 30
_FAILED_KEY = "trade_journal_failed"
_UNREADABLE_KEY = "trade_journal_unreadable"
_EVAL_CURSOR_KEY = "trade_journal_eval_cursor"
_EVAL_LIMIT = 40          # per run, so a large backlog can't flood Yahoo
_EVAL_DAYS = (30, 60)
MIN_TRADES = 30

# Wealthsimple has changed the order of these lines over the years, so each is found on its own
_FIELDS = {
    "account": re.compile(r"Account:\s*([^\n\r]+?)[ \t]*(?:[\n\r]|$)"),
    "type": re.compile(r"Type:\s*([^\n\r]+?)[ \t]*(?:[\n\r]|$)"),
    "symbol": re.compile(r"Symbol:\s*([A-Z0-9.\-]+)(?=\s|$)"),
    "shares": re.compile(r"Shares:\s*([\d,.]+)"),
    "price": re.compile(r"Average price:\s*((?:US\$|C\$|CA\$|\$)[ \t]*[\d,.]+)"),
    "time": re.compile(r"Time:\s*([A-Z][a-z]+ \d{1,2}, \d{4})"),
}


def _is_genuine(msg) -> bool:
    """Gmail's own verdict, from the top header it added: DMARC passed for wealthsimple.com.

    Senders can influence the other clauses of that header, so only a clause that is itself the DMARC
    result counts, after removing quoted text and comments.
    """
    if not _is_wealthsimple(parseaddr(msg.get("From", ""))[1].rsplit("@", 1)[-1]):
        return False
    results = [str(h) for h in msg.get_all("Authentication-Results", [])]
    if not results:
        return False
    text = re.sub(r'"[^"]*"', "", results[0])
    while re.search(r"\([^()]*\)", text):
        text = re.sub(r"\([^()]*\)", " ", text)
    clauses = [c.strip() for c in text.split(";")]
    if clauses[0].lower() != "mx.google.com":
        return False
    dmarc = [c for c in clauses[1:] if c.lower().startswith("dmarc=")]
    if len(dmarc) != 1:
        return False
    m = re.fullmatch(r"dmarc=pass\s+header\.from=(\S+)", " ".join(dmarc[0].split()), re.I)
    return bool(m and _is_wealthsimple(m.group(1)))


def _is_wealthsimple(domain: str) -> bool:
    domain = domain.lower()
    return domain == "wealthsimple.com" or domain.endswith(".wealthsimple.com")


def _body_text(msg) -> str:
    part = msg.get_body(preferencelist=("plain", "html"))
    text = part.get_content() if part else ""
    text = re.sub(r"<(?:br|/p|/div|/tr|/td)[^>]*>", "\n", text, flags=re.I)
    # Some older emails mark bold text with asterisks, even in the middle of a value
    return re.sub(r"[ \t]+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text)).replace("*", ""))


def _yahoo_symbol(symbol: str, currency: str) -> str:
    """Yahoo's name for what was traded. A US name priced in CAD is a Canadian listing of it, not the US stock."""
    name = symbol.replace(".", "-")
    if currency == "CAD":
        return f"{name}.NE" if symbol in TICKERS else f"{name}.TO"
    return name


def parse_fill(raw: bytes) -> dict | None:
    """One filled order from raw email bytes, or None if it isn't genuine or can't be read."""
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    if not _is_genuine(msg):
        return None
    text = _body_text(msg)
    m = {name: found.group(1) for name, pattern in _FIELDS.items() if (found := pattern.search(text))}
    if len(m) < len(_FIELDS):
        return None
    kind = m["type"].lower()
    side = "buy" if "buy" in kind else "sell" if "sell" in kind else None
    if not side:
        return None
    currency = "USD" if m["price"].startswith("US") else "CAD"
    try:
        day = datetime.datetime.strptime(m["time"], "%B %d, %Y").date()
        shares = float(m["shares"].replace(",", ""))
        price = float(re.sub(r"[^\d.]", "", m["price"]))
    except ValueError:
        return None
    message_id = msg.get("Message-ID")
    # A future date would also push the next search past every real email
    if not message_id or day > datetime.date.today() + datetime.timedelta(days=1):
        return None
    key = hashlib.sha256(str(message_id).encode()).hexdigest()
    return {"message_key": key, "trade_date": day.isoformat(), "ticker": _yahoo_symbol(m["symbol"], currency),
            "side": side, "order_type": m["type"], "account": m["account"], "shares": shares, "price": price,
            "currency": currency}


def fetch_fill_emails(after: str | None = None) -> list[bytes]:
    """Raw fill emails, opened read-only so nothing gets marked as read."""
    query = _SEARCH + (f" after:{after}" if after else "")
    conn = imaplib.IMAP4_SSL(_IMAP_HOST, timeout=_TIMEOUT, ssl_context=ssl.create_default_context())
    try:
        conn.login(SMTP_USER, SMTP_PASSWORD)
        status, _ = conn.select(_MAILBOX, readonly=True)
        if status != "OK":
            raise imaplib.IMAP4.error("select failed")
        status, data = conn.search(None, "X-GM-RAW", '"' + query.replace('"', '\\"') + '"')
        if status != "OK":
            raise imaplib.IMAP4.error("search failed")
        raws = []
        for num in data[0].split():
            status, parts = conn.fetch(num, "(BODY.PEEK[])")
            if status != "OK":
                raise imaplib.IMAP4.error("fetch failed")
            raws += [p[1] for p in parts if isinstance(p, tuple)]
        return raws
    finally:
        try:
            conn.logout()
        except Exception:
            pass


def _state_at_trade(ticker: str) -> tuple[str, str]:
    """What the system was showing on the trade's day: a recent High signal, and any exit rules on."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT signal_type, confidence FROM positional_signals WHERE ticker=? AND signal_ts>=? "
            "ORDER BY signal_ts DESC LIMIT 1",
            (ticker, datetime.datetime.now().timestamp() - 30 * 86400),
        ).fetchone()
    signal = f"{row['signal_type']} {row['confidence']}" if row else "none"
    exits: list[str] = []
    if ticker in HOLDING_TICKERS:
        try:
            from recommendations import active_exit_rules
            exits = active_exit_rules(ticker)[0]
        except Exception as e:
            log.warning("Exit state unavailable for %s: %s", ticker, type(e).__name__)
    return signal, json.dumps(exits)


def _is_unreadable_fill(raw: bytes) -> bool:
    """A genuine Wealthsimple email that isn't crypto or gold but couldn't be read. Forged mail can't raise this alarm.

    Gold is bought in ounces at a price Yahoo doesn't carry, so its date goes in .env instead.
    """
    try:
        msg = email.message_from_bytes(raw, policy=email.policy.default)
        text = _body_text(msg)
        return _is_genuine(msg) and "Cryptocurrency:" not in text and "Ounces:" not in text
    except Exception:
        return False


def add_fills(raws: list[bytes], backfill: bool) -> tuple[int, int]:
    """(new trades stored, genuine emails that couldn't be read). Crypto orders and forged mail are skipped.

    A malformed email from anyone only loses that one email, never the batch.
    """
    added = unreadable = 0
    today = datetime.date.today().isoformat()
    for raw in raws:
        try:
            fill = parse_fill(raw)
        except Exception as e:
            log.warning("Order email unreadable: %s", type(e).__name__)
            fill = None
        if not fill:
            unreadable += _is_unreadable_fill(raw)
            continue
        with get_conn() as conn:
            if conn.execute("SELECT 1 FROM trades WHERE message_key=?", (fill["message_key"],)).fetchone():
                continue
        # Only today's state describes the trade: a catch-up run would record what appeared afterward
        current = not backfill and fill["trade_date"] == today
        signal, exits = _state_at_trade(fill["ticker"]) if current else (None, None)
        try:
            with get_conn() as conn:
                conn.execute(
                    "INSERT INTO trades (message_key, trade_date, ticker, side, order_type, account, shares, price, "
                    "currency, backfilled, signal_at_trade, exits_at_trade) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (fill["message_key"], fill["trade_date"], fill["ticker"], fill["side"], fill["order_type"],
                     fill["account"], fill["shares"], fill["price"], fill["currency"], int(backfill), signal, exits),
                )
            added += 1
        except sqlite3.IntegrityError:
            pass  # Same email seen twice
    return added, unreadable


def update_journal() -> None:
    """Add new fills. The first run reads past emails too. One health email per outage, then quiet."""
    from email_system import send_health_alert

    with get_conn() as conn:
        latest = conn.execute("SELECT MAX(trade_date) AS d FROM trades WHERE trade_date <= ?",
                              (datetime.date.today().isoformat(),)).fetchone()["d"]
    backfill = latest is None
    after = None
    if latest:
        after = (datetime.date.fromisoformat(latest) - datetime.timedelta(days=3)).strftime("%Y/%m/%d")
    try:
        raws = fetch_fill_emails(after)
        added, unreadable = add_fills(raws, backfill)
        log.info("Trade journal: %d new, %d unreadable of %d emails", added, unreadable, len(raws))
        state_set(_FAILED_KEY, False)
        if not unreadable:
            state_set(_UNREADABLE_KEY, False)
        elif not backfill and not state_get(_UNREADABLE_KEY):
            # Probably a new email layout. New trades would otherwise go missing without notice
            if send_health_alert(f"The trade journal couldn't read {unreadable} order email(s). "
                                 "Wealthsimple may have changed its email layout, so new trades may be missing."):
                state_set(_UNREADABLE_KEY, True)
    except Exception as e:
        log.warning("Trade journal could not read email: %s", type(e).__name__)
        if not state_get(_FAILED_KEY):
            if send_health_alert("The trade journal couldn't read your order emails, so new trades aren't being recorded. "
                                 "The Gmail app password may have changed."):
                state_set(_FAILED_KEY, True)


def evaluate_trades(today: datetime.date | None = None) -> int:
    """Store each trade's return and SPY's over the same dates, 30 and 60 days on.

    Works through the backlog in turn, so trades that can't be priced (a delisted stock, say) can't block the rest.
    """
    today = today or datetime.date.today()
    with get_conn() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM trades WHERE id > ? AND (ret_30d IS NULL OR spy_30d IS NULL OR ret_60d IS NULL OR spy_60d IS NULL) "
            "ORDER BY id LIMIT ?", (state_get(_EVAL_CURSOR_KEY) or 0, _EVAL_LIMIT))]
    state_set(_EVAL_CURSOR_KEY, rows[-1]["id"] if len(rows) == _EVAL_LIMIT else 0)
    updated = 0
    for t in rows:
        start = datetime.date.fromisoformat(t["trade_date"])
        for days in _EVAL_DAYS:
            target = start + datetime.timedelta(days=days)
            # Strictly before today: during market hours today's "close" is only the latest price
            if target >= today or (t[f"ret_{days}d"] is not None and t[f"spy_{days}d"] is not None):
                continue
            close = fetch_close_on_or_after(t["ticker"], target, before=today)
            spy_start = fetch_close_on_or_after("SPY", start, before=today)
            spy_end = fetch_close_on_or_after("SPY", target, before=today)
            if not close or not spy_start or not spy_end or not t["price"]:
                continue
            factor = fetch_split_factor(t["ticker"], start, today, strict=True)
            if factor is None:
                continue  # A wrong factor would store a wrong return permanently, so retry later
            entry = t["price"] / factor
            with get_conn() as conn:
                conn.execute(f"UPDATE trades SET ret_{days}d=?, spy_{days}d=? WHERE id=?",
                             (round((close - entry) / entry * 100, 2), round((spy_end - spy_start) / spy_start * 100, 2), t["id"]))
            updated += 1
    return updated


def average_buy_dates(holdings: dict, tolerance: float = 0.02) -> dict[str, datetime.date | None]:
    """When each holding was bought, on average, weighted by cost. Sells remove the oldest shares first.

    None when the emails don't account for the shares you hold (a transfer, or a holding outside
    Wealthsimple), so a wrong date is never shown.
    """
    with get_conn() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM trades ORDER BY trade_date, id")]
    out = {}
    for ticker, h in holdings.items():
        if h.get("bought"):
            # Your own date in .env wins, for holdings the emails can't explain
            try:
                out[ticker] = datetime.date.fromisoformat(h["bought"])
                continue
            except (TypeError, ValueError):
                log.warning("Holding %s has an unreadable purchase date", ticker)
        held = h.get("shares")
        if not held:
            out[ticker] = None
            continue
        lots: list[list] = []  # [date, shares, price]
        for r in (x for x in rows if x["ticker"] == ticker):
            if r["side"] == "buy":
                lots.append([datetime.date.fromisoformat(r["trade_date"]), r["shares"], r["price"]])
                continue
            left = r["shares"]
            while left > 1e-9 and lots:
                take = min(left, lots[0][1])
                lots[0][1] -= take
                left -= take
                if lots[0][1] <= 1e-9:
                    lots.pop(0)
        total = sum(lot[1] for lot in lots)
        cost = sum(lot[1] * lot[2] for lot in lots)
        if not lots or cost <= 0 or abs(total - held) > max(0.01, held * tolerance):
            out[ticker] = None
            continue
        start = min(lot[0] for lot in lots)
        days = sum((lot[0] - start).days * lot[1] * lot[2] for lot in lots) / cost
        out[ticker] = start + datetime.timedelta(days=round(days))
    return out


def _gap(row: dict, days: int) -> float | None:
    """Positive means the trade worked: a buy beat SPY, or a stock you sold then lagged SPY."""
    ret, spy = row.get(f"ret_{days}d"), row.get(f"spy_{days}d")
    if ret is None or spy is None:
        return None
    return (ret - spy) * (1 if row["side"] == "buy" else -1)


def journal_summary() -> dict:
    with get_conn() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM trades")]
    cutoff = (datetime.date.today() - datetime.timedelta(days=max(_EVAL_DAYS) + 7)).isoformat()
    out = {"trades": len(rows), "by_period": {},
           "measuring": any(r["trade_date"] < cutoff and r["ret_60d"] is None for r in rows)}
    for days in _EVAL_DAYS:
        for side in ("buy", "sell"):
            gaps = [g for r in rows if r["side"] == side and (g := _gap(r, days)) is not None]
            out["by_period"][f"{side}_{days}"] = {
                "n": len(gaps), "avg": round(sum(gaps) / len(gaps), 2) if gaps else None,
                "worked_pct": round(sum(g > 0 for g in gaps) / len(gaps) * 100, 1) if gaps else None,
            }
    return out


def journal_html(summary: dict | None = None) -> str:
    s = summary or journal_summary()
    if not s["trades"]:
        return ""
    c = s["by_period"]["buy_60"]
    # A backlog being measured oldest first would look like a full result, so wait until it's done
    result = (f"your buys vs SPY after 60 days: {c['avg']:+.1f}% on average"
              if c["n"] >= MIN_TRADES and not s["measuring"] else "too early to judge")
    return f'<div class="row">Trade journal: {s["trades"]} trades, {result}.</div>'
