from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, List, Optional

import pandas as pd

from src.analysis.indicators import add_all_indicators
from src.analysis.news_guard import NewsGuardStatus, evaluate_news_window
from src.analysis.sessions import SessionStatus, classify_market_regime, classify_session
from src.analysis.smc import SMCAnalysis, analyze_smc
from src.data.models import NewsEvent, SymbolSpec, TickQuote


@dataclass(frozen=True)
class ScreenerSignalRow:
    symbol: str
    timeframe: str
    last_price: float
    spread_pips: float
    spread_ok: bool
    session: str
    news_level: str
    regime: str
    htf_bias: str
    ltf_trigger: str
    ema_trend: str
    rsi_14: float
    adx_14: float
    atr_pips: float
    vwap_pos: str
    smc_zone: str
    score: int  # -100 to +100
    verdict: str  # "STRONG BUY" | "BUY SETUP" | "STRONG SELL" | "SELL SETUP" | "WAIT" | "CAUTION (SPREAD/NEWS)"
    suggested_sl: Optional[float]
    suggested_tp: Optional[float]
    reason: str
    source: str


def evaluate_pair_timeframe(
    symbol: str,
    timeframe: str,
    df_ltf: pd.DataFrame,
    spec: SymbolSpec,
    df_htf: Optional[pd.DataFrame] = None,
    tick: Optional[TickQuote] = None,
    max_spread_pips: float = 3.0,
    news_events: Optional[List[NewsEvent]] = None,
    source: str = "mt5",
) -> ScreenerSignalRow:
    if df_ltf.empty or len(df_ltf) < 30:
        return ScreenerSignalRow(
            symbol=symbol,
            timeframe=timeframe,
            last_price=0.0,
            spread_pips=0.0,
            spread_ok=False,
            session="UNKNOWN",
            news_level="CLEAR",
            regime="UNKNOWN",
            htf_bias="NEUTRAL",
            ltf_trigger="NONE",
            ema_trend="NEUTRAL",
            rsi_14=50.0,
            adx_14=0.0,
            atr_pips=0.0,
            vwap_pos="NEUTRAL",
            smc_zone="-",
            score=0,
            verdict="WAIT",
            suggested_sl=None,
            suggested_tp=None,
            reason="Data candle belum cukup.",
            source=source,
        )

    ind = add_all_indicators(df_ltf)
    smc_ltf: SMCAnalysis = analyze_smc(df_ltf, swing_left=3, swing_right=3)
    regime = classify_market_regime(df_ltf, spec)

    last_row = ind.iloc[-1]
    last_close = float(tick.bid if tick else last_row["close"])
    cur_spread = float(
        tick.spread_pips
        if tick is not None
        else (last_row["spread_pips"] if "spread_pips" in ind.columns else spec.spread_pips)
    )
    spread_ok = cur_spread <= max_spread_pips

    now_utc = tick.time_utc if tick else df_ltf.index[-1].to_pydatetime()
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    sess: SessionStatus = classify_session(now_utc)
    ng: NewsGuardStatus = evaluate_news_window(now_utc, symbol, news_events or [])

    # HTF Bias
    htf_bias = smc_ltf.current_bias
    if df_htf is not None and len(df_htf) >= 35:
        htf_ind = add_all_indicators(df_htf)
        htf_smc = analyze_smc(df_htf, swing_left=3, swing_right=3)
        h_last = htf_ind.iloc[-1]
        e21 = float(h_last["ema_21"]) if pd.notna(h_last["ema_21"]) else float(h_last["close"])
        e50 = float(h_last["ema_50"]) if pd.notna(h_last["ema_50"]) else float(h_last["close"])
        if htf_smc.current_bias == "BULLISH" and float(h_last["close"]) > e21 >= e50:
            htf_bias = "BULLISH"
        elif htf_smc.current_bias == "BEARISH" and float(h_last["close"]) < e21 <= e50:
            htf_bias = "BEARISH"
        elif float(h_last["close"]) > e50:
            htf_bias = "BULLISH"
        elif float(h_last["close"]) < e50:
            htf_bias = "BEARISH"

    # Indicators on LTF
    e9 = float(last_row["ema_9"]) if pd.notna(last_row["ema_9"]) else last_close
    e21_l = float(last_row["ema_21"]) if pd.notna(last_row["ema_21"]) else last_close
    e50_l = float(last_row["ema_50"]) if pd.notna(last_row["ema_50"]) else last_close
    vwap_val = float(last_row["vwap"]) if pd.notna(last_row["vwap"]) else last_close
    cur_rsi = float(last_row["rsi_14"])
    cur_adx = float(last_row["adx_14"])
    cur_atr = max(float(last_row["atr_14"]) if pd.notna(last_row["atr_14"]) else spec.pip_size * 5.0, spec.pip_size * 2.0)
    atr_pips = cur_atr / spec.pip_size

    ema_trend = "BULLISH" if (e9 > e21_l and last_close > e50_l) else (
        "BEARISH" if (e9 < e21_l and last_close < e50_l) else "MIXED"
    )
    vwap_pos = "ABOVE" if last_close >= vwap_val else "BELOW"

    # LTF SMC context & recent triggers (within last 3 bars)
    n = len(df_ltf)
    recent_sweeps = [sw for sw in smc_ltf.sweeps if sw.idx >= n - 4]
    recent_struct = [ev for ev in smc_ltf.structure_events if ev.idx >= n - 4]

    in_bull_fvg = any(f.bottom <= last_close <= f.top for f in smc_ltf.active_bullish_fvgs[-3:])
    in_bear_fvg = any(f.bottom <= last_close <= f.top for f in smc_ltf.active_bearish_fvgs[-3:])
    in_bull_ob = any(
        ob.direction == "BULLISH" and ob.bottom <= last_close <= ob.top
        for ob in smc_ltf.active_order_blocks[-4:]
    )
    in_bear_ob = any(
        ob.direction == "BEARISH" and ob.bottom <= last_close <= ob.top
        for ob in smc_ltf.active_order_blocks[-4:]
    )

    smc_zones: List[str] = []
    if in_bull_fvg:
        smc_zones.append("In Bull FVG")
    if in_bear_fvg:
        smc_zones.append("In Bear FVG")
    if in_bull_ob:
        smc_zones.append("In Bull OB")
    if in_bear_ob:
        smc_zones.append("In Bear OB")

    ltf_triggers: List[str] = []
    score = 0
    reasons: List[str] = []

    if htf_bias == "BULLISH":
        score += 25
        reasons.append("HTF Bullish")
    elif htf_bias == "BEARISH":
        score -= 25
        reasons.append("HTF Bearish")

    if ema_trend == "BULLISH":
        score += 15
    elif ema_trend == "BEARISH":
        score -= 15

    if vwap_pos == "ABOVE":
        score += 10
    else:
        score -= 10

    if in_bull_fvg or in_bull_ob:
        score += 20
        reasons.append("Retest Zona Demand/FVG Bullish")
    if in_bear_fvg or in_bear_ob:
        score -= 20
        reasons.append("Retest Zona Supply/FVG Bearish")

    for sw in recent_sweeps:
        if sw.direction == "BULLISH_SWEEP":
            score += 20
            ltf_triggers.append("Bull Sweep")
            reasons.append("Liquidity Sweep Low")
        else:
            score -= 20
            ltf_triggers.append("Bear Sweep")
            reasons.append("Liquidity Sweep High")

    for ev in recent_struct:
        if ev.direction == "BULLISH":
            score += 15
            ltf_triggers.append(f"Bull {ev.event_type}")
            reasons.append(f"Bullish {ev.event_type}")
        else:
            score -= 15
            ltf_triggers.append(f"Bear {ev.event_type}")
            reasons.append(f"Bearish {ev.event_type}")

    if 50 <= cur_rsi <= 70 and score > 0:
        score += 10
    elif 30 <= cur_rsi <= 50 and score < 0:
        score -= 10
    elif cur_rsi > 75 and score > 0:
        score -= 10  # overbought caution
    elif cur_rsi < 25 and score < 0:
        score += 10  # oversold caution

    score = max(-100, min(100, int(score)))

    blocked_by_news = ng.level == "BLOCKED_NEWS_WINDOW"
    if not spread_ok or blocked_by_news or sess.is_rollover:
        verdict = "CAUTION (SPREAD/NEWS)"
        if not spread_ok:
            reasons.append(f"Spread tinggi ({cur_spread:.2f} > {max_spread_pips:.2f} pips)")
        if blocked_by_news:
            reasons.append(ng.message)
        if sess.is_rollover:
            reasons.append("Sesi Rollover (likuiditas tipis)")
    elif score >= 60:
        verdict = "STRONG BUY"
    elif score >= 35:
        verdict = "BUY SETUP"
    elif score <= -60:
        verdict = "STRONG SELL"
    elif score <= -35:
        verdict = "SELL SETUP"
    else:
        verdict = "WAIT"

    sl_px: Optional[float] = None
    tp_px: Optional[float] = None
    if score >= 35:
        sl_dist = cur_atr * 1.5
        sl_px = round(last_close - sl_dist, spec.digits)
        tp_px = round(last_close + sl_dist * 2.0, spec.digits)
    elif score <= -35:
        sl_dist = cur_atr * 1.5
        sl_px = round(last_close + sl_dist, spec.digits)
        tp_px = round(last_close - sl_dist * 2.0, spec.digits)

    return ScreenerSignalRow(
        symbol=symbol,
        timeframe=timeframe,
        last_price=round(last_close, spec.digits),
        spread_pips=round(cur_spread, 2),
        spread_ok=spread_ok,
        session=sess.primary_session,
        news_level=ng.level,
        regime=regime.regime,
        htf_bias=htf_bias,
        ltf_trigger=", ".join(ltf_triggers) if ltf_triggers else "-",
        ema_trend=ema_trend,
        rsi_14=round(cur_rsi, 1),
        adx_14=round(cur_adx, 1),
        atr_pips=round(atr_pips, 2),
        vwap_pos=vwap_pos,
        smc_zone=", ".join(smc_zones) if smc_zones else "-",
        score=score,
        verdict=verdict,
        suggested_sl=sl_px,
        suggested_tp=tp_px,
        reason=" | ".join(reasons) if reasons else "Menunggu konfirmasi struktur/indikator.",
        source=source,
    )
