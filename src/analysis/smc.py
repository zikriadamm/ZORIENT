from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from src.analysis.indicators import atr


@dataclass(frozen=True)
class SwingPoint:
    pivot_idx: int
    confirmed_idx: int
    time: pd.Timestamp
    confirmed_time: pd.Timestamp
    kind: str  # "HIGH" | "LOW"
    price: float


@dataclass(frozen=True)
class StructureEvent:
    idx: int
    time: pd.Timestamp
    event_type: str  # "BOS" | "CHOCH"
    direction: str  # "BULLISH" | "BEARISH"
    broken_level: float
    swing_time: pd.Timestamp


@dataclass(frozen=True)
class FairValueGap:
    created_idx: int
    time: pd.Timestamp
    end_time: pd.Timestamp
    direction: str  # "BULLISH" | "BEARISH"
    top: float
    bottom: float
    mitigated: bool
    mitigated_idx: Optional[int] = None


@dataclass(frozen=True)
class OrderBlock:
    candle_idx: int
    confirmed_idx: int
    time: pd.Timestamp
    direction: str  # "BULLISH" | "BEARISH"
    top: float
    bottom: float
    mitigated: bool
    mitigated_idx: Optional[int] = None


@dataclass(frozen=True)
class LiquiditySweep:
    idx: int
    time: pd.Timestamp
    direction: str  # "BULLISH_SWEEP" (low swept -> bounce up) | "BEARISH_SWEEP" (high swept -> drop)
    swept_level: float
    wick_extreme: float
    swing_time: pd.Timestamp


@dataclass(frozen=True)
class SessionRange:
    date_utc: str
    session_name: str  # "ASIAN" | "LONDON"
    high: float
    low: float
    start_time: pd.Timestamp
    end_time: pd.Timestamp


@dataclass
class SMCAnalysis:
    swings: List[SwingPoint]
    structure_events: List[StructureEvent]
    trend_series: pd.Series
    fvgs: List[FairValueGap]
    order_blocks: List[OrderBlock]
    sweeps: List[LiquiditySweep]
    session_ranges: List[SessionRange]

    @property
    def current_bias(self) -> str:
        if self.trend_series.empty:
            return "NEUTRAL"
        val = int(self.trend_series.iloc[-1])
        return "BULLISH" if val > 0 else ("BEARISH" if val < 0 else "NEUTRAL")

    @property
    def active_bullish_fvgs(self) -> List[FairValueGap]:
        return [f for f in self.fvgs if not f.mitigated and f.direction == "BULLISH"]

    @property
    def active_bearish_fvgs(self) -> List[FairValueGap]:
        return [f for f in self.fvgs if not f.mitigated and f.direction == "BEARISH"]

    @property
    def active_order_blocks(self) -> List[OrderBlock]:
        return [ob for ob in self.order_blocks if not ob.mitigated]


def detect_swing_points(
    df: pd.DataFrame, left: int = 3, right: int = 3
) -> List[SwingPoint]:
    if len(df) < left + right + 1:
        return []

    highs = df["high"].to_numpy(dtype=float)
    lows = df["low"].to_numpy(dtype=float)
    times = df.index
    swings: List[SwingPoint] = []

    for i in range(left, len(df) - right):
        win_high = highs[i - left : i + right + 1]
        win_low = lows[i - left : i + right + 1]
        conf_idx = i + right

        if highs[i] == np.max(win_high) and np.sum(win_high == highs[i]) == 1:
            swings.append(
                SwingPoint(
                    pivot_idx=i,
                    confirmed_idx=conf_idx,
                    time=times[i],
                    confirmed_time=times[conf_idx],
                    kind="HIGH",
                    price=float(highs[i]),
                )
            )
        if lows[i] == np.min(win_low) and np.sum(win_low == lows[i]) == 1:
            swings.append(
                SwingPoint(
                    pivot_idx=i,
                    confirmed_idx=conf_idx,
                    time=times[i],
                    confirmed_time=times[conf_idx],
                    kind="LOW",
                    price=float(lows[i]),
                )
            )

    swings.sort(key=lambda s: (s.confirmed_idx, s.pivot_idx))
    return swings


