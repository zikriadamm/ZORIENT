from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from src.analysis.indicators import adx, atr, ema, rsi, session_vwap
from src.analysis.sessions import classify_session
from src.analysis.smc import analyze_smc
from src.data.models import SymbolSpec


@dataclass(frozen=True)
class StrategySignal:
    bar_idx: int
    direction: int  # 1 = BUY, -1 = SELL, 0 = NONE
    sl_price: float
    tp_price: float
    reason: str = ""


STRATEGY_REGISTRY: Dict[str, Dict[str, Any]] = {
    "SMC FVG + Trend": {
        "description": "Entry searah tren (EMA50/200 & struktur SMC) saat harga retest ke Fair Value Gap aktif dengan konfirmasi penolakan candle.",
        "default_params": {
            "ema_fast": 50,
            "ema_slow": 200,
            "rr_ratio": 2.0,
            "atr_buffer": 0.5,
            "min_fvg_atr": 0.2,
            "session_filter": "ACTIVE_LONDON_NY",
        },
    },
    "Liquidity Sweep Reversal": {
        "description": "Entry reversal setelah liquidity sweep (stop-hunt wick di atas swing high / di bawah swing low) dikonfirmasi oleh RSI & close kembali masuk range.",
        "default_params": {
            "swing_lr": 3,
            "rsi_buy_max": 45.0,
            "rsi_sell_min": 55.0,
            "rr_ratio": 2.0,
            "atr_buffer": 0.6,
            "session_filter": "ALL",
        },
    },
    "EMA + VWAP + RSI Scalp": {
        "description": "Scalping momentum searah EMA cepat/lambat, posisi terhadap session VWAP, filter ADX anti-chop, dan RSI terarah.",
        "default_params": {
            "ema_fast": 9,
            "ema_slow": 21,
            "min_adx": 20.0,
            "atr_sl_mult": 1.5,
            "rr_ratio": 1.8,
            "session_filter": "ACTIVE_LONDON_NY",
        },
    },
    "Asian Range Breakout": {
        "description": "Breakout rentang Asian Session (00:00-07:00 UTC) pada awal sesi London/NY dengan konfirmasi volume/ATR.",
        "default_params": {
            "rr_ratio": 2.0,
            "atr_sl_mult": 1.5,
            "max_trades_per_day": 2,
            "session_filter": "LONDON_NY",
        },
    },
}


def _session_allowed(ts: pd.Timestamp, mode: str) -> bool:
    if mode == "ALL":
        return True
    dt = ts.to_pydatetime()
    st = classify_session(dt)
    if st.is_rollover or st.liquidity_grade == "WEEKEND_CLOSED":
        return False
    if mode == "ACTIVE_LONDON_NY":
        return any(s in ("LONDON", "NEW_YORK") for s in st.active_sessions)
    if mode == "LONDON_NY":
        return st.primary_session in ("LONDON", "LONDON_NY_OVERLAP", "NEW_YORK")
    return True


def generate_strategy_signals(
    df: pd.DataFrame,
    spec: SymbolSpec,
    strategy_name: str,
    params: Optional[Dict[str, Any]] = None,
) -> List[StrategySignal]:
    """Strictly causal signal generator: signal at bar i only uses information available at bar i."""
    if df.empty or len(df) < 40:
        return []

    cfg = dict(STRATEGY_REGISTRY[strategy_name]["default_params"])
    if params:
        cfg.update(params)

    if strategy_name == "SMC FVG + Trend":
        return _strat_smc_fvg_trend(df, spec, cfg)
    if strategy_name == "Liquidity Sweep Reversal":
        return _strat_liquidity_sweep(df, spec, cfg)
    if strategy_name == "EMA + VWAP + RSI Scalp":
        return _strat_ema_vwap_rsi(df, spec, cfg)
    if strategy_name == "Asian Range Breakout":
        return _strat_asian_breakout(df, spec, cfg)
    raise ValueError(f"Strategi tidak dikenal: {strategy_name}")


