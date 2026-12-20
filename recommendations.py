"""Turns rule outputs and backtest evidence into BUY / SELL / HOLD / WAIT labels.

Mechanical on purpose: a BUY or SELL needs a triggered rule that passed the backtest. Anything
unproven is reported as a fact but cannot change the label. AI explains these; it never sets them.
"""
from __future__ import annotations

import datetime
import html
import time
from dataclasses import dataclass

from ai_engine import ai_engine
from backtest import PRIMARY_HORIZON, load_results
from config import HOLDING_TICKERS, TICKERS, log
from data_fetcher import fetch_daily, fetch_earnings_date
from database import state_get, state_set
from exit_rules import EXIT_RULES, exit_fired, exit_states
from news import fetch_headlines, headlines_unavailable, is_material, next_cpi, next_fomc, top_holdings
from plain_summary import NAMES, plain_html
from portfolio import portfolio_html, position_line, positions

_MAX_RESULT_AGE_DAYS = 45    # the backtest refreshes monthly; older than this counts as no evidence
_EARNINGS_WINDOW_DAYS = 21
_MAX_NEWS_ITEMS = 10
_MAX_NEWS_PER_TICKER = 3
_MAX_NEWS_TRIAGE = 40
_NEWS_SEEN_KEY = "news_seen"
_NEWS_SEEN_LIMIT = 500
_EVIDENCE_WORDS = {
    "supported": "supported by the backtest",
    "not_supported": "no measurable edge in the backtest",
    "insufficient": "too few past events to judge",
}


@dataclass
class Recommendation:
    ticker: str
    is_holding: bool
    action: str         # BUY | SELL | HOLD | WAIT
    reason: str


def current_evidence() -> dict:
    """Backtest results, or {} if missing or stale (which blocks every BUY and SELL)."""
    res = load_results()
    try:
        age = datetime.datetime.now() - datetime.datetime.fromisoformat(res["generated"])
    except (KeyError, ValueError):
        return {}
    return res if age.days <= _MAX_RESULT_AGE_DAYS else {}


def rule_evidence(evidence: dict, rule: str) -> str:
    return evidence.get("rules", {}).get(rule, {}).get("evidence", "unavailable")


def recommend(result, active_exits: list[str], evidence: dict) -> Recommendation:
    """Label for one ticker. active_exits only applies to holdings."""
    t, holding = result.ticker, result.is_holding
    risk = evidence.get("exit_risk_by_ticker", {}).get(t, {})
    notes = []

    signal_rule = f"{result.signal_type}_{result.confidence}" if result.confidence == "High" else None
    signal_proven = bool(signal_rule) and rule_evidence(evidence, signal_rule) == "supported"
    if signal_rule:
        notes.append(f"High {result.signal_type} signal: "
                     f"{_EVIDENCE_WORDS.get(rule_evidence(evidence, signal_rule), 'no evidence available')}")

    protective = []
    if holding:
        for rule in active_exits:
            if risk.get(rule, {}).get("protects"):
                protective.append(rule)
                notes.append(f"Exit rule ON: {EXIT_RULES[rule]} (passed the protection test for {t})")
            elif rule not in risk:
                notes.append(f"Exit rule ON: {EXIT_RULES[rule]} (not tested for {t}, so no SELL)")
            else:
                notes.append(f"Exit rule ON: {EXIT_RULES[rule]} (failed the protection test for {t}, so no SELL)")

    if holding and (protective or (signal_proven and result.signal_type == "bearish")):
        action = "SELL"
    elif signal_proven and result.signal_type == "bullish":
        action = "BUY"
    else:
        action = "HOLD" if holding else "WAIT"
    return Recommendation(t, holding, action, "; ".join(notes) or "No rule triggered")


def recommend_all(results: list) -> tuple[list[Recommendation], dict[str, list[str]]]:
    """Labels for every ticker, plus the exit rules on for each holding."""
    evidence = current_evidence()
    recs, active_by_ticker = [], {}
    for r in results:
        active = []
        if r.is_holding:
            try:
                active = active_exit_rules(r.ticker)[0]
            except Exception as e:
                log.warning("Exit rules unavailable for %s: %s", r.ticker, e)
        active_by_ticker[r.ticker] = active
        recs.append(recommend(r, active, evidence))
    return recs, active_by_ticker


