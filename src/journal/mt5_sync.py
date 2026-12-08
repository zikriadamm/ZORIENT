from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from config.settings import AppSettings, get_settings
from src.data.mt5_client import MT5ReadOnlyClient
from src.journal.storage import JournalStorage

logger = logging.getLogger(__name__)


class MT5JournalSyncService:
    """Thread-safe 100% Read-Only MT5 sync service with SQLite persistence & offline fallback."""

    def __init__(
        self,
        storage: Optional[JournalStorage] = None,
        settings: Optional[AppSettings] = None,
        client: Optional[MT5ReadOnlyClient] = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.storage = storage or JournalStorage()
        self.client = client or MT5ReadOnlyClient(self.settings)
        self._lock = threading.Lock()
        self.mt5_online: bool = False
        self.status_message: str = "Menghubungkan ke MetaTrader 5..."
        self.active_login: Optional[int] = None
        self._last_history_sync_ts: float = 0.0
        self._last_snapshot_ts: float = 0.0
        self._last_open_count: int = -1

    def sync_once(self, force_history: bool = False) -> Dict[str, Any]:
        with self._lock:
            now_ts = time.time()
            now_utc = datetime.now(timezone.utc)

            if not self.client.is_connected:
                ok, msg = self.client.connect()
                if not ok:
                    self.mt5_online = False
                    self.status_message = msg
                    cached = self.storage.get_latest_account(self.active_login)
                    return {
                        "online": False,
                        "message": msg,
                        "account": cached,
                        "open_positions": self.storage.get_open_positions(cached["login"]) if cached else [],
                    }

            snap = self.client.get_account_snapshot()
            if snap is None:
                self.mt5_online = False
                self.status_message = "MT5 terhubung tapi akun belum login."
                cached = self.storage.get_latest_account(self.active_login)
                return {
                    "online": False,
                    "message": self.status_message,
                    "account": cached,
                    "open_positions": self.storage.get_open_positions(cached["login"]) if cached else [],
                }

            self.mt5_online = True
            self.active_login = snap.login
            self.status_message = f"Live • {snap.company} ({snap.server})"
            self.storage.upsert_account(snap, synced_utc=now_utc)

            pos_df = self.client.get_open_positions()
            open_positions = pos_df.to_dict(orient="records") if not pos_df.empty else []
            for p in open_positions:
                if hasattr(p.get("open_time_utc"), "isoformat"):
                    p["open_time_utc"] = p["open_time_utc"].isoformat()
            self.storage.replace_open_positions(snap.login, open_positions)

            # Sync full history on startup, every 15s, when forced, or when open positions count drops (a trade closed)
            open_count_changed = self._last_open_count != -1 and len(open_positions) != self._last_open_count
            self._last_open_count = len(open_positions)

            if force_history or open_count_changed or (now_ts - self._last_history_sync_ts) >= 15.0:
                trades, cashflows = self.client.get_full_history_with_cashflows()
                self.storage.upsert_closed_trades(snap.login, trades)
                self.storage.upsert_cashflows(snap.login, cashflows)
                self._last_history_sync_ts = now_ts

            # Record equity snapshot every 60 seconds
            if (now_ts - self._last_snapshot_ts) >= 60.0:
                self.storage.record_equity_snapshot(
                    login=snap.login,
                    balance=snap.balance,
                    equity=snap.equity,
                    open_positions_count=len(open_positions),
                    ts_utc=now_utc,
                )
                self._last_snapshot_ts = now_ts

            account_dict = self.storage.get_latest_account(snap.login)
            return {
                "online": True,
                "message": self.status_message,
                "account": account_dict,
                "open_positions": open_positions,
            }
