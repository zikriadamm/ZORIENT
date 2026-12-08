from __future__ import annotations

import asyncio
import contextlib
import hmac
import logging
import os
from pathlib import Path
from typing import Any, Dict, Optional, Set

from fastapi import FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from config.settings import get_settings
from src.journal.analytics import build_dashboard_analytics
from src.journal.mt5_sync import MT5JournalSyncService
from src.journal.storage import JournalStorage

logger = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).resolve().parent / "static"


class PinVerifyRequest(BaseModel):
    pin: str = ""


class TradeNoteRequest(BaseModel):
    login: Optional[int] = None
    setup_tag: str = Field(default="", max_length=80)
    emotion_tag: str = Field(default="", max_length=60)
    rating: int = Field(default=0, ge=0, le=5)
    notes: str = Field(default="", max_length=4000)
    pin: Optional[str] = None


class LiveWSManager:
    def __init__(self) -> None:
        self._clients: Set[WebSocket] = set()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self._clients.add(ws)

    def disconnect(self, ws: WebSocket) -> None:
        self._clients.discard(ws)

    async def broadcast(self, payload: Dict[str, Any]) -> None:
        dead: list[WebSocket] = []
        for ws in list(self._clients):
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws)


def _get_admin_pin() -> str:
    return os.getenv("JOURNAL_ADMIN_PIN", "1234").strip() or "1234"


def _verify_pin(candidate: Optional[str]) -> bool:
    expected = _get_admin_pin()
    if not candidate:
        return False
    return hmac.compare_digest(candidate.strip(), expected)


