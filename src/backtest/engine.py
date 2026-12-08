from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

import numpy as np
import pandas as pd

from src.analysis.news_guard import evaluate_news_window
from src.backtest.costs import (
    BrokerCostModel,
    calculate_lot_size,
    calculate_trade_pnl_usd,
    round_lot_to_spec,
)
from src.backtest.metrics import calculate_backtest_metrics
from src.backtest.strategies import StrategySignal
from src.data.models import NewsEvent, SymbolSpec


@dataclass
class OpenPosition:
    side: str
    entry_idx: int
    entry_time: pd.Timestamp
    entry_price: float
    sl_price: float
    tp_price: float
    lots: float
    entry_spread_pips: float
    reason: str


@dataclass
class BacktestResult:
    equity_curve: pd.DataFrame
    trades: pd.DataFrame
    metrics: Dict[str, Any]
    skipped_spread_count: int = 0
    skipped_news_count: int = 0
    ambiguous_bars_sl_first: int = 0


class EventDrivenBacktester:
    """Conservative bar-by-bar Forex backtester (no look-ahead, Bid-bar MT5 spread, SL-first)."""

    def __init__(
        self,
        spec: SymbolSpec,
        cost_model: BrokerCostModel,
        initial_capital: float = 10_000.0,
        risk_per_trade_pct: float = 1.0,
        fixed_lots: Optional[float] = None,
        max_spread_pips: Optional[float] = None,
        timeframe: str = "M5",
        news_events: Optional[List[NewsEvent]] = None,
        block_news_window: bool = False,
        news_pre_minutes: int = 30,
        news_post_minutes: int = 15,
    ) -> None:
        self.spec = spec
        self.cost_model = cost_model
        self.initial_capital = float(initial_capital)
        self.risk_per_trade_pct = float(risk_per_trade_pct)
        self.fixed_lots = fixed_lots
        self.max_spread_pips = max_spread_pips
        self.timeframe = timeframe
        self.news_events = news_events or []
        self.block_news_window = block_news_window
        self.news_pre_minutes = news_pre_minutes
        self.news_post_minutes = news_post_minutes

    def _bar_spread_price(self, row_spread_pips: float) -> float:
        pips = row_spread_pips if self.cost_model.use_bar_spread else self.cost_model.fallback_spread_pips
        if pips <= 0:
            pips = self.spec.spread_pips or self.cost_model.fallback_spread_pips
        return pips * self.spec.pip_size

    def run(self, df: pd.DataFrame, signals: List[StrategySignal]) -> BacktestResult:
        if df.empty:
            empty_eq = pd.DataFrame(columns=["equity", "drawdown_pct"])
            empty_tr = pd.DataFrame()
            return BacktestResult(
                empty_eq,
                empty_tr,
                calculate_backtest_metrics(empty_eq, empty_tr, self.initial_capital, self.timeframe),
            )

        sig_map: Dict[int, StrategySignal] = {}
        for s in signals:
            if s.direction in (-1, 1) and s.bar_idx not in sig_map:
                sig_map[s.bar_idx] = s

        opens = df["open"].to_numpy(dtype=float)
        highs = df["high"].to_numpy(dtype=float)
        lows = df["low"].to_numpy(dtype=float)
        closes = df["close"].to_numpy(dtype=float)
        spread_pips_arr = (
            df["spread_pips"].to_numpy(dtype=float)
            if "spread_pips" in df.columns
            else np.full(len(df), self.spec.spread_pips or self.cost_model.fallback_spread_pips)
        )
        times = df.index
        slippage_price = self.cost_model.extra_slippage_pips * self.spec.pip_size

        balance = self.initial_capital
        position: Optional[OpenPosition] = None
        pending_signal: Optional[StrategySignal] = None

        equity_rows: List[tuple] = []
        trade_rows: List[Dict[str, Any]] = []
        skipped_spread = 0
        skipped_news = 0
        ambiguous_sl_first = 0

        for i in range(len(df)):
            bar_spread_pips = float(spread_pips_arr[i])
            bar_spread_price = self._bar_spread_price(bar_spread_pips)

            # 1. Execute signal generated on bar (i-1) at bar i open (eliminates look-ahead bias)
            if pending_signal is not None and position is None:
                allow_entry = True
                if self.max_spread_pips is not None and bar_spread_pips > self.max_spread_pips:
                    skipped_spread += 1
                    allow_entry = False

                if allow_entry and self.block_news_window and self.news_events:
                    ng = evaluate_news_window(
                        times[i].to_pydatetime(),
                        self.spec.canonical,
                        self.news_events,
                        pre_minutes=self.news_pre_minutes,
                        post_minutes=self.news_post_minutes,
                    )
                    if ng.level == "BLOCKED_NEWS_WINDOW":
                        skipped_news += 1
                        allow_entry = False

                if allow_entry:
                    side = "BUY" if pending_signal.direction == 1 else "SELL"
                    if side == "BUY":
                        entry_px = opens[i] + bar_spread_price + slippage_price
                        valid_levels = pending_signal.sl_price < entry_px < pending_signal.tp_price
                        sl_pips = (entry_px - pending_signal.sl_price) / self.spec.pip_size
                    else:
                        entry_px = opens[i] - slippage_price
                        valid_levels = pending_signal.tp_price < entry_px < pending_signal.sl_price
                        sl_pips = (pending_signal.sl_price - entry_px) / self.spec.pip_size

                    if valid_levels and sl_pips > 0.5:
                        if self.fixed_lots is not None:
                            lots = round_lot_to_spec(self.fixed_lots, self.spec)
                        else:
                            lots = calculate_lot_size(
                                balance, self.risk_per_trade_pct, sl_pips, self.spec
                            )
                        if lots > 0:
                            position = OpenPosition(
                                side=side,
                                entry_idx=i,
                                entry_time=times[i],
                                entry_price=float(entry_px),
                                sl_price=float(pending_signal.sl_price),
                                tp_price=float(pending_signal.tp_price),
                                lots=lots,
                                entry_spread_pips=round(bar_spread_pips, 2),
                                reason=pending_signal.reason,
                            )
                pending_signal = None

            # 2. Evaluate open position SL/TP against current bar (conservative SL-first rule)
            if position is not None:
                exit_price: Optional[float] = None
                exit_reason = ""

                if position.side == "BUY":
                    sl_hit = lows[i] <= position.sl_price
                    tp_hit = highs[i] >= position.tp_price
                    if sl_hit and tp_hit:
                        ambiguous_sl_first += 1
                        exit_price = position.sl_price - slippage_price
                        exit_reason = "SL (Conservative Both-Hit)"
                    elif sl_hit:
                        exit_price = position.sl_price - slippage_price
                        exit_reason = "Stop Loss"
                    elif tp_hit:
                        exit_price = position.tp_price
                        exit_reason = "Take Profit"
                else:
                    # SELL closes at Ask = Bid + spread
                    ask_high = highs[i] + bar_spread_price
                    ask_low = lows[i] + bar_spread_price
                    sl_hit = ask_high >= position.sl_price
                    tp_hit = ask_low <= position.tp_price
                    if sl_hit and tp_hit:
                        ambiguous_sl_first += 1
                        exit_price = position.sl_price + slippage_price
                        exit_reason = "SL (Conservative Both-Hit)"
                    elif sl_hit:
                        exit_price = position.sl_price + slippage_price
                        exit_reason = "Stop Loss"
                    elif tp_hit:
                        exit_price = position.tp_price
                        exit_reason = "Take Profit"

                # Close at end of backtest horizon if still open
                if exit_price is None and i == len(df) - 1:
                    if position.side == "BUY":
                        exit_price = closes[i] - slippage_price
                    else:
                        exit_price = closes[i] + bar_spread_price + slippage_price
                    exit_reason = "End of Data"

                if exit_price is not None:
                    pips, gross, comm, net = calculate_trade_pnl_usd(
                        position.side,
                        position.entry_price,
                        float(exit_price),
                        position.lots,
                        self.spec,
                        self.cost_model,
                    )
                    balance += net
                    trade_rows.append(
                        {
                            "side": position.side,
                            "entry_time": position.entry_time,
                            "exit_time": times[i],
                            "entry_price": round(position.entry_price, self.spec.digits),
                            "exit_price": round(float(exit_price), self.spec.digits),
                            "sl_price": round(position.sl_price, self.spec.digits),
                            "tp_price": round(position.tp_price, self.spec.digits),
                            "lots": position.lots,
                            "spread_pips": position.entry_spread_pips,
                            "pips": pips,
                            "gross_pnl_usd": gross,
                            "commission_usd": comm,
                            "net_pnl_usd": net,
                            "exit_reason": exit_reason,
                            "signal_reason": position.reason,
                            "bars_held": i - position.entry_idx + 1,
                        }
                    )
                    position = None

            # 3. Mark-to-market equity at bar close
            floating = 0.0
            if position is not None:
                mark_px = closes[i] if position.side == "BUY" else closes[i] + bar_spread_price
                _, _, _, net_est = calculate_trade_pnl_usd(
                    position.side,
                    position.entry_price,
                    mark_px,
                    position.lots,
                    self.spec,
                    self.cost_model,
                )
                floating = net_est
            equity_rows.append((times[i], round(balance + floating, 2)))

            # 4. Queue signal from bar i for execution at bar i+1 open
            if position is None and i in sig_map:
                pending_signal = sig_map[i]

        equity_df = pd.DataFrame(equity_rows, columns=["time", "equity"]).set_index("time")
        roll_max = equity_df["equity"].cummax()
        equity_df["drawdown_pct"] = (
            (equity_df["equity"] - roll_max) / roll_max.replace(0.0, np.nan)
        ).fillna(0.0) * 100.0

        trades_df = pd.DataFrame(trade_rows)
        metrics = calculate_backtest_metrics(
            equity_df, trades_df, self.initial_capital, self.timeframe
        )
        return BacktestResult(
            equity_curve=equity_df,
            trades=trades_df,
            metrics=metrics,
            skipped_spread_count=skipped_spread,
            skipped_news_count=skipped_news,
            ambiguous_bars_sl_first=ambiguous_sl_first,
        )


