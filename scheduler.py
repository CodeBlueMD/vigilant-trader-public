"""APScheduler wiring for VigilantTrader positional edition.

Schedule:
  Weekdays 4:15 PM ET  — positional analysis + alerts on confirmed signals
  Daily    5:00 AM ET  — evaluate open signal outcomes (30d/60d)
  Sunday   8:00 AM ET  — weekly summary + monthly report (first Sunday only)
"""
from __future__ import annotations

import datetime
import subprocess
import sys
import threading
import time

import pytz
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from accuracy_tracker import evaluate_open_signals, log_signal, update_spy_comparisons
from config import ANALYSIS_HOUR, ANALYSIS_MINUTE, HOLDING_TICKERS, PROJECT_ROOT, TICKERS, TIMEZONE, log
from data_fetcher import fetch_daily
from database import has_recent_signal, state_get, state_set
from drawdown_monitor import check_holdings_drawdown
from earnings_reports import run_earnings_reports
from email_system import save_status, send_daily_email, send_drawdown_alert, send_exit_alert, send_health_alert, send_news_alert, send_positional_alert
from monthly_report import run_monthly_report
from news_scores import evaluate_scores, run_scoring
from positional_analyst import run_analysis_cycle
from plain_summary import move_lines
from recommendations import check_exit_rules, check_material_news, mark_exit_alerted, mark_news_seen, signal_evidence_html
from trade_journal import evaluate_trades, update_journal
from weekly_summary import run_weekly_summary

_COOLDOWN_DAYS = 30        # re-alert a still-active signal after this long
_CLEAR_GAP_DAYS = 5        # not seen for this long (covers weekends/holidays) = signal cleared

_LAST_ANALYSIS_KEY = "last_analysis_date"

_lock = threading.Lock()
_scheduler: BackgroundScheduler | None = None
_started = False


def _check_analysis_ran(today: datetime.date | None = None) -> None:
    """Add a warning to the next email if the last weekday's analysis never finished, so a missed run can't look like a quiet day."""
    today = today or datetime.datetime.now(pytz.timezone(TIMEZONE)).date()
    expected = today - datetime.timedelta(days=1)
    while expected.weekday() >= 5:
        expected -= datetime.timedelta(days=1)
    last = state_get(_LAST_ANALYSIS_KEY)
    if not last or last < expected.isoformat():
        send_health_alert(f"{expected.strftime('%A')}'s market analysis didn't finish, so alerts may be missing. "
                          "The Mac may have been off, asleep or offline at 4:15 PM.")


def _run_daily_email() -> None:
    try:
        _check_analysis_ran()
    except Exception as e:
        log.warning("Analysis check failed: %s", type(e).__name__)
    send_daily_email()


def _alert_once(result) -> None:
    """Email a High signal once, not every weekday it stays valid.

    Re-alerts if the direction changes, the signal disappeared for a few days, or 30 days pass.
    The alert is only recorded after the email succeeds, so a failed send retries next run.
    """
    key = f"alert_cooldown:{result.ticker}"
    prev = state_get(key) or {}
    now = time.time()
    still_active = (
        prev.get("direction") == result.signal_type
        and now - prev.get("seen_ts", 0) < _CLEAR_GAP_DAYS * 86400
        and now - prev.get("alert_ts", 0) < _COOLDOWN_DAYS * 86400
    )
    if still_active:
        state_set(key, {**prev, "seen_ts": now})
        log.info("Alert for %s %s suppressed — already alerted, signal still active", result.ticker, result.signal_type)
    elif send_positional_alert(result, signal_evidence_html(result)):
        state_set(key, {"direction": result.signal_type, "seen_ts": now, "alert_ts": now})


