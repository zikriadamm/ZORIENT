from __future__ import annotations

from dataclasses import dataclass

from src.backtest.costs import round_lot_to_spec
from src.data.models import SymbolSpec


@dataclass(frozen=True)
class PositionSizePlan:
    symbol: str
    side: str
    entry_price: float
    sl_price: float
    sl_pips: float
    risk_pct: float
    risk_amount_usd: float
    pip_value_per_lot: float
    recommended_lots: float
    actual_risk_usd: float
    estimated_margin_usd: float
    spread_cost_usd: float
    tp_1r5: float
    tp_2r0: float
    tp_3r0: float


def compute_position_size(
    balance: float,
    risk_pct: float,
    entry_price: float,
    sl_price: float,
    spec: SymbolSpec,
    leverage: int = 100,
    side: str | None = None,
) -> PositionSizePlan:
    if balance <= 0:
        raise ValueError("Saldo akun harus > 0.")
    if risk_pct <= 0 or risk_pct > 25:
        raise ValueError("Persentase risiko per trade harus antara 0% - 25%.")

    inferred_side = side
    if not inferred_side:
        inferred_side = "BUY" if entry_price > sl_price else "SELL"

    sl_dist = abs(entry_price - sl_price)
    if sl_dist <= 0 or spec.pip_size <= 0:
        raise ValueError("Jarak Entry ke Stop Loss harus lebih besar dari 0.")

    sl_pips = sl_dist / spec.pip_size
    pip_val = spec.pip_value_per_lot
    target_risk_usd = balance * (risk_pct / 100.0)
    raw_lots = target_risk_usd / (sl_pips * pip_val) if pip_val > 0 else 0.0
    lots = round_lot_to_spec(raw_lots, spec)
    actual_risk = lots * sl_pips * pip_val
    spread_cost = lots * spec.spread_pips * pip_val

    notional_usd = lots * spec.contract_size * entry_price
    # Note: for USD-base pairs (e.g. USDJPY), contract value is in USD already (~100k per lot)
    if spec.canonical.startswith("USD") and len(spec.canonical) == 6:
        notional_usd = lots * spec.contract_size
    acct_factor = 100.0 if getattr(spec, "account_currency", "USD").upper() == "USC" else 1.0
    est_margin = (notional_usd * acct_factor) / max(leverage, 1)

    if inferred_side.upper() == "BUY":
        tp_1r5 = entry_price + 1.5 * sl_dist
        tp_2r0 = entry_price + 2.0 * sl_dist
        tp_3r0 = entry_price + 3.0 * sl_dist
    else:
        tp_1r5 = entry_price - 1.5 * sl_dist
        tp_2r0 = entry_price - 2.0 * sl_dist
        tp_3r0 = entry_price - 3.0 * sl_dist

    return PositionSizePlan(
        symbol=spec.canonical,
        side=inferred_side.upper(),
        entry_price=round(entry_price, spec.digits),
        sl_price=round(sl_price, spec.digits),
        sl_pips=round(sl_pips, 2),
        risk_pct=round(risk_pct, 2),
        risk_amount_usd=round(target_risk_usd, 2),
        pip_value_per_lot=round(pip_val, 3),
        recommended_lots=lots,
        actual_risk_usd=round(actual_risk, 2),
        estimated_margin_usd=round(est_margin, 2),
        spread_cost_usd=round(spread_cost, 2),
        tp_1r5=round(tp_1r5, spec.digits),
        tp_2r0=round(tp_2r0, spec.digits),
        tp_3r0=round(tp_3r0, spec.digits),
    )