class VectorizedBacktester:
    """Fast vectorized signal sanity-check backtester (strict shift(1) causality)."""

    def __init__(
        self,
        initial_capital: float = 10_000.0,
        cost_bps_per_turn: float = 1.5,
    ) -> None:
        self.initial_capital = float(initial_capital)
        self.cost_rate = float(cost_bps_per_turn) / 10_000.0

    def run(
        self,
        prices: pd.DataFrame,
        signal_func: Callable[[pd.DataFrame], pd.Series],
    ) -> Dict[str, Any]:
        signals = signal_func(prices).shift(1).fillna(0.0)
        returns = prices["close"].pct_change().fillna(0.0)
        turnover = signals.diff().abs().fillna(0.0)
        strat_returns = signals * returns - turnover * self.cost_rate
        equity = (1.0 + strat_returns).cumprod() * self.initial_capital
        roll_max = equity.cummax()
        max_dd = abs(float(((equity - roll_max) / roll_max).min())) * 100.0
        total_ret = (float(equity.iloc[-1]) / self.initial_capital - 1.0) * 100.0
        return {
            "equity": equity,
            "returns": strat_returns,
            "signals": signals,
            "total_return_pct": round(total_ret, 2),
            "max_drawdown_pct": round(max_dd, 2),
        }
