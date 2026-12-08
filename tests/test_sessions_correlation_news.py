from __future__ import annotations

from datetime import datetime, timezone

import numpy as np
import pandas as pd

from src.analysis.correlation import (
    analyze_intermarket_panel,
    compute_correlation_matrix,
    detect_smt_divergence,
)
from src.analysis.news_guard import evaluate_news_window
from src.analysis.sessions import (
    classify_market_regime,
    classify_session,
    session_volatility_stats,
)
from src.data.fallback_provider import generate_synthetic_forex_bars
from src.data.models import NewsEvent


def test_session_classification_dst_and_rollover():
    # July (EDT/BST): 13:30 UTC -> London open (14:30 BST) & NY open (09:30 EDT) -> overlap!
    summer_overlap = datetime(2026, 7, 15, 13, 30, tzinfo=timezone.utc)
    st_sum = classify_session(summer_overlap)
    assert st_sum.primary_session == "LONDON_NY_OVERLAP"
    assert st_sum.is_london_ny_overlap

    # Rollover in winter (EST = UTC-5): 17:15 NY = 22:15 UTC
    winter_roll = datetime(2026, 1, 15, 22, 15, tzinfo=timezone.utc)
    st_roll = classify_session(winter_roll)
    assert st_roll.is_rollover
    assert st_roll.liquidity_grade == "ROLLOVER_CAUTION"

    # Saturday closed
    sat = datetime(2026, 11, 7, 12, 0, tzinfo=timezone.utc)
    assert classify_session(sat).primary_session == "WEEKEND_CLOSED"


def test_session_stats_and_regime():
    df, spec = generate_synthetic_forex_bars("XAUUSD", "M15", bars=300, seed=15)
    stats = session_volatility_stats(df, spec)
    assert not stats.empty
    assert "avg_range_pips" in stats.columns
    regime = classify_market_regime(df, spec)
    assert regime.regime in ("TRENDING_BULL", "TRENDING_BEAR", "RANGING", "HIGH_VOLATILITY")


def test_correlation_intermarket_and_smt():
    df_eu, _ = generate_synthetic_forex_bars("EURUSD", "H1", bars=150, seed=1)
    df_gu, _ = generate_synthetic_forex_bars("GBPUSD", "H1", bars=150, seed=2)
    df_oil, _ = generate_synthetic_forex_bars("USOIL", "H1", bars=150, seed=3)

    corr = compute_correlation_matrix({"EURUSD": df_eu, "GBPUSD": df_gu, "USOIL": df_oil})
    assert corr.shape == (3, 3)
    assert np.isclose(corr.loc["EURUSD", "EURUSD"], 1.0)
    assert corr.values.min() >= -1.001 and corr.values.max() <= 1.001

    insights = analyze_intermarket_panel({"USOIL": df_oil}, {"USOIL": "test"})
    assert len(insights) == 1
    assert insights[0].symbol == "USOIL"

    smt = detect_smt_divergence(df_eu, df_gu, "EURUSD", "GBPUSD")
    assert smt.divergence_type in ("BULLISH_SMT", "BEARISH_SMT", "NONE")


def test_news_guard_window_blocking():
    cpi_time = datetime(2026, 11, 12, 13, 30, tzinfo=timezone.utc)
    events = [
        NewsEvent(
            event_id="cpi_1",
            title="US Core CPI m/m",
            currency="USD",
            impact="HIGH",
            time_utc=cpi_time,
            forecast="0.3%",
            previous="0.3%",
        )
    ]
    # 10 minutes before CPI on XAUUSD -> BLOCKED
    st_block = evaluate_news_window(
        datetime(2026, 11, 12, 13, 20, tzinfo=timezone.utc), "XAUUSD", events
    )
    assert st_block.level == "BLOCKED_NEWS_WINDOW"
    assert st_block.is_caution

    # 90 minutes before CPI -> UPCOMING
    st_up = evaluate_news_window(
        datetime(2026, 11, 12, 12, 0, tzinfo=timezone.utc), "EURUSD", events
    )
    assert st_up.level == "UPCOMING_HIGH_IMPACT"

    # Unrelated currency pair (EURGBP) -> CLEAR
    st_clear = evaluate_news_window(
        datetime(2026, 11, 12, 13, 25, tzinfo=timezone.utc), "EURGBP", events
    )
    assert st_clear.level == "CLEAR"
