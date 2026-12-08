from __future__ import annotations

import json
import math
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from config.settings import DATA_DIR

WITA_TZ = ZoneInfo("Asia/Makassar")
DEFAULT_PAPER_DB = DATA_DIR / "paper_trading.sqlite"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _fmt_wita(iso_str: Optional[str]) -> str:
    if not iso_str:
        return "-"
    try:
        dt = datetime.fromisoformat(iso_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(WITA_TZ).strftime("%m-%d %H:%M:%S")
    except ValueError:
        return iso_str


def _round_step(val: float, step: float, vmin: float, vmax: float) -> float:
    if step <= 0:
        step = 0.01
    clamped = max(vmin, min(vmax, val))
    units = math.floor((clamped + 1e-12) / step)
    res = max(vmin, units * step)
    decimals = max(0, min(6, int(round(-math.log10(step))))) if step < 1 else 0
    return round(res, decimals)


class PaperTradingEngine:
    """Thread-safe local SQLite paper-trading engine with realistic MT5 Bid/Ask & contract math.

    100% local simulation — never sends any orders to MetaTrader 5.
    """

    def __init__(self, db_path: Path = DEFAULT_PAPER_DB) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS paper_account (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    balance REAL NOT NULL,
                    initial_balance REAL NOT NULL,
                    currency TEXT NOT NULL,
                    leverage INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS paper_positions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    broker_symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    order_type TEXT NOT NULL,
                    status TEXT NOT NULL,
                    volume REAL NOT NULL,
                    initial_volume REAL NOT NULL,
                    open_price REAL NOT NULL,
                    trigger_price REAL,
                    sl REAL,
                    tp REAL,
                    close_price REAL,
                    close_reason TEXT,
                    digits INTEGER NOT NULL DEFAULT 2,
                    contract_size REAL NOT NULL DEFAULT 1.0,
                    tick_size REAL NOT NULL DEFAULT 0.01,
                    tick_value REAL NOT NULL DEFAULT 1.0,
                    pip_size REAL NOT NULL DEFAULT 0.1,
                    spec_currency TEXT NOT NULL DEFAULT 'USC',
                    setup_tag TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    realized_pnl REAL NOT NULL DEFAULT 0.0,
                    opened_at TEXT NOT NULL,
                    closed_at TEXT
                );

                CREATE TABLE IF NOT EXISTS equity_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    balance REAL NOT NULL,
                    trade_pnl REAL NOT NULL,
                    symbol TEXT NOT NULL DEFAULT '',
                    reason TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS manual_drawings (
                    id TEXT PRIMARY KEY,
                    symbol TEXT NOT NULL,
                    timeframe TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )
            cur = conn.execute("SELECT id FROM paper_account WHERE id = 1")
            if cur.fetchone() is None:
                now = _now_iso()
                conn.execute(
                    """
                    INSERT INTO paper_account (id, balance, initial_balance, currency, leverage, created_at, updated_at)
                    VALUES (1, 1000.0, 1000.0, 'USC', 2000, ?, ?)
                    """,
                    (now, now),
                )
                conn.execute(
                    "INSERT INTO equity_history (ts, balance, trade_pnl, symbol, reason) VALUES (?, 1000.0, 0.0, '', 'INIT')",
                    (now,),
                )
            conn.commit()

    # ---------- Currency / Contract Math ----------

    def _pnl_multiplier(
        self,
        account_currency: str,
        spec_currency: str,
        tick_size: float,
        tick_value: float,
        contract_size: float,
    ) -> float:
        """Return currency P&L per 1.0 price move per 1.0 lot in the paper account's currency."""
        if tick_size > 0 and tick_value > 0:
            per_price_unit = tick_value / tick_size
        else:
            per_price_unit = max(1.0, contract_size)

        acc_c = account_currency.upper()
        sp_c = spec_currency.upper()
        # Scale cleanly when demo account switches between USC (cent) and USD (standard)
        if acc_c == "USD" and sp_c == "USC":
            # Keep intuitive USD scaling (1 cent-lot XAUUSD-STDc = 1 oz -> $1/pt, standard = 100 oz;
            # dividing USC tick_value by 100 converts cents to USD directly!)
            return per_price_unit / 100.0
        if acc_c == "USC" and sp_c == "USD":
            return per_price_unit * 100.0
        return per_price_unit

    def compute_pnl(
        self,
        side: str,
        entry_price: float,
        exit_price: float,
        volume: float,
        account_currency: str,
        spec_currency: str,
        tick_size: float,
        tick_value: float,
        contract_size: float,
    ) -> float:
        diff = (exit_price - entry_price) if side.upper() == "BUY" else (entry_price - exit_price)
        mult = self._pnl_multiplier(account_currency, spec_currency, tick_size, tick_value, contract_size)
        return round(diff * volume * mult, 2)

    def compute_margin(
        self,
        price: float,
        volume: float,
        contract_size: float,
        leverage: int,
        account_currency: str,
        spec_currency: str,
    ) -> float:
        lev = max(1, int(leverage))
        notional = volume * max(1.0, contract_size) * price
        if account_currency.upper() == "USC":
            # In cent accounts, 1 USD notional = 100 USC
            notional_acc = notional * 100.0 if spec_currency.upper() == "USC" else notional * 100.0
        else:
            notional_acc = notional
        return round(notional_acc / lev, 2)

    # ---------- Account Operations ----------

    def get_account(self) -> Dict[str, Any]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM paper_account WHERE id = 1").fetchone()
            return dict(row)

    def reset_account(
        self,
        balance: float = 1000.0,
        currency: str = "USC",
        leverage: int = 2000,
    ) -> Dict[str, Any]:
        bal = max(10.0, float(balance))
        curr = "USD" if str(currency).upper() == "USD" else "USC"
        lev = max(10, min(5000, int(leverage)))
        now = _now_iso()
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM paper_positions")
            conn.execute("DELETE FROM equity_history")
            conn.execute(
                """
                UPDATE paper_account
                SET balance = ?, initial_balance = ?, currency = ?, leverage = ?, created_at = ?, updated_at = ?
                WHERE id = 1
                """,
                (bal, bal, curr, lev, now, now),
            )
            conn.execute(
                "INSERT INTO equity_history (ts, balance, trade_pnl, symbol, reason) VALUES (?, ?, 0.0, '', 'RESET')",
                (now, bal),
            )
            conn.commit()
        return self.get_account()

    # ---------- Risk Calculation & Soft Guardrail ----------

    def calculate_lot_for_risk(
        self,
        risk_pct: float,
        entry_price: float,
        sl_price: float,
        spec: Dict[str, Any],
    ) -> Dict[str, Any]:
        acc = self.get_account()
        balance = float(acc["balance"])
        acc_curr = str(acc["currency"])
        leverage = int(acc["leverage"])

        risk_amount = balance * (max(0.05, float(risk_pct)) / 100.0)
        sl_dist = abs(float(entry_price) - float(sl_price))
        pip_size = float(spec.get("pip_size", 0.1) or 0.1)
        sl_pips = sl_dist / pip_size if pip_size > 0 else 0.0

        mult = self._pnl_multiplier(
            acc_curr,
            str(spec.get("account_currency", acc_curr)),
            float(spec.get("tick_size", 0.01) or 0.01),
            float(spec.get("tick_value", 1.0) or 1.0),
            float(spec.get("contract_size", 1.0) or 1.0),
        )
        loss_per_lot = sl_dist * mult
        if loss_per_lot <= 0:
            raw_lot = float(spec.get("volume_min", 0.01) or 0.01)
        else:
            raw_lot = risk_amount / loss_per_lot

        lot = _round_step(
            raw_lot,
            float(spec.get("volume_step", 0.01) or 0.01),
            float(spec.get("volume_min", 0.01) or 0.01),
            float(spec.get("volume_max", 100.0) or 100.0),
        )
        actual_risk = round(lot * loss_per_lot, 2)
        actual_risk_pct = round((actual_risk / balance) * 100.0, 2) if balance > 0 else 0.0
        margin_req = self.compute_margin(
            entry_price,
            lot,
            float(spec.get("contract_size", 1.0) or 1.0),
            leverage,
            acc_curr,
            str(spec.get("account_currency", acc_curr)),
        )
        return {
            "recommended_lot": lot,
            "sl_pips": round(sl_pips, 1),
            "target_risk_amount": round(risk_amount, 2),
            "actual_risk_amount": actual_risk,
            "actual_risk_pct": actual_risk_pct,
            "margin_required": margin_req,
            "currency": acc_curr,
        }

    def evaluate_order_risk(
        self,
        side: str,
        entry_price: float,
        volume: float,
        sl: Optional[float],
        tp: Optional[float],
        spec: Dict[str, Any],
    ) -> Dict[str, Any]:
        acc = self.get_account()
        balance = float(acc["balance"])
        acc_curr = str(acc["currency"])
        warnings: List[str] = []
        risk_amount: Optional[float] = None
        risk_pct: Optional[float] = None
        reward_amount: Optional[float] = None
        rr_ratio: Optional[float] = None

        if sl is None or sl <= 0:
            warnings.append("Tanpa Stop Loss (SL) — posisi sangat berisiko jika market berbalik cepat.")
        else:
            valid_sl = (side == "BUY" and sl < entry_price) or (side == "SELL" and sl > entry_price)
            if not valid_sl:
                warnings.append(f"Posisi SL ({sl}) salah sisi untuk {side} di {entry_price}.")
            else:
                risk_amount = abs(
                    self.compute_pnl(
                        side,
                        entry_price,
                        sl,
                        volume,
                        acc_curr,
                        str(spec.get("account_currency", acc_curr)),
                        float(spec.get("tick_size", 0.01) or 0.01),
                        float(spec.get("tick_value", 1.0) or 1.0),
                        float(spec.get("contract_size", 1.0) or 1.0),
                    )
                )
                risk_pct = round((risk_amount / balance) * 100.0, 2) if balance > 0 else 0.0
                if risk_pct > 2.0:
                    warnings.append(
                        f"Risiko {risk_pct:.1f}% ({risk_amount:.2f} {acc_curr}) melebihi batas aman 2% per trade!"
                    )

        if tp is not None and tp > 0:
            valid_tp = (side == "BUY" and tp > entry_price) or (side == "SELL" and tp < entry_price)
            if not valid_tp:
                warnings.append(f"Posisi TP ({tp}) salah sisi untuk {side} di {entry_price}.")
            else:
                reward_amount = abs(
                    self.compute_pnl(
                        side,
                        entry_price,
                        tp,
                        volume,
                        acc_curr,
                        str(spec.get("account_currency", acc_curr)),
                        float(spec.get("tick_size", 0.01) or 0.01),
                        float(spec.get("tick_value", 1.0) or 1.0),
                        float(spec.get("contract_size", 1.0) or 1.0),
                    )
                )
                if risk_amount and risk_amount > 0:
                    rr_ratio = round(reward_amount / risk_amount, 2)
                    if rr_ratio < 1.0:
                        warnings.append(f"Risk:Reward hanya 1:{rr_ratio} (< 1:1) — potensi profit lebih kecil dari risiko.")

        return {
            "warnings": warnings,
            "risk_amount": round(risk_amount, 2) if risk_amount is not None else None,
            "risk_pct": risk_pct,
            "reward_amount": round(reward_amount, 2) if reward_amount is not None else None,
            "rr_ratio": rr_ratio,
            "currency": acc_curr,
        }

    # ---------- Order Placement & Lifecycle ----------

    def place_order(
        self,
        symbol: str,
        side: str,
        order_type: str,
        volume: float,
        bid: float,
        ask: float,
        spec: Dict[str, Any],
        trigger_price: Optional[float] = None,
        sl: Optional[float] = None,
        tp: Optional[float] = None,
        setup_tag: str = "",
        notes: str = "",
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        side_u = side.upper().strip()
        otype_u = order_type.upper().strip()
        if side_u not in ("BUY", "SELL"):
            raise ValueError("Side harus BUY atau SELL.")
        if otype_u not in ("MARKET", "BUY_LIMIT", "SELL_LIMIT", "BUY_STOP", "SELL_STOP"):
            raise ValueError(f"Order type tidak valid: {order_type}")
        if volume <= 0:
            raise ValueError("Lot harus > 0.")

        digits = int(spec.get("digits", 2))
        if otype_u == "MARKET":
            fill_price = round(float(ask if side_u == "BUY" else bid), digits)
            status = "OPEN"
            trig = None
        else:
            if trigger_price is None or trigger_price <= 0:
                raise ValueError("Harga pending order harus diisi.")
            fill_price = round(float(trigger_price), digits)
            trig = fill_price
            status = "PENDING"
            # Validate pending order side vs current market price
            if otype_u == "BUY_LIMIT" and trig >= ask:
                raise ValueError(f"BUY LIMIT ({trig}) harus di bawah Ask saat ini ({ask}).")
            if otype_u == "SELL_LIMIT" and trig <= bid:
                raise ValueError(f"SELL LIMIT ({trig}) harus di atas Bid saat ini ({bid}).")
            if otype_u == "BUY_STOP" and trig <= ask:
                raise ValueError(f"BUY STOP ({trig}) harus di atas Ask saat ini ({ask}).")
            if otype_u == "SELL_STOP" and trig >= bid:
                raise ValueError(f"SELL STOP ({trig}) harus di bawah Bid saat ini ({bid}).")

        sl_val = round(float(sl), digits) if (sl is not None and float(sl) > 0) else None
        tp_val = round(float(tp), digits) if (tp is not None and float(tp) > 0) else None

        # Reject logically inverted SL/TP so auto-trigger doesn't close immediately by mistake
        if sl_val is not None:
            if side_u == "BUY" and sl_val >= fill_price:
                raise ValueError(f"SL BUY ({sl_val}) harus di bawah harga entry ({fill_price}).")
            if side_u == "SELL" and sl_val <= fill_price:
                raise ValueError(f"SL SELL ({sl_val}) harus di atas harga entry ({fill_price}).")
        if tp_val is not None:
            if side_u == "BUY" and tp_val <= fill_price:
                raise ValueError(f"TP BUY ({tp_val}) harus di atas harga entry ({fill_price}).")
            if side_u == "SELL" and tp_val >= fill_price:
                raise ValueError(f"TP SELL ({tp_val}) harus di bawah harga entry ({fill_price}).")

        risk_info = self.evaluate_order_risk(side_u, fill_price, volume, sl_val, tp_val, spec)

        now = _now_iso()
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO paper_positions (
                    symbol, broker_symbol, side, order_type, status,
                    volume, initial_volume, open_price, trigger_price, sl, tp,
                    digits, contract_size, tick_size, tick_value, pip_size, spec_currency,
                    setup_tag, notes, realized_pnl, opened_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0.0, ?)
                """,
                (
                    symbol.upper(),
                    str(spec.get("broker_symbol", symbol.upper())),
                    side_u,
                    otype_u,
                    status,
                    round(float(volume), 4),
                    round(float(volume), 4),
                    fill_price,
                    trig,
                    sl_val,
                    tp_val,
                    digits,
                    float(spec.get("contract_size", 1.0) or 1.0),
                    float(spec.get("tick_size", 0.01) or 0.01),
                    float(spec.get("tick_value", 1.0) or 1.0),
                    float(spec.get("pip_size", 0.1) or 0.1),
                    str(spec.get("account_currency", "USC")),
                    setup_tag.strip(),
                    notes.strip(),
                    now,
                ),
            )
            pos_id = int(cur.lastrowid)
            conn.commit()
            row = conn.execute("SELECT * FROM paper_positions WHERE id = ?", (pos_id,)).fetchone()
            return self._row_to_dict(row), risk_info

    def modify_position(
        self,
        pos_id: int,
        sl: Optional[float] = None,
        tp: Optional[float] = None,
        current_bid: Optional[float] = None,
        current_ask: Optional[float] = None,
    ) -> Dict[str, Any]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM paper_positions WHERE id = ?", (pos_id,)).fetchone()
            if row is None or row["status"] not in ("OPEN", "PENDING"):
                raise ValueError("Posisi tidak ditemukan atau sudah ditutup.")
            digits = int(row["digits"])
            sl_val = round(float(sl), digits) if (sl is not None and float(sl) > 0) else None
            tp_val = round(float(tp), digits) if (tp is not None and float(tp) > 0) else None

            ref_price = (
                (current_bid if row["side"] == "BUY" else current_ask)
                if (row["status"] == "OPEN" and current_bid and current_ask)
                else float(row["open_price"])
            )
            if sl_val is not None:
                if row["side"] == "BUY" and sl_val >= ref_price:
                    raise ValueError(f"SL BUY ({sl_val}) harus di bawah harga acuan ({ref_price}).")
                if row["side"] == "SELL" and sl_val <= ref_price:
                    raise ValueError(f"SL SELL ({sl_val}) harus di atas harga acuan ({ref_price}).")
            if tp_val is not None:
                if row["side"] == "BUY" and tp_val <= ref_price:
                    raise ValueError(f"TP BUY ({tp_val}) harus di atas harga acuan ({ref_price}).")
                if row["side"] == "SELL" and tp_val >= ref_price:
                    raise ValueError(f"TP SELL ({tp_val}) harus di bawah harga acuan ({ref_price}).")

            conn.execute(
                "UPDATE paper_positions SET sl = ?, tp = ? WHERE id = ?",
                (sl_val, tp_val, pos_id),
            )
            conn.commit()
            updated = conn.execute("SELECT * FROM paper_positions WHERE id = ?", (pos_id,)).fetchone()
            return self._row_to_dict(updated)

    def move_sl_to_breakeven(
        self, pos_id: int, current_bid: float, current_ask: float, buffer_pips: float = 1.0
    ) -> Dict[str, Any]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM paper_positions WHERE id = ?", (pos_id,)).fetchone()
            if row is None or row["status"] != "OPEN":
                raise ValueError("Posisi aktif tidak ditemukan.")
            entry = float(row["open_price"])
            pip = float(row["pip_size"])
            digits = int(row["digits"])
            if row["side"] == "BUY":
                if current_bid <= entry:
                    raise ValueError("Harga belum profit — belum bisa geser SL ke BE+.")
                new_sl = round(min(current_bid - pip * 0.5, entry + buffer_pips * pip), digits)
                if new_sl < entry:
                    new_sl = round(entry, digits)
            else:
                if current_ask >= entry:
                    raise ValueError("Harga belum profit — belum bisa geser SL ke BE+.")
                new_sl = round(max(current_ask + pip * 0.5, entry - buffer_pips * pip), digits)
                if new_sl > entry:
                    new_sl = round(entry, digits)

            conn.execute("UPDATE paper_positions SET sl = ? WHERE id = ?", (new_sl, pos_id))
            conn.commit()
            updated = conn.execute("SELECT * FROM paper_positions WHERE id = ?", (pos_id,)).fetchone()
            return self._row_to_dict(updated)

    def close_position(
        self, pos_id: int, bid: float, ask: float, reason: str = "MANUAL"
    ) -> Dict[str, Any]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM paper_positions WHERE id = ?", (pos_id,)).fetchone()
            if row is None or row["status"] != "OPEN":
                raise ValueError("Posisi aktif tidak ditemukan.")
            acc = conn.execute("SELECT * FROM paper_account WHERE id = 1").fetchone()
            exit_price = round(float(bid if row["side"] == "BUY" else ask), int(row["digits"]))
            pnl = self.compute_pnl(
                row["side"],
                float(row["open_price"]),
                exit_price,
                float(row["volume"]),
                acc["currency"],
                row["spec_currency"],
                float(row["tick_size"]),
                float(row["tick_value"]),
                float(row["contract_size"]),
            )
            now = _now_iso()
            new_bal = round(float(acc["balance"]) + pnl, 2)
            total_pnl = round(float(row["realized_pnl"]) + pnl, 2)
            conn.execute(
                """
                UPDATE paper_positions
                SET status = 'CLOSED', close_price = ?, close_reason = ?, realized_pnl = ?, closed_at = ?
                WHERE id = ?
                """,
                (exit_price, reason, total_pnl, now, pos_id),
            )
            conn.execute(
                "UPDATE paper_account SET balance = ?, updated_at = ? WHERE id = 1",
                (new_bal, now),
            )
            conn.execute(
                "INSERT INTO equity_history (ts, balance, trade_pnl, symbol, reason) VALUES (?, ?, ?, ?, ?)",
                (now, new_bal, pnl, row["symbol"], reason),
            )
            conn.commit()
            updated = conn.execute("SELECT * FROM paper_positions WHERE id = ?", (pos_id,)).fetchone()
            return self._row_to_dict(updated)

    def partial_close(
        self, pos_id: int, close_fraction: float, bid: float, ask: float
    ) -> Dict[str, Any]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM paper_positions WHERE id = ?", (pos_id,)).fetchone()
            if row is None or row["status"] != "OPEN":
                raise ValueError("Posisi aktif tidak ditemukan.")
            vol = float(row["volume"])
            close_vol = round(vol * max(0.1, min(0.95, float(close_fraction))), 2)
            rem_vol = round(vol - close_vol, 2)
            if close_vol < 0.01 or rem_vol < 0.01:
                return self.close_position(pos_id, bid, ask, reason="MANUAL")

            acc = conn.execute("SELECT * FROM paper_account WHERE id = 1").fetchone()
            exit_price = round(float(bid if row["side"] == "BUY" else ask), int(row["digits"]))
            pnl = self.compute_pnl(
                row["side"],
                float(row["open_price"]),
                exit_price,
                close_vol,
                acc["currency"],
                row["spec_currency"],
                float(row["tick_size"]),
                float(row["tick_value"]),
                float(row["contract_size"]),
            )
            now = _now_iso()
            new_bal = round(float(acc["balance"]) + pnl, 2)
            new_realized = round(float(row["realized_pnl"]) + pnl, 2)
            conn.execute(
                "UPDATE paper_positions SET volume = ?, realized_pnl = ? WHERE id = ?",
                (rem_vol, new_realized, pos_id),
            )
            # Log closed partial slice as its own journal entry for clean statistics
            conn.execute(
                """
                INSERT INTO paper_positions (
                    symbol, broker_symbol, side, order_type, status,
                    volume, initial_volume, open_price, trigger_price, sl, tp,
                    close_price, close_reason, digits, contract_size, tick_size, tick_value, pip_size,
                    spec_currency, setup_tag, notes, realized_pnl, opened_at, closed_at
                ) VALUES (?, ?, ?, ?, 'CLOSED', ?, ?, ?, ?, ?, ?, ?, 'PARTIAL', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["symbol"],
                    row["broker_symbol"],
                    row["side"],
                    row["order_type"],
                    close_vol,
                    close_vol,
                    row["open_price"],
                    row["trigger_price"],
                    row["sl"],
                    row["tp"],
                    exit_price,
                    row["digits"],
                    row["contract_size"],
                    row["tick_size"],
                    row["tick_value"],
                    row["pip_size"],
                    row["spec_currency"],
                    row["setup_tag"],
                    f"Partial close dari #{pos_id}",
                    pnl,
                    row["opened_at"],
                    now,
                ),
            )
            conn.execute(
                "UPDATE paper_account SET balance = ?, updated_at = ? WHERE id = 1",
                (new_bal, now),
            )
            conn.execute(
                "INSERT INTO equity_history (ts, balance, trade_pnl, symbol, reason) VALUES (?, ?, ?, ?, 'PARTIAL')",
                (now, new_bal, pnl, row["symbol"]),
            )
            conn.commit()
            updated = conn.execute("SELECT * FROM paper_positions WHERE id = ?", (pos_id,)).fetchone()
            return self._row_to_dict(updated)

    def cancel_pending(self, pos_id: int) -> Dict[str, Any]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM paper_positions WHERE id = ?", (pos_id,)).fetchone()
            if row is None or row["status"] != "PENDING":
                raise ValueError("Pending order tidak ditemukan.")
            now = _now_iso()
            conn.execute(
                "UPDATE paper_positions SET status = 'CANCELLED', close_reason = 'CANCELLED', closed_at = ? WHERE id = ?",
                (now, pos_id),
            )
            conn.commit()
            updated = conn.execute("SELECT * FROM paper_positions WHERE id = ?", (pos_id,)).fetchone()
            return self._row_to_dict(updated)

    # ---------- Realtime Tick Auto-Execution ----------

    def process_tick(self, symbol: str, bid: float, ask: float) -> List[Dict[str, Any]]:
        """Process live Bid/Ask tick: trigger pending orders & auto-execute SL/TP."""
        sym_u = symbol.upper()
        events: List[Dict[str, Any]] = []
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM paper_positions WHERE (symbol = ? OR broker_symbol = ?) AND status IN ('PENDING', 'OPEN')",
                (sym_u, symbol),
            ).fetchall()

            for row in rows:
                pos_id = int(row["id"])
                status = row["status"]
                side = row["side"]
                otype = row["order_type"]

                if status == "PENDING":
                    trig = float(row["trigger_price"])
                    filled = (
                        (otype == "BUY_LIMIT" and ask <= trig)
                        or (otype == "SELL_LIMIT" and bid >= trig)
                        or (otype == "BUY_STOP" and ask >= trig)
                        or (otype == "SELL_STOP" and bid <= trig)
                    )
                    if filled:
                        fill_px = round(trig, int(row["digits"]))
                        now = _now_iso()
                        conn.execute(
                            "UPDATE paper_positions SET status = 'OPEN', open_price = ?, opened_at = ? WHERE id = ?",
                            (fill_px, now, pos_id),
                        )
                        conn.commit()
                        events.append(
                            {
                                "event": "PENDING_FILLED",
                                "id": pos_id,
                                "symbol": row["symbol"],
                                "side": side,
                                "price": fill_px,
                                "volume": float(row["volume"]),
                            }
                        )
                    continue

                # OPEN position: check SL conservatively first, then TP
                sl = float(row["sl"]) if row["sl"] is not None else None
                tp = float(row["tp"]) if row["tp"] is not None else None
                hit_reason: Optional[str] = None
                exec_bid, exec_ask = bid, ask

                if side == "BUY":
                    if sl is not None and bid <= sl:
                        hit_reason = "SL"
                        exec_bid = sl
                    elif tp is not None and bid >= tp:
                        hit_reason = "TP"
                        exec_bid = tp
                else:
                    if sl is not None and ask >= sl:
                        hit_reason = "SL"
                        exec_ask = sl
                    elif tp is not None and ask <= tp:
                        hit_reason = "TP"
                        exec_ask = tp

                if hit_reason is not None:
                    closed = self.close_position(pos_id, exec_bid, exec_ask, reason=hit_reason)
                    events.append(
                        {
                            "event": f"{hit_reason}_HIT",
                            "id": pos_id,
                            "symbol": row["symbol"],
                            "side": side,
                            "price": closed["close_price"],
                            "pnl": closed["realized_pnl"],
                        }
                    )
        return events

    # ---------- Full State & Performance Journal ----------

    def get_state(self, live_quotes: Optional[Dict[str, Tuple[float, float]]] = None) -> Dict[str, Any]:
        quotes = live_quotes or {}
        with self._lock, self._connect() as conn:
            acc = dict(conn.execute("SELECT * FROM paper_account WHERE id = 1").fetchone())
            open_rows = conn.execute(
                "SELECT * FROM paper_positions WHERE status = 'OPEN' ORDER BY id DESC"
            ).fetchall()
            pending_rows = conn.execute(
                "SELECT * FROM paper_positions WHERE status = 'PENDING' ORDER BY id DESC"
            ).fetchall()
            closed_rows = conn.execute(
                "SELECT * FROM paper_positions WHERE status = 'CLOSED' ORDER BY id DESC LIMIT 60"
            ).fetchall()

        open_list: List[Dict[str, Any]] = []
        floating_total = 0.0
        used_margin = 0.0

        for r in open_rows:
            d = self._row_to_dict(r)
            q = quotes.get(d["symbol"]) or quotes.get(d["broker_symbol"])
            if q is not None:
                bid, ask = q
                mark = bid if d["side"] == "BUY" else ask
            else:
                mark = d["open_price"]
            fl = self.compute_pnl(
                d["side"],
                d["open_price"],
                mark,
                d["volume"],
                acc["currency"],
                d["spec_currency"],
                d["tick_size"],
                d["tick_value"],
                d["contract_size"],
            )
            margin = self.compute_margin(
                d["open_price"],
                d["volume"],
                d["contract_size"],
                acc["leverage"],
                acc["currency"],
                d["spec_currency"],
            )
            d["current_price"] = round(mark, d["digits"])
            d["floating_pnl"] = fl
            d["margin"] = margin
            floating_total += fl
            used_margin += margin
            open_list.append(d)

        balance = round(float(acc["balance"]), 2)
        floating_total = round(floating_total, 2)
        equity = round(balance + floating_total, 2)
        used_margin = round(used_margin, 2)
        free_margin = round(equity - used_margin, 2)
        margin_level = round((equity / used_margin) * 100.0, 1) if used_margin > 0 else 0.0

        return {
            "account": {
                "balance": balance,
                "initial_balance": round(float(acc["initial_balance"]), 2),
                "equity": equity,
                "floating_pnl": floating_total,
                "used_margin": used_margin,
                "free_margin": free_margin,
                "margin_level_pct": margin_level,
                "currency": acc["currency"],
                "leverage": int(acc["leverage"]),
                "net_return_pct": round(
                    ((equity - float(acc["initial_balance"])) / max(1.0, float(acc["initial_balance"]))) * 100.0, 2
                ),
            },
            "open_positions": open_list,
            "pending_orders": [self._row_to_dict(r) for r in pending_rows],
            "closed_trades": [self._row_to_dict(r) for r in closed_rows],
        }

    def get_stats(self) -> Dict[str, Any]:
        with self._lock, self._connect() as conn:
            acc = dict(conn.execute("SELECT * FROM paper_account WHERE id = 1").fetchone())
            closed = conn.execute(
                "SELECT * FROM paper_positions WHERE status = 'CLOSED' ORDER BY id ASC"
            ).fetchall()
            eq_rows = conn.execute("SELECT * FROM equity_history ORDER BY id ASC").fetchall()

        pnls = [float(r["realized_pnl"]) for r in closed]
        total = len(pnls)
        wins = [p for p in pnls if p > 0]
        losses = [p for p in pnls if p < 0]
        gross_win = sum(wins)
        gross_loss = abs(sum(losses))
        winrate = round((len(wins) / total) * 100.0, 1) if total > 0 else 0.0
        pf = round(gross_win / gross_loss, 2) if gross_loss > 0 else (99.0 if gross_win > 0 else 0.0)
        avg_win = round(gross_win / len(wins), 2) if wins else 0.0
        avg_loss = round(gross_loss / len(losses), 2) if losses else 0.0

        # Max drawdown from equity history
        peak = float(acc["initial_balance"])
        max_dd_pct = 0.0
        curve = []
        for er in eq_rows:
            b = float(er["balance"])
            if b > peak:
                peak = b
            dd = ((peak - b) / peak) * 100.0 if peak > 0 else 0.0
            if dd > max_dd_pct:
                max_dd_pct = dd
            curve.append({"ts": _fmt_wita(er["ts"]), "balance": round(b, 2), "pnl": round(float(er["trade_pnl"]), 2)})

        by_setup: Dict[str, Dict[str, Any]] = {}
        for r in closed:
            tag = r["setup_tag"] or "Tanpa Tag"
            st = by_setup.setdefault(tag, {"tag": tag, "trades": 0, "wins": 0, "net_pnl": 0.0})
            st["trades"] += 1
            p = float(r["realized_pnl"])
            if p > 0:
                st["wins"] += 1
            st["net_pnl"] = round(st["net_pnl"] + p, 2)
        for st in by_setup.values():
            st["winrate"] = round((st["wins"] / st["trades"]) * 100.0, 1) if st["trades"] > 0 else 0.0

        return {
            "currency": acc["currency"],
            "total_trades": total,
            "wins": len(wins),
            "losses": len(losses),
            "winrate_pct": winrate,
            "net_pnl": round(sum(pnls), 2),
            "profit_factor": pf,
            "avg_win": avg_win,
            "avg_loss": avg_loss,
            "max_drawdown_pct": round(max_dd_pct, 2),
            "equity_curve": curve[-80:],
            "by_setup": sorted(by_setup.values(), key=lambda x: x["trades"], reverse=True),
        }

    # ---------- Manual Drawings Persistence ----------

    def list_drawings(self, symbol: str) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM manual_drawings WHERE symbol = ? ORDER BY created_at ASC",
                (symbol.upper(),),
            ).fetchall()
        out = []
        for r in rows:
            out.append(
                {
                    "id": r["id"],
                    "symbol": r["symbol"],
                    "timeframe": r["timeframe"],
                    "kind": r["kind"],
                    "data": json.loads(r["payload_json"]),
                    "created_at": r["created_at"],
                }
            )
        return out

    def save_drawing(self, symbol: str, timeframe: str, kind: str, data: Dict[str, Any]) -> Dict[str, Any]:
        did = uuid.uuid4().hex[:10]
        now = _now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO manual_drawings (id, symbol, timeframe, kind, payload_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (did, symbol.upper(), timeframe.upper(), kind, json.dumps(data), now),
            )
            conn.commit()
        return {"id": did, "symbol": symbol.upper(), "timeframe": timeframe.upper(), "kind": kind, "data": data, "created_at": now}

    def delete_drawing(self, drawing_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM manual_drawings WHERE id = ?", (drawing_id,))
            conn.commit()
            return cur.rowcount > 0

    def clear_drawings(self, symbol: str) -> int:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM manual_drawings WHERE symbol = ?", (symbol.upper(),))
            conn.commit()
            return cur.rowcount

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["opened_wita"] = _fmt_wita(d.get("opened_at"))
        d["closed_wita"] = _fmt_wita(d.get("closed_at"))
        return d