def active_exit_rules(ticker: str) -> tuple[list[str], list[str], object, float | None, dict]:
    """(rules on now, rules that turned on at the latest close, latest row's date, latest close,
    the date each rule now on first turned on)."""
    df = fetch_daily(ticker, period="2y")
    if df is None or len(df) < 60:
        return [], [], None, None, {}
    states = exit_states(df)
    fired = exit_fired(states)
    on_now = [r for r in EXIT_RULES if states[r].iloc[-1]]
    return (
        on_now,
        [r for r in EXIT_RULES if fired[r].iloc[-1]],
        df.index[-1].date(),
        float(df["close"].iloc[-1]),
        {r: _on_since(states[r]) for r in on_now},
    )


def _on_since(state) -> object | None:
    """The date this rule's current run of ON days started, or None if it is not on now."""
    if not bool(state.iloc[-1]):
        return None
    off = state[~state]
    if off.empty:
        return state.index[0].date()
    return state.index[state.index.get_loc(off.index[-1]) + 1].date()


def _trade_off_html(ticker: str, rule: str, evidence: dict) -> str:
    risk = evidence.get("exit_risk_by_ticker", {}).get(ticker, {}).get(rule)
    if not risk:
        return '<div class="row">No backtest available for this rule on this ticker.</div>'
    verdict = "passed" if risk["protects"] else "did not pass"
    return (
        f'<div class="row"><strong>{html.escape(EXIT_RULES[rule])}</strong></div>'
        f'<table><tr><th></th><th>Per year</th><th>Worst drop</th></tr>'
        f'<tr><td>Simply holding</td><td>{risk["hold_annual_pct"]:+.1f}%</td><td>-{risk["hold_worst_drop_pct"]:.1f}%</td></tr>'
        f'<tr><td>Following this rule</td><td>{risk["rule_annual_pct"]:+.1f}%</td><td>-{risk["rule_worst_drop_pct"]:.1f}%</td></tr></table>'
        f'<div class="row" style="font-size:12px;color:#475569">{risk["years"]} years tested, {risk["exits"]} exits, '
        f'out of the market {risk["pct_time_out"]:.0f}% of the time. It {verdict} the protection test '
        f'(worst drop cut by 25%+, at most 1 point a year given up, 5+ years of data). '
        f'Excludes taxes and trading costs.</div>'
    )


def _headlines_html(ticker: str) -> str:
    items = fetch_headlines(ticker)
    if not items:
        if headlines_unavailable(ticker):
            return (f'<div class="box"><h2>{html.escape(ticker)} headlines</h2><div class="row">'
                    "Google News did not answer, so there are none here. Nothing was read and found "
                    "quiet — this is a gap.</div></div>")
        return ""
    rows = "".join(
        f'<div class="row" style="font-size:13px">{i["date"]} · '
        f'<a href="{html.escape(i["link"], quote=True)}">{html.escape(i["title"])}</a></div>'
        for i in items
    )
    return f'<div class="box"><h2>{html.escape(ticker)} headlines (context only, unverified)</h2>{rows}</div>'


def signal_evidence_html(result, evidence: dict | None = None) -> str:
    """Evidence box for a High signal alert: what this kind of signal has actually done."""
    evidence = current_evidence() if evidence is None else evidence
    rule = f"{result.signal_type}_{result.confidence}"
    info = evidence.get("rules", {}).get(rule)
    if not info:
        text = "No current backtest evidence for this signal, so it cannot produce a BUY or SELL label."
    else:
        text = (f"This signal fired {info['n']} time(s) in the past 10 years across your watchlist: "
                f"{_EVIDENCE_WORDS.get(info['evidence'], info['evidence'])}. Treat it as a fact to review, "
                f"not a proven edge.") if info["evidence"] != "supported" else (
                f"This signal fired {info['n']} times in the past 10 years and passed the backtest.")
    label = recommend(result, [], evidence).action
    return (f'<div class="box"><h2>Rule output: {label}</h2><div class="row">{html.escape(text)}</div></div>'
            + _headlines_html(result.ticker))


def check_exit_rules() -> list[dict]:
    """Holdings that need an exit-rule alert, for either of two reasons.

    The rule turned on at the latest close, or a rule that was already on now passes the protection
    test and the owner has never been told. The backtest refreshes monthly, so a rule's verdict can
    change weeks after the rule itself turned on. Without the second trigger that change is never
    alerted and only shows up as a SELL label in the Sunday table (GLD, Sep-Dec 2026).
    """
    alerts = []
    evidence = current_evidence()
    for ticker in HOLDING_TICKERS:
        try:
            on_now, fired, day, price, on_since = active_exit_rules(ticker)
            for rule in on_now:
                keys, reason = _exit_alert_due(ticker, rule, rule in fired, str(day), evidence)
                if not keys:
                    continue
                alerts.append({"ticker": ticker, "rule": rule, "keys": keys, "reason": reason,
                               "day": str(day), "price": price,
                               "currency": "CAD" if ticker.endswith(".TO") else "USD",
                               "body_html": exit_alert_body(ticker, rule, evidence, on_since.get(rule))})
        except Exception as e:
            log.exception("Exit check failed for %s: %s", ticker, e)
    return alerts


