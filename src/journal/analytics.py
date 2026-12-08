from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from src.analysis.sessions import classify_session
from src.data.models import ClosedTrade
from src.risk.account_audit import audit_closed_trades


def _safe_zone(tz_name: str) -> ZoneInfo:
    try:
        return ZoneInfo(tz_name)
    except Exception:
        return ZoneInfo("Asia/Makassar")


def compute_cashflow_summary(
    cashflows: List[Dict[str, Any]],
    current_balance: float,
    all_time_trading_profit: float,
) -> Dict[str, Any]:
    total_deposits = sum(
        float(c["amount"]) for c in cashflows if c.get("deal_type") == "DEPOSIT" and float(c["amount"]) > 0
    )
    total_withdrawals = sum(
        abs(float(c["amount"]))
        for c in cashflows
        if c.get("deal_type") == "WITHDRAWAL" or (c.get("deal_type") == "DEPOSIT" and float(c["amount"]) < 0)
    )
    total_credit = sum(float(c["amount"]) for c in cashflows if c.get("deal_type") == "CREDIT")
    total_adjustment = sum(float(c["amount"]) for c in cashflows if c.get("deal_type") == "ADJUSTMENT")
    net_deposited = total_deposits - total_withdrawals

    if total_deposits > 0:
        base_capital = total_deposits
    else:
        inferred_start = current_balance - all_time_trading_profit - total_credit - total_adjustment
        base_capital = inferred_start if inferred_start > 0 else max(abs(current_balance), 1.0)

    growth_pct = (all_time_trading_profit / base_capital * 100.0) if base_capital > 0 else 0.0

    return {
        "total_deposits": round(total_deposits, 2),
        "total_withdrawals": round(total_withdrawals, 2),
        "net_deposited": round(net_deposited, 2),
        "total_credit": round(total_credit, 2),
        "base_capital": round(base_capital, 2),
        "all_time_trading_profit": round(all_time_trading_profit, 2),
        "growth_pct": round(growth_pct, 2),
    }