def detect_market_structure(
    df: pd.DataFrame, swings: List[SwingPoint]
) -> Tuple[List[StructureEvent], pd.Series]:
    """Point-in-time BOS / CHoCH detection using only confirmed swings (zero look-ahead)."""
    n = len(df)
    trend = np.zeros(n, dtype=int)
    if n == 0:
        return [], pd.Series(dtype=int)

    closes = df["close"].to_numpy(dtype=float)
    times = df.index
    events: List[StructureEvent] = []

    swings_by_conf: Dict[int, List[SwingPoint]] = {}
    for s in swings:
        swings_by_conf.setdefault(s.confirmed_idx, []).append(s)

    last_swing_high: Optional[SwingPoint] = None
    last_swing_low: Optional[SwingPoint] = None
    broken_high_pivots: set[int] = set()
    broken_low_pivots: set[int] = set()
    current_trend = 0

    for i in range(n):
        for s in swings_by_conf.get(i, []):
            if s.kind == "HIGH":
                last_swing_high = s
            else:
                last_swing_low = s

        c = closes[i]
        if last_swing_high is not None and last_swing_high.pivot_idx not in broken_high_pivots:
            if c > last_swing_high.price:
                broken_high_pivots.add(last_swing_high.pivot_idx)
                ev_type = "CHOCH" if current_trend == -1 else "BOS"
                current_trend = 1
                events.append(
                    StructureEvent(
                        idx=i,
                        time=times[i],
                        event_type=ev_type,
                        direction="BULLISH",
                        broken_level=last_swing_high.price,
                        swing_time=last_swing_high.time,
                    )
                )

        if last_swing_low is not None and last_swing_low.pivot_idx not in broken_low_pivots:
            if c < last_swing_low.price:
                broken_low_pivots.add(last_swing_low.pivot_idx)
                ev_type = "CHOCH" if current_trend == 1 else "BOS"
                current_trend = -1
                events.append(
                    StructureEvent(
                        idx=i,
                        time=times[i],
                        event_type=ev_type,
                        direction="BEARISH",
                        broken_level=last_swing_low.price,
                        swing_time=last_swing_low.time,
                    )
                )

        trend[i] = current_trend

    return events, pd.Series(trend, index=df.index, name="smc_trend")


def detect_fair_value_gaps(
    df: pd.DataFrame, min_gap_atr_ratio: float = 0.15
) -> List[FairValueGap]:
    if len(df) < 3:
        return []

    highs = df["high"].to_numpy(dtype=float)
    lows = df["low"].to_numpy(dtype=float)
    atr_vals = atr(df, 14).fillna(0.0).to_numpy(dtype=float)
    times = df.index
    fvgs: List[FairValueGap] = []

    for i in range(2, len(df)):
        min_gap = atr_vals[i] * min_gap_atr_ratio
        # Bullish FVG: candle[i].low > candle[i-2].high
        if lows[i] > highs[i - 2] and (lows[i] - highs[i - 2]) >= min_gap:
            top = float(lows[i])
            bottom = float(highs[i - 2])
            mitigated = False
            mit_idx: Optional[int] = None
            for j in range(i + 1, len(df)):
                if lows[j] <= bottom:
                    mitigated = True
                    mit_idx = j
                    break
            end_t = times[mit_idx] if mit_idx is not None else times[-1]
            fvgs.append(
                FairValueGap(
                    created_idx=i,
                    time=times[i - 1],
                    end_time=end_t,
                    direction="BULLISH",
                    top=top,
                    bottom=bottom,
                    mitigated=mitigated,
                    mitigated_idx=mit_idx,
                )
            )

        # Bearish FVG: candle[i].high < candle[i-2].low
        if highs[i] < lows[i - 2] and (lows[i - 2] - highs[i]) >= min_gap:
            top = float(lows[i - 2])
            bottom = float(highs[i])
            mitigated = False
            mit_idx = None
            for j in range(i + 1, len(df)):
                if highs[j] >= top:
                    mitigated = True
                    mit_idx = j
                    break
            end_t = times[mit_idx] if mit_idx is not None else times[-1]
            fvgs.append(
                FairValueGap(
                    created_idx=i,
                    time=times[i - 1],
                    end_time=end_t,
                    direction="BEARISH",
                    top=top,
                    bottom=bottom,
                    mitigated=mitigated,
                    mitigated_idx=mit_idx,
                )
            )

    return fvgs


def detect_order_blocks(
    df: pd.DataFrame, structure_events: List[StructureEvent], lookback: int = 8
) -> List[OrderBlock]:
    if df.empty or not structure_events:
        return []

    opens = df["open"].to_numpy(dtype=float)
    highs = df["high"].to_numpy(dtype=float)
    lows = df["low"].to_numpy(dtype=float)
    closes = df["close"].to_numpy(dtype=float)
    times = df.index
    order_blocks: List[OrderBlock] = []
    used_candles: set[Tuple[int, str]] = set()

    for ev in structure_events:
        start = max(0, ev.idx - lookback)
        ob_idx: Optional[int] = None
        if ev.direction == "BULLISH":
            for k in range(ev.idx - 1, start - 1, -1):
                if closes[k] < opens[k]:  # last bearish candle before bullish break
                    ob_idx = k
                    break
        else:
            for k in range(ev.idx - 1, start - 1, -1):
                if closes[k] > opens[k]:  # last bullish candle before bearish break
                    ob_idx = k
                    break

        if ob_idx is None or (ob_idx, ev.direction) in used_candles:
            continue
        used_candles.add((ob_idx, ev.direction))

        top = float(highs[ob_idx])
        bottom = float(lows[ob_idx])
        mitigated = False
        mit_idx: Optional[int] = None
        for j in range(ev.idx + 1, len(df)):
            if ev.direction == "BULLISH" and closes[j] < bottom:
                mitigated = True
                mit_idx = j
                break
            if ev.direction == "BEARISH" and closes[j] > top:
                mitigated = True
                mit_idx = j
                break

        order_blocks.append(
            OrderBlock(
                candle_idx=ob_idx,
                confirmed_idx=ev.idx,
                time=times[ob_idx],
                direction=ev.direction,
                top=top,
                bottom=bottom,
                mitigated=mitigated,
                mitigated_idx=mit_idx,
            )
        )

    return order_blocks


