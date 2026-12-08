from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from src.analysis.indicators import add_all_indicators, ema
from src.analysis.smc import SMCAnalysis, analyze_smc

WITA_TZ = ZoneInfo("Asia/Makassar")
NY_TZ = ZoneInfo("America/New_York")


@dataclass
class QuarterBlock:
    start_ts: int
    end_ts: int
    macro_session: str  # "ASIAN" | "LONDON" | "NY_AM" | "NY_PM"
    quarter: str  # "Q1" | "Q2" | "Q3" | "Q4"
    phase: str  # "Akumulasi" | "Manipulasi" | "Ekspansi" | "Lanjutan"
    label: str
    high: float
    low: float
    open_price: float
    close_price: float


@dataclass
class CRTProjection:
    htf_timeframe: str
    candle_time_ts: int
    candle_time_wita: str
    crh: float
    mid: float
    crl: float
    candle_direction: str  # "BULLISH" | "BEARISH"
    sweep_status: str  # "BULLISH_TURTLE_SOUP" | "BEARISH_TURTLE_SOUP" | "INSIDE_RANGE" | "BREAKOUT_UP" | "BREAKOUT_DOWN"
    sweep_detail: str
    sweep_time_ts: Optional[int] = None
    sweep_price: Optional[float] = None


@dataclass
class SSMTResult:
    primary_symbol: str
    pair_symbol: str
    inverse: bool
    status: str  # "BULLISH_SSMT" | "BEARISH_SSMT" | "ALIGNED_BULL" | "ALIGNED_BEAR" | "NEUTRAL" | "UNAVAILABLE"
    headline: str
    detail: str
    primary_q_prev_hi: Optional[float] = None
    primary_q_curr_hi: Optional[float] = None
    pair_q_prev_hi: Optional[float] = None
    pair_q_curr_hi: Optional[float] = None
    primary_q_prev_lo: Optional[float] = None
    primary_q_curr_lo: Optional[float] = None
    pair_q_prev_lo: Optional[float] = None
    pair_q_curr_lo: Optional[float] = None


@dataclass
class CupAndHandlePattern:
    direction: str  # "BULLISH" | "BEARISH"
    status: str  # "BREAKOUT" | "FORMING_HANDLE"
    left_rim_ts: int
    left_rim_price: float
    cup_extreme_ts: int
    cup_extreme_price: float
    right_rim_ts: int
    right_rim_price: float
    neckline: float
    cup_depth: float
    handle_end_ts: int
    handle_high: float
    handle_low: float
    entry: float
    sl: float
    target_100: float
    rr: float
    detail: str


