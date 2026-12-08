from __future__ import annotations

from dataclasses import dataclass
from typing import Dict

import numpy as np
import pandas as pd


@dataclass
class MonteCarloResult:
    n_simulations: int
    n_trades_per_sim: int
    expected_final_equity: float
    lower_bound_equity: float
    upper_bound_equity: float
    expected_max_dd_pct: float
    median_max_dd_pct: float
    worst_95_dd_pct: float
    worst_99_dd_pct: float
    worst_case_dd_pct: float
    probability_of_loss_pct: float
    probability_of_ruin_pct: float
    ruin_dd_threshold_pct: float
    sample_equity_paths: np.ndarray  # shape: (min(50, n_simulations), n_trades_per_sim + 1)
    max_drawdowns_pct: np.ndarray


class MonteCarloSimulator:
    """Bootstrap Monte Carlo simulation on trade-by-trade returns for robustness analysis."""

    def __init__(
        self,
        n_simulations: int = 1000,
        confidence: float = 0.95,
        ruin_dd_threshold_pct: float = 20.0,
        seed: int = 42,
    ) -> None:
        self.n_simulations = int(n_simulations)
        self.confidence = float(confidence)
        self.ruin_dd_threshold_pct = float(ruin_dd_threshold_pct)
        self.seed = int(seed)

    def run_from_trades(
        self,
        trades_df: pd.DataFrame,
        initial_capital: float = 10_000.0,
        n_trades: int | None = None,
    ) -> MonteCarloResult:
        if trades_df.empty or "net_pnl_usd" not in trades_df.columns:
            raise ValueError("Minimal butuh data trade backtest untuk menjalankan Monte Carlo.")

        pnls = trades_df["net_pnl_usd"].to_numpy(dtype=float)
        # Convert trade PnL into proportional return relative to starting capital
        # (or per-trade capital ratio if available) so compounding/drawdown stays bounded
        trade_returns = pnls / max(initial_capital, 1.0)
        return self.run_from_trade_returns(
            trade_returns=trade_returns,
            initial_capital=initial_capital,
            n_trades=n_trades,
        )

    def run_from_trade_returns(
        self,
        trade_returns: np.ndarray,
        initial_capital: float = 10_000.0,
        n_trades: int | None = None,
    ) -> MonteCarloResult:
        if len(trade_returns) == 0:
            raise ValueError("Array trade_returns kosong.")

        steps = int(n_trades or len(trade_returns))
        rng = np.random.default_rng(self.seed)

        # Sample returns with replacement: shape (n_simulations, steps)
        sampled = rng.choice(trade_returns, size=(self.n_simulations, steps), replace=True)
        # Floor single-step loss at -99% to avoid negative equity math explosion
        sampled = np.clip(sampled, -0.99, None)

        growth = np.cumprod(1.0 + sampled, axis=1)
        paths = np.hstack([np.ones((self.n_simulations, 1)), growth]) * float(initial_capital)

        rolling_max = np.maximum.accumulate(paths, axis=1)
        drawdowns_pct = np.abs((paths - rolling_max) / np.where(rolling_max > 0, rolling_max, 1.0)) * 100.0
        max_dds = drawdowns_pct.max(axis=1)

        final_equities = paths[:, -1]
        alpha_low = (1.0 - self.confidence) / 2.0 * 100.0
        alpha_high = (1.0 + self.confidence) / 2.0 * 100.0

        prob_loss = float((final_equities < initial_capital).mean() * 100.0)
        prob_ruin = float((max_dds >= self.ruin_dd_threshold_pct).mean() * 100.0)

        sample_count = min(50, self.n_simulations)

        return MonteCarloResult(
            n_simulations=self.n_simulations,
            n_trades_per_sim=steps,
            expected_final_equity=round(float(final_equities.mean()), 2),
            lower_bound_equity=round(float(np.percentile(final_equities, alpha_low)), 2),
            upper_bound_equity=round(float(np.percentile(final_equities, alpha_high)), 2),
            expected_max_dd_pct=round(float(max_dds.mean()), 2),
            median_max_dd_pct=round(float(np.median(max_dds)), 2),
            worst_95_dd_pct=round(float(np.percentile(max_dds, 95.0)), 2),
            worst_99_dd_pct=round(float(np.percentile(max_dds, 99.0)), 2),
            worst_case_dd_pct=round(float(max_dds.max()), 2),
            probability_of_loss_pct=round(prob_loss, 2),
            probability_of_ruin_pct=round(prob_ruin, 2),
            ruin_dd_threshold_pct=self.ruin_dd_threshold_pct,
            sample_equity_paths=paths[:sample_count],
            max_drawdowns_pct=max_dds,
        )