def build_dashboard_analytics(
    account: Optional[Dict[str, Any]],
    all_trades: List[ClosedTrade],
    cashflows: List[Dict[str, Any]],
    open_positions: List[Dict[str, Any]],
    notes_map: Dict[int, Dict[str, Any]],
    equity_snapshots: List[Dict[str, Any]],
    days: Optional[int] = None,
    symbol_filter: Optional[str] = None,
    tz_name: str = "Asia/Makassar",
) -> Dict[str, Any]:
    tz = _safe_zone(tz_name)
    current_balance = float(account["balance"]) if account else 0.0
    current_equity = float(account["equity"]) if account else 0.0
    all_time_trading_profit = sum(t.net_profit for t in all_trades)

    cashflow_summary = compute_cashflow_summary(
        cashflows=cashflows,
        current_balance=current_balance,
        all_time_trading_profit=all_time_trading_profit,
    )

    filtered = list(all_trades)
    if days is not None and days > 0:
        cutoff = datetime.now(timezone.utc) - timedelta(days=int(days))
        filtered = [t for t in filtered if t.close_time_utc >= cutoff]
    if symbol_filter:
        sf = symbol_filter.strip().upper()
        filtered = [t for t in filtered if sf in t.symbol.upper()]

    # Determine starting balance for the filtered window
    filtered_net = sum(t.net_profit for t in filtered)
    starting_balance = max(0.0, current_balance - filtered_net) if account else cashflow_summary["base_capital"]
    if days is None and not symbol_filter and cashflow_summary["total_deposits"] > 0:
        starting_balance = cashflow_summary["base_capital"]

    audit = audit_closed_trades(filtered, starting_balance=starting_balance)
    summary = dict(audit.summary)

    # Extra metrics: avg win, avg loss, payoff ratio, streaks, period growth %
    pnls_chrono = [t.net_profit for t in sorted(filtered, key=lambda x: x.close_time_utc)]
    wins = [p for p in pnls_chrono if p > 0]
    losses = [p for p in pnls_chrono if p < 0]
    avg_win = round(sum(wins) / len(wins), 2) if wins else 0.0
    avg_loss = round(abs(sum(losses) / len(losses)), 2) if losses else 0.0
    payoff_ratio = round(avg_win / avg_loss, 2) if avg_loss > 1e-9 else (10.0 if avg_win > 0 else 0.0)

    cur_streak = 0
    max_win_streak = 0
    max_loss_streak = 0
    run_w = 0
    run_l = 0
    for p in pnls_chrono:
        if p > 0:
            run_w += 1
            run_l = 0
            cur_streak = cur_streak + 1 if cur_streak >= 0 else 1
        elif p < 0:
            run_l += 1
            run_w = 0
            cur_streak = cur_streak - 1 if cur_streak <= 0 else -1
        max_win_streak = max(max_win_streak, run_w)
        max_loss_streak = max(max_loss_streak, run_l)

    period_base = cashflow_summary["base_capital"] if (days is None and not symbol_filter) else max(starting_balance, 1.0)
    period_growth_pct = round((filtered_net / period_base * 100.0), 2) if period_base > 0 else 0.0

    summary.update(
        {
            "wins_count": len(wins),
            "losses_count": len(losses),
            "breakeven_count": len(pnls_chrono) - len(wins) - len(losses),
            "avg_win": avg_win,
            "avg_loss": avg_loss,
            "payoff_ratio": payoff_ratio,
            "best_trade": round(max(pnls_chrono), 2) if pnls_chrono else 0.0,
            "worst_trade": round(min(pnls_chrono), 2) if pnls_chrono else 0.0,
            "current_streak": cur_streak,
            "max_win_streak": max_win_streak,
            "max_loss_streak": max_loss_streak,
            "period_growth_pct": period_growth_pct,
            "all_time_growth_pct": cashflow_summary["growth_pct"],
        }
    )

    # Equity curve from closed trades + live equity point
    eq_curve: List[Dict[str, Any]] = []
    if not audit.equity_curve.empty:
        base_for_pct = max(starting_balance, 1.0)
        for row in audit.equity_curve.to_dict(orient="records"):
            ts = row["close_time_utc"]
            cum_pnl = float(row["cumulative_pnl"])
            eq_curve.append(
                {
                    "time_utc": ts.isoformat() if hasattr(ts, "isoformat") else str(ts),
                    "equity": float(row["equity"]),
                    "cumulative_pnl": cum_pnl,
                    "growth_pct": round(cum_pnl / base_for_pct * 100.0, 2),
                    "drawdown_pct": float(row["drawdown_pct"]),
                }
            )
    if account:
        floating_pnl = round(current_equity - current_balance, 2)
        if eq_curve:
            last_cum = eq_curve[-1]["cumulative_pnl"]
            live_cum = round(last_cum + floating_pnl, 2)
            base_for_pct = max(starting_balance, 1.0)
            eq_curve.append(
                {
                    "time_utc": datetime.now(timezone.utc).isoformat(),
                    "equity": round(current_equity, 2),
                    "cumulative_pnl": live_cum,
                    "growth_pct": round(live_cum / base_for_pct * 100.0, 2),
                    "drawdown_pct": eq_curve[-1]["drawdown_pct"],
                    "is_live": True,
                }
            )

    # Daily P&L calendar (grouped in user's local timezone)
    daily_map: Dict[str, Dict[str, Any]] = {}
    for t in filtered:
        local_dt = t.close_time_utc.astimezone(tz)
        date_key = local_dt.strftime("%Y-%m-%d")
        bucket = daily_map.setdefault(
            date_key,
            {"date": date_key, "net_profit": 0.0, "trades": 0, "wins": 0, "losses": 0},
        )
        bucket["net_profit"] = round(bucket["net_profit"] + t.net_profit, 2)
        bucket["trades"] += 1
        if t.net_profit > 0:
            bucket["wins"] += 1
        elif t.net_profit < 0:
            bucket["losses"] += 1

    daily_pnl = sorted(daily_map.values(), key=lambda x: x["date"])

    # Enrich trades with session and journal notes
    enriched_trades: List[Dict[str, Any]] = []
    for t in filtered:
        sess = classify_session(t.open_time_utc).primary_session
        note = notes_map.get(t.position_id, {})
        enriched_trades.append(
            {
                "position_id": t.position_id,
                "symbol": t.symbol,
                "side": t.side,
                "volume": t.volume,
                "open_time_utc": t.open_time_utc.isoformat(),
                "close_time_utc": t.close_time_utc.isoformat(),
                "open_price": t.open_price,
                "close_price": t.close_price,
                "commission": t.commission,
                "swap": t.swap,
                "gross_profit": t.gross_profit,
                "net_profit": t.net_profit,
                "duration_minutes": t.duration_minutes,
                "session": sess,
                "comment": t.comment,
                "setup_tag": note.get("setup_tag", ""),
                "emotion_tag": note.get("emotion_tag", ""),
                "rating": int(note.get("rating", 0) or 0),
                "notes": note.get("notes", ""),
            }
        )

    return {
        "summary": summary,
        "cashflows": cashflow_summary,
        "cashflow_list": cashflows,
        "equity_curve": eq_curve,
        "equity_snapshots": equity_snapshots,
        "daily_pnl": daily_pnl,
        "by_symbol": audit.by_symbol.to_dict(orient="records") if not audit.by_symbol.empty else [],
        "by_session": audit.by_session.to_dict(orient="records") if not audit.by_session.empty else [],
        "by_side": audit.by_side.to_dict(orient="records") if not audit.by_side.empty else [],
        "open_positions": open_positions,
        "trades": enriched_trades,
    }