def _exit_alert_due(ticker: str, rule: str, fired: bool, day: str, evidence: dict) -> tuple[dict, str]:
    """(state keys to write once the alert is queued, why it fired). No keys means nothing new to say.

    Each reason is recorded separately, so a rule that turns on today as a HOLD still alerts later if
    a backtest refresh turns it into a SELL.
    """
    turned_on_key = f"exit_alert:{ticker}:{rule}"
    said_sell_key = f"exit_sell:{ticker}:{rule}"
    protects = bool(evidence.get("exit_risk_by_ticker", {}).get(ticker, {}).get(rule, {}).get("protects"))
    new_turn_on = fired and state_get(turned_on_key) != day
    new_sell = protects and not state_get(said_sell_key)
    if not (new_turn_on or new_sell):
        return {}, ""
    keys = {said_sell_key: day} if protects else {}
    if new_turn_on:
        keys[turned_on_key] = day
    return keys, "turned_on" if new_turn_on else "now_protects"


def exit_alert_body(ticker: str, rule: str, evidence: dict, on_since: object | None = None) -> str:
    risk = evidence.get("exit_risk_by_ticker", {}).get(ticker, {}).get(rule)
    label = "SELL" if risk and risk["protects"] else "HOLD"
    since = f'<div class="row">This rule has been on since {on_since:%b %-d, %Y}.</div>' if on_since else ""
    return (f'<div class="box"><h2>Rule output: {label}</h2>{since}{position_line(ticker)}'
            f'{_trade_off_html(ticker, rule, evidence)}</div>'
            + _headlines_html(ticker))


def mark_exit_alerted(alert: dict) -> None:
    for key, value in alert["keys"].items():
        state_set(key, value)


def _news_key(item: dict) -> str:
    return f'{item["ticker"]}:{item["title"].lower()[:120]}'


def check_material_news(today: datetime.date | None = None) -> tuple[list[dict], list[dict], str]:
    """(headlines to show, all newly matched, AI summary). Holdings first, capped per ticker.

    AI can only narrow the keyword matches. If it fails, the keyword results go out unchanged.
    """
    today = today or datetime.date.today()
    since = (today - datetime.timedelta(days=1)).isoformat()
    seen = set(state_get(_NEWS_SEEN_KEY) or [])
    found = []
    for ticker in TICKERS:
        for item in fetch_headlines(ticker, limit=100):
            candidate = {**item, "ticker": ticker, "is_holding": ticker in HOLDING_TICKERS}
            if item["date"] >= since and is_material(ticker, item["title"]) and _news_key(candidate) not in seen:
                found.append(candidate)
    found.sort(key=lambda x: (not x["is_holding"], -x["_sort"]))
    kept, summary = found, ""
    triage = ai_engine.triage_headlines(found[:_MAX_NEWS_TRIAGE]) if found else None
    if triage is not None:
        kept, summary = triage
        log.info("News triage kept %d of %d matched headlines", len(kept), len(found))
    shown, per_ticker = [], {}
    for item in kept:
        per_ticker[item["ticker"]] = per_ticker.get(item["ticker"], 0) + 1
        if per_ticker[item["ticker"]] <= _MAX_NEWS_PER_TICKER and len(shown) < _MAX_NEWS_ITEMS:
            shown.append(item)
    return shown, found, summary


def mark_news_seen(items: list[dict]) -> None:
    seen = (state_get(_NEWS_SEEN_KEY) or []) + [_news_key(i) for i in items]
    state_set(_NEWS_SEEN_KEY, seen[-_NEWS_SEEN_LIMIT:])


