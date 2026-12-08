from __future__ import annotations

import math
from dataclasses import dataclass

from config.settings import ACCOUNT_PRESETS
from src.data.models import SymbolSpec


@dataclass(frozen=True)
class BrokerCostModel:
    preset_name: str = "ECN / Raw"
    commission_per_lot: float = 7.0
    extra_slippage_pips: float = 0.1
    use_bar_spread: bool = True
    fallback_spread_pips: float = 1.5

    @classmethod
    def from_preset(
        cls,
        preset_name: str,
        commission_override: float | None = None,
        slippage_override: float | None = None,
    ) -> "BrokerCostModel":
        preset = ACCOUNT_PRESETS.get(preset_name, ACCOUNT_PRESETS["ECN / Raw"])
        return cls(
            preset_name=preset.name,
            commission_per_lot=(
                float(commission_override)
                if commission_override is not None
                else preset.commission_per_lot
            ),
            extra_slippage_pips=(
                float(slippage_override)
                if slippage_override is not None
                else preset.extra_slippage_pips
            ),
            use_bar_spread=True,
        )


def round_lot_to_spec(raw_lots: float, spec: SymbolSpec) -> float:
    if raw_lots <= 0:
        return 0.0
    step = spec.volume_step if spec.volume_step > 0 else 0.01
    steps = math.floor(round(raw_lots, 8) / step + 1e-9)
    lots = round(steps * step, 4)
    if lots < spec.volume_min:
        return 0.0
    return min(lots, spec.volume_max)


def calculate_lot_size(
    equity: float,
    risk_pct: float,
    sl_pips: float,
    spec: SymbolSpec,
) -> float:
    if equity <= 0 or risk_pct <= 0 or sl_pips <= 0:
        return 0.0
    risk_amount = equity * (risk_pct / 100.0)
    pip_val = spec.pip_value_per_lot
    if pip_val <= 0:
        return 0.0
    raw_lots = risk_amount / (sl_pips * pip_val)
    return round_lot_to_spec(raw_lots, spec)


def calculate_trade_pnl_usd(
    side: str,
    entry_price: float,
    exit_price: float,
    lots: float,
    spec: SymbolSpec,
    cost_model: BrokerCostModel,
) -> tuple[float, float, float, float]:
    """Returns (pips, gross_pnl_usd, commission_usd, net_pnl_usd)."""
    if spec.pip_size <= 0:
        return 0.0, 0.0, 0.0, 0.0

    if side.upper() == "BUY":
        pips = (exit_price - entry_price) / spec.pip_size
    else:
        pips = (entry_price - exit_price) / spec.pip_size

    gross = pips * spec.pip_value_per_lot * lots
    commission = cost_model.commission_per_lot * lots
    net = gross - commission
    return round(pips, 2), round(gross, 2), round(commission, 2), round(net, 2)