def _strat_smc_fvg_trend(
    df: pd.DataFrame, spec: SymbolSpec, cfg: Dict[str, Any]
) -> List[StrategySignal]:
    ema_f = ema(df["close"], int(cfg["ema_fast"]))
    ema_s = ema(df["close"], int(cfg["ema_slow"]))
    atr_s = atr(df, 14).fillna(spec.pip_size * 5.0)
    smc = analyze_smc(df, swing_left=3, swing_right=3, min_fvg_atr_ratio=float(cfg["min_fvg_atr"]))

    opens = df["open"].to_numpy(dtype=float)
    highs = df["high"].to_numpy(dtype=float)
    lows = df["low"].to_numpy(dtype=float)
    closes = df["close"].to_numpy(dtype=float)
    times = df.index

    rr = float(cfg["rr_ratio"])
    buf = float(cfg["atr_buffer"])
    sess_mode = str(cfg.get("session_filter", "ACTIVE_LONDON_NY"))
    signals: List[StrategySignal] = []

    for i in range(30, len(df) - 1):
        if not _session_allowed(times[i], sess_mode):
            continue
        ef = float(ema_f.iloc[i]) if pd.notna(ema_f.iloc[i]) else closes[i]
        es = float(ema_s.iloc[i]) if pd.notna(ema_s.iloc[i]) else closes[i]
        cur_atr = max(float(atr_s.iloc[i]), spec.pip_size * 2.0)

        # Active causal FVGs at bar i: created strictly before bar i, not yet mitigated before i
        active_bull_fvgs = [
            f
            for f in smc.fvgs
            if f.direction == "BULLISH"
            and f.created_idx < i
            and (f.mitigated_idx is None or f.mitigated_idx >= i)
        ]
        active_bear_fvgs = [
            f
            for f in smc.fvgs
            if f.direction == "BEARISH"
            and f.created_idx < i
            and (f.mitigated_idx is None or f.mitigated_idx >= i)
        ]

        bull_bias = (closes[i] > es and ef >= es) or int(smc.trend_series.iloc[i]) == 1
        bear_bias = (closes[i] < es and ef <= es) or int(smc.trend_series.iloc[i]) == -1

        if bull_bias and active_bull_fvgs and closes[i] > opens[i]:
            recent_fvg = active_bull_fvgs[-1]
            if lows[i] <= recent_fvg.top and closes[i] >= recent_fvg.bottom:
                sl = min(lows[i], recent_fvg.bottom) - cur_atr * buf
                risk = max(closes[i] - sl, cur_atr * 0.6)
                sl = closes[i] - risk
                tp = closes[i] + risk * rr
                signals.append(
                    StrategySignal(i, 1, sl, tp, "Bullish FVG retest searah tren + rejection close")
                )
                continue

        if bear_bias and active_bear_fvgs and closes[i] < opens[i]:
            recent_fvg = active_bear_fvgs[-1]
            if highs[i] >= recent_fvg.bottom and closes[i] <= recent_fvg.top:
                sl = max(highs[i], recent_fvg.top) + cur_atr * buf
                risk = max(sl - closes[i], cur_atr * 0.6)
                sl = closes[i] + risk
                tp = closes[i] - risk * rr
                signals.append(
                    StrategySignal(i, -1, sl, tp, "Bearish FVG retest searah tren + rejection close")
                )

    return signals


def _strat_liquidity_sweep(
    df: pd.DataFrame, spec: SymbolSpec, cfg: Dict[str, Any]
) -> List[StrategySignal]:
    lr = int(cfg["swing_lr"])
    smc = analyze_smc(df, swing_left=lr, swing_right=lr)
    rsi_s = rsi(df["close"], 14)
    atr_s = atr(df, 14).fillna(spec.pip_size * 5.0)
    closes = df["close"].to_numpy(dtype=float)
    times = df.index

    rr = float(cfg["rr_ratio"])
    buf = float(cfg["atr_buffer"])
    rsi_buy_max = float(cfg["rsi_buy_max"])
    rsi_sell_min = float(cfg["rsi_sell_min"])
    sess_mode = str(cfg.get("session_filter", "ALL"))

    sweep_by_idx = {sw.idx: sw for sw in smc.sweeps}
    signals: List[StrategySignal] = []

    for i in range(25, len(df) - 1):
        sw = sweep_by_idx.get(i)
        if sw is None or not _session_allowed(times[i], sess_mode):
            continue
        cur_atr = max(float(atr_s.iloc[i]), spec.pip_size * 2.0)
        cur_rsi = float(rsi_s.iloc[i])

        if sw.direction == "BULLISH_SWEEP" and cur_rsi <= rsi_buy_max:
            sl = sw.wick_extreme - cur_atr * buf
            risk = max(closes[i] - sl, cur_atr * 0.6)
            tp = closes[i] + risk * rr
            signals.append(
                StrategySignal(i, 1, closes[i] - risk, tp, f"Bullish Liquidity Sweep @ {sw.swept_level:.{spec.digits}f}")
            )
        elif sw.direction == "BEARISH_SWEEP" and cur_rsi >= rsi_sell_min:
            sl = sw.wick_extreme + cur_atr * buf
            risk = max(sl - closes[i], cur_atr * 0.6)
            tp = closes[i] - risk * rr
            signals.append(
                StrategySignal(i, -1, closes[i] + risk, tp, f"Bearish Liquidity Sweep @ {sw.swept_level:.{spec.digits}f}")
            )

    return signals