def _ensure_utc_index(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df
    out = df.copy()
    if out.index.tz is None:
        out.index = out.index.tz_localize("UTC")
    else:
        out.index = out.index.tz_convert("UTC")
    return out


def _ny_quarter_info(dt_utc: datetime) -> Tuple[str, str, str, int]:
    """Classify a UTC timestamp into Daye's Quarterly Theory 6h Macro Session + 90-min Micro Quarter.

    Macro 6h blocks (New York local time):
      - 18:00-00:00 NY -> ASIAN (Macro Q1)
      - 00:00-06:00 NY -> LONDON (Macro Q2)
      - 06:00-12:00 NY -> NY_AM (Macro Q3)
      - 12:00-18:00 NY -> NY_PM (Macro Q4)
    Each 6h block divides into four 90-minute micro quarters:
      Q1 (0-90m Akumulasi), Q2 (90-180m Manipulasi), Q3 (180-270m Ekspansi), Q4 (270-360m Lanjutan).
    """
    dt_ny = dt_utc.astimezone(NY_TZ)
    mins = dt_ny.hour * 60 + dt_ny.minute
    if mins >= 18 * 60:
        macro = "ASIAN"
        offset_m = mins - 18 * 60
        block_start_ny = dt_ny.replace(hour=18, minute=0, second=0, microsecond=0)
    elif mins < 6 * 60:
        macro = "LONDON"
        offset_m = mins
        block_start_ny = dt_ny.replace(hour=0, minute=0, second=0, microsecond=0)
    elif mins < 12 * 60:
        macro = "NY_AM"
        offset_m = mins - 6 * 60
        block_start_ny = dt_ny.replace(hour=6, minute=0, second=0, microsecond=0)
    else:
        macro = "NY_PM"
        offset_m = mins - 12 * 60
        block_start_ny = dt_ny.replace(hour=12, minute=0, second=0, microsecond=0)

    q_idx = min(3, offset_m // 90)
    quarters = [
        ("Q1", "Akumulasi"),
        ("Q2", "Manipulasi"),
        ("Q3", "Ekspansi"),
        ("Q4", "Lanjutan"),
    ]
    q_code, phase = quarters[q_idx]
    q_start_ny = block_start_ny + timedelta(minutes=q_idx * 90)
    q_start_utc = int(q_start_ny.astimezone(timezone.utc).timestamp())
    return macro, q_code, phase, q_start_utc


def compute_quarterly_theory(df: pd.DataFrame, timeframe: str = "M15") -> Dict[str, Any]:
    """Compute Quarterly Theory blocks, True Day Open (00:00 NY), and True Session Open."""
    if df.empty:
        return {
            "blocks": [],
            "current": None,
            "true_day_open": None,
            "true_session_open": None,
            "asian_range": None,
        }

    work = _ensure_utc_index(df)
    tf_upper = timeframe.upper()
    use_macro_blocks = tf_upper in ("H1", "H4", "D1")

    grouped: Dict[int, Dict[str, Any]] = {}
    tdo_price: Optional[float] = None
    tdo_ts: Optional[int] = None
    tso_price: Optional[float] = None
    tso_ts: Optional[int] = None

    for ts_pd, row in work.iterrows():
        dt_utc = ts_pd.to_pydatetime()
        dt_ny = dt_utc.astimezone(NY_TZ)
        dt_wita = dt_utc.astimezone(WITA_TZ)
        macro, q_code, phase, q_start_utc = _ny_quarter_info(dt_utc)

        if use_macro_blocks:
            # 6-hour macro blocks for H1/H4
            macro_map = {
                "ASIAN": ("Q1", "Akumulasi"),
                "LONDON": ("Q2", "Manipulasi"),
                "NY_AM": ("Q3", "Ekspansi"),
                "NY_PM": ("Q4", "Lanjutan"),
            }
            q_code, phase = macro_map[macro]
            h_block = (dt_ny.hour // 6) * 6
            b_start_ny = dt_ny.replace(hour=h_block, minute=0, second=0, microsecond=0)
            block_key = int(b_start_ny.astimezone(timezone.utc).timestamp())
            block_end = block_key + 6 * 3600
            start_wita = b_start_ny.astimezone(WITA_TZ).strftime("%H:%M")
            label = f"{macro} {q_code} ({start_wita})"
        else:
            block_key = q_start_utc
            block_end = q_start_utc + 90 * 60
            start_wita = datetime.fromtimestamp(q_start_utc, tz=timezone.utc).astimezone(WITA_TZ).strftime("%H:%M")
            short_macro = {"ASIAN": "ASN", "LONDON": "LON", "NY_AM": "NY", "NY_PM": "PM"}[macro]
            label = f"{short_macro} {q_code} {phase[:4]} ({start_wita})"

        if block_key not in grouped:
            grouped[block_key] = {
                "start_ts": block_key,
                "end_ts": block_end,
                "macro_session": macro,
                "quarter": q_code,
                "phase": phase,
                "label": label,
                "high": float(row["high"]),
                "low": float(row["low"]),
                "open_price": float(row["open"]),
                "close_price": float(row["close"]),
            }
        else:
            b = grouped[block_key]
            b["high"] = max(b["high"], float(row["high"]))
            b["low"] = min(b["low"], float(row["low"]))
            b["close_price"] = float(row["close"])

        # True Day Open: 00:00 NY (13:00 WITA in winter / 12:00 WITA in summer)
        if dt_ny.hour == 0 and dt_ny.minute < 60:
            if tdo_ts is None or int(dt_utc.timestamp()) > tdo_ts + 12 * 3600:
                tdo_price = float(row["open"])
                tdo_ts = int(dt_utc.timestamp())
        # True Session Open: start of Q2 inside current macro block
        if not use_macro_blocks and q_code == "Q2":
            if tso_ts is None or block_key > tso_ts:
                tso_price = float(grouped[block_key]["open_price"])
                tso_ts = block_key

    blocks = [grouped[k] for k in sorted(grouped.keys())]
    current = blocks[-1] if blocks else None

    # Latest Asian range (18:00-00:00 NY)
    asian_blocks = [b for b in blocks if b["macro_session"] == "ASIAN"]
    asian_range = None
    if asian_blocks:
        # Group consecutive Asian blocks belonging to the latest session
        last_asian = asian_blocks[-1]
        cutoff = last_asian["start_ts"] - 6 * 3600
        same_session = [b for b in asian_blocks if b["start_ts"] >= cutoff]
        asian_range = {
            "high": round(max(b["high"] for b in same_session), 5),
            "low": round(min(b["low"] for b in same_session), 5),
            "start_ts": same_session[0]["start_ts"],
            "end_ts": same_session[-1]["end_ts"],
        }

    return {
        "blocks": blocks[-20:],
        "current": current,
        "true_day_open": {"price": round(tdo_price, 5), "ts": tdo_ts} if tdo_price is not None else None,
        "true_session_open": {"price": round(tso_price, 5), "ts": tso_ts} if tso_price is not None else None,
        "asian_range": asian_range,
    }


def compute_crt_projection(
    df_ltf: pd.DataFrame,
    df_htf: Optional[pd.DataFrame],
    htf_timeframe: str = "H4",
) -> Optional[CRTProjection]:
    """Compute Candle Range Theory (CRT) projection from the latest completed HTF candle.

    Uses the last CLOSED HTF candle (iloc[-2] when >= 2 bars) as the CRT Range Candle:
      - CRH = Range Candle High
      - CRL = Range Candle Low
      - Mid = 50% Equilibrium
    Then checks recent LTF candles after the CRT range candle's start for a Turtle Soup sweep:
      - Bullish Turtle Soup: wick broke below CRL then closed back above CRL
      - Bearish Turtle Soup: wick broke above CRH then closed back below CRH
    """
    if df_ltf.empty:
        return None
    source_htf = df_htf if (df_htf is not None and len(df_htf) >= 2) else None
    if source_htf is None:
        return None

    htf = _ensure_utc_index(source_htf)
    ltf = _ensure_utc_index(df_ltf)

    # Last completed HTF candle is iloc[-2] (iloc[-1] is still forming)
    range_candle = htf.iloc[-2]
    range_ts = htf.index[-2]
    active_htf_start = htf.index[-1]

    crh = float(range_candle["high"])
    crl = float(range_candle["low"])
    mid = (crh + crl) / 2.0
    direction = "BULLISH" if float(range_candle["close"]) >= float(range_candle["open"]) else "BEARISH"

    # Check LTF candles occurring during the current active HTF period (post-CRT range candle)
    after = ltf[ltf.index >= active_htf_start]
    if after.empty:
        after = ltf.tail(12)

    last_close = float(ltf["close"].iloc[-1])
    sweep_status = "INSIDE_RANGE"
    sweep_detail = f"Harga di dalam range CRT {htf_timeframe} ({crl:.2f} – {crh:.2f}). Tunggu sapuan CRH/CRL."
    sweep_ts: Optional[int] = None
    sweep_price: Optional[float] = None

    # Scan chronologically so latest sweep wins
    for idx_t, row in after.iterrows():
        hi = float(row["high"])
        lo = float(row["low"])
        cl = float(row["close"])
        t_sec = int(idx_t.timestamp())
        if lo < crl and cl > crl:
            sweep_status = "BULLISH_TURTLE_SOUP"
            sweep_ts = t_sec
            sweep_price = lo
            sweep_detail = (
                f"Bullish CRT Sweep! Ekor menyapu CRL {crl:.2f} (low {lo:.2f}) lalu close balik di dalam range → target CRT 50% ({mid:.2f}) & CRH ({crh:.2f})."
            )
        elif hi > crh and cl < crh:
            sweep_status = "BEARISH_TURTLE_SOUP"
            sweep_ts = t_sec
            sweep_price = hi
            sweep_detail = (
                f"Bearish CRT Sweep! Ekor menyapu CRH {crh:.2f} (high {hi:.2f}) lalu close balik di dalam range → target CRT 50% ({mid:.2f}) & CRL ({crl:.2f})."
            )

    if sweep_status == "INSIDE_RANGE":
        if last_close > crh:
            sweep_status = "BREAKOUT_UP"
            sweep_detail = f"Close di atas CRH {htf_timeframe} ({crh:.2f}) → ekspansi bullish keluar dari CRT range."
        elif last_close < crl:
            sweep_status = "BREAKOUT_DOWN"
            sweep_detail = f"Close di bawah CRL {htf_timeframe} ({crl:.2f}) → ekspansi bearish keluar dari CRT range."

    return CRTProjection(
        htf_timeframe=htf_timeframe.upper(),
        candle_time_ts=int(range_ts.timestamp()),
        candle_time_wita=range_ts.to_pydatetime().astimezone(WITA_TZ).strftime("%m-%d %H:%M WITA"),
        crh=round(crh, 5),
        mid=round(mid, 5),
        crl=round(crl, 5),
        candle_direction=direction,
        sweep_status=sweep_status,
        sweep_detail=sweep_detail,
        sweep_time_ts=sweep_ts,
        sweep_price=round(sweep_price, 5) if sweep_price is not None else None,
    )


def compute_ssmt_divergence(
    primary_symbol: str,
    df_primary: pd.DataFrame,
    pair_symbol: str,
    df_pair: Optional[pd.DataFrame],
    timeframe: str = "M15",
    inverse: bool = False,
) -> SSMTResult:
    """Compute Sequential SMT (SSMT) across the latest two Quarterly Theory blocks."""
    if df_primary.empty or df_pair is None or df_pair.empty:
        return SSMTResult(
            primary_symbol=primary_symbol,
            pair_symbol=pair_symbol,
            inverse=inverse,
            status="UNAVAILABLE",
            headline=f"SSMT {primary_symbol} vs {pair_symbol}: Data pasangan belum tersedia",
            detail="Simbol pembanding tidak aktif atau cache MT5 belum sinkron.",
        )

    qt_p = compute_quarterly_theory(df_primary, timeframe)
    qt_s = compute_quarterly_theory(df_pair, timeframe)

    blocks_p = {b["start_ts"]: b for b in qt_p["blocks"]}
    blocks_s = {b["start_ts"]: b for b in qt_s["blocks"]}
    common_keys = sorted(set(blocks_p.keys()) & set(blocks_s.keys()))

    if len(common_keys) < 2:
        return SSMTResult(
            primary_symbol=primary_symbol,
            pair_symbol=pair_symbol,
            inverse=inverse,
            status="UNAVAILABLE",
            headline=f"SSMT {primary_symbol} vs {pair_symbol}: Data kuartal belum cukup",
            detail="Belum ditemukan minimal 2 blok kuartal waktu yang overlap.",
        )

    k_prev, k_curr = common_keys[-2], common_keys[-1]
    p_prev, p_curr = blocks_p[k_prev], blocks_p[k_curr]
    s_prev, s_curr = blocks_s[k_prev], blocks_s[k_curr]

    p_hh = p_curr["high"] > p_prev["high"]
    p_ll = p_curr["low"] < p_prev["low"]

    if not inverse:
        s_hh = s_curr["high"] > s_prev["high"]
        s_ll = s_curr["low"] < s_prev["low"]
        bear_div = (p_hh and not s_hh) or (not p_hh and s_hh)
        bull_div = (p_ll and not s_ll) or (not p_ll and s_ll)
        aligned_bull = p_hh and s_hh
        aligned_bear = p_ll and s_ll
    else:
        # Inverse correlation (e.g. EURUSD vs DXY): primary HH should match pair LL
        s_confirm_bull = s_curr["low"] < s_prev["low"]
        s_confirm_bear = s_curr["high"] > s_prev["high"]
        bear_div = (p_hh and not s_confirm_bull) or (not p_hh and s_confirm_bull)
        bull_div = (p_ll and not s_confirm_bear) or (not p_ll and s_confirm_bear)
        aligned_bull = p_hh and s_confirm_bull
        aligned_bear = p_ll and s_confirm_bear

    q_label = f"{p_prev['quarter']}→{p_curr['quarter']}"
    if bear_div and not bull_div:
        status = "BEARISH_SSMT"
        headline = f"BEARISH SSMT ({q_label}): {primary_symbol} vs {pair_symbol}"
        detail = (
            f"Divergence di puncak kuartal {q_label}: {primary_symbol} high {p_prev['high']:.2f}→{p_curr['high']:.2f}, "
            f"sedangkan {pair_symbol} {s_prev['high']:.3f}→{s_curr['high']:.3f}. Waspada manipulasi / reversal turun."
        )
    elif bull_div and not bear_div:
        status = "BULLISH_SSMT"
        headline = f"BULLISH SSMT ({q_label}): {primary_symbol} vs {pair_symbol}"
        detail = (
            f"Divergence di dasar kuartal {q_label}: {primary_symbol} low {p_prev['low']:.2f}→{p_curr['low']:.2f}, "
            f"sedangkan {pair_symbol} {s_prev['low']:.3f}→{s_curr['low']:.3f}. Sinyal akumulasi / reversal naik."
        )
    elif aligned_bull:
        status = "ALIGNED_BULL"
        headline = f"Kompak Bullish ({q_label}): Belum ada Bearish SSMT"
        detail = (
            f"Keduanya sama-sama menembus high kuartal sebelumnya ({primary_symbol} {p_prev['high']:.2f}→{p_curr['high']:.2f} & "
            f"{pair_symbol} {s_prev['high']:.3f}→{s_curr['high']:.3f}). Tren naik masih sehat."
        )
    elif aligned_bear:
        status = "ALIGNED_BEAR"
        headline = f"Kompak Bearish ({q_label}): Belum ada Bullish SSMT"
        detail = (
            f"Keduanya kompak menembus low kuartal sebelumnya ({primary_symbol} {p_prev['low']:.2f}→{p_curr['low']:.2f} & "
            f"{pair_symbol} {s_prev['low']:.3f}→{s_curr['low']:.3f}). Tekanan turun masih dominan."
        )
    else:
        status = "NEUTRAL"
        headline = f"SSMT Netral / Inside Quarter ({q_label})"
        detail = (
            f"Harga masih bergerak di dalam range kuartal {p_prev['quarter']} tanpa sapuan high/low baru pada kedua aset."
        )

    return SSMTResult(
        primary_symbol=primary_symbol,
        pair_symbol=pair_symbol,
        inverse=inverse,
        status=status,
        headline=headline,
        detail=detail,
        primary_q_prev_hi=round(p_prev["high"], 5),
        primary_q_curr_hi=round(p_curr["high"], 5),
        pair_q_prev_hi=round(s_prev["high"], 5),
        pair_q_curr_hi=round(s_curr["high"], 5),
        primary_q_prev_lo=round(p_prev["low"], 5),
        primary_q_curr_lo=round(p_curr["low"], 5),
        pair_q_prev_lo=round(s_prev["low"], 5),
        pair_q_curr_lo=round(s_curr["low"], 5),
    )


def detect_cup_and_handle(
    df: pd.DataFrame,
    digits: int = 2,
    lookback: int = 140,
) -> Optional[CupAndHandlePattern]:
    """Detect Bullish or Bearish (Inverted) Cup & Handle with 100% Measured-Move Target."""
    if df.empty or len(df) < 30:
        return None

    work = _ensure_utc_index(df.tail(lookback))
    n = len(work)
    highs = work["high"].to_numpy(dtype=float)
    lows = work["low"].to_numpy(dtype=float)
    closes = work["close"].to_numpy(dtype=float)
    times = [int(t.timestamp()) for t in work.index]
    tr = np.maximum(highs - lows, 1e-6)
    atr_est = float(np.mean(tr[-14:]))

    best: Optional[Tuple[float, CupAndHandlePattern]] = None

    # Helper to evaluate Bullish Cup & Handle: Left Rim -> Cup Bottom -> Right Rim -> Handle Pullback
    def _scan_bullish() -> Optional[Tuple[float, CupAndHandlePattern]]:
        best_bull = None
        for r_idx in range(max(18, n - 30), n - 3):
            # Right rim must be a local high
            r_win = highs[max(0, r_idx - 3) : min(n, r_idx + 4)]
            if highs[r_idx] < np.max(r_win) - 1e-9:
                continue
            r_price = float(highs[r_idx])

            # Handle spans r_idx+1 .. n-1
            h_lows = lows[r_idx + 1 :]
            h_highs = highs[r_idx + 1 :]
            if len(h_lows) < 3:
                continue
            handle_low = float(np.min(h_lows))
            handle_high = float(np.max(h_highs))

            # Search left rim 12..85 bars before right rim
            l_start = max(0, r_idx - 85)
            l_end = r_idx - 12
            if l_end <= l_start:
                continue
            l_rel = int(np.argmax(highs[l_start:l_end]))
            l_idx = l_start + l_rel
            l_price = float(highs[l_idx])

            # Rims should be roughly aligned (neckline resistance)
            neckline = max(l_price, r_price)
            rim_diff = abs(l_price - r_price)
            # Cup bottom between l_idx+2 and r_idx-2
            if r_idx - l_idx < 10:
                continue
            b_rel = int(np.argmin(lows[l_idx + 2 : r_idx - 2]))
            b_idx = l_idx + 2 + b_rel
            b_price = float(lows[b_idx])

            depth = neckline - b_price
            if depth < max(atr_est * 2.2, neckline * 0.0015):
                continue
            if rim_diff > depth * 0.35:
                continue
            # Ensure cup interior doesn't spike way above neckline
            if np.max(highs[l_idx + 1 : r_idx]) > neckline + depth * 0.12:
                continue
            # Handle pullback must stay inside upper 55% of cup & actually pull back >= 8%
            handle_pullback = r_price - handle_low
            if handle_pullback < depth * 0.08 or handle_pullback > depth * 0.58:
                continue

            last_c = float(closes[-1])
            if last_c > neckline:
                status = "BREAKOUT"
            elif last_c >= handle_low and last_c <= neckline * 1.002:
                status = "FORMING_HANDLE"
            else:
                continue

            entry = round(neckline, digits)
            sl = round(handle_low - atr_est * 0.15, digits)
            target_100 = round(neckline + depth, digits)
            risk = max(1e-6, entry - sl)
            rr = round((target_100 - entry) / risk, 2)
            if rr < 1.1:
                continue

            score = (2.0 if status == "BREAKOUT" else 1.0) + min(2.0, rr / 2.0) - (rim_diff / depth)
            pat = CupAndHandlePattern(
                direction="BULLISH",
                status=status,
                left_rim_ts=times[l_idx],
                left_rim_price=round(l_price, digits),
                cup_extreme_ts=times[b_idx],
                cup_extreme_price=round(b_price, digits),
                right_rim_ts=times[r_idx],
                right_rim_price=round(r_price, digits),
                neckline=round(neckline, digits),
                cup_depth=round(depth, digits),
                handle_end_ts=times[-1],
                handle_high=round(handle_high, digits),
                handle_low=round(handle_low, digits),
                entry=entry,
                sl=sl,
                target_100=target_100,
                rr=rr,
                detail=(
                    f"Bullish Cup & Handle ({'BREAKOUT!' if status == 'BREAKOUT' else 'Forming Handle'}): "
                    f"Neckline {entry:.{digits}f}, SL bawah Handle {sl:.{digits}f}, Target 100% {target_100:.{digits}f} (1:{rr})."
                ),
            )
            if best_bull is None or score > best_bull[0]:
                best_bull = (score, pat)
        return best_bull

    # Helper to evaluate Inverted (Bearish) Cup & Handle: Left Valley -> Cup Top -> Right Valley -> Handle Bounce
    def _scan_bearish() -> Optional[Tuple[float, CupAndHandlePattern]]:
        best_bear = None
        for r_idx in range(max(18, n - 30), n - 3):
            r_win = lows[max(0, r_idx - 3) : min(n, r_idx + 4)]
            if lows[r_idx] > np.min(r_win) + 1e-9:
                continue
            r_price = float(lows[r_idx])

            h_highs = highs[r_idx + 1 :]
            h_lows = lows[r_idx + 1 :]
            if len(h_highs) < 3:
                continue
            handle_high = float(np.max(h_highs))
            handle_low = float(np.min(h_lows))

            l_start = max(0, r_idx - 85)
            l_end = r_idx - 12
            if l_end <= l_start:
                continue
            l_rel = int(np.argmin(lows[l_start:l_end]))
            l_idx = l_start + l_rel
            l_price = float(lows[l_idx])

            neckline = min(l_price, r_price)
            rim_diff = abs(l_price - r_price)
            if r_idx - l_idx < 10:
                continue
            t_rel = int(np.argmax(highs[l_idx + 2 : r_idx - 2]))
            t_idx = l_idx + 2 + t_rel
            t_price = float(highs[t_idx])

            depth = t_price - neckline
            if depth < max(atr_est * 2.2, neckline * 0.0015):
                continue
            if rim_diff > depth * 0.35:
                continue
            if np.min(lows[l_idx + 1 : r_idx]) < neckline - depth * 0.12:
                continue
            handle_bounce = handle_high - r_price
            if handle_bounce < depth * 0.08 or handle_bounce > depth * 0.58:
                continue

            last_c = float(closes[-1])
            if last_c < neckline:
                status = "BREAKOUT"
            elif last_c <= handle_high and last_c >= neckline * 0.998:
                status = "FORMING_HANDLE"
            else:
                continue

            entry = round(neckline, digits)
            sl = round(handle_high + atr_est * 0.15, digits)
            target_100 = round(neckline - depth, digits)
            risk = max(1e-6, sl - entry)
            rr = round((entry - target_100) / risk, 2)
            if rr < 1.1:
                continue

            score = (2.0 if status == "BREAKOUT" else 1.0) + min(2.0, rr / 2.0) - (rim_diff / depth)
            pat = CupAndHandlePattern(
                direction="BEARISH",
                status=status,
                left_rim_ts=times[l_idx],
                left_rim_price=round(l_price, digits),
                cup_extreme_ts=times[t_idx],
                cup_extreme_price=round(t_price, digits),
                right_rim_ts=times[r_idx],
                right_rim_price=round(r_price, digits),
                neckline=round(neckline, digits),
                cup_depth=round(depth, digits),
                handle_end_ts=times[-1],
                handle_high=round(handle_high, digits),
                handle_low=round(handle_low, digits),
                entry=entry,
                sl=sl,
                target_100=target_100,
                rr=rr,
                detail=(
                    f"Bearish Inverted Cup & Handle ({'BREAKDOWN!' if status == 'BREAKOUT' else 'Forming Handle'}): "
                    f"Support Neckline {entry:.{digits}f}, SL atas Handle {sl:.{digits}f}, Target 100% {target_100:.{digits}f} (1:{rr})."
                ),
            )
            if best_bear is None or score > best_bear[0]:
                best_bear = (score, pat)
        return best_bear

    cand_bull = _scan_bullish()
    cand_bear = _scan_bearish()
    for c in (cand_bull, cand_bear):
        if c is not None and (best is None or c[0] > best[0]):
            best = c
    return best[1] if best is not None else None


def compute_order_flow_proxy(df: pd.DataFrame) -> Dict[str, Any]:
    """Compute MT5 Tick-Volume Order Flow Proxy: Bar Delta, CVD, Absorption & CVD Divergence."""
    if df.empty or len(df) < 10:
        return {
            "status": "BALANCED",
            "headline": "OF: Netral",
            "detail": "Data volume belum cukup untuk membaca Order Flow.",
            "buy_pressure_pct": 50.0,
            "cvd_latest": 0.0,
            "absorptions": [],
        }

    work = _ensure_utc_index(df)
    o = work["open"].to_numpy(dtype=float)
    h = work["high"].to_numpy(dtype=float)
    l = work["low"].to_numpy(dtype=float)
    c = work["close"].to_numpy(dtype=float)
    v = work["volume"].to_numpy(dtype=float) if "volume" in work.columns else np.ones(len(work))
    v = np.where(v > 0, v, 1.0)
    times = [int(t.timestamp()) for t in work.index]

    rng = np.maximum(h - l, 1e-9)
    buy_ratio = np.clip((c - l) / rng, 0.0, 1.0)
    delta = v * (2.0 * buy_ratio - 1.0)
    cvd = np.cumsum(delta)

    vol_ma20 = pd.Series(v).rolling(20, min_periods=5).mean().to_numpy(dtype=float)
    absorptions: List[Dict[str, Any]] = []
    for i in range(max(5, len(work) - 60), len(work)):
        if vol_ma20[i] <= 0:
            continue
        vr = float(v[i] / vol_ma20[i])
        if vr < 1.55:
            continue
        lower_wick = (min(o[i], c[i]) - l[i]) / rng[i]
        upper_wick = (h[i] - max(o[i], c[i])) / rng[i]
        if lower_wick >= 0.38 and buy_ratio[i] >= 0.55:
            absorptions.append(
                {
                    "ts": times[i],
                    "price": float(l[i]),
                    "direction": "BULLISH",
                    "vol_ratio": round(vr, 2),
                    "label": f"ABS ▲ ({vr:.1f}x)",
                }
            )
        elif upper_wick >= 0.38 and buy_ratio[i] <= 0.45:
            absorptions.append(
                {
                    "ts": times[i],
                    "price": float(h[i]),
                    "direction": "BEARISH",
                    "vol_ratio": round(vr, 2),
                    "label": f"ABS ▼ ({vr:.1f}x)",
                }
            )

    # Recent 12-bar buying vs selling pressure & CVD divergence vs price
    recent_v = float(np.sum(v[-12:]))
    recent_buy_v = float(np.sum(v[-12:] * buy_ratio[-12:]))
    buy_pct = round((recent_buy_v / max(1e-9, recent_v)) * 100.0, 1)

    p_slope = float(c[-1] - c[-min(16, len(c))])
    cvd_slope = float(cvd[-1] - cvd[-min(16, len(cvd))])

    if p_slope < 0 and cvd_slope > 0:
        status = "BULLISH_CVD_DIV"
        headline = f"OF: Bullish CVD Div ({buy_pct:.0f}% Buy)"
        detail = f"Order Flow Divergence Bullish: harga turun tapi CVD naik (tekanan beli {buy_pct:.0f}% — indikasi akumulasi/serapan buyer)."
    elif p_slope > 0 and cvd_slope < 0:
        status = "BEARISH_CVD_DIV"
        headline = f"OF: Bearish CVD Div ({100 - buy_pct:.0f}% Sell)"
        detail = f"Order Flow Divergence Bearish: harga naik tapi CVD turun (tekanan jual {100 - buy_pct:.0f}% — indikasi distribusi/serapan seller)."
    elif buy_pct >= 58.0:
        status = "BUYER_DOMINANT"
        headline = f"OF: Buyer Dominan ({buy_pct:.0f}%)"
        detail = f"Tekanan beli agresif dominan di 12 candle terakhir ({buy_pct:.0f}% Buy Delta). Searah untuk cari BUY saat pullback."
    elif buy_pct <= 42.0:
        status = "SELLER_DOMINANT"
        headline = f"OF: Seller Dominan ({100 - buy_pct:.0f}%)"
        detail = f"Tekanan jual agresif dominan di 12 candle terakhir ({100 - buy_pct:.0f}% Sell Delta). Searah untuk cari SELL saat pullback."
    else:
        status = "BALANCED"
        headline = f"OF: Seimbang ({buy_pct:.0f}% Buy)"
        detail = f"Order Flow sementara seimbang ({buy_pct:.0f}% Buy vs {100 - buy_pct:.0f}% Sell) — tunggu spike delta atau absorption."

    return {
        "status": status,
        "headline": headline,
        "detail": detail,
        "buy_pressure_pct": buy_pct,
        "cvd_latest": round(float(cvd[-1]), 1),
        "absorptions": absorptions[-8:],
    }


def compute_ote_and_poc(
    df: pd.DataFrame,
    smc: SMCAnalysis,
    digits: int = 2,
) -> Optional[Dict[str, Any]]:
    """Compute ICT Optimal Trade Entry (0.62 / 0.705 / 0.79) + Fixed Range Volume Profile PoC on latest impulse."""
    if df.empty or len(df) < 20:
        return None

    work = _ensure_utc_index(df)
    n = len(work)
    highs = work["high"].to_numpy(dtype=float)
    lows = work["low"].to_numpy(dtype=float)
    closes = work["close"].to_numpy(dtype=float)
    vols = work["volume"].to_numpy(dtype=float) if "volume" in work.columns else np.ones(n)
    vols = np.where(vols > 0, vols, 1.0)
    times = [int(t.timestamp()) for t in work.index]

    # Pick direction from latest SMC structure event (or fallback to recent 40-bar move)
    bias = smc.current_bias
    if bias == "NEUTRAL":
        bias = "BULLISH" if closes[-1] >= closes[-min(30, n)] else "BEARISH"

    # Anchor swing leg within recent 70 bars
    win_start = max(0, n - 70)
    if bias == "BULLISH":
        lo_rel = int(np.argmin(lows[win_start:]))
        origin_idx = win_start + lo_rel
        if origin_idx >= n - 3:
            # Find earlier low if lowest is at the very end
            lo_rel = int(np.argmin(lows[win_start : n - 4]))
            origin_idx = win_start + lo_rel
        hi_rel = int(np.argmax(highs[origin_idx:]))
        extreme_idx = origin_idx + hi_rel
        origin_px = float(lows[origin_idx])
        extreme_px = float(highs[extreme_idx])
        rng = extreme_px - origin_px
        if rng <= 1e-6 or extreme_idx - origin_idx < 3:
            return None
        fib_62 = extreme_px - 0.62 * rng
        fib_705 = extreme_px - 0.705 * rng
        fib_79 = extreme_px - 0.79 * rng
        tp_0 = extreme_px
        tp_27 = extreme_px + 0.27 * rng
        sl_px = origin_px - rng * 0.05
    else:
        hi_rel = int(np.argmax(highs[win_start:]))
        origin_idx = win_start + hi_rel
        if origin_idx >= n - 3:
            hi_rel = int(np.argmax(highs[win_start : n - 4]))
            origin_idx = win_start + hi_rel
        lo_rel = int(np.argmin(lows[origin_idx:]))
        extreme_idx = origin_idx + lo_rel
        origin_px = float(highs[origin_idx])
        extreme_px = float(lows[extreme_idx])
        rng = origin_px - extreme_px
        if rng <= 1e-6 or extreme_idx - origin_idx < 3:
            return None
        fib_62 = extreme_px + 0.62 * rng
        fib_705 = extreme_px + 0.705 * rng
        fib_79 = extreme_px + 0.79 * rng
        tp_0 = extreme_px
        tp_27 = extreme_px - 0.27 * rng
        sl_px = origin_px + rng * 0.05

    # Fixed Range Volume Profile (20 bins) across [origin_idx .. extreme_idx]
    seg_h = highs[origin_idx : extreme_idx + 1]
    seg_l = lows[origin_idx : extreme_idx + 1]
    seg_v = vols[origin_idx : extreme_idx + 1]
    lo_b = float(np.min(seg_l))
    hi_b = float(np.max(seg_h))
    num_bins = 20
    edges = np.linspace(lo_b, hi_b, num_bins + 1)
    hist = np.zeros(num_bins, dtype=float)
    step = max(1e-9, (hi_b - lo_b) / num_bins)
    for hh, ll, vv in zip(seg_h, seg_l, seg_v):
        b0 = max(0, min(num_bins - 1, int((ll - lo_b) / step)))
        b1 = max(0, min(num_bins - 1, int((hh - lo_b) / step)))
        hist[b0 : b1 + 1] += vv / (b1 - b0 + 1)

    max_v = float(np.max(hist)) if np.max(hist) > 0 else 1.0
    poc_bin = int(np.argmax(hist))
    poc_px = float((edges[poc_bin] + edges[poc_bin + 1]) / 2.0)

    ote_low = min(fib_62, fib_79)
    ote_high = max(fib_62, fib_79)
    poc_in_ote = ote_low <= poc_px <= ote_high

    bins_out = [
        {
            "p_low": round(float(edges[k]), digits),
            "p_high": round(float(edges[k + 1]), digits),
            "pct": round(float(hist[k] / max_v), 3),
            "is_poc": k == poc_bin,
        }
        for k in range(num_bins)
    ]

    rr = round(abs(tp_0 - fib_705) / max(1e-6, abs(fib_705 - sl_px)), 2)
    detail = (
        f"OTE {bias}: Sweet Spot 0.705 di {fib_705:.{digits}f} (Zona {ote_low:.{digits}f}–{ote_high:.{digits}f}), "
        f"SL {sl_px:.{digits}f}, TP1 {tp_0:.{digits}f} / TP2 {tp_27:.{digits}f} (1:{rr}). "
        f"FRVP PoC di {poc_px:.{digits}f}"
        + (" ★ A+ KONFLUENSI (PoC di dalam OTE)!" if poc_in_ote else ".")
    )

    return {
        "direction": bias,
        "origin_ts": times[origin_idx],
        "extreme_ts": times[extreme_idx],
        "origin": round(origin_px, digits),
        "extreme": round(extreme_px, digits),
        "fib_62": round(fib_62, digits),
        "fib_705": round(fib_705, digits),
        "fib_79": round(fib_79, digits),
        "sl": round(sl_px, digits),
        "tp_0": round(tp_0, digits),
        "tp_27": round(tp_27, digits),
        "rr": rr,
        "poc": round(poc_px, digits),
        "poc_in_ote": poc_in_ote,
        "bins": bins_out,
        "detail": detail,
    }


def default_smt_partner(symbol: str) -> Tuple[str, bool]:
    """Return (correlated_partner_symbol, is_inverse)."""
    u = symbol.upper()
    if "XAU" in u or "GOLD" in u:
        return "XAGUSD", False
    if "XAG" in u or "SILVER" in u:
        return "XAUUSD", False
    if "NAS" in u or "USTEC" in u or "US100" in u:
        return "US500", False
    if "SP500" in u or "US500" in u or "SPX" in u:
        return "NAS100", False
    if "EUR" in u or "GBP" in u or "AUD" in u:
        return "DXY", True
    if "USDJPY" in u or "USDCAD" in u or "USDCHF" in u:
        return "DXY", False
    return "DXY", True


def default_crt_htf(timeframe: str) -> str:
    tf = timeframe.upper()
    if tf in ("M1", "M5"):
        return "H1"
    if tf == "M15":
        return "H4"
    if tf in ("H1", "H4"):
        return "D1"
    return "D1"


def build_auto_analysis_payload(
    symbol: str,
    timeframe: str,
    df_ltf: pd.DataFrame,
    df_htf: Optional[pd.DataFrame] = None,
    htf_timeframe: Optional[str] = None,
    pair_symbol: Optional[str] = None,
    df_pair: Optional[pd.DataFrame] = None,
    inverse_pair: bool = False,
    digits: int = 2,
    source: str = "auto_engine",
) -> Dict[str, Any]:
    """Build complete structured overlay payload for the interactive chart workstation."""
    work = _ensure_utc_index(df_ltf)
    ind = add_all_indicators(work)
    smc: SMCAnalysis = analyze_smc(work)

    htf_tf = htf_timeframe or default_crt_htf(timeframe)
    qt = compute_quarterly_theory(work, timeframe)
    crt = compute_crt_projection(work, df_htf, htf_tf)
    partner = pair_symbol or default_smt_partner(symbol)[0]
    ssmt = compute_ssmt_divergence(symbol, work, partner, df_pair, timeframe, inverse=inverse_pair)
    cup_handle = detect_cup_and_handle(work, digits=digits)
    order_flow = compute_order_flow_proxy(work)
    ote_poc = compute_ote_and_poc(work, smc, digits=digits)

    last_close = float(work["close"].iloc[-1])
    last_ts = int(work.index[-1].timestamp())
    e20_val = float(ema(work["close"], 20).iloc[-1])
    e50_val = float(ind["ema_50"].iloc[-1]) if pd.notna(ind["ema_50"].iloc[-1]) else e20_val
    vwap_val = float(ind["vwap"].iloc[-1]) if pd.notna(ind["vwap"].iloc[-1]) else last_close
    rsi_val = float(ind["rsi_14"].iloc[-1]) if pd.notna(ind["rsi_14"].iloc[-1]) else 50.0
    atr_val = float(ind["atr_14"].iloc[-1]) if pd.notna(ind["atr_14"].iloc[-1]) else max(0.01, last_close * 0.002)

    # Determine unified bias
    score = 0
    if last_close > e20_val and e20_val >= e50_val:
        score += 2
    elif last_close < e20_val and e20_val <= e50_val:
        score -= 2
    if smc.current_bias == "BULLISH":
        score += 2
    elif smc.current_bias == "BEARISH":
        score -= 2
    if ssmt.status == "BULLISH_SSMT":
        score += 2
    elif ssmt.status == "BEARISH_SSMT":
        score -= 2
    elif ssmt.status == "ALIGNED_BULL":
        score += 1
    elif ssmt.status == "ALIGNED_BEAR":
        score -= 1
    if crt is not None:
        if crt.sweep_status == "BULLISH_TURTLE_SOUP":
            score += 2
        elif crt.sweep_status == "BEARISH_TURTLE_SOUP":
            score -= 2
    if cup_handle is not None:
        ch_weight = 2 if cup_handle.status == "BREAKOUT" else 1
        score += ch_weight if cup_handle.direction == "BULLISH" else -ch_weight
    if order_flow["status"] in ("BUYER_DOMINANT", "BULLISH_CVD_DIV"):
        score += 1
    elif order_flow["status"] in ("SELLER_DOMINANT", "BEARISH_CVD_DIV"):
        score -= 1

    bias = "BULLISH" if score >= 2 else ("BEARISH" if score <= -2 else "NEUTRAL")

    # Export clean zones (recent active FVGs with C.E + active OBs)
    zones: List[Dict[str, Any]] = []
    for fvg in smc.active_bullish_fvgs[-3:] + smc.active_bearish_fvgs[-3:]:
        ce = (fvg.top + fvg.bottom) / 2.0
        zones.append(
            {
                "kind": "FVG",
                "direction": fvg.direction,
                "start_ts": int(fvg.time.timestamp()),
                "top": round(fvg.top, digits),
                "bottom": round(fvg.bottom, digits),
                "ce": round(ce, digits),
                "label": f"{'Bull' if fvg.direction == 'BULLISH' else 'Bear'} FVG · C.E {ce:.{digits}f}",
            }
        )

    for ob in smc.active_order_blocks[-4:]:
        zones.append(
            {
                "kind": "OB",
                "direction": ob.direction,
                "start_ts": int(ob.time.timestamp()),
                "top": round(ob.top, digits),
                "bottom": round(ob.bottom, digits),
                "ce": round((ob.top + ob.bottom) / 2.0, digits),
                "label": f"{'Bull' if ob.direction == 'BULLISH' else 'Bear'} OB ({ob.bottom:.{digits}f}–{ob.top:.{digits}f})",
            }
        )

    # Structure lines (BOS / CHoCH + BSL / SSL)
    structures: List[Dict[str, Any]] = []
    for ev in smc.structure_events[-5:]:
        structures.append(
            {
                "type": ev.event_type,
                "direction": ev.direction,
                "price": round(ev.broken_level, digits),
                "start_ts": int(ev.swing_time.timestamp()),
                "end_ts": int(ev.time.timestamp()),
                "label": f"{ev.event_type} {'▲' if ev.direction == 'BULLISH' else '▼'} {ev.broken_level:.{digits}f}",
            }
        )

    # Key horizontal lines (BSL, SSL, True Day Open)
    key_levels: List[Dict[str, Any]] = []
    recent_hi = float(work["high"].tail(40).max())
    recent_lo = float(work["low"].tail(40).min())
    hi_ts = int(work["high"].tail(40).idxmax().timestamp())
    lo_ts = int(work["low"].tail(40).idxmin().timestamp())
    key_levels.append(
        {"kind": "BSL", "price": round(recent_hi, digits), "start_ts": hi_ts, "label": f"BSL {recent_hi:.{digits}f}"}
    )
    key_levels.append(
        {"kind": "SSL", "price": round(recent_lo, digits), "start_ts": lo_ts, "label": f"SSL {recent_lo:.{digits}f}"}
    )
    if qt["true_day_open"] is not None:
        tdo = qt["true_day_open"]
        key_levels.append(
            {
                "kind": "TDO",
                "price": round(tdo["price"], digits),
                "start_ts": tdo["ts"],
                "label": f"TDO {tdo['price']:.{digits}f}",
            }
        )

    # Projected Scenario A (with bias) & Scenario B (invalidation/counter) + RR Box
    step_sec = 900 if timeframe.upper() == "M15" else (300 if timeframe.upper() == "M5" else 3600)
    scenarios: List[Dict[str, Any]] = []
    rr_box: Optional[Dict[str, Any]] = None

    if bias == "BULLISH":
        pullback = max(recent_lo, round(last_close - 0.6 * atr_val, digits))
        sl_lvl = round(pullback - 1.2 * atr_val, digits)
        tp_lvl = round(max(recent_hi, pullback + 2.4 * atr_val), digits)
        scenarios.append(
            {
                "name": "Skenario A (BUY Pullback)",
                "color": "bull",
                "points": [
                    {"ts": last_ts, "price": round(last_close, digits)},
                    {"ts": last_ts + 3 * step_sec, "price": pullback},
                    {"ts": last_ts + 8 * step_sec, "price": tp_lvl},
                ],
            }
        )
        scenarios.append(
            {
                "name": "Skenario B (Batal / Sweep)",
                "color": "bear",
                "points": [
                    {"ts": last_ts, "price": round(last_close, digits)},
                    {"ts": last_ts + 3 * step_sec, "price": round(last_close + 0.5 * atr_val, digits)},
                    {"ts": last_ts + 8 * step_sec, "price": round(sl_lvl - 0.6 * atr_val, digits)},
                ],
            }
        )
        rr_box = {
            "side": "BUY",
            "start_ts": last_ts + 2 * step_sec,
            "end_ts": last_ts + 8 * step_sec,
            "entry": pullback,
            "sl": sl_lvl,
            "tp": tp_lvl,
            "rr": round(abs(tp_lvl - pullback) / max(1e-6, abs(pullback - sl_lvl)), 2),
        }
    elif bias == "BEARISH":
        pullback = min(recent_hi, round(last_close + 0.6 * atr_val, digits))
        sl_lvl = round(pullback + 1.2 * atr_val, digits)
        tp_lvl = round(min(recent_lo, pullback - 2.4 * atr_val), digits)
        scenarios.append(
            {
                "name": "Skenario A (SELL Pullback)",
                "color": "bear",
                "points": [
                    {"ts": last_ts, "price": round(last_close, digits)},
                    {"ts": last_ts + 3 * step_sec, "price": pullback},
                    {"ts": last_ts + 8 * step_sec, "price": tp_lvl},
                ],
            }
        )
        scenarios.append(
            {
                "name": "Skenario B (CHoCH Naik)",
                "color": "bull",
                "points": [
                    {"ts": last_ts, "price": round(last_close, digits)},
                    {"ts": last_ts + 3 * step_sec, "price": round(last_close - 0.5 * atr_val, digits)},
                    {"ts": last_ts + 8 * step_sec, "price": round(sl_lvl + 0.6 * atr_val, digits)},
                ],
            }
        )
        rr_box = {
            "side": "SELL",
            "start_ts": last_ts + 2 * step_sec,
            "end_ts": last_ts + 8 * step_sec,
            "entry": pullback,
            "sl": sl_lvl,
            "tp": tp_lvl,
            "rr": round(abs(pullback - tp_lvl) / max(1e-6, abs(sl_lvl - pullback)), 2),
        }
    else:
        scenarios.append(
            {
                "name": "Skenario A (Break Atas)",
                "color": "bull",
                "points": [
                    {"ts": last_ts, "price": round(last_close, digits)},
                    {"ts": last_ts + 4 * step_sec, "price": round(last_close + 1.2 * atr_val, digits)},
                    {"ts": last_ts + 8 * step_sec, "price": round(recent_hi, digits)},
                ],
            }
        )
        scenarios.append(
            {
                "name": "Skenario B (Break Bawah)",
                "color": "bear",
                "points": [
                    {"ts": last_ts, "price": round(last_close, digits)},
                    {"ts": last_ts + 4 * step_sec, "price": round(last_close - 1.2 * atr_val, digits)},
                    {"ts": last_ts + 8 * step_sec, "price": round(recent_lo, digits)},
                ],
            }
        )

    notes: List[str] = [
        f"Struktur SMC: {smc.current_bias} | EMA20 {e20_val:.{digits}f} vs EMA50 {e50_val:.{digits}f} | RSI {rsi_val:.1f} | VWAP {vwap_val:.{digits}f}",
        ssmt.detail,
    ]
    if qt["current"]:
        q_cur = qt["current"]
        notes.append(f"Quarterly Theory: {q_cur['macro_session']} {q_cur['quarter']} ({q_cur['phase']}) — {q_cur['label']}")
    if crt is not None:
        notes.append(crt.sweep_detail)
    if cup_handle is not None:
        notes.append(cup_handle.detail)
    if ote_poc is not None:
        notes.append(ote_poc["detail"])
    notes.append(order_flow["detail"])

    return {
        "symbol": symbol.upper(),
        "timeframe": timeframe.upper(),
        "source": source,
        "generated_at_wita": datetime.now(WITA_TZ).strftime("%Y-%m-%d %H:%M:%S WITA"),
        "bias": bias,
        "title": f"{symbol.upper()} {timeframe.upper()} — {bias} ({'Auto-Scan' if source == 'auto_engine' else 'Analisa AI'})",
        "summary": notes[0],
        "notes": notes,
        "metrics": {
            "last_close": round(last_close, digits),
            "ema20": round(e20_val, digits),
            "ema50": round(e50_val, digits),
            "vwap": round(vwap_val, digits),
            "rsi14": round(rsi_val, 1),
            "atr14": round(atr_val, digits),
            "smc_bias": smc.current_bias,
        },
        "zones": zones,
        "structures": structures,
        "key_levels": key_levels,
        "quarterly": qt,
        "crt": asdict(crt) if crt is not None else None,
        "ssmt": asdict(ssmt),
        "cup_handle": asdict(cup_handle) if cup_handle is not None else None,
        "ote_poc": ote_poc,
        "order_flow": order_flow,
        "scenarios": scenarios,
        "rr_box": rr_box,
    }
