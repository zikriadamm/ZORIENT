from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from config.settings import DATA_DIR
from src.analysis.sessions import classify_session
from src.data.models import AccountSnapshot, ClosedTrade

JOURNAL_DB_PATH = DATA_DIR / "live_journal.sqlite"


def _utc_iso(dt: Optional[datetime] = None) -> str:
    val = dt or datetime.now(timezone.utc)
    if val.tzinfo is None:
        val = val.replace(tzinfo=timezone.utc)
    return val.astimezone(timezone.utc).isoformat()


def _parse_utc(iso_str: str) -> datetime:
    dt = datetime.fromisoformat(iso_str)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class JournalStorage:
    """SQLite persistence for live MT5 trading documentation, equity snapshots, and journal notes."""

    def __init__(self, db_path: Path = JOURNAL_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS accounts (
                    login INTEGER PRIMARY KEY,
                    server TEXT NOT NULL,
                    company TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    leverage INTEGER NOT NULL,
                    trade_mode TEXT NOT NULL,
                    balance REAL NOT NULL,
                    equity REAL NOT NULL,
                    margin REAL NOT NULL,
                    free_margin REAL NOT NULL,
                    margin_level REAL NOT NULL,
                    last_synced_utc TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS closed_trades (
                    login INTEGER NOT NULL,
                    position_id INTEGER NOT NULL,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    volume REAL NOT NULL,
                    open_time_utc TEXT NOT NULL,
                    close_time_utc TEXT NOT NULL,
                    open_price REAL NOT NULL,
                    close_price REAL NOT NULL,
                    commission REAL NOT NULL,
                    swap REAL NOT NULL,
                    gross_profit REAL NOT NULL,
                    net_profit REAL NOT NULL,
                    duration_minutes REAL NOT NULL,
                    session TEXT NOT NULL,
                    comment TEXT DEFAULT '',
                    magic INTEGER DEFAULT 0,
                    PRIMARY KEY (login, position_id)
                );

                CREATE TABLE IF NOT EXISTS cashflows (
                    login INTEGER NOT NULL,
                    deal_ticket INTEGER NOT NULL,
                    deal_type TEXT NOT NULL,
                    amount REAL NOT NULL,
                    time_utc TEXT NOT NULL,
                    comment TEXT DEFAULT '',
                    PRIMARY KEY (login, deal_ticket)
                );

                CREATE TABLE IF NOT EXISTS equity_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    login INTEGER NOT NULL,
                    ts_utc TEXT NOT NULL,
                    balance REAL NOT NULL,
                    equity REAL NOT NULL,
                    floating_pnl REAL NOT NULL,
                    open_positions_count INTEGER NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_eq_login_ts
                ON equity_snapshots (login, ts_utc);

                CREATE TABLE IF NOT EXISTS open_positions_cache (
                    login INTEGER NOT NULL,
                    ticket INTEGER NOT NULL,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    volume REAL NOT NULL,
                    open_price REAL NOT NULL,
                    current_price REAL NOT NULL,
                    sl REAL NOT NULL,
                    tp REAL NOT NULL,
                    swap REAL NOT NULL,
                    profit REAL NOT NULL,
                    open_time_utc TEXT NOT NULL,
                    comment TEXT DEFAULT '',
                    updated_at_utc TEXT NOT NULL,
                    PRIMARY KEY (login, ticket)
                );

                CREATE TABLE IF NOT EXISTS trade_notes (
                    login INTEGER NOT NULL,
                    position_id INTEGER NOT NULL,
                    setup_tag TEXT DEFAULT '',
                    emotion_tag TEXT DEFAULT '',
                    rating INTEGER DEFAULT 0,
                    notes TEXT DEFAULT '',
                    updated_at_utc TEXT NOT NULL,
                    PRIMARY KEY (login, position_id)
                );
                """
            )

    def upsert_account(self, snap: AccountSnapshot, synced_utc: Optional[datetime] = None) -> None:
        ts = _utc_iso(synced_utc)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO accounts (
                    login, server, company, currency, leverage, trade_mode,
                    balance, equity, margin, free_margin, margin_level, last_synced_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(login) DO UPDATE SET
                    server=excluded.server,
                    company=excluded.company,
                    currency=excluded.currency,
                    leverage=excluded.leverage,
                    trade_mode=excluded.trade_mode,
                    balance=excluded.balance,
                    equity=excluded.equity,
                    margin=excluded.margin,
                    free_margin=excluded.free_margin,
                    margin_level=excluded.margin_level,
                    last_synced_utc=excluded.last_synced_utc
                """,
                (
                    snap.login,
                    snap.server,
                    snap.company,
                    snap.currency,
                    snap.leverage,
                    snap.trade_mode,
                    snap.balance,
                    snap.equity,
                    snap.margin,
                    snap.free_margin,
                    snap.margin_level,
                    ts,
                ),
            )

    def get_latest_account(self, login: Optional[int] = None) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            if login is not None:
                row = conn.execute("SELECT * FROM accounts WHERE login = ?", (login,)).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM accounts ORDER BY last_synced_utc DESC LIMIT 1"
                ).fetchone()
        return dict(row) if row else None

    def list_accounts(self) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM accounts ORDER BY last_synced_utc DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    def upsert_closed_trades(self, login: int, trades: List[ClosedTrade]) -> int:
        if not trades:
            return 0
        rows = []
        for t in trades:
            sess = classify_session(t.open_time_utc).primary_session
            rows.append(
                (
                    login,
                    t.position_id,
                    t.symbol,
                    t.side,
                    t.volume,
                    _utc_iso(t.open_time_utc),
                    _utc_iso(t.close_time_utc),
                    t.open_price,
                    t.close_price,
                    t.commission,
                    t.swap,
                    t.gross_profit,
                    t.net_profit,
                    t.duration_minutes,
                    sess,
                    t.comment,
                    t.magic,
                )
            )
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO closed_trades (
                    login, position_id, symbol, side, volume,
                    open_time_utc, close_time_utc, open_price, close_price,
                    commission, swap, gross_profit, net_profit, duration_minutes,
                    session, comment, magic
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(login, position_id) DO UPDATE SET
                    symbol=excluded.symbol,
                    side=excluded.side,
                    volume=excluded.volume,
                    open_time_utc=excluded.open_time_utc,
                    close_time_utc=excluded.close_time_utc,
                    open_price=excluded.open_price,
                    close_price=excluded.close_price,
                    commission=excluded.commission,
                    swap=excluded.swap,
                    gross_profit=excluded.gross_profit,
                    net_profit=excluded.net_profit,
                    duration_minutes=excluded.duration_minutes,
                    session=excluded.session,
                    comment=excluded.comment,
                    magic=excluded.magic
                """,
                rows,
            )
        return len(rows)

    def get_closed_trades(self, login: int) -> List[ClosedTrade]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM closed_trades
                WHERE login = ?
                ORDER BY close_time_utc DESC
                """,
                (login,),
            ).fetchall()
        out: List[ClosedTrade] = []
        for r in rows:
            out.append(
                ClosedTrade(
                    position_id=int(r["position_id"]),
                    symbol=str(r["symbol"]),
                    side=str(r["side"]),
                    volume=float(r["volume"]),
                    open_time_utc=_parse_utc(r["open_time_utc"]),
                    close_time_utc=_parse_utc(r["close_time_utc"]),
                    open_price=float(r["open_price"]),
                    close_price=float(r["close_price"]),
                    commission=float(r["commission"]),
                    swap=float(r["swap"]),
                    gross_profit=float(r["gross_profit"]),
                    net_profit=float(r["net_profit"]),
                    duration_minutes=float(r["duration_minutes"]),
                    comment=str(r["comment"] or ""),
                    magic=int(r["magic"] or 0),
                )
            )
        return out

    def upsert_cashflows(self, login: int, cashflows: List[Dict[str, Any]]) -> int:
        if not cashflows:
            return 0
        rows = [
            (
                login,
                int(c["deal_ticket"]),
                str(c["deal_type"]),
                float(c["amount"]),
                _utc_iso(c["time_utc"]) if isinstance(c["time_utc"], datetime) else str(c["time_utc"]),
                str(c.get("comment", "") or ""),
            )
            for c in cashflows
        ]
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO cashflows (login, deal_ticket, deal_type, amount, time_utc, comment)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(login, deal_ticket) DO UPDATE SET
                    deal_type=excluded.deal_type,
                    amount=excluded.amount,
                    time_utc=excluded.time_utc,
                    comment=excluded.comment
                """,
                rows,
            )
        return len(rows)

    def get_cashflows(self, login: int) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM cashflows WHERE login = ? ORDER BY time_utc ASC",
                (login,),
            ).fetchall()
        return [dict(r) for r in rows]

    def replace_open_positions(self, login: int, positions: List[Dict[str, Any]]) -> None:
        now_iso = _utc_iso()
        with self._connect() as conn:
            conn.execute("DELETE FROM open_positions_cache WHERE login = ?", (login,))
            if positions:
                rows = [
                    (
                        login,
                        int(p["ticket"]),
                        str(p["symbol"]),
                        str(p["side"]),
                        float(p["volume"]),
                        float(p["open_price"]),
                        float(p["current_price"]),
                        float(p["sl"]),
                        float(p["tp"]),
                        float(p["swap"]),
                        float(p["profit"]),
                        p["open_time_utc"].isoformat()
                        if isinstance(p["open_time_utc"], datetime)
                        else str(p["open_time_utc"]),
                        str(p.get("comment", "") or ""),
                        now_iso,
                    )
                    for p in positions
                ]
                conn.executemany(
                    """
                    INSERT INTO open_positions_cache (
                        login, ticket, symbol, side, volume, open_price, current_price,
                        sl, tp, swap, profit, open_time_utc, comment, updated_at_utc
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    rows,
                )

    def get_open_positions(self, login: int) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM open_positions_cache WHERE login = ? ORDER BY open_time_utc DESC",
                (login,),
            ).fetchall()
        return [dict(r) for r in rows]

    def record_equity_snapshot(
        self,
        login: int,
        balance: float,
        equity: float,
        open_positions_count: int,
        ts_utc: Optional[datetime] = None,
    ) -> None:
        floating = round(float(equity) - float(balance), 2)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO equity_snapshots (
                    login, ts_utc, balance, equity, floating_pnl, open_positions_count
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (login, _utc_iso(ts_utc), float(balance), float(equity), floating, int(open_positions_count)),
            )

    def get_equity_snapshots(self, login: int, limit: int = 1000) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT ts_utc, balance, equity, floating_pnl, open_positions_count
                FROM equity_snapshots
                WHERE login = ?
                ORDER BY ts_utc DESC
                LIMIT ?
                """,
                (login, limit),
            ).fetchall()
        result = [dict(r) for r in rows]
        result.reverse()
        return result

    def upsert_trade_note(
        self,
        login: int,
        position_id: int,
        setup_tag: str = "",
        emotion_tag: str = "",
        rating: int = 0,
        notes: str = "",
    ) -> Dict[str, Any]:
        now_iso = _utc_iso()
        clean_rating = max(0, min(5, int(rating)))
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO trade_notes (login, position_id, setup_tag, emotion_tag, rating, notes, updated_at_utc)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(login, position_id) DO UPDATE SET
                    setup_tag=excluded.setup_tag,
                    emotion_tag=excluded.emotion_tag,
                    rating=excluded.rating,
                    notes=excluded.notes,
                    updated_at_utc=excluded.updated_at_utc
                """,
                (
                    login,
                    position_id,
                    setup_tag.strip(),
                    emotion_tag.strip(),
                    clean_rating,
                    notes.strip(),
                    now_iso,
                ),
            )
        return {
            "login": login,
            "position_id": position_id,
            "setup_tag": setup_tag.strip(),
            "emotion_tag": emotion_tag.strip(),
            "rating": clean_rating,
            "notes": notes.strip(),
            "updated_at_utc": now_iso,
        }

    def get_trade_notes_map(self, login: int) -> Dict[int, Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM trade_notes WHERE login = ?",
                (login,),
            ).fetchall()
        return {int(r["position_id"]): dict(r) for r in rows}
