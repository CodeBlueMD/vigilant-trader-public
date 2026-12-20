"""Central configuration for VigilantTrader — Positional Edition."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent
load_dotenv(PROJECT_ROOT / ".env")


def _split_csv(value: str) -> list[str]:
    return [item.strip() for item in (value or "").split(",") if item.strip()]


# --- Watchlist ---
# Set both in .env. These defaults are only so the app starts before you configure it.
HOLDING_TICKERS: list[str] = _split_csv(
    os.getenv("HOLDING_TICKERS", "SPY")
)
WATCHLIST_TICKERS: list[str] = _split_csv(
    os.getenv("WATCHLIST_TICKERS", "SPY,QQQ")
)
TICKERS: list[str] = HOLDING_TICKERS + [
    t for t in WATCHLIST_TICKERS if t not in HOLDING_TICKERS
]

# --- Portfolio context ---
AVAILABLE_CAPITAL_USD: float = float(os.getenv("AVAILABLE_CAPITAL_USD", "0"))
try:
    PORTFOLIO_HOLDINGS: dict = json.loads(os.getenv("PORTFOLIO_HOLDINGS_JSON", "{}"))
except Exception:
    PORTFOLIO_HOLDINGS = {}

# Your yearly gain goal, shown next to each holding's progress. A goal only: no rule aims for it.
_goal = os.getenv("YEARLY_GAIN_GOAL_PCT", "20").strip()
YEARLY_GAIN_GOAL_PCT: float | None = float(_goal) if _goal else None

# Your own all-in rate on a realized gain, e.g. 25. Blank means no tax estimate is shown.
_tax_rate = os.getenv("CAPITAL_GAINS_TAX_RATE_PCT", "").strip()
CAPITAL_GAINS_TAX_RATE_PCT: float | None = float(_tax_rate) if _tax_rate else None

# --- Email (single recipient) ---
SMTP_HOST: str = os.getenv("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT: int = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER: str = os.getenv("SMTP_USER", "")
SMTP_PASSWORD: str = os.getenv("SMTP_PASSWORD", "")
ALERT_RECIPIENT: str = os.getenv("ALERT_RECIPIENT", "")

# --- SEC filings (company results) ---
# Contact address the SEC asks for in the User-Agent. Sent only to sec.gov; never logged. Blank = feature off.
SEC_CONTACT_EMAIL: str = os.getenv("SEC_CONTACT_EMAIL", "").strip()

# --- AI backends ---
AI_TIMEOUT_SECONDS: int = 30
# Claude Code on this Mac, using your Claude plan's login. Blank path disables it.
CLAUDE_CLI_PATH: str = os.getenv("CLAUDE_CLI_PATH", str(Path.home() / ".local/bin/claude")).strip()
CLAUDE_CLI_MODEL: str = os.getenv("CLAUDE_CLI_MODEL", "sonnet")

# --- Holdings drawdown protection ---
# How far a holding must fall, in ATR(50), before a drawdown alert fires. Tune per ticker:
# a volatile holding needs a wider threshold or it will cry wolf. Anything not listed uses 2.0.
HOLDING_ATR_MULTIPLIERS: dict = {
    # "BTC-USD": 3.0,   # crypto — wider, to filter normal volatility
    # "QQQ":     2.0,   # broad equity ETF — standard
    # "GLD":     1.5,   # gold — tighter, large moves are significant
}

# --- Schedule (US/Eastern) ---
TIMEZONE: str = os.getenv("TIMEZONE", "America/Toronto")
ANALYSIS_HOUR: int = int(os.getenv("ANALYSIS_HOUR", "16"))
ANALYSIS_MINUTE: int = int(os.getenv("ANALYSIS_MINUTE", "15"))

# --- Storage ---
DB_PATH: str = os.getenv("DB_PATH", str(PROJECT_ROOT / "vigilant.db"))
LOG_FILE: str = os.getenv("LOG_FILE", str(PROJECT_ROOT / "vigilant.log"))

if not os.path.isabs(DB_PATH):
    DB_PATH = str(PROJECT_ROOT / DB_PATH)
if not os.path.isabs(LOG_FILE):
    LOG_FILE = str(PROJECT_ROOT / LOG_FILE)

AI_DISCLAIMER: str = (
    "AI analysis is advisory only and is NOT financial advice. "
    "Always do your own research before making any investment decision."
)


def setup_logging() -> logging.Logger:
    logger = logging.getLogger("vigilant")
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    fmt = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    fh = logging.FileHandler(LOG_FILE)
    fh.setFormatter(fmt)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    logger.addHandler(fh)
    logger.addHandler(sh)
    return logger


log = setup_logging()


def email_configured() -> bool:
    return bool(SMTP_USER and SMTP_PASSWORD and ALERT_RECIPIENT)
