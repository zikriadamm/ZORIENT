from __future__ import annotations

from typing import Any, Dict, List

import numpy as np
import pandas as pd


def calculate_backtest_metrics(
    equity_df: pd.DataFrame,
    trades_df: pd.DataFrame,
    initial_capital: float,
    timeframe: str = "M5",
    rf_rate: float = 0.02,
) -> Dict[str, Any]:
    if equity_df.empty:
        return {
            "initial_capital": initial_capital,
            "final_equity": initial_capital,
            "total_return_pct": 0.0,
            "annual_return_pct": 0.0,
            "annual_volatility_pct": 0.0,
            "sharpe_ratio": 0.0,
            "sortino_ratio": 0.0,
            "calmar_ratio": 0.0,
            "max_drawdown_pct": 0.0,
            "max_drawdown_usd": 0.0,
            "num_trades": 0,
            "win_rate_pct": 0.0,
            "profit_factor": 0.0,
            "expectancy_usd": 0.0,
            "avg_win_usd": 0.0,
            "avg_loss_usd": 0.0,
            "avg_rr": 0.0,
            "total_commission_usd": 0.0,
            "max_consecutive_wins": 0,
            "max_consecutive_losses": 0,
        }

    eq = equity_df["equity"].astype(float)
    final_equity = float(eq.iloc[-1])
    total_return = (final_equity / initial_capital) - 1.0 if initial_capital > 0 else 0.0

    # Estimate annualization factor based on actual elapsed time or bar frequency
    if isinstance(equity_df.index, pd.DatetimeIndex) and len(equity_df) >= 2:
        elapsed_days = max(
            1.0 / 24.0, (equity_df.index[-1] - equity_df.index[0]).total_seconds() / 86400.0
        )
        years = elapsed_days / 252.0  # trading-day equivalent (~252 FX days/year)
    else:
        bars_per_year = {"M1": 252 * 1440, "M5": 252 * 288, "M15": 252 * 96, "H1": 252 * 24, "H4": 252 * 6, "D1": 252}.get(
            timeframe.upper(), 252 * 288
        )
        years = max(1.0 / 252.0, len(equity_df) / bars_per_year)

    bars_per_day = {"M1": 1440, "M5": 288, "M15": 96, "H1": 24, "H4": 6, "D1": 1}.get(
        timeframe.upper(), 288
    )
    ann_factor = 252 * bars_per_day

    returns = eq.pct_change().dropna()
    if len(returns) > 1 and years > 0:
        capped_base = max(1e-6, 1.0 + total_return)
        annual_return = capped_base ** (1.0 / max(years, 0.05)) - 1.0
        annual_vol = float(returns.std(ddof=1)) * np.sqrt(ann_factor)
    else:
        annual_return = 0.0
        annual_vol = 0.0

    sharpe = (annual_return - rf_rate) / annual_vol if annual_vol > 1e-9 else 0.0
    downside = returns[returns < 0]
    downside_vol = float(downside.std(ddof=1)) * np.sqrt(ann_factor) if len(downside) > 1 else 0.0
    sortino = (annual_return - rf_rate) / downside_vol if downside_vol > 1e-9 else 0.0

    rolling_max = eq.cummax()
    dd_pct_series = ((eq - rolling_max) / rolling_max.replace(0.0, np.nan)).fillna(0.0)
    dd_usd_series = eq - rolling_max
    max_dd_pct = abs(float(dd_pct_series.min())) * 100.0
    max_dd_usd = abs(float(dd_usd_series.min()))

    calmar = (annual_return * 100.0) / max_dd_pct if max_dd_pct > 1e-6 else 0.0

    if trades_df.empty:
        return {
            "initial_capital": round(float(initial_capital), 2),
            "final_equity": round(float(final_equity), 2),
            "total_return_pct": round(float(total_return * 100.0), 2),
            "annual_return_pct": round(float(annual_return * 100.0), 2),
            "annual_volatility_pct": round(float(annual_vol * 100.0), 2),
            "sharpe_ratio": round(float(sharpe), 3),
            "sortino_ratio": round(float(sortino), 3),
            "calmar_ratio": round(float(calmar), 3),
            "max_drawdown_pct": round(float(max_dd_pct), 2),
            "max_drawdown_usd": round(float(max_dd_usd), 2),
            "num_trades": 0,
            "win_rate_pct": 0.0,
            "profit_factor": 0.0,
            "expectancy_usd": 0.0,
            "avg_win_usd": 0.0,
            "avg_loss_usd": 0.0,
            "avg_rr": 0.0,
            "total_commission_usd": 0.0,
            "max_consecutive_wins": 0,
            "max_consecutive_losses": 0,
        }

    net_pnls = trades_df["net_pnl_usd"].astype(float)
    wins = net_pnls[net_pnls > 0]
    losses = net_pnls[net_pnls < 0]

    num_trades = len(trades_df)
    win_rate = (len(wins) / num_trades * 100.0) if num_trades > 0 else 0.0
    gross_wins = float(wins.sum()) if len(wins) > 0 else 0.0
    gross_losses = abs(float(losses.sum())) if len(losses) > 0 else 0.0
    profit_factor = (gross_wins / gross_losses) if gross_losses > 1e-9 else (10.0 if gross_wins > 0 else 0.0)
    expectancy = float(net_pnls.mean())
    avg_win = float(wins.mean()) if len(wins) > 0 else 0.0
    avg_loss = abs(float(losses.mean())) if len(losses) > 0 else 0.0
    avg_rr = (avg_win / avg_loss) if avg_loss > 1e-9 else 0.0
    total_comm = float(trades_df["commission_usd"].sum()) if "commission_usd" in trades_df.columns else 0.0

    max_w_streak, max_l_streak = _streaks(net_pnls.tolist())

    return {
        "initial_capital": round(float(initial_capital), 2),
        "final_equity": round(float(final_equity), 2),
        "total_return_pct": round(float(total_return * 100.0), 2),
        "annual_return_pct": round(float(annual_return * 100.0), 2),
        "annual_volatility_pct": round(float(annual_vol * 100.0), 2),
        "sharpe_ratio": round(float(sharpe), 3),
        "sortino_ratio": round(float(sortino), 3),
        "calmar_ratio": round(float(calmar), 3),
        "max_drawdown_pct": round(float(max_dd_pct), 2),
        "max_drawdown_usd": round(float(max_dd_usd), 2),
        "num_trades": int(num_trades),
        "win_rate_pct": round(float(win_rate), 2),
        "profit_factor": round(float(profit_factor), 3),
        "expectancy_usd": round(float(expectancy), 2),
        "avg_win_usd": round(float(avg_win), 2),
        "avg_loss_usd": round(float(avg_loss), 2),
        "avg_rr": round(float(avg_rr), 2),
        "total_commission_usd": round(float(total_comm), 2),
        "max_consecutive_wins": int(max_w_streak),
        "max_consecutive_losses": int(max_l_streak),
    }


def _streaks(pnls: List[float]) -> tuple[int, int]:
    max_w = max_l = cur_w = cur_l = 0
    for p in pnls:
        if p > 0:
            cur_w += 1
            cur_l = 0
            max_w = max(max_w, cur_w)
        elif p < 0:
            cur_l += 1
            cur_w = 0
            max_l = max(max_l, cur_l)
        else:
            cur_w = 0
            cur_l = 0
    return max_w, max_l
