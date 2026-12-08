from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")

DATA_DIR = PROJECT_ROOT / "data"
CACHE_DIR = DATA_DIR / "parquet_cache"
CSV_DIR = DATA_DIR / "csv"
DB_PATH = DATA_DIR / "forex_analyzer.sqlite"

DEFAULT_PAIRS: List[str] = ["EURUSD", "GBPUSD", "USDJPY", "XAUUSD"]
DEFAULT_TIMEFRAMES: List[str] = ["M1", "M5", "M15", "H1"]

TIMEFRAME_SECONDS: Dict[str, int] = {
    "M1": 60,
    "M5": 300,
    "M15": 900,
    "H1": 3600,
    "H4": 14400,
    "D1": 86400,
}

TIMEZONE_LABELS: Dict[str, str] = {
    "WITA (UTC+8)": "Asia/Makassar",
    "WIB (UTC+7)": "Asia/Jakarta",
    "UTC (UTC+0)": "UTC",
    "Jam Server MT5": "MT5_SERVER",
}

SYMBOL_ALIASES: Dict[str, List[str]] = {
    "EURUSD": ["EURUSD"],
    "GBPUSD": ["GBPUSD"],
    "USDJPY": ["USDJPY"],
    "XAUUSD": ["XAUUSD", "GOLD"],
    "USOIL": ["USOUSD", "USOIL", "WTI", "XTIUSD", "CL-OIL", "CL"],
    "DXY": ["USDX", "DXY", "USDOLLAR", "DX"],
    "US10Y": ["US10Y", "TNX"],
    "US500": ["SP500", "US500", "SPX500"],
    "NAS100": ["NAS100", "USTEC", "US100", "NDX"],
    "XAGUSD": ["XAGUSD", "SILVER"],
}

YFINANCE_MAP: Dict[str, str] = {
    "EURUSD": "EURUSD=X",
    "GBPUSD": "GBPUSD=X",
    "USDJPY": "JPY=X",
    "XAUUSD": "GC=F",
    "USOIL": "CL=F",
    "DXY": "DX-Y.NYB",
    "US10Y": "^TNX",
    "US500": "^GSPC",
    "NAS100": "^IXIC",
    "XAGUSD": "SI=F",
}

INTERMARKET_PANEL_SYMBOLS: Dict[str, Dict[str, str]] = {
    "USOIL": {"label": "US Oil (WTI)", "role": "Tekanan energi & Headline CPI"},
    "DXY": {"label": "US Dollar Index (DXY)", "role": "Kekuatan murni USD"},
    "US10Y": {"label": "US 10Y Yield", "role": "Arah USDJPY & tekanan XAUUSD"},
    "US500": {"label": "S&P 500 (US500)", "role": "Sentimen Risk-On / Risk-Off"},
    "XAGUSD": {"label": "Silver (XAGUSD)", "role": "Konfirmasi & SMT Divergence Gold"},
}


@dataclass(frozen=True)
class AccountCostPreset:
    name: str
    commission_per_lot: float
    extra_slippage_pips: float
    description: str


ACCOUNT_PRESETS: Dict[str, AccountCostPreset] = {
    "Standard": AccountCostPreset(
        name="Standard",
        commission_per_lot=0.0,
        extra_slippage_pips=0.2,
        description="Akun Standard: $0 komisi, memakai spread historis penuh per bar MT5 + slippage ringan.",
    ),
    "ECN / Raw": AccountCostPreset(
        name="ECN / Raw",
        commission_per_lot=7.0,
        extra_slippage_pips=0.1,
        description="Akun ECN/Raw: spread tipis MT5 + komisi $7/lot round-turn + slippage minimal.",
    ),
}


@dataclass(frozen=True)
class DefaultInstrumentSpec:
    canonical: str
    digits: int
    point: float
    pip_size: float
    contract_size: float
    tick_size: float
    tick_value_usd: float
    default_spread_pips: float


DEFAULT_INSTRUMENT_SPECS: Dict[str, DefaultInstrumentSpec] = {
    "EURUSD": DefaultInstrumentSpec("EURUSD", 5, 0.00001, 0.0001, 100_000.0, 0.00001, 1.0, 1.2),
    "GBPUSD": DefaultInstrumentSpec("GBPUSD", 5, 0.00001, 0.0001, 100_000.0, 0.00001, 1.0, 1.5),
    "USDJPY": DefaultInstrumentSpec("USDJPY", 3, 0.001, 0.01, 100_000.0, 0.001, 0.67, 1.3),
    "XAUUSD": DefaultInstrumentSpec("XAUUSD", 2, 0.01, 0.10, 100.0, 0.01, 1.0, 2.5),
    "AUDUSD": DefaultInstrumentSpec("AUDUSD", 5, 0.00001, 0.0001, 100_000.0, 0.00001, 1.0, 1.4),
    "USDCAD": DefaultInstrumentSpec("USDCAD", 5, 0.00001, 0.0001, 100_000.0, 0.00001, 0.74, 1.6),
    "USDCHF": DefaultInstrumentSpec("USDCHF", 5, 0.00001, 0.0001, 100_000.0, 0.00001, 1.12, 1.5),
    "EURJPY": DefaultInstrumentSpec("EURJPY", 3, 0.001, 0.01, 100_000.0, 0.001, 0.67, 1.8),
    "GBPJPY": DefaultInstrumentSpec("GBPJPY", 3, 0.001, 0.01, 100_000.0, 0.001, 0.67, 2.4),
    "XAGUSD": DefaultInstrumentSpec("XAGUSD", 3, 0.001, 0.01, 5000.0, 0.001, 5.0, 2.5),
    "USOIL": DefaultInstrumentSpec("USOIL", 2, 0.01, 0.10, 1000.0, 0.01, 10.0, 3.0),
    "DXY": DefaultInstrumentSpec("DXY", 3, 0.001, 0.01, 1000.0, 0.001, 1.0, 2.0),
    "US10Y": DefaultInstrumentSpec("US10Y", 3, 0.001, 0.01, 1.0, 0.001, 1.0, 1.0),
    "US500": DefaultInstrumentSpec("US500", 2, 0.01, 1.0, 1.0, 0.01, 0.01, 0.5),
    "NAS100": DefaultInstrumentSpec("NAS100", 2, 0.01, 1.0, 1.0, 0.01, 0.01, 1.2),
}


@dataclass
class AppSettings:
    mt5_terminal_path: str = field(
        default_factory=lambda: os.getenv("MT5_TERMINAL_PATH", "").strip()
    )
    mt5_login: str = field(default_factory=lambda: os.getenv("MT5_LOGIN", "").strip())
    mt5_password: str = field(default_factory=lambda: os.getenv("MT5_PASSWORD", "").strip())
    mt5_server: str = field(default_factory=lambda: os.getenv("MT5_SERVER", "").strip())
    default_timezone: str = field(
        default_factory=lambda: os.getenv("DEFAULT_TIMEZONE", "Asia/Makassar").strip()
    )
    telegram_bot_token: str = field(
        default_factory=lambda: os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    )
    telegram_chat_id: str = field(
        default_factory=lambda: os.getenv("TELEGRAM_CHAT_ID", "").strip()
    )
    alert_cooldown_seconds: int = field(
        default_factory=lambda: int(os.getenv("ALERT_COOLDOWN_SECONDS", "300"))
    )

    def ensure_dirs(self) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        CSV_DIR.mkdir(parents=True, exist_ok=True)


def get_settings() -> AppSettings:
    settings = AppSettings()
    settings.ensure_dirs()
    return settings