def _run_analysis() -> None:
    tz = pytz.timezone(TIMEZONE)
    if datetime.datetime.now(tz).weekday() >= 5:  # 5=Sat, 6=Sun
        log.info("Skipping analysis — weekend (APScheduler guard).")
        return
    if not _lock.acquire(blocking=False):
        log.info("Analysis already running — skipped.")
        return
    try:
        results = run_analysis_cycle()
        bad = [r.ticker for r in results if r.not_confirmed_reason.startswith("Data error")]
        if len(results) < len(TICKERS) or len(bad) >= len(TICKERS) / 2:
            send_health_alert(
                f"Analysis ran but data was missing: {len(results)}/{len(TICKERS)} tickers analysed, "
                f"{len(bad)} with data errors ({', '.join(bad) or 'none'})."
            )
        for result in results:
            if not result.signal_type:
                continue
            if result.confidence != "High":
                continue
            # Track each idea once per 30 days so repeat daily signals don't inflate accuracy stats
            if not has_recent_signal(result.ticker, result.signal_type):
                log_signal(
                    ticker=result.ticker,
                    signal_type=result.signal_type,
                    confidence=result.confidence or "High",
                    entry_price=result.price or 0,
                    gates=result.gates,
                    atr_stop=result.atr_stop,
                    suggested_position_usd=result.suggested_position_usd,
                    ai_narrative="",
                    entry_range_high=result.entry_high,
                    entry_range_low=result.entry_low,
                    volatility_tier=result.volatility_tier,
                )
            _alert_once(result)
        _run_drawdown_check()
        _run_exit_check()
        day = datetime.datetime.now(tz).date().isoformat()
        try:
            # Only holdings that had a bigger day than usual; none means this alone sends no email
            save_status(day, move_lines(HOLDING_TICKERS, fetch_daily, datetime.date.fromisoformat(day)))
        except Exception as e:
            log.warning("Holdings move check unavailable: %s", type(e).__name__)
        state_set(_LAST_ANALYSIS_KEY, day)
    except Exception as e:
        log.exception("Analysis cycle failed: %s", e)
        send_health_alert(f"The daily analysis run crashed: {type(e).__name__}: {e}")
    finally:
        _lock.release()


def _run_evaluations() -> None:
    try:
        n = evaluate_open_signals()
        if n:
            log.info("Evaluated %d open signal(s)", n)
        n = update_spy_comparisons()
        if n:
            log.info("Stored %d SPY comparison(s)", n)
    except Exception as e:
        log.exception("Signal evaluation failed: %s", e)
    for name, evaluate in (("News score", evaluate_scores), ("Trade", evaluate_trades)):
        try:
            n = evaluate()
            if n:
                log.info("%s evaluations updated: %d", name, n)
        except Exception as e:
            log.warning("%s evaluation failed: %s", name, type(e).__name__)


def _run_drawdown_check(tickers: list[str] | None = None) -> None:
    tz = pytz.timezone(TIMEZONE)
    if datetime.datetime.now(tz).weekday() >= 5:
        return
    try:
        alerts = check_holdings_drawdown(tickers)
        for alert in alerts:
            send_drawdown_alert(alert)
    except Exception as e:
        log.exception("Drawdown check failed: %s", e)


def _run_exit_check() -> None:
    try:
        for alert in check_exit_rules():
            if send_exit_alert(alert["ticker"], alert["price"], alert["currency"], alert["body_html"],
                               alert["reason"]):
                mark_exit_alerted(alert)
    except Exception as e:
        log.exception("Exit rule check failed: %s", e)


def _run_news_check() -> None:
    try:
        shown, matched, summary = check_material_news()
        # Marks every match as seen, so headlines cut by AI or the per-ticker cap don't return tomorrow
        if shown:
            if send_news_alert(shown, summary):
                mark_news_seen(matched)
        elif matched:
            mark_news_seen(matched)
    except Exception as e:
        log.exception("News check failed: %s", e)


def _run_ibit_monday() -> None:
    if "IBIT" in HOLDING_TICKERS:
        _run_drawdown_check(["IBIT"])