def _strat_ema_vwap_rsi(
    df: pd.DataFrame, spec: SymbolSpec, cfg: Dict[str, Any]
) -> List[StrategySignal]:
    ef = ema(df["close"], int(cfg["ema_fast"]))
    es = ema(df["close"], int(cfg["ema_slow"]))
    vwap_s = session_vwap(df)
    rsi_s = rsi(df["close"], 14)
    adx_s, _, _ = adx(df, 14)
    atr_s = atr(df, 14).fillna(spec.pip_size * 5.0)

    closes = df["close"].to_numpy(dtype=float)
    times = df.index
    min_adx = float(cfg["min_adx"])
    atr_sl = float(cfg["atr_sl_mult"])
    rr = float(cfg["rr_ratio"])
    sess_mode = str(cfg.get("session_filter", "ACTIVE_LONDON_NY"))
    signals: List[StrategySignal] = []

    for i in range(30, len(df) - 1):
        if not _session_allowed(times[i], sess_mode):
            continue
        if float(adx_s.iloc[i]) < min_adx:
            continue

        c = closes[i]
        vwap_val = float(vwap_s.iloc[i]) if pd.notna(vwap_s.iloc[i]) else c
        cur_atr = max(float(atr_s.iloc[i]), spec.pip_size * 2.0)
        cur_rsi = float(rsi_s.iloc[i])

        cross_up = ef.iloc[i - 1] <= es.iloc[i - 1] and ef.iloc[i] > es.iloc[i]
        cross_dn = ef.iloc[i - 1] >= es.iloc[i - 1] and ef.iloc[i] < es.iloc[i]

        if cross_up and c > vwap_val and 50.0 <= cur_rsi <= 74.0:
            risk = cur_atr * atr_sl
            signals.append(
                StrategySignal(i, 1, c - risk, c + risk * rr, "EMA Cross Up + di atas VWAP + ADX kuat")
            )
        elif cross_dn and c < vwap_val and 26.0 <= cur_rsi <= 50.0:
            risk = cur_atr * atr_sl
            signals.append(
                StrategySignal(i, -1, c + risk, c - risk * rr, "EMA Cross Down + di bawah VWAP + ADX kuat")
            )

    return signals


def _strat_asian_breakout(
    df: pd.DataFrame, spec: SymbolSpec, cfg: Dict[str, Any]
) -> List[StrategySignal]:
    idx_utc = df.index.tz_convert("UTC") if df.index.tz is not None else df.index.tz_localize("UTC")
    atr_s = atr(df, 14).fillna(spec.pip_size * 5.0)
    closes = df["close"].to_numpy(dtype=float)
    highs = df["high"].to_numpy(dtype=float)
    lows = df["low"].to_numpy(dtype=float)

    rr = float(cfg["rr_ratio"])
    atr_sl = float(cfg["atr_sl_mult"])
    max_per_day = int(cfg["max_trades_per_day"])

    asian_bounds: Dict[str, tuple[float, float]] = {}
    day_trade_count: Dict[str, int] = {}
    signals: List[StrategySignal] = []

    # First collect Asian range ONLY from 00:00-06:59 UTC; only evaluate breakouts at >= 07:00 UTC (causal!)
    for i in range(len(df) - 1):
        ts = idx_utc[i]
        dkey = ts.strftime("%Y-%m-%d")
        hour = ts.hour

        if 0 <= hour < 7:
            prev = asian_bounds.get(dkey)
            if prev is None:
                asian_bounds[dkey] = (float(highs[i]), float(lows[i]))
            else:
                asian_bounds[dkey] = (max(prev[0], float(highs[i])), min(prev[1], float(lows[i])))
            continue

        if not (7 <= hour < 16):
            continue
        bounds = asian_bounds.get(dkey)
        if bounds is None or i == 0:
            continue
        if day_trade_count.get(dkey, 0) >= max_per_day:
            continue

        asian_hi, asian_lo = bounds
        cur_atr = max(float(atr_s.iloc[i]), spec.pip_size * 2.0)
        c = closes[i]
        prev_c = closes[i - 1]

        if prev_c <= asian_hi and c > asian_hi:
            risk = max(c - asian_lo, cur_atr * atr_sl)
            risk = min(risk, cur_atr * 3.0)
            signals.append(
                StrategySignal(i, 1, c - risk, c + risk * rr, f"Breakout Asian High ({asian_hi:.{spec.digits}f})")
            )
            day_trade_count[dkey] = day_trade_count.get(dkey, 0) + 1
        elif prev_c >= asian_lo and c < asian_lo:
            risk = max(asian_hi - c, cur_atr * atr_sl)
            risk = min(risk, cur_atr * 3.0)
            signals.append(
                StrategySignal(i, -1, c + risk, c - risk * rr, f"Breakout Asian Low ({asian_lo:.{spec.digits}f})")
            )
            day_trade_count[dkey] = day_trade_count.get(dkey, 0) + 1

    return signals
