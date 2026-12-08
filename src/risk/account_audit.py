from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List

import numpy as np
import pandas as pd

from src.analysis.sessions import classify_session
from src.data.models import ClosedTrade


@dataclass
class AccountAuditReport:
    summary: Dict[str, Any]
    trades_df: pd.DataFrame
    by_symbol: pd.DataFrame
    by_session: pd.DataFrame
    by_side: pd.DataFrame
    equity_curve: pd.DataFrame


def trades_to_dataframe(trades: List[ClosedTrade]) -> pd.DataFrame:
    if not trades:
        return pd.DataFrame()
    rows = []
    for t in trades:
        sess = classify_session(t.open_time_utc).primary_session
        rows.append(
            {
                "position_id": t.position_id,
                "symbol": t.symbol,
                "side": t.side,
                "volume": t.volume,
                "open_time_utc": t.open_time_utc,
                "close_time_utc": t.close_time_utc,
                "open_price": t.open_price,
                "close_price": t.close_price,
                "commission": t.commission,
                "swap": t.swap,
                "gross_profit": t.gross_profit,
                "net_profit": t.net_profit,
                "duration_minutes": t.duration_minutes,
                "session": sess,
                "comment": t.comment,
            }
        )
    df = pd.DataFrame(rows).sort_values("close_time_utc").reset_index(drop=True)
    return df


def audit_closed_trades(
    trades: List[ClosedTrade], starting_balance: float = 10_000.0
) -> AccountAuditReport:
    df = trades_to_dataframe(trades)
    if df.empty:
        return AccountAuditReport(
            summary={
                "total_trades": 0,
                "net_profit": 0.0,
                "win_rate_pct": 0.0,
                "profit_factor": 0.0,
                "expectancy_usd": 0.0,
                "max_drawdown_usd": 0.0,
                "max_drawdown_pct": 0.0,
                "avg_duration_min": 0.0,
                "total_commission": 0.0,
                "total_swap": 0.0,
            },
            trades_df=df,
            by_symbol=pd.DataFrame(),
            by_session=pd.DataFrame(),
            by_side=pd.DataFrame(),
            equity_curve=pd.DataFrame(),
        )

    pnls = df["net_profit"].astype(float)
    wins = pnls[pnls > 0]
    losses = pnls[pnls < 0]
    gross_win = float(wins.sum()) if len(wins) > 0 else 0.0
    gross_loss = abs(float(losses.sum())) if len(losses) > 0 else 0.0
    pf = (gross_win / gross_loss) if gross_loss > 1e-9 else (10.0 if gross_win > 0 else 0.0)

    cum_pnl = pnls.cumsum()
    # Infer baseline before these closed trades if current balance is passed, or anchor to starting_balance
    eq_series = float(starting_balance) + cum_pnl
    roll_max = eq_series.cummax()
    dd_usd = eq_series - roll_max
    dd_pct = (dd_usd / roll_max.replace(0.0, np.nan)).fillna(0.0) * 100.0

    eq_df = pd.DataFrame(
        {
            "close_time_utc": df["close_time_utc"],
            "equity": eq_series.round(2),
            "cumulative_pnl": cum_pnl.round(2),
            "drawdown_pct": dd_pct.round(2),
        }
    )

    by_symbol = (
        df.groupby("symbol", sort=False)
        .agg(
            trades=("net_profit", "count"),
            wins=("net_profit", lambda s: int((s > 0).sum())),
            net_profit=("net_profit", "sum"),
            avg_profit=("net_profit", "mean"),
        )
        .reset_index()
    )
    by_symbol["win_rate_pct"] = (by_symbol["wins"] / by_symbol["trades"] * 100.0).round(2)
    by_symbol = by_symbol.sort_values("net_profit", ascending=False).round(2).reset_index(drop=True)

    by_session = (
        df.groupby("session", sort=False)
        .agg(
            trades=("net_profit", "count"),
            wins=("net_profit", lambda s: int((s > 0).sum())),
            net_profit=("net_profit", "sum"),
            avg_profit=("net_profit", "mean"),
        )
        .reset_index()
    )
    by_session["win_rate_pct"] = (by_session["wins"] / by_session["trades"] * 100.0).round(2)
    by_session = by_session.sort_values("net_profit", ascending=False).round(2).reset_index(drop=True)

    by_side = (
        df.groupby("side", sort=False)
        .agg(
            trades=("net_profit", "count"),
            wins=("net_profit", lambda s: int((s > 0).sum())),
            net_profit=("net_profit", "sum"),
        )
        .reset_index()
    )
    by_side["win_rate_pct"] = (by_side["wins"] / by_side["trades"] * 100.0).round(2)
    by_side = by_side.round(2)

    summary = {
        "total_trades": int(len(df)),
        "net_profit": round(float(pnls.sum()), 2),
        "win_rate_pct": round(float((pnls > 0).mean() * 100.0), 2),
        "profit_factor": round(pf, 3),
        "expectancy_usd": round(float(pnls.mean()), 2),
        "max_drawdown_usd": round(abs(float(dd_usd.min())), 2),
        "max_drawdown_pct": round(abs(float(dd_pct.min())), 2),
        "avg_duration_min": round(float(df["duration_minutes"].mean()), 1),
        "total_commission": round(float(df["commission"].sum()), 2),
        "total_swap": round(float(df["swap"].sum()), 2),
    }

    return AccountAuditReport(
        summary=summary,
        trades_df=df,
        by_symbol=by_symbol,
        by_session=by_session,
        by_side=by_side,
        equity_curve=eq_df,
    )


def parse_trades_from_csv(df: pd.DataFrame) -> List[ClosedTrade]:
    """Fallback CSV trade history importer (for offline audit testing or broker statement CSVs)."""
    if df.empty:
        return []
    work = df.copy()
    work.columns = [str(c).strip().lower() for c in work.columns]
    trades: List[ClosedTrade] = []
    for idx, row in work.iterrows():
        open_t = pd.to_datetime(row.get("open_time", row.get("open_time_utc")), utc=True)
        close_t = pd.to_datetime(row.get("close_time", row.get("close_time_utc")), utc=True)
        comm = float(row.get("commission", 0.0) or 0.0)
        swap = float(row.get("swap", 0.0) or 0.0)
        gross = float(row.get("gross_profit", row.get("profit", 0.0)) or 0.0)
        net = float(row.get("net_profit", gross + comm + swap))
        dur = max(0.0, (close_t - open_t).total_seconds() / 60.0)
        trades.append(
            ClosedTrade(
                position_id=int(row.get("position_id", idx + 1)),
                symbol=str(row.get("symbol", "EURUSD")).upper(),
                side=str(row.get("side", row.get("type", "BUY"))).upper(),
                volume=float(row.get("volume", row.get("lots", 0.01))),
                open_time_utc=open_t.to_pydatetime(),
                close_time_utc=close_t.to_pydatetime(),
                open_price=float(row.get("open_price", 0.0)),
                close_price=float(row.get("close_price", 0.0)),
                commission=comm,
                swap=swap,
                gross_profit=gross,
                net_profit=net,
                duration_minutes=round(dur, 2),
                comment=str(row.get("comment", "")),
            )
        )
    return trades
