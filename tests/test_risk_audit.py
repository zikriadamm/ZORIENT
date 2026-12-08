from __future__ import annotations

import pandas as pd

from src.data.fallback_provider import default_spec_for_symbol
from src.risk.account_audit import audit_closed_trades, parse_trades_from_csv
from src.risk.position_sizer import compute_position_size


def test_position_sizing_eurusd_usdjpy_xauusd():
    # EURUSD: $10,000 * 1% = $100 risk, 20 pips SL, $10/pip/lot -> 0.50 lots
    eu_spec = default_spec_for_symbol("EURUSD")
    eu_plan = compute_position_size(10_000.0, 1.0, 1.0850, 1.0830, eu_spec, leverage=100, side="BUY")
    assert eu_plan.sl_pips == 20.0
    assert eu_plan.recommended_lots == 0.5

    # XAUUSD: 1 pip = $0.10 -> $2.00 SL = 20 pips; tick_size=0.01, tick_value=1.0 -> pip_val=$10/lot -> 0.50 lots
    au_spec = default_spec_for_symbol("XAUUSD")
    au_plan = compute_position_size(10_000.0, 1.0, 2680.00, 2678.00, au_spec, leverage=100, side="BUY")
    assert au_plan.sl_pips == 20.0
    assert au_plan.recommended_lots == 0.5
    assert au_plan.tp_2r0 == 2684.00

    # USDJPY: 20 pips SL = 0.20 JPY
    jpy_spec = default_spec_for_symbol("USDJPY")
    jpy_plan = compute_position_size(10_000.0, 1.0, 152.50, 152.70, jpy_spec, leverage=100, side="SELL")
    assert jpy_plan.sl_pips == 20.0
    assert jpy_plan.recommended_lots > 0


def test_position_sizing_cent_account_usc_margin_and_lots():
    from src.data.models import SymbolSpec

    cent_xau = SymbolSpec(
        canonical="XAUUSD",
        broker_symbol="XAUUSD-STDc",
        digits=2,
        point=0.01,
        pip_size=0.10,
        contract_size=1.0,
        tick_size=0.01,
        tick_value=1.0,
        account_currency="USC",
    )
    # 10,000 USC ($100), 1% risk = 100 USC, SL $2.00 = 20 pips, 10 USC/pip/cent-lot -> 0.50 cent-lots
    # Notional = 0.50 * 1.0 * 4000 = $2,000 = 200,000 USC; margin @ 1:2000 = 100.0 USC
    plan = compute_position_size(10_000.0, 1.0, 4000.00, 3998.00, cent_xau, leverage=2000, side="BUY")
    assert plan.recommended_lots == 0.5
    assert plan.actual_risk_usd == 100.0
    assert plan.estimated_margin_usd == 100.0


def test_account_audit_from_csv():
    raw = pd.DataFrame(
        [
            {
                "position_id": 1,
                "symbol": "EURUSD",
                "side": "BUY",
                "volume": 0.1,
                "open_time": "2026-11-09 08:30:00+00:00",
                "close_time": "2026-11-09 09:00:00+00:00",
                "open_price": 1.0800,
                "close_price": 1.0820,
                "commission": -0.70,
                "swap": 0.0,
                "gross_profit": 20.0,
            },
            {
                "position_id": 2,
                "symbol": "XAUUSD",
                "side": "SELL",
                "volume": 0.1,
                "open_time": "2026-11-09 13:30:00+00:00",
                "close_time": "2026-11-09 14:00:00+00:00",
                "open_price": 2680.0,
                "close_price": 2681.0,
                "commission": -0.70,
                "swap": 0.0,
                "gross_profit": -10.0,
            },
        ]
    )
    trades = parse_trades_from_csv(raw)
    report = audit_closed_trades(trades, starting_balance=1000.0)
    assert report.summary["total_trades"] == 2
    assert report.summary["win_rate_pct"] == 50.0
    assert report.summary["net_profit"] == 8.6
    assert len(report.by_symbol) == 2
    assert len(report.by_session) == 2