def weekly_brief(results: list) -> dict:
    """Everything the Sunday email adds: labels, evidence, calendar, overlap, headlines."""
    evidence = current_evidence()
    recs, active_by_ticker = [], {}
    for r in results:
        active = []
        if r.is_holding:
            try:
                active = active_exit_rules(r.ticker)[0]
            except Exception as e:
                log.warning("Exit rules unavailable for %s: %s", r.ticker, e)
        active_by_ticker[r.ticker] = active
        recs.append(recommend(r, active, evidence))

    rows = "".join(
        f'<tr><td><strong>{html.escape(x.ticker)}{"*" if x.is_holding else ""}</strong></td>'
        f'<td><strong>{x.action}</strong></td><td style="font-size:12px">{html.escape(x.reason)}</td></tr>'
        for x in recs
    )
    labels_html = (
        '<div class="box"><h2>This week\'s rule output (* = holding)</h2>'
        f'<table><tr><th>Ticker</th><th>Label</th><th>Why</th></tr>{rows}</table>'
        '<div class="row" style="font-size:12px;color:#475569">BUY or SELL appears only when a triggered rule '
        'passed the backtest. Otherwise HOLD (holdings) or WAIT (watchlist).</div></div>'
    )

    if evidence:
        ev_rows = "".join(
            f'<tr><td style="font-size:12px">{html.escape(EXIT_RULES.get(k, k.replace("_", " ")))}</td><td>{v["n"]}</td>'
            f'<td>{_primary_cell(v)}</td>'
            f'<td style="font-size:12px">{html.escape(_EVIDENCE_WORDS.get(v["evidence"], v["evidence"]))}</td></tr>'
            for k, v in evidence["rules"].items()
        )
        evidence_html = (
            f'<div class="box"><h2>Do the rules work? Backtest {evidence["period"][0]} to {evidence["period"][1]}</h2>'
            f'<table><tr><th>Rule</th><th>Events</th><th>vs normal, ~2 months</th><th>Verdict</th></tr>{ev_rows}</table>'
            '<div class="row" style="font-size:12px;color:#475569">"vs normal" compares returns after the rule fired '
            "with that stock's usual return. Uses today's watchlist, so past winners flatter the raw returns. "
            'Excludes taxes and costs. Past results do not predict future results.</div></div>'
        )
    else:
        evidence_html = ('<div class="box"><h2>Evidence</h2><div class="row">Backtest results are missing or out of date, '
                         'so no BUY or SELL labels can be issued.</div></div>')

    context_html = _calendar_html(results)
    news_html, headlines = "", []
    for ticker in HOLDING_TICKERS:
        news_html += _headlines_html(ticker)
        headlines += [f"{ticker}: {i['title']}" for i in fetch_headlines(ticker)]

    facts = "\n".join(f"{x.ticker}: {x.action} — {x.reason}" for x in recs)
    return {
        "html": (
            plain_html(results, recs, active_by_ticker, positions(), evidence)
            + context_html
            + '<h1 style="margin-top:22px">The details</h1>'
            + '<div class="row" style="font-size:12px;color:#475569">Optional reading, for reference.</div>'
            + labels_html + portfolio_html() + evidence_html + news_html
        ),
        "facts": facts,
        "headlines": "\n".join(headlines),
        "recommendations": recs,
    }


def _primary_cell(rule: dict) -> str:
    stats = rule["horizons"].get(str(PRIMARY_HORIZON))
    return "—" if not stats else f'{stats["vs_own_normal_pct"]:+.1f}%'


def _calendar_html(results: list) -> str:
    today = datetime.date.today()
    lines = []
    fomc = next_fomc(today)
    if fomc:
        lines.append(f"US interest rate decision: {fomc:%b %-d, %Y}")
    cpi = next_cpi(today)
    if cpi:
        lines.append(f"US inflation report: {cpi:%b %-d, %Y}")

    earnings = {r.ticker: r.earnings_date for r in results if getattr(r, "earnings_date", None)}
    overlap = []
    etfs = {}
    for t in HOLDING_TICKERS:
        held = top_holdings(t)
        if held:
            etfs[t] = held
            inside = [f"{k} {v * 100:.1f}%" for k, v in held.items() if k in TICKERS]
            if inside:
                overlap.append(f"Your {NAMES.get(t, t)} already owns these stocks from your list: {', '.join(inside)} of the fund")
    wanted = set(TICKERS) | {k for held in etfs.values() for k in held}
    for t in sorted(wanted - set(earnings)):
        d = fetch_earnings_date(t)
        if d:
            earnings[t] = d
        time.sleep(0.2)
    soon = sorted((d, t) for t, d in earnings.items()
                  if 0 <= (d - today).days <= _EARNINGS_WINDOW_DAYS)
    if soon:
        lines.append("Company results in the next 3 weeks (prices can jump either way): " + ", ".join(f"{NAMES.get(t, t)} {d:%b %-d}" for d, t in soon))
    lines += overlap
    if not lines:
        return ""
    rows = "".join(f'<div class="row" style="font-size:13px">{html.escape(x)}</div>' for x in lines)
    return f'<div class="box"><h2>Dates and overlap to know</h2>{rows}</div>'

