from __future__ import annotations

import pandas as pd

from src.backtest.costs import BrokerCostModel
from src.backtest.engine import EventDrivenBacktester, VectorizedBacktester
from src.backtest.strategies import STRATEGY_REGISTRY, StrategySignal, generate_strategy_signals
from src.data.fallback_provider import default_spec_for_symbol, generate_synthetic_forex_bars


def test_conservative_sl_first_when_both_sl_and_tp_hit_same_bar():
    spec = default_spec_for_symbol("EURUSD")
    cost = BrokerCostModel.from_preset("Standard", commission_override=0.0, slippage_override=0.0)
    idx = pd.date_range("2026-11-10 09:00", periods=4, freq="5min", tz="UTC")
    # Signal at bar 0 -> enters BUY at bar 1 open + spread (1.0800 + 0.0001 = 1.0801)
    # Bar 2 hits BOTH SL (1.0785) and TP (1.0830) -> conservative rule must exit at SL!
    df = pd.DataFrame(
        {
            "open": [1.0800, 1.0800, 1.0805, 1.0810],
            "high": [1.0805, 1.0808, 1.0850, 1.0820],
            "low": [1.0795, 1.0798, 1.0770, 1.0800],
            "close": [1.0800, 1.0805, 1.0820, 1.0815],
            "volume": [100, 100, 500, 100],
            "spread_pips": [1.0, 1.0, 1.0, 1.0],
        },
        index=idx,
    )
    sig = StrategySignal(bar_idx=0, direction=1, sl_price=1.0785, tp_price=1.0830, reason="test")
    bt = EventDrivenBacktester(spec=spec, cost_model=cost, initial_capital=10_000.0, fixed_lots=0.10)
    res = bt.run(df, [sig])

    assert res.ambiguous_bars_sl_first == 1
    assert len(res.trades) == 1
    assert res.trades.iloc[0]["exit_reason"] == "Stop Loss" or "SL" in res.trades.iloc[0]["exit_reason"]
    assert res.trades.iloc[0]["net_pnl_usd"] < 0


def test_ecn_vs_standard_commission_and_spread_filter():
    df, spec = generate_synthetic_forex_bars("EURUSD", "M5", bars=10, seed=1)
    df["spread_pips"] = 5.0  # exceeds max_spread_pips=2.0
    sig = StrategySignal(
        bar_idx=0,
        direction=1,
        sl_price=float(df["open"].iloc[1]) - 0.0020,
        tp_price=float(df["open"].iloc[1]) + 0.0040,
        reason="spread test",
    )
    ecn = BrokerCostModel.from_preset("ECN / Raw")
    bt = EventDrivenBacktester(
        spec=spec,
        cost_model=ecn,
        initial_capital=10_000.0,
        fixed_lots=0.10,
        max_spread_pips=2.0,
    )
    res = bt.run(df, [sig])
    assert res.skipped_spread_count == 1
    assert res.metrics["num_trades"] == 0


def test_zero_lookahead_prefix_invariance():
    df, spec = generate_synthetic_forex_bars("EURUSD", "M5", bars=320, seed=21)
    cutoff = 240
    for strat_name in STRATEGY_REGISTRY:
        full_sigs = generate_strategy_signals(df, spec, strat_name)
        prefix_sigs = generate_strategy_signals(df.iloc[:cutoff], spec, strat_name)
        # Note: loop stops at len(df)-1 so bar cutoff-1 is excluded in prefix run
        full_filtered = [(s.bar_idx, s.direction, round(s.sl_price, 5), round(s.tp_price, 5)) for s in full_sigs if s.bar_idx < cutoff - 1]
        pref_filtered = [(s.bar_idx, s.direction, round(s.sl_price, 5), round(s.tp_price, 5)) for s in prefix_sigs]
        assert full_filtered == pref_filtered, f"Look-ahead leak detected in {strat_name}!"


def test_vectorized_backtester_runs():
    df, _ = generate_synthetic_forex_bars("USDJPY", "M15", bars=200, seed=5)
    vbt = VectorizedBacktester(initial_capital=10_000.0)
    res = vbt.run(df, lambda p: (p["close"] > p["close"].rolling(20).mean()).astype(int))
    assert len(res["equity"]) == len(df)
    assert res["max_drawdown_pct"] >= 0.0
