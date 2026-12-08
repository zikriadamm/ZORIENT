from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from src.analysis.indicators import add_all_indicators
from src.analysis.smc import analyze_smc, detect_fair_value_gaps, detect_swing_points
from src.data.fallback_provider import generate_synthetic_forex_bars


def test_indicators_shapes_and_ranges():
    df, _ = generate_synthetic_forex_bars("EURUSD", "M5", bars=300, seed=7)
    ind = add_all_indicators(df)
    for col in ["ema_9", "ema_21", "ema_50", "ema_200", "rsi_14", "atr_14", "adx_14", "vwap"]:
        assert col in ind.columns
    assert ind["rsi_14"].between(0.0, 100.0).all()
    assert (ind["atr_14"].dropna() > 0).all()
    assert (ind["adx_14"] >= 0).all()
    assert ind["vwap"].notna().all()


def test_smc_swing_confirmation_has_no_lookahead():
    df, _ = generate_synthetic_forex_bars("XAUUSD", "M5", bars=250, seed=11)
    swings = detect_swing_points(df, left=3, right=3)
    assert len(swings) > 0
    for s in swings:
        assert s.confirmed_idx == s.pivot_idx + 3


def test_smc_fvg_detection_on_known_impulse():
    idx = pd.date_range("2026-11-10 08:00", periods=6, freq="5min", tz="UTC")
    # Bar 2 creates clear bullish gap: low[2]=1.0850 > high[0]=1.0820
    df = pd.DataFrame(
        {
            "open": [1.0800, 1.0815, 1.0855, 1.0870, 1.0865, 1.0880],
            "high": [1.0820, 1.0860, 1.0880, 1.0885, 1.0878, 1.0895],
            "low": [1.0795, 1.0810, 1.0850, 1.0855, 1.0858, 1.0862],
            "close": [1.0815, 1.0855, 1.0872, 1.0865, 1.0875, 1.0890],
            "volume": [100, 300, 280, 150, 140, 200],
        },
        index=idx,
    )
    fvgs = detect_fair_value_gaps(df, min_gap_atr_ratio=0.05)
    bull_fvgs = [f for f in fvgs if f.direction == "BULLISH"]
    assert len(bull_fvgs) >= 1
    assert np.isclose(bull_fvgs[0].bottom, 1.0820)
    assert np.isclose(bull_fvgs[0].top, 1.0850)
    assert bull_fvgs[0].created_idx == 2


def test_smc_full_analysis_runs():
    df, _ = generate_synthetic_forex_bars("GBPUSD", "M15", bars=400, seed=99)
    smc = analyze_smc(df)
    assert smc.current_bias in ("BULLISH", "BEARISH", "NEUTRAL")
    assert len(smc.trend_series) == len(df)
    assert len(smc.session_ranges) >= 1


def test_read_only_security_no_order_send():
    root = Path(__file__).resolve().parent.parent
    files_to_check = list((root / "src").rglob("*.py")) + [root / "analyze.py"]
    for py_file in files_to_check:
        if not py_file.exists():
            continue
        content = py_file.read_text(encoding="utf-8")
        # Ensure MT5 order execution APIs are never referenced as calls
        assert "order_send(" not in content, f"Forbidden order_send in {py_file}"
        assert "order_check(" not in content, f"Forbidden order_check in {py_file}"
