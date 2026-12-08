from __future__ import annotations

from dataclasses import dataclass
from itertools import product
from typing import Any, Dict, List, Tuple

import numpy as np
import pandas as pd

from src.backtest.costs import BrokerCostModel
from src.backtest.engine import EventDrivenBacktester
from src.backtest.metrics import calculate_backtest_metrics
from src.backtest.strategies import generate_strategy_signals
from src.data.models import SymbolSpec


@dataclass(frozen=True)
class WalkForwardSplitResult:
    split_idx: int
    train_start: pd.Timestamp
    train_end: pd.Timestamp
    test_start: pd.Timestamp
    test_end: pd.Timestamp
    best_params: Dict[str, Any]
    train_metric: float
    test_metrics: Dict[str, Any]


@dataclass
class WalkForwardResult:
    mode: str  # "rolling" | "anchored"
    metric_optimized: str
    splits: List[WalkForwardSplitResult]
    combined_oos_equity: pd.DataFrame
    combined_oos_trades: pd.DataFrame
    combined_oos_metrics: Dict[str, Any]


def split_train_val_test(
    df: pd.DataFrame, train_ratio: float = 0.6, val_ratio: float = 0.2
) -> Tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    n = len(df)
    train_end = int(n * train_ratio)
    val_end = int(n * (train_ratio + val_ratio))
    return df.iloc[:train_end], df.iloc[train_end:val_end], df.iloc[val_end:]


class WalkForwardOptimizer:
    """Rolling or anchored walk-forward optimization with strictly out-of-sample evaluation."""

    def __init__(
        self,
        train_bars: int,
        test_bars: int,
        anchored: bool = False,
        min_train_trades: int = 3,
    ) -> None:
        self.train_bars = int(train_bars)
        self.test_bars = int(test_bars)
        self.anchored = bool(anchored)
        self.min_train_trades = int(min_train_trades)

    def generate_splits(self, df: pd.DataFrame) -> List[Tuple[pd.DataFrame, pd.DataFrame]]:
        splits: List[Tuple[pd.DataFrame, pd.DataFrame]] = []
        n = len(df)
        start = 0
        while start + self.train_bars + self.test_bars <= n:
            train_start = 0 if self.anchored else start
            train_end = start + self.train_bars
            test_end = min(train_end + self.test_bars, n)
            splits.append((df.iloc[train_start:train_end], df.iloc[train_end:test_end]))
            start += self.test_bars
        return splits

    def optimize(
        self,
        df: pd.DataFrame,
        spec: SymbolSpec,
        cost_model: BrokerCostModel,
        strategy_name: str,
        param_grid: Dict[str, List[Any]],
        base_params: Dict[str, Any],
        initial_capital: float = 10_000.0,
        risk_per_trade_pct: float = 1.0,
        max_spread_pips: float | None = None,
        timeframe: str = "M5",
        metric: str = "sharpe_ratio",
    ) -> WalkForwardResult:
        splits = self.generate_splits(df)
        if not splits:
            raise ValueError(
                f"Jumlah candle ({len(df)}) tidak cukup untuk train_bars={self.train_bars} + test_bars={self.test_bars}."
            )

        keys = list(param_grid.keys())
        combos = [dict(zip(keys, vals)) for vals in product(*param_grid.values())] if keys else [{}]

        split_results: List[WalkForwardSplitResult] = []
        oos_trades_list: List[pd.DataFrame] = []
        oos_eq_segments: List[pd.DataFrame] = []
        running_capital = float(initial_capital)

        for idx, (train_df, test_df) in enumerate(splits):
            best_params = dict(base_params)
            best_score = -np.inf

            for combo in combos:
                candidate = {**base_params, **combo}
                sigs = generate_strategy_signals(train_df, spec, strategy_name, candidate)
                bt = EventDrivenBacktester(
                    spec=spec,
                    cost_model=cost_model,
                    initial_capital=initial_capital,
                    risk_per_trade_pct=risk_per_trade_pct,
                    max_spread_pips=max_spread_pips,
                    timeframe=timeframe,
                )
                res = bt.run(train_df, sigs)
                if res.metrics["num_trades"] < self.min_train_trades:
                    continue
                score = float(res.metrics.get(metric, 0.0))
                if score > best_score:
                    best_score = score
                    best_params = candidate

            if best_score == -np.inf:
                best_score = 0.0

            # Strictly Out-of-Sample evaluation on test_df carrying running equity
            test_sigs = generate_strategy_signals(test_df, spec, strategy_name, best_params)
            oos_bt = EventDrivenBacktester(
                spec=spec,
                cost_model=cost_model,
                initial_capital=running_capital,
                risk_per_trade_pct=risk_per_trade_pct,
                max_spread_pips=max_spread_pips,
                timeframe=timeframe,
            )
            oos_res = oos_bt.run(test_df, test_sigs)
            running_capital = float(oos_res.metrics["final_equity"])

            if not oos_res.trades.empty:
                tr = oos_res.trades.copy()
                tr["wf_split"] = idx + 1
                oos_trades_list.append(tr)
            if not oos_res.equity_curve.empty:
                oos_eq_segments.append(oos_res.equity_curve)

            split_results.append(
                WalkForwardSplitResult(
                    split_idx=idx + 1,
                    train_start=train_df.index[0],
                    train_end=train_df.index[-1],
                    test_start=test_df.index[0],
                    test_end=test_df.index[-1],
                    best_params=best_params,
                    train_metric=round(float(best_score), 3),
                    test_metrics=oos_res.metrics,
                )
            )

        combined_eq = pd.concat(oos_eq_segments) if oos_eq_segments else pd.DataFrame()
        if not combined_eq.empty:
            roll_max = combined_eq["equity"].cummax()
            combined_eq["drawdown_pct"] = (
                (combined_eq["equity"] - roll_max) / roll_max.replace(0.0, np.nan)
            ).fillna(0.0) * 100.0
        combined_trades = (
            pd.concat(oos_trades_list, ignore_index=True) if oos_trades_list else pd.DataFrame()
        )
        combined_metrics = calculate_backtest_metrics(
            combined_eq, combined_trades, initial_capital, timeframe
        )

        return WalkForwardResult(
            mode="anchored" if self.anchored else "rolling",
            metric_optimized=metric,
            splits=split_results,
            combined_oos_equity=combined_eq,
            combined_oos_trades=combined_trades,
            combined_oos_metrics=combined_metrics,
        )