def _refresh_backtest() -> None:
    """Separate process so the heavy replay can't disturb the scheduler. Old results stay on failure."""
    try:
        subprocess.run(
            [sys.executable, "-W", "ignore", str(PROJECT_ROOT / "backtest.py")],
            cwd=PROJECT_ROOT, timeout=900, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except Exception as e:
        log.exception("Backtest refresh failed: %s", e)
        send_health_alert(f"Monthly backtest refresh failed: {type(e).__name__}. Older results are still in use until they expire.")


def _run_sunday() -> None:
    try:
        _check_analysis_ran()
        first_sunday = datetime.date.today().day <= 7
        if first_sunday:
            _refresh_backtest()
        if first_sunday:
            run_monthly_report()  # A line in the weekly email, so it must be queued first
        run_weekly_summary()
    except Exception as e:
        log.exception("Sunday emails failed: %s", e)
        send_health_alert(f"The Sunday summary failed: {type(e).__name__}: {e}")


def start_scheduler(run_initial: bool = False) -> BackgroundScheduler:
    global _scheduler, _started
    if _started and _scheduler:
        return _scheduler

    tz = pytz.timezone(TIMEZONE)
    # This runs on a laptop: if it was asleep at job time, run on wake instead of skipping (default grace is 1s)
    sched = BackgroundScheduler(timezone=tz, job_defaults={"misfire_grace_time": 6 * 3600, "coalesce": True})

    sched.add_job(
        _run_analysis,
        CronTrigger(day_of_week="mon-fri", hour=ANALYSIS_HOUR, minute=ANALYSIS_MINUTE, timezone=tz),
        id="analysis_cycle", replace_existing=True, max_instances=1, coalesce=True,
    )
    sched.add_job(
        _run_evaluations,
        CronTrigger(hour=5, minute=0, timezone=tz),
        id="evaluations", replace_existing=True,
    )
    sched.add_job(
        _run_news_check,
        CronTrigger(hour=7, minute=30, timezone=tz),
        id="news_check", replace_existing=True,
    )
    sched.add_job(
        run_scoring,
        CronTrigger(hour=7, minute=45, timezone=tz),
        id="news_scores", replace_existing=True,
    )
    sched.add_job(
        update_journal,
        CronTrigger(day_of_week="mon-fri", hour=16, minute=5, timezone=tz),
        id="trade_journal", replace_existing=True,
    )
    sched.add_job(
        run_earnings_reports,
        CronTrigger(day_of_week="mon-fri", hour=6, minute=30, timezone=tz),
        id="earnings_reports", replace_existing=True, misfire_grace_time=6 * 3600, coalesce=True,
    )
    sched.add_job(
        _run_daily_email,
        CronTrigger(day_of_week="mon-fri", hour=8, minute=0, timezone=tz),
        id="daily_email", replace_existing=True,
    )
    sched.add_job(
        _run_sunday,
        CronTrigger(day_of_week="sun", hour=8, minute=0, timezone=tz),
        id="sunday_emails", replace_existing=True,
    )
    sched.add_job(
        _run_ibit_monday,
        CronTrigger(day_of_week="mon", hour=8, minute=0, timezone=tz),
        id="ibit_monday_check", replace_existing=True,
    )

    sched.start()
    _scheduler = sched
    _started = True
    log.info(
        "Scheduler started — analysis weekdays %02d:%02d, drawdown check same time, evals 05:00, news 07:30, news scores 07:45, trade journal weekdays 16:05, company results weekdays 06:30, daily email weekdays 08:00, Sunday 08:00, IBIT Monday 08:00 (%s)",
        ANALYSIS_HOUR, ANALYSIS_MINUTE, TIMEZONE,
    )

    if run_initial:
        threading.Thread(target=_run_analysis, daemon=True).start()

    return sched


if __name__ == "__main__":
    start_scheduler(run_initial=True)
    try:
        while True:
            time.sleep(60)
    except (KeyboardInterrupt, SystemExit):
        if _scheduler:
            _scheduler.shutdown()
