from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from config.settings import INTERMARKET_PANEL_SYMBOLS
from src.analysis.indicators import ema
from src.analysis.smc import detect_swing_points


@dataclass(frozen=True)
class IntermarketInsight:
    symbol: str
    label: str
    role: str
    last_price: float
    pct_change_window: float
    trend_bias: str  # "UP" | "DOWN" | "FLAT"
    implication: str
    source: str


@dataclass(frozen=True)
class SMTDivergence:
    pair_a: str
    pair_b: str
    divergence_type: str  # "BULLISH_SMT" | "BEARISH_SMT" | "NONE"
    description: str


def compute_correlation_matrix(
    bars_by_symbol: Dict[str, pd.DataFrame], lookback: int = 200
) -> pd.DataFrame:
    """Compute Pearson correlation matrix on aligned log-returns."""
    series_map: Dict[str, pd.Series] = {}
    for sym, df in bars_by_symbol.items():
        if df.empty or len(df) < 10:
            continue
        close = df["close"].astype(float)
        close = close.where(close > 0.0)
        log_ret = np.log(close / close.shift(1)).dropna()
        if len(log_ret) > lookback:
            log_ret = log_ret.iloc[-lookback:]
        series_map[sym] = log_ret

    if len(series_map) < 2:
        return pd.DataFrame()

    aligned = pd.DataFrame(series_map).dropna(how="any")
    if len(aligned) < 10:
        # Fallback to pairwise min_periods if timestamps differ slightly (e.g. XAUUSD vs EURUSD)
        aligned = pd.DataFrame(series_map)
        return aligned.corr(min_periods=10).round(3)
    return aligned.corr().round(3)


def _interpret_intermarket(symbol: str, pct_change: float, trend_bias: str) -> str:
    up = trend_bias == "UP" or pct_change > 0.15
    down = trend_bias == "DOWN" or pct_change < -0.15
    if symbol == "USOIL":
        if up:
            return "Minyak menguat -> potensi tekanan naik ekspektasi Headline CPI (hawkish USD jika berlanjut)."
        if down:
            return "Minyak melemah -> tekanan inflasi energi mereda (cenderung dovish)."
        return "Minyak relatif datar -> kontribusi netral terhadap ekspektasi inflasi energi."
    if symbol == "DXY":
        if up:
            return "DXY menguat -> tekanan turun pada EURUSD, GBPUSD, XAUUSD; dorongan naik pada USDJPY."
        if down:
            return "DXY melemah -> mendukung kenaikan EURUSD, GBPUSD, XAUUSD; menekan USDJPY."
        return "DXY konsolidasi -> tunggu breakout DXY sebelum entry agresif pair USD."
    if symbol == "US10Y":
        if up:
            return "Yield 10Y AS naik -> suportif bagi USDJPY, menekan XAUUSD (opportunity cost emas naik)."
        if down:
            return "Yield 10Y AS turun -> positif bagi XAUUSD dan menekan USDJPY."
        return "Yield 10Y AS stabil -> perhatikan lonjakan yield saat rilis CPI/NFP."
    if symbol == "US500":
        if up:
            return "Ekuitas AS Risk-On -> sentimen positif; waspadai pelemahan safe-haven USD."
        if down:
            return "Ekuitas AS Risk-Off -> hati-hati safe-haven flow ke USD atau JPY."
        return "Indeks saham AS netral/sideways."
    if symbol == "XAGUSD":
        if up:
            return "Silver menguat -> mendukung momentum bullish logam mulia (cek SMT dengan XAUUSD)."
        if down:
            return "Silver melemah -> konfirmasi tekanan bearish sektor logam mulia."
        return "Silver konsolidasi."
    return "Pantau konfirmasi searah sebelum entry."


