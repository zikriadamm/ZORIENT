from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, List
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from src.analysis.indicators import adx, atr, ema
from src.data.models import SymbolSpec

TZ_TOKYO = ZoneInfo("Asia/Tokyo")
TZ_LONDON = ZoneInfo("Europe/London")
TZ_NEW_YORK = ZoneInfo("America/New_York")


@dataclass(frozen=True)
class SessionStatus:
    time_utc: datetime
    active_sessions: List[str]
    primary_session: str
    liquidity_grade: str  # "HIGH" | "MEDIUM" | "LOW" | "ROLLOVER_CAUTION" | "WEEKEND_CLOSED"
    is_london_ny_overlap: bool
    is_rollover: bool


def classify_session(dt_utc: datetime) -> SessionStatus:
    if dt_utc.tzinfo is None:
        dt_utc = dt_utc.replace(tzinfo=timezone.utc)
    else:
        dt_utc = dt_utc.astimezone(timezone.utc)

    ny_dt = dt_utc.astimezone(TZ_NEW_YORK)
    lon_dt = dt_utc.astimezone(TZ_LONDON)
    tok_dt = dt_utc.astimezone(TZ_TOKYO)

    ny_wd = ny_dt.weekday()
    ny_hm = ny_dt.hour * 60 + ny_dt.minute
    if (ny_wd == 4 and ny_hm >= 17 * 60) or ny_wd == 5 or (ny_wd == 6 and ny_hm < 17 * 60):
        return SessionStatus(
            time_utc=dt_utc,
            active_sessions=["WEEKEND"],
            primary_session="WEEKEND_CLOSED",
            liquidity_grade="WEEKEND_CLOSED",
            is_london_ny_overlap=False,
            is_rollover=False,
        )

    is_rollover = 17 * 60 <= ny_hm < 18 * 60

    tok_hm = tok_dt.hour * 60 + tok_dt.minute
    lon_hm = lon_dt.hour * 60 + lon_dt.minute

    active: List[str] = []
    if 9 * 60 <= tok_hm < 18 * 60:
        active.append("ASIA")
    if 8 * 60 <= lon_hm < 16 * 60 + 30:
        active.append("LONDON")
    if 8 * 60 <= ny_hm < 17 * 60:
        active.append("NEW_YORK")

    is_overlap = "LONDON" in active and "NEW_YORK" in active

    if is_rollover:
        primary = "ROLLOVER"
        grade = "ROLLOVER_CAUTION"
    elif is_overlap:
        primary = "LONDON_NY_OVERLAP"
        grade = "HIGH"
    elif "LONDON" in active:
        primary = "LONDON"
        grade = "HIGH"
    elif "NEW_YORK" in active:
        primary = "NEW_YORK"
        grade = "HIGH"
    elif "ASIA" in active:
        primary = "ASIA"
        grade = "MEDIUM"
    else:
        primary = "OFF_PEAK"
        grade = "LOW"

    return SessionStatus(
        time_utc=dt_utc,
        active_sessions=active or ["OFF_PEAK"],
        primary_session=primary,
        liquidity_grade=grade,
        is_london_ny_overlap=is_overlap,
        is_rollover=is_rollover,
    )


def tag_sessions(df: pd.DataFrame) -> pd.Series:
    if df.empty:
        return pd.Series(dtype=str)
    idx_utc = df.index.tz_convert("UTC") if df.index.tz is not None else df.index.tz_localize("UTC")
    return pd.Series(
        [classify_session(ts.to_pydatetime()).primary_session for ts in idx_utc],
        index=df.index,
        name="session",
    )


def session_volatility_stats(df: pd.DataFrame, spec: SymbolSpec) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame()

    work = df.copy()
    work["session"] = tag_sessions(work)
    work["range_pips"] = (work["high"] - work["low"]) / spec.pip_size
    work["body_pips"] = (work["close"] - work["open"]).abs() / spec.pip_size
    if "spread_pips" not in work.columns:
        work["spread_pips"] = spec.spread_pips

    grouped = (
        work.groupby("session", sort=False)
        .agg(
            bars=("close", "count"),
            avg_range_pips=("range_pips", "mean"),
            max_range_pips=("range_pips", "max"),
            avg_body_pips=("body_pips", "mean"),
            avg_spread_pips=("spread_pips", "mean"),
            avg_volume=("volume", "mean"),
        )
        .reset_index()
    )
    order = ["ASIA", "LONDON", "LONDON_NY_OVERLAP", "NEW_YORK", "ROLLOVER", "OFF_PEAK", "WEEKEND_CLOSED"]
    grouped["_rank"] = grouped["session"].map(lambda s: order.index(s) if s in order else 99)
    grouped = grouped.sort_values("_rank").drop(columns=["_rank"]).reset_index(drop=True)
    return grouped.round(2)


@dataclass(frozen=True)
class MarketRegime:
    regime: str  # "TRENDING_BULL" | "TRENDING_BEAR" | "RANGING" | "HIGH_VOLATILITY"
    adx: float
    atr_pips: float
    atr_percentile: float
    ema_alignment: str
    description: str


def classify_market_regime(df: pd.DataFrame, spec: SymbolSpec) -> MarketRegime:
    if len(df) < 30:
        return MarketRegime(
            regime="UNKNOWN",
            adx=0.0,
            atr_pips=0.0,
            atr_percentile=50.0,
            ema_alignment="NEUTRAL",
            description="Data belum cukup untuk klasifikasi market regime.",
        )

    adx_s, plus_di, minus_di = adx(df, 14)
    atr_s = atr(df, 14)
    ema21 = ema(df["close"], 21)
    ema50 = ema(df["close"], 50)

    cur_adx = float(adx_s.iloc[-1])
    cur_atr = float(atr_s.iloc[-1])
    atr_pips = cur_atr / spec.pip_size if spec.pip_size > 0 else 0.0

    valid_atr = atr_s.dropna()
    atr_pct = float((valid_atr <= cur_atr).mean() * 100.0) if len(valid_atr) > 0 else 50.0

    c = float(df["close"].iloc[-1])
    e21 = float(ema21.iloc[-1]) if pd.notna(ema21.iloc[-1]) else c
    e50 = float(ema50.iloc[-1]) if pd.notna(ema50.iloc[-1]) else c

    if c > e21 > e50:
        align = "BULLISH"
    elif c < e21 < e50:
        align = "BEARISH"
    else:
        align = "MIXED"

    if atr_pct >= 88.0 and cur_adx >= 20.0:
        regime = "HIGH_VOLATILITY"
        desc = "Volatilitas tinggi (ATR persentil atas) — rawan spike, perlu SL adaptif & filter spread ketat."
    elif cur_adx >= 25.0 and (align == "BULLISH" or float(plus_di.iloc[-1]) > float(minus_di.iloc[-1])):
        regime = "TRENDING_BULL"
        desc = "Tren bullish kuat (ADX >= 25) — prioritaskan setup pullback/FVG searah beli."
    elif cur_adx >= 25.0 and (align == "BEARISH" or float(minus_di.iloc[-1]) > float(plus_di.iloc[-1])):
        regime = "TRENDING_BEAR"
        desc = "Tren bearish kuat (ADX >= 25) — prioritaskan setup pullback/FVG searah jual."
    else:
        regime = "RANGING"
        desc = "Pasar sideways/konsolidasi (ADX < 25) — lebih cocok strategi liquidity sweep / range rejection."

    return MarketRegime(
        regime=regime,
        adx=round(cur_adx, 2),
        atr_pips=round(atr_pips, 2),
        atr_percentile=round(atr_pct, 1),
        ema_alignment=align,
        description=desc,
    )