def detect_liquidity_sweeps(
    df: pd.DataFrame, swings: List[SwingPoint], max_swing_age: int = 80
) -> List[LiquiditySweep]:
    if df.empty or not swings:
        return []

    highs = df["high"].to_numpy(dtype=float)
    lows = df["low"].to_numpy(dtype=float)
    closes = df["close"].to_numpy(dtype=float)
    times = df.index
    sweeps: List[LiquiditySweep] = []
    swept_swings: set[Tuple[int, str]] = set()

    for i in range(len(df)):
        h, l, c = highs[i], lows[i], closes[i]
        for s in swings:
            if s.confirmed_idx >= i or (i - s.pivot_idx) > max_swing_age:
                continue
            key = (s.pivot_idx, s.kind)
            if key in swept_swings:
                continue

            if s.kind == "HIGH" and h > s.price and c < s.price:
                swept_swings.add(key)
                sweeps.append(
                    LiquiditySweep(
                        idx=i,
                        time=times[i],
                        direction="BEARISH_SWEEP",
                        swept_level=s.price,
                        wick_extreme=float(h),
                        swing_time=s.time,
                    )
                )
            elif s.kind == "LOW" and l < s.price and c > s.price:
                swept_swings.add(key)
                sweeps.append(
                    LiquiditySweep(
                        idx=i,
                        time=times[i],
                        direction="BULLISH_SWEEP",
                        swept_level=s.price,
                        wick_extreme=float(l),
                        swing_time=s.time,
                    )
                )

    return sweeps


def detect_session_ranges(df: pd.DataFrame) -> List[SessionRange]:
    """Compute Asian (00:00-07:00 UTC) and London (07:00-16:00 UTC) session high/low ranges."""
    if df.empty:
        return []

    idx_utc = df.index.tz_convert("UTC") if df.index.tz is not None else df.index.tz_localize("UTC")
    work = df.copy()
    work["_utc_hour"] = idx_utc.hour
    work["_utc_date"] = idx_utc.strftime("%Y-%m-%d")

    ranges: List[SessionRange] = []
    for date_str, day_df in work.groupby("_utc_date", sort=True):
        asian = day_df[(day_df["_utc_hour"] >= 0) & (day_df["_utc_hour"] < 7)]
        if not asian.empty:
            ranges.append(
                SessionRange(
                    date_utc=str(date_str),
                    session_name="ASIAN",
                    high=float(asian["high"].max()),
                    low=float(asian["low"].min()),
                    start_time=asian.index[0],
                    end_time=asian.index[-1],
                )
            )
        london = day_df[(day_df["_utc_hour"] >= 7) & (day_df["_utc_hour"] < 16)]
        if not london.empty:
            ranges.append(
                SessionRange(
                    date_utc=str(date_str),
                    session_name="LONDON",
                    high=float(london["high"].max()),
                    low=float(london["low"].min()),
                    start_time=london.index[0],
                    end_time=london.index[-1],
                )
            )
    return ranges


def analyze_smc(
    df: pd.DataFrame,
    swing_left: int = 3,
    swing_right: int = 3,
    min_fvg_atr_ratio: float = 0.15,
) -> SMCAnalysis:
    swings = detect_swing_points(df, left=swing_left, right=swing_right)
    structure_events, trend_series = detect_market_structure(df, swings)
    fvgs = detect_fair_value_gaps(df, min_gap_atr_ratio=min_fvg_atr_ratio)
    order_blocks = detect_order_blocks(df, structure_events)
    sweeps = detect_liquidity_sweeps(df, swings)
    session_ranges = detect_session_ranges(df)
    return SMCAnalysis(
        swings=swings,
        structure_events=structure_events,
        trend_series=trend_series,
        fvgs=fvgs,
        order_blocks=order_blocks,
        sweeps=sweeps,
        session_ranges=session_ranges,
    )
