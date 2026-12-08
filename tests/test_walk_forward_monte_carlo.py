from __future__ import annotations

import numpy as np
import pandas as pd

from src.backtest.costs import BrokerCostModel
from src.backtest.monte_carlo import MonteCarloSimulator
from src.backtest.strategies import STRATEGY_REGISTRY
from src.backtest.walk_forward import WalkForwardOptimizer, split_train_val_test
from src.data.fallback_provider import generate_synthetic_forex_bars


def test_train_val_test_split():
    df, _ = generate_synthetic_forex_bars("EURUSD", "M5", bars=500, seed=3)
    tr, val, te = split_train_val_test(df, 0.6, 0.2)
    assert len(tr) == 300
    assert len(val) == 100
    assert len(te) == 100
    assert tr.index[-1] < val.index[0] < te.index[0]


def test_walk_forward_rolling_and_anchored():
    df, spec = generate_synthetic_forex_bars("EURUSD", "M5", bars=900, seed=42)
    cost = BrokerCostModel.from_preset("ECN / Raw")
    base_params = dict(STRATEGY_REGISTRY["EMA + VWAP + RSI Scalp"]["default_params"])
    base_params["session_filter"] = "ALL"

    for anchored in (False, True):
        wfo = WalkForwardOptimizer(train_bars=400, test_bars=200, anchored=anchored, min_train_trades=1)
        res = wfo.optimize(
            df=df,
            spec=spec,
            cost_model=cost,
            strategy_name="EMA + VWAP + RSI Scalp",
            param_grid={"rr_ratio": [1.5, 2.0]},
            base_params=base_params,
            initial_capital=10_000.0,
            timeframe="M5",
        )
        assert len(res.splits) == 2
        assert not res.combined_oos_equity.empty
        assert res.mode == ("anchored" if anchored else "rolling")


def test_monte_carlo_drawdown_ordering():
    rng = np.random.default_rng(12)
    pnls = rng.normal(35.0, 120.0, size=60)
    trades_df = pd.DataFrame({"net_pnl_usd": pnls})

    mc = MonteCarloSimulator(n_simulations=500, confidence=0.95, ruin_dd_threshold_pct=20.0, seed=7)
    res = mc.run_from_trades(trades_df, initial_capital=10_000.0)
    assert res.median_max_dd_pct <= res.worst_95_dd_pct <= res.worst_99_dd_pct <= res.worst_case_dd_pct
    assert res.lower_bound_equity <= res.expected_final_equity <= res.upper_bound_equity
    assert 0.0 <= res.probability_of_loss_pct <= 100.0
    assert 0.0 <= res.probability_of_ruin_pct <= 100.0
