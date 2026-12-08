from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Tuple

import requests

from src.data.models import NewsEvent
from src.data.storage import SQLiteStorage

logger = logging.getLogger(__name__)

# Standard public weekly calendar mirror (optional online enrichment; safe offline fallback)
FOREX_FACTORY_WEEK_JSON = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"


@dataclass(frozen=True)
class NewsGuardStatus:
    is_caution: bool
    level: str  # "BLOCKED_NEWS_WINDOW" | "UPCOMING_HIGH_IMPACT" | "CLEAR"
    active_event: Optional[NewsEvent]
    minutes_to_event: Optional[float]
    message: str


CPI_CHECKLIST: List[str] = [
    "Bandingkan Core CPI (m/m & y/y) vs Forecast — Core CPI biasanya lebih menentukan arah The Fed dibanding Headline.",
    "Cek US02Y & US10Y Yield + DXY sebagai konfirmasi arah USD dan tekanan terhadap XAUUSD/USDJPY.",
    "Pantau US Oil (WTI) sebagai leading pressure untuk Headline CPI dan US500/US100 untuk sentimen Risk-On/Risk-Off.",
    "Hindari entry market 15-30 menit sebelum & 5-15 menit sesudah rilis saat spread melebar; tunggu M5/M15 close & retest FVG/OB.",
]


def _symbol_currencies(symbol: str) -> List[str]:
    upper = symbol.upper().strip()
    if len(upper) >= 6:
        base = upper[:3]
        quote = upper[3:6]
        if base == "XAU" or base == "XAG":
            return ["USD"]
        return [base, quote]
    return ["USD"]


def fetch_public_weekly_calendar(timeout: int = 8) -> Tuple[List[NewsEvent], Optional[str]]:
    """Optional fetch of current week's economic calendar (USD/EUR/GBP/JPY High/Medium impact)."""
    try:
        resp = requests.get(FOREX_FACTORY_WEEK_JSON, timeout=timeout)
        resp.raise_for_status()
        payload = resp.json()
        events: List[NewsEvent] = []
        for idx, item in enumerate(payload):
            country = str(item.get("country", "")).upper()
            impact = str(item.get("impact", "")).upper()
            if country not in ("USD", "EUR", "GBP", "JPY"):
                continue
            if impact not in ("HIGH", "MEDIUM"):
                continue
            raw_date = str(item.get("date", "")).strip()
            if not raw_date:
                continue
            dt = datetime.fromisoformat(raw_date)
            dt_utc = dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
            title = str(item.get("title", "Macro Event"))
            event_id = f"ff_{country}_{int(dt_utc.timestamp())}_{idx}"
            events.append(
                NewsEvent(
                    event_id=event_id,
                    title=title,
                    currency=country,
                    impact=impact,
                    time_utc=dt_utc,
                    forecast=str(item.get("forecast", "")),
                    previous=str(item.get("previous", "")),
                    actual=str(item.get("actual", "")),
                    source="faireconomy",
                )
            )
        events.sort(key=lambda e: e.time_utc)
        return events, None
    except Exception as exc:
        logger.info("Economic calendar online fetch skipped/failed: %s", exc)
        return [], f"Kalender online tidak terjangkau ({exc}). Gunakan jadwal manual/lokal."


def load_saved_events(storage: SQLiteStorage) -> List[NewsEvent]:
    rows = storage.list_custom_news_events()
    events: List[NewsEvent] = []
    for row in rows:
        dt = datetime.fromisoformat(row["time_utc"])
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = dt.astimezone(timezone.utc)
        events.append(
            NewsEvent(
                event_id=row["event_id"],
                title=row["title"],
                currency=row["currency"],
                impact=row["impact"],
                time_utc=dt,
                forecast=row.get("forecast", ""),
                previous=row.get("previous", ""),
                actual=row.get("actual", ""),
                notes=row.get("notes", ""),
                source=row.get("source", "manual"),
            )
        )
    events.sort(key=lambda e: e.time_utc)
    return events


def save_news_event(storage: SQLiteStorage, event: NewsEvent) -> None:
    storage.upsert_news_event(
        {
            "event_id": event.event_id,
            "title": event.title,
            "currency": event.currency.upper(),
            "impact": event.impact.upper(),
            "time_utc": event.time_utc.astimezone(timezone.utc).isoformat(),
            "forecast": event.forecast,
            "previous": event.previous,
            "actual": event.actual,
            "notes": event.notes,
            "source": event.source,
        }
    )


def evaluate_news_window(
    now_utc: datetime,
    symbol: str,
    events: List[NewsEvent],
    pre_minutes: int = 30,
    post_minutes: int = 15,
    upcoming_warn_minutes: int = 120,
) -> NewsGuardStatus:
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    else:
        now_utc = now_utc.astimezone(timezone.utc)

    currencies = set(_symbol_currencies(symbol))
    relevant = [
        e for e in events if e.currency.upper() in currencies and e.impact.upper() == "HIGH"
    ]

    for ev in relevant:
        diff_min = (ev.time_utc - now_utc).total_seconds() / 60.0
        if -post_minutes <= diff_min <= pre_minutes:
            phase = f"dalam {diff_min:.0f} menit" if diff_min >= 0 else f"baru rilis {abs(diff_min):.0f} menit lalu"
            return NewsGuardStatus(
                is_caution=True,
                level="BLOCKED_NEWS_WINDOW",
                active_event=ev,
                minutes_to_event=round(diff_min, 1),
                message=f"PERINGATAN NEWS ({ev.currency}): {ev.title} ({phase}) — risiko spread melebar & spike!",
            )

    future_events = [e for e in relevant if e.time_utc > now_utc]
    if future_events:
        nxt = min(future_events, key=lambda e: e.time_utc)
        diff_min = (nxt.time_utc - now_utc).total_seconds() / 60.0
        if diff_min <= upcoming_warn_minutes:
            return NewsGuardStatus(
                is_caution=True,
                level="UPCOMING_HIGH_IMPACT",
                active_event=nxt,
                minutes_to_event=round(diff_min, 1),
                message=f"News High-Impact dekat ({nxt.currency}): {nxt.title} dalam {diff_min:.0f} menit.",
            )

    return NewsGuardStatus(
        is_caution=False,
        level="CLEAR",
        active_event=None,
        minutes_to_event=None,
        message="Tidak ada jendela High-Impact News aktif pada pasangan mata uang ini.",
    )