def analyze_intermarket_panel(
    bars_by_symbol: Dict[str, pd.DataFrame],
    sources_by_symbol: Dict[str, str],
    change_bars: int = 24,
) -> List[IntermarketInsight]:
    insights: List[IntermarketInsight] = []
    for sym, meta in INTERMARKET_PANEL_SYMBOLS.items():
        df = bars_by_symbol.get(sym, pd.DataFrame())
        if df.empty or len(df) < 5:
            continue

        closes = df["close"].astype(float)
        last_price = float(closes.iloc[-1])
        ref_idx = max(0, len(closes) - 1 - min(change_bars, len(closes) - 1))
        ref_price = float(closes.iloc[ref_idx])
        pct_change = ((last_price - ref_price) / ref_price * 100.0) if ref_price != 0 else 0.0

        ema21 = ema(closes, min(21, len(closes))).iloc[-1]
        if last_price > ema21 and pct_change > 0.05:
            bias = "UP"
        elif last_price < ema21 and pct_change < -0.05:
            bias = "DOWN"
        else:
            bias = "FLAT"

        insights.append(
            IntermarketInsight(
                symbol=sym,
                label=meta["label"],
                role=meta["role"],
                last_price=round(last_price, 4),
                pct_change_window=round(pct_change, 2),
                trend_bias=bias,
                implication=_interpret_intermarket(sym, pct_change, bias),
                source=sources_by_symbol.get(sym, "none"),
            )
        )
    return insights


def detect_smt_divergence(
    df_a: pd.DataFrame,
    df_b: pd.DataFrame,
    name_a: str,
    name_b: str,
    inverse_correlation: bool = False,
) -> SMTDivergence:
    """Detect simple Smart Money Technique (SMT) divergence on recent two confirmed swings."""
    if df_a.empty or df_b.empty or len(df_a) < 25 or len(df_b) < 25:
        return SMTDivergence(name_a, name_b, "NONE", "Data belum cukup untuk SMT Divergence.")

    sw_a = detect_swing_points(df_a.iloc[-100:], left=3, right=3)
    sw_b = detect_swing_points(df_b.iloc[-100:], left=3, right=3)

    a_highs = [s for s in sw_a if s.kind == "HIGH"]
    a_lows = [s for s in sw_a if s.kind == "LOW"]
    b_highs = [s for s in sw_b if s.kind == "HIGH"]
    b_lows = [s for s in sw_b if s.kind == "LOW"]

    if not inverse_correlation:
        # Positive correlation (e.g. EURUSD & GBPUSD, or XAUUSD & XAGUSD)
        if len(a_lows) >= 2 and len(b_lows) >= 2:
            a_ll = a_lows[-1].price < a_lows[-2].price
            b_hl = b_lows[-1].price > b_lows[-2].price
            a_hl = a_lows[-1].price > a_lows[-2].price
            b_ll = b_lows[-1].price < b_lows[-2].price
            if (a_ll and b_hl) or (a_hl and b_ll):
                return SMTDivergence(
                    name_a,
                    name_b,
                    "BULLISH_SMT",
                    f"Bullish SMT: {name_a} vs {name_b} gagal membuat Lower Low bersamaan (indikasi akumulasi/pembalikan naik).",
                )

        if len(a_highs) >= 2 and len(b_highs) >= 2:
            a_hh = a_highs[-1].price > a_highs[-2].price
            b_lh = b_highs[-1].price < b_highs[-2].price
            a_lh = a_highs[-1].price < a_highs[-2].price
            b_hh = b_highs[-1].price > b_highs[-2].price
            if (a_hh and b_lh) or (a_lh and b_hh):
                return SMTDivergence(
                    name_a,
                    name_b,
                    "BEARISH_SMT",
                    f"Bearish SMT: {name_a} vs {name_b} gagal membuat Higher High bersamaan (indikasi distribusi/pembalikan turun).",
                )
    else:
        # Inverse correlation (e.g. EURUSD vs DXY)
        if len(a_lows) >= 2 and len(b_highs) >= 2:
            a_ll = a_lows[-1].price < a_lows[-2].price
            b_lh = b_highs[-1].price < b_highs[-2].price
            if a_ll and b_lh:
                return SMTDivergence(
                    name_a,
                    name_b,
                    "BULLISH_SMT",
                    f"Bullish SMT: {name_a} cetak Lower Low sementara {name_b} gagal cetak Higher High.",
                )
        if len(a_highs) >= 2 and len(b_lows) >= 2:
            a_hh = a_highs[-1].price > a_highs[-2].price
            b_hl = b_lows[-1].price > b_lows[-2].price
            if a_hh and b_hl:
                return SMTDivergence(
                    name_a,
                    name_b,
                    "BEARISH_SMT",
                    f"Bearish SMT: {name_a} cetak Higher High sementara {name_b} gagal cetak Lower Low.",
                )

    return SMTDivergence(name_a, name_b, "NONE", f"Belum terdeteksi SMT Divergence antara {name_a} dan {name_b}.")