def create_journal_app(
    storage: Optional[JournalStorage] = None,
    sync_service: Optional[MT5JournalSyncService] = None,
    enable_background_sync: bool = True,
) -> FastAPI:
    settings = get_settings()
    store = storage or JournalStorage()
    syncer = sync_service or MT5JournalSyncService(storage=store, settings=settings)
    ws_manager = LiveWSManager()

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        task: Optional[asyncio.Task[None]] = None
        if enable_background_sync:
            await asyncio.to_thread(syncer.sync_once, True)

            async def _poll_loop() -> None:
                while True:
                    try:
                        prev_hist = syncer._last_history_sync_ts
                        state = await asyncio.to_thread(syncer.sync_once, False)
                        history_updated = syncer._last_history_sync_ts != prev_hist
                        await ws_manager.broadcast(
                            {
                                "type": "live_tick",
                                "online": state["online"],
                                "message": state["message"],
                                "account": state["account"],
                                "open_positions": state["open_positions"],
                                "history_updated": history_updated,
                            }
                        )
                    except asyncio.CancelledError:
                        break
                    except Exception as exc:
                        logger.warning("Background MT5 sync error: %s", exc)
                    await asyncio.sleep(2.0)

            task = asyncio.create_task(_poll_loop())
        try:
            yield
        finally:
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

    app = FastAPI(
        title="Live Trading Documentation & MT5 Journal",
        version="1.0.0",
        lifespan=lifespan,
    )

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    async def index_page():
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/api/health")
    async def health():
        acct = store.get_latest_account(syncer.active_login)
        return {
            "status": "ok",
            "mt5_online": syncer.mt5_online,
            "message": syncer.status_message,
            "last_synced_utc": acct["last_synced_utc"] if acct else None,
            "title": os.getenv("JOURNAL_TITLE", "Live Trading Documentation").strip()
            or "Live Trading Documentation",
            "timezone": settings.default_timezone,
        }

    @app.get("/api/dashboard")
    async def get_dashboard(
        days: Optional[int] = None,
        symbol: Optional[str] = None,
        login: Optional[int] = None,
    ):
        target_login = login if login is not None else syncer.active_login
        acct = store.get_latest_account(target_login)
        accounts = store.list_accounts()

        if acct is None:
            empty_data = build_dashboard_analytics(
                account=None,
                all_trades=[],
                cashflows=[],
                open_positions=[],
                notes_map={},
                equity_snapshots=[],
                days=days,
                symbol_filter=symbol,
                tz_name=settings.default_timezone,
            )
            return {
                "title": os.getenv("JOURNAL_TITLE", "Live Trading Documentation").strip()
                or "Live Trading Documentation",
                "timezone": settings.default_timezone,
                "mt5_online": syncer.mt5_online,
                "status_message": syncer.status_message,
                "account": None,
                "accounts": [],
                **empty_data,
            }

        acct_login = int(acct["login"])
        trades = store.get_closed_trades(acct_login)
        cashflows = store.get_cashflows(acct_login)
        open_positions = store.get_open_positions(acct_login)
        notes_map = store.get_trade_notes_map(acct_login)
        eq_snapshots = store.get_equity_snapshots(acct_login, limit=1000)

        analytics = build_dashboard_analytics(
            account=acct,
            all_trades=trades,
            cashflows=cashflows,
            open_positions=open_positions,
            notes_map=notes_map,
            equity_snapshots=eq_snapshots,
            days=days,
            symbol_filter=symbol,
            tz_name=settings.default_timezone,
        )

        return {
            "title": os.getenv("JOURNAL_TITLE", "Live Trading Documentation").strip()
            or "Live Trading Documentation",
            "timezone": settings.default_timezone,
            "mt5_online": syncer.mt5_online,
            "status_message": syncer.status_message,
            "account": acct,
            "accounts": [
                {
                    "login": a["login"],
                    "server": a["server"],
                    "company": a["company"],
                    "currency": a["currency"],
                    "trade_mode": a["trade_mode"],
                }
                for a in accounts
            ],
            **analytics,
        }

    @app.post("/api/auth/verify-pin")
    async def verify_pin_endpoint(req: PinVerifyRequest):
        if not _verify_pin(req.pin):
            raise HTTPException(status_code=403, detail="PIN admin salah.")
        return {"ok": True}

    @app.post("/api/trades/{position_id}/note")
    async def save_trade_note(
        position_id: int,
        req: TradeNoteRequest,
        x_admin_pin: Optional[str] = Header(default=None, alias="X-Admin-Pin"),
    ):
        pin = x_admin_pin or req.pin
        if not _verify_pin(pin):
            raise HTTPException(status_code=403, detail="PIN admin diperlukan untuk mengedit jurnal.")

        acct = store.get_latest_account(req.login if req.login is not None else syncer.active_login)
        if acct is None:
            raise HTTPException(status_code=404, detail="Belum ada akun MT5 yang tersinkronisasi.")

        saved = store.upsert_trade_note(
            login=int(acct["login"]),
            position_id=position_id,
            setup_tag=req.setup_tag,
            emotion_tag=req.emotion_tag,
            rating=req.rating,
            notes=req.notes,
        )
        return {"ok": True, "note": saved}

    @app.post("/api/sync")
    async def trigger_sync(
        x_admin_pin: Optional[str] = Header(default=None, alias="X-Admin-Pin"),
    ):
        if not _verify_pin(x_admin_pin):
            raise HTTPException(status_code=403, detail="PIN admin diperlukan untuk memicu sinkronisasi manual.")
        state = await asyncio.to_thread(syncer.sync_once, True)
        return {"ok": state["online"], "message": state["message"], "account": state["account"]}

    @app.websocket("/ws/live")
    async def ws_live(websocket: WebSocket):
        await ws_manager.connect(websocket)
        try:
            acct = store.get_latest_account(syncer.active_login)
            open_pos = store.get_open_positions(int(acct["login"])) if acct else []
            await websocket.send_json(
                {
                    "type": "live_tick",
                    "online": syncer.mt5_online,
                    "message": syncer.status_message,
                    "account": acct,
                    "open_positions": open_pos,
                    "history_updated": False,
                }
            )
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            ws_manager.disconnect(websocket)
        except Exception:
            ws_manager.disconnect(websocket)

    return app


app = create_journal_app()
