from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from zoneinfo import ZoneInfo

import pandas as pd
from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from config.settings import TIMEFRAME_SECONDS, get_settings
from src.analysis.ict_qt_crt import (
    build_auto_analysis_payload,
    default_crt_htf,
    default_smt_partner,
)
from src.analysis.indicators import ema, session_vwap
from src.data.fallback_provider import default_spec_for_symbol, generate_synthetic_forex_bars
from src.data.mt5_client import MT5ReadOnlyClient
from src.web.paper_engine import DEFAULT_PAPER_DB, PaperTradingEngine

logger = logging.getLogger("trading_web")
WITA_TZ = ZoneInfo("Asia/Makassar")
STATIC_DIR = Path(__file__).resolve().parent / "static"

WATCHLIST_DEFAULTS = [
    {"canonical": "XAUUSD", "label": "XAUUSD", "category": "Gold"},
    {"canonical": "NAS100", "label": "NAS100", "category": "Index"},
    {"canonical": "US500", "label": "SP500", "category": "Index"},
    {"canonical": "XAGUSD", "label": "SILVER", "category": "SMT"},
    {"canonical": "DXY", "label": "DXY", "category": "SMT"},
]


class MarketDataHub:
    """Thread-safe 100% Read-Only MT5 market data hub with graceful offline fallback."""

    def __init__(self, allow_mt5: bool = True) -> None:
        self.allow_mt5 = allow_mt5
        self.mt5_client = MT5ReadOnlyClient(get_settings()) if allow_mt5 else None
        self._lock = threading.RLock()
        self._mt5_ready = False
        self._live_quotes: Dict[str, Dict[str, Any]] = {}
        self._spec_cache: Dict[str, Dict[str, Any]] = {}
        self._fallback_bars: Dict[Tuple[str, str], pd.DataFrame] = {}

    def connect(self) -> Tuple[bool, str]:
        if not self.allow_mt5 or self.mt5_client is None:
            return False, "MT5 dinonaktifkan (mode test/offline)."
        with self._lock:
            ok, msg = self.mt5_client.connect()
            self._mt5_ready = ok
            if ok:
                # Warm up core watchlist symbols
                for item in WATCHLIST_DEFAULTS:
                    self.mt5_client.resolve_symbol(item["canonical"])
                time.sleep(0.25)
            return ok, msg

    def disconnect(self) -> None:
        if self.mt5_client is not None:
            with self._lock:
                self.mt5_client.disconnect()
                self._mt5_ready = False

    def _normalize_canonical(self, symbol: str) -> str:
        s = symbol.upper().strip()
        if s in ("SP500", "SP500.", "SPX500", "US500."):
            return "US500"
        if s in ("NAS100.", "USTEC", "US100"):
            return "NAS100"
        if s in ("XAUUSD-STDC", "GOLD"):
            return "XAUUSD"
        if s in ("XAGUSD.C", "SILVER"):
            return "XAGUSD"
        if s in ("USDX.", "USDX"):
            return "DXY"
        return s

    def _resolve_exact_or_canonical(self, symbol: str) -> Tuple[str, Optional[str]]:
        canonical = self._normalize_canonical(symbol)
        if not self._mt5_ready or self.mt5_client is None:
            return canonical, None
        with self._lock:
            # Check exact broker symbol first if user searched a specific ticker
            raw = symbol.strip()
            all_syms = self.mt5_client.list_symbols()
            if raw in all_syms:
                return canonical, raw
            resolved = self.mt5_client.resolve_symbol(canonical)
            return canonical, resolved

    def get_spec(self, symbol: str) -> Dict[str, Any]:
        canonical = self._normalize_canonical(symbol)
        if canonical in self._spec_cache:
            return self._spec_cache[canonical]

        if self._mt5_ready and self.mt5_client is not None:
            with self._lock:
                spec = self.mt5_client.get_symbol_spec(canonical)
                if spec is None:
                    # Try raw broker symbol name directly via MT5
                    import MetaTrader5 as mt5  # type: ignore

                    raw = symbol.strip()
                    mt5.symbol_select(raw, True)
                    info = mt5.symbol_info(raw)
                    if info is not None:
                        acc = mt5.account_info()
                        acc_curr = str(getattr(acc, "currency", "USC") or "USC").upper() if acc else "USC"
                        digits = int(getattr(info, "digits", 2))
                        point = float(getattr(info, "point", 0.01) or 0.01)
                        pip_size = round(point * 10.0, 10) if digits in (3, 5) else point
                        d = {
                            "canonical": raw.upper(),
                            "broker_symbol": raw,
                            "digits": digits,
                            "point": point,
                            "pip_size": pip_size,
                            "contract_size": float(getattr(info, "trade_contract_size", 1.0) or 1.0),
                            "tick_size": float(getattr(info, "trade_tick_size", point) or point),
                            "tick_value": float(getattr(info, "trade_tick_value", 1.0) or 1.0),
                            "volume_min": float(getattr(info, "volume_min", 0.01) or 0.01),
                            "volume_max": float(getattr(info, "volume_max", 100.0) or 100.0),
                            "volume_step": float(getattr(info, "volume_step", 0.01) or 0.01),
                            "account_currency": acc_curr,
                            "source": "mt5",
                        }
                        self._spec_cache[raw.upper()] = d
                        return d
                else:
                    d = {
                        "canonical": spec.canonical,
                        "broker_symbol": spec.broker_symbol,
                        "digits": spec.digits,
                        "point": spec.point,
                        "pip_size": spec.pip_size,
                        "contract_size": spec.contract_size,
                        "tick_size": spec.tick_size,
                        "tick_value": spec.tick_value,
                        "volume_min": spec.volume_min,
                        "volume_max": spec.volume_max,
                        "volume_step": spec.volume_step,
                        "account_currency": spec.account_currency,
                        "source": "mt5",
                    }
                    self._spec_cache[canonical] = d
                    return d

        fb = default_spec_for_symbol(canonical)
        d = {
            "canonical": fb.canonical,
            "broker_symbol": fb.broker_symbol,
            "digits": fb.digits,
            "point": fb.point,
            "pip_size": fb.pip_size,
            "contract_size": fb.contract_size,
            "tick_size": fb.tick_size,
            "tick_value": fb.tick_value,
            "volume_min": fb.volume_min,
            "volume_max": fb.volume_max,
            "volume_step": fb.volume_step,
            "account_currency": "USD",
            "source": "fallback",
        }
        self._spec_cache[canonical] = d
        return d

    def get_tick(self, symbol: str) -> Optional[Dict[str, Any]]:
        canonical = self._normalize_canonical(symbol)
        spec = self.get_spec(symbol)
        if self._mt5_ready and self.mt5_client is not None:
            with self._lock:
                import MetaTrader5 as mt5  # type: ignore

                bsym = spec["broker_symbol"]
                mt5.symbol_select(bsym, True)
                tick = mt5.symbol_info_tick(bsym)
                if tick is not None and tick.bid > 0 and tick.ask > 0:
                    offset = self.mt5_client.detect_server_offset_seconds(canonical)
                    utc_ts = int(float(tick.time) - offset)
                    digits = int(spec["digits"])
                    bid = round(float(tick.bid), digits)
                    ask = round(float(tick.ask), digits)
                    spread_price = max(0.0, ask - bid)
                    pip_size = float(spec["pip_size"]) or 0.1
                    q = {
                        "symbol": canonical,
                        "broker_symbol": bsym,
                        "bid": bid,
                        "ask": ask,
                        "spread_pips": round(spread_price / pip_size, 2),
                        "spread_pts": round(spread_price, digits),
                        "ts": utc_ts,
                        "wita": datetime.fromtimestamp(utc_ts, tz=timezone.utc).astimezone(WITA_TZ).strftime("%H:%M:%S"),
                        "source": "mt5",
                    }
                    self._live_quotes[canonical] = q
                    return q

        # Fallback quote from synthetic bars
        df = self._get_fallback_df(canonical, "M15")
        last_close = float(df["close"].iloc[-1])
        digits = int(spec["digits"])
        spread = float(spec["pip_size"]) * 1.5
        bid = round(last_close, digits)
        ask = round(last_close + spread, digits)
        now_ts = int(datetime.now(timezone.utc).timestamp())
        q = {
            "symbol": canonical,
            "broker_symbol": spec["broker_symbol"],
            "bid": bid,
            "ask": ask,
            "spread_pips": 1.5,
            "spread_pts": round(spread, digits),
            "ts": now_ts,
            "wita": datetime.now(WITA_TZ).strftime("%H:%M:%S"),
            "source": "fallback",
        }
        self._live_quotes[canonical] = q
        return q

    def _get_fallback_df(self, canonical: str, timeframe: str, count: int = 240) -> pd.DataFrame:
        key = (canonical, timeframe.upper())
        if key not in self._fallback_bars:
            seed = sum(ord(c) for c in canonical) % 97 + 7
            df, _ = generate_synthetic_forex_bars(canonical, timeframe.upper(), bars=max(count, 240), seed=seed)
            self._fallback_bars[key] = df
        return self._fallback_bars[key].tail(count)

    def get_bars_raw(
        self, symbol: str, timeframe: str = "M15", count: int = 220
    ) -> Tuple[pd.DataFrame, Dict[str, Any], str, Optional[str]]:
        canonical = self._normalize_canonical(symbol)
        tf_u = timeframe.upper()
        spec = self.get_spec(symbol)

        if self._mt5_ready and self.mt5_client is not None:
            with self._lock:
                import MetaTrader5 as mt5  # type: ignore

                tf_map = {
                    "M1": mt5.TIMEFRAME_M1,
                    "M5": mt5.TIMEFRAME_M5,
                    "M15": mt5.TIMEFRAME_M15,
                    "H1": mt5.TIMEFRAME_H1,
                    "H4": mt5.TIMEFRAME_H4,
                    "D1": mt5.TIMEFRAME_D1,
                }
                tf_const = tf_map.get(tf_u, mt5.TIMEFRAME_M15)
                bsym = spec["broker_symbol"]
                mt5.symbol_select(bsym, True)
                rates = mt5.copy_rates_from_pos(bsym, tf_const, 0, int(count))
                if rates is not None and len(rates) > 0:
                    df = pd.DataFrame(rates)
                    offset = self.mt5_client.detect_server_offset_seconds(canonical)
                    utc_epochs = df["time"].astype("int64") - int(offset)
                    df["time"] = pd.to_datetime(utc_epochs, unit="s", utc=True)
                    df = df.set_index("time").sort_index()
                    df = df[~df.index.duplicated(keep="last")]
                    df = df.rename(columns={"tick_volume": "volume"})
                    for col in ["open", "high", "low", "close", "volume", "spread"]:
                        if col not in df.columns:
                            df[col] = 0.0
                    df = df[["open", "high", "low", "close", "volume", "spread"]].astype(float)

                    # Honest freshness check against live tick
                    tick = self.get_tick(symbol)
                    feed_status = "LIVE"
                    stale_note: Optional[str] = None
                    if tick is not None:
                        last_bar_ts = int(df.index[-1].timestamp())
                        tf_sec = TIMEFRAME_SECONDS.get(tf_u, 900)
                        lag_sec = max(0, int(tick["ts"]) - last_bar_ts)
                        if lag_sec > max(tf_sec * 2 + 120, 300):
                            feed_status = "STALE"
                            stale_note = (
                                f"Cache candle {bsym} {tf_u} di MT5 tertinggal ~{lag_sec // 60} menit "
                                f"(tick live tetap realtime di {tick['bid']})."
                            )
                    return df, spec, feed_status, stale_note

        df_fb = self._get_fallback_df(canonical, tf_u, count)
        return df_fb, spec, "FALLBACK", "MT5 belum terhubung — menampilkan data simulasi lokal."

    def get_silver_live_bars(self, timeframe: str, count: int = 160) -> Tuple[str, Optional[pd.DataFrame]]:
        """Pick whichever Silver symbol on MT5 (XAGUSD or XAGAUD) has genuinely fresh bars for SSMT."""
        if not self._mt5_ready or self.mt5_client is None:
            df_fb, _, _, _ = self.get_bars_raw("XAGUSD", timeframe, count)
            return "XAGUSD", df_fb

        with self._lock:
            import MetaTrader5 as mt5  # type: ignore

            candidates = [s.name for s in (mt5.symbols_get("*XAG*") or [])]
            # Prefer USD silver first, then AUD silver if USD cache is stale
            candidates.sort(key=lambda name: (0 if "USD" in name.upper() else 1, len(name)))
            for cand in candidates:
                df, _, status, _ = self.get_bars_raw(cand, timeframe, count)
                if not df.empty and status == "LIVE":
                    return cand, df
            # Fall back to first non-empty
            for cand in candidates:
                df, _, _, _ = self.get_bars_raw(cand, timeframe, count)
                if not df.empty:
                    return cand, df
        return "XAGUSD", None

    def search_symbols(self, query: str = "") -> Dict[str, Any]:
        q = query.strip().upper()
        watchlist = []
        for item in WATCHLIST_DEFAULTS:
            spec = self.get_spec(item["canonical"])
            tick = self.get_tick(item["canonical"])
            watchlist.append(
                {
                    "canonical": item["canonical"],
                    "label": item["label"],
                    "category": item["category"],
                    "broker_symbol": spec["broker_symbol"],
                    "digits": spec["digits"],
                    "bid": tick["bid"] if tick else None,
                    "ask": tick["ask"] if tick else None,
                }
            )

        matches: List[str] = []
        if q and self._mt5_ready and self.mt5_client is not None:
            with self._lock:
                all_syms = self.mt5_client.list_symbols()
                matches = [s for s in all_syms if q in s.upper()][:25]
        return {"watchlist": watchlist, "matches": matches, "mt5_connected": self._mt5_ready}

    def get_live_mt5_readonly(self) -> Dict[str, Any]:
        """Strictly Read-Only view of the user's real MT5 account & open positions."""
        if not self._mt5_ready or self.mt5_client is None:
            return {"connected": False, "account": None, "positions": []}
        with self._lock:
            acc = self.mt5_client.get_account_snapshot()
            pos_df = self.mt5_client.get_open_positions()
            positions = []
            if not pos_df.empty:
                for _, r in pos_df.iterrows():
                    open_wita = (
                        r["open_time_utc"].astimezone(WITA_TZ).strftime("%m-%d %H:%M")
                        if pd.notna(r["open_time_utc"])
                        else "-"
                    )
                    positions.append(
                        {
                            "ticket": int(r["ticket"]),
                            "symbol": str(r["symbol"]),
                            "side": str(r["side"]),
                            "volume": float(r["volume"]),
                            "open_price": float(r["open_price"]),
                            "current_price": float(r["current_price"]),
                            "sl": float(r["sl"]),
                            "tp": float(r["tp"]),
                            "profit": round(float(r["profit"]), 2),
                            "swap": round(float(r["swap"]), 2),
                            "open_wita": open_wita,
                        }
                    )
            acc_dict = None
            if acc is not None:
                acc_dict = {
                    "login": acc.login,
                    "server": acc.server,
                    "company": acc.company,
                    "currency": acc.currency,
                    "balance": round(acc.balance, 2),
                    "equity": round(acc.equity, 2),
                    "margin": round(acc.margin, 2),
                    "free_margin": round(acc.free_margin, 2),
                    "margin_level": round(acc.margin_level, 1),
                    "leverage": acc.leverage,
                    "trade_mode": acc.trade_mode,
                }
            return {"connected": True, "account": acc_dict, "positions": positions}


# ---------- Pydantic Request Models ----------


class OrderRequest(BaseModel):
    symbol: str
    side: str
    order_type: str = "MARKET"
    volume: float
    trigger_price: Optional[float] = None
    sl: Optional[float] = None
    tp: Optional[float] = None
    setup_tag: str = ""
    notes: str = ""


class CalcLotRequest(BaseModel):
    symbol: str
    risk_pct: float = Field(gt=0, le=50)
    entry_price: float = Field(gt=0)
    sl_price: float = Field(gt=0)


class ModifyPositionRequest(BaseModel):
    sl: Optional[float] = None
    tp: Optional[float] = None


class PartialCloseRequest(BaseModel):
    fraction: float = Field(default=0.5, gt=0.05, le=0.95)


class ResetAccountRequest(BaseModel):
    balance: float = Field(default=1000.0, ge=10.0)
    currency: str = Field(default="USC")
    leverage: int = Field(default=2000, ge=10, le=5000)


class ManualDrawingRequest(BaseModel):
    symbol: str
    timeframe: str = "M15"
    kind: str  # "hline" | "box" | "trendline"
    data: Dict[str, Any]


class AnalysisPushRequest(BaseModel):
    symbol: str
    timeframe: str = "M15"
    bias: str = "NEUTRAL"
    title: str = ""
    summary: str = ""
    notes: List[str] = Field(default_factory=list)
    zones: List[Dict[str, Any]] = Field(default_factory=list)
    structures: List[Dict[str, Any]] = Field(default_factory=list)
    key_levels: List[Dict[str, Any]] = Field(default_factory=list)
    quarterly: Optional[Dict[str, Any]] = None
    crt: Optional[Dict[str, Any]] = None
    ssmt: Optional[Dict[str, Any]] = None
    cup_handle: Optional[Dict[str, Any]] = None
    ote_poc: Optional[Dict[str, Any]] = None
    scenarios: List[Dict[str, Any]] = Field(default_factory=list)
    rr_box: Optional[Dict[str, Any]] = None
    switch_view: bool = True
    merge_auto_context: bool = True


# ---------- WebSocket Connection Manager ----------


class ConnectionManager:
    def __init__(self) -> None:
        self.clients: Dict[WebSocket, Dict[str, str]] = {}

    async def connect(self, ws: WebSocket, symbol: str = "XAUUSD", tf: str = "M15") -> None:
        await ws.accept()
        self.clients[ws] = {"symbol": symbol.upper(), "tf": tf.upper()}

    def disconnect(self, ws: WebSocket) -> None:
        self.clients.pop(ws, None)

    def set_subscription(self, ws: WebSocket, symbol: str, tf: str) -> None:
        if ws in self.clients:
            self.clients[ws] = {"symbol": symbol.upper(), "tf": tf.upper()}

    def active_symbols(self) -> Set[str]:
        return {meta["symbol"] for meta in self.clients.values()}

    async def broadcast(self, message: Dict[str, Any]) -> None:
        dead: List[WebSocket] = []
        payload = json.dumps(message, default=str)
        for ws in list(self.clients.keys()):
            try:
                await ws.send_text(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws)


# ---------- App Factory ----------


def create_app(
    db_path: Path = DEFAULT_PAPER_DB,
    allow_mt5: bool = True,
    enable_background_loop: bool = True,
) -> FastAPI:
    hub = MarketDataHub(allow_mt5=allow_mt5)
    paper = PaperTradingEngine(db_path=db_path)
    ws_mgr = ConnectionManager()
    analysis_store: Dict[Tuple[str, str], Dict[str, Any]] = {}
    stop_event = asyncio.Event()

    def _run_auto_analysis(symbol: str, tf: str) -> Dict[str, Any]:
        canonical = hub._normalize_canonical(symbol)
        tf_u = tf.upper()
        df_ltf, spec, _, _ = hub.get_bars_raw(canonical, tf_u, count=220)
        htf_tf = default_crt_htf(tf_u)
        df_htf, _, _, _ = hub.get_bars_raw(canonical, htf_tf, count=60)
        partner, is_inv = default_smt_partner(canonical)
        if partner == "XAGUSD":
            actual_partner, df_pair = hub.get_silver_live_bars(tf_u, count=160)
        else:
            df_pair, _, _, _ = hub.get_bars_raw(partner, tf_u, count=160)
            actual_partner = partner

        payload = build_auto_analysis_payload(
            symbol=canonical,
            timeframe=tf_u,
            df_ltf=df_ltf,
            df_htf=df_htf,
            htf_timeframe=htf_tf,
            pair_symbol=actual_partner,
            df_pair=df_pair,
            inverse_pair=is_inv,
            digits=int(spec["digits"]),
            source="auto_engine",
        )
        payload["_generated_epoch"] = time.time()
        return payload

    def _live_quotes_map() -> Dict[str, Tuple[float, float]]:
        out: Dict[str, Tuple[float, float]] = {}
        for k, q in hub._live_quotes.items():
            out[k] = (float(q["bid"]), float(q["ask"]))
            out[str(q["broker_symbol"])] = (float(q["bid"]), float(q["ask"]))
        return out

    async def _tick_streamer() -> None:
        last_auto_refresh: Dict[Tuple[str, str], float] = {}
        while not stop_event.is_set():
            try:
                state_peek = paper.get_state()
                needed_syms: Set[str] = set(ws_mgr.active_symbols())
                for p in state_peek["open_positions"] + state_peek["pending_orders"]:
                    needed_syms.add(p["symbol"])
                if not needed_syms and not ws_mgr.clients:
                    await asyncio.sleep(1.0)
                    continue
                if not needed_syms:
                    needed_syms.add("XAUUSD")

                quotes_payload: Dict[str, Dict[str, Any]] = {}
                all_events: List[Dict[str, Any]] = []
                for sym in list(needed_syms):
                    q = await asyncio.to_thread(hub.get_tick, sym)
                    if q is not None:
                        quotes_payload[q["symbol"]] = q
                        evs = paper.process_tick(q["symbol"], q["bid"], q["ask"])
                        if evs:
                            all_events.extend(evs)

                if ws_mgr.clients:
                    p_state = paper.get_state(_live_quotes_map())
                    await ws_mgr.broadcast(
                        {
                            "type": "tick",
                            "quotes": quotes_payload,
                            "paper": p_state,
                            "events": all_events,
                            "server_wita": datetime.now(WITA_TZ).strftime("%H:%M:%S"),
                        }
                    )

                    # Periodically refresh live auto-analysis & scenarios every 30s for active views
                    now_ep = time.time()
                    active_pairs = {(m["symbol"], m["tf"]) for m in ws_mgr.clients.values()}
                    for sym_k, tf_k in active_pairs:
                        existing = analysis_store.get((sym_k, tf_k))
                        # Preserve manual AI-chat pushed drawings for 15 minutes before auto-refreshing
                        if existing and existing.get("source") == "ai_chat":
                            if now_ep - float(existing.get("_generated_epoch", 0)) < 900:
                                continue
                        if now_ep - last_auto_refresh.get((sym_k, tf_k), 0.0) >= 30.0:
                            last_auto_refresh[(sym_k, tf_k)] = now_ep
                            fresh = await asyncio.to_thread(_run_auto_analysis, sym_k, tf_k)
                            analysis_store[(sym_k, tf_k)] = fresh
                            await ws_mgr.broadcast(
                                {
                                    "type": "analysis_update",
                                    "symbol": sym_k,
                                    "timeframe": tf_k,
                                    "switch_view": False,
                                    "silent": True,
                                    "analysis": fresh,
                                }
                            )
            except Exception as exc:
                logger.warning("Tick loop error: %s", exc)
            await asyncio.sleep(0.45)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if allow_mt5:
            ok, msg = hub.connect()
            logger.info("MT5 startup: %s (%s)", ok, msg)
        task = asyncio.create_task(_tick_streamer()) if enable_background_loop else None
        try:
            yield
        finally:
            stop_event.set()
            if task is not None:
                task.cancel()
            hub.disconnect()

    app = FastAPI(title="Antigravity Realtime Trading & Paper Demo", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.state.hub = hub
    app.state.paper = paper
    app.state.ws_mgr = ws_mgr
    app.state.analysis_store = analysis_store

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/")
    async def root_page():
        index_file = STATIC_DIR / "index.html"
        if not index_file.exists():
            raise HTTPException(status_code=404, detail="Frontend index.html belum tersedia.")
        return FileResponse(index_file)

    @app.get("/api/health")
    async def health():
        return {
            "ok": True,
            "mt5_connected": hub._mt5_ready,
            "read_only_mt5": True,
            "server_wita": datetime.now(WITA_TZ).strftime("%Y-%m-%d %H:%M:%S WITA"),
            "clients": len(ws_mgr.clients),
        }

    @app.get("/api/symbols")
    async def list_symbols(q: str = ""):
        return await asyncio.to_thread(hub.search_symbols, q)

    @app.get("/api/candles")
    async def get_candles(
        symbol: str = Query(default="XAUUSD"),
        tf: str = Query(default="M15"),
        count: int = Query(default=220, ge=30, le=600),
    ):
        df, spec, feed_status, stale_note = await asyncio.to_thread(hub.get_bars_raw, symbol, tf, count)
        if df.empty:
            raise HTTPException(status_code=404, detail=f"Data candle {symbol} {tf} kosong.")

        e20 = ema(df["close"], 20)
        e50 = ema(df["close"], 50)
        vw = session_vwap(df)
        digits = int(spec["digits"])
        candles = []
        cum_delta = 0.0
        for idx_t, row in df.iterrows():
            ts = int(idx_t.timestamp())
            dt_wita = idx_t.to_pydatetime().astimezone(WITA_TZ)
            hi_v, lo_v, cl_v = float(row["high"]), float(row["low"]), float(row["close"])
            vol_v = float(row["volume"]) if float(row["volume"]) > 0 else 1.0
            buy_r = (cl_v - lo_v) / max(1e-9, hi_v - lo_v)
            bar_delta = vol_v * (2.0 * buy_r - 1.0)
            cum_delta += bar_delta
            candles.append(
                {
                    "ts": ts,
                    "t": dt_wita.strftime("%H:%M"),
                    "dt": dt_wita.strftime("%m-%d %H:%M"),
                    "o": round(float(row["open"]), digits),
                    "h": round(hi_v, digits),
                    "l": round(lo_v, digits),
                    "c": round(cl_v, digits),
                    "v": vol_v,
                    "delta": round(bar_delta, 1),
                    "cvd": round(cum_delta, 1),
                    "e20": round(float(e20.loc[idx_t]), digits) if pd.notna(e20.loc[idx_t]) else None,
                    "e50": round(float(e50.loc[idx_t]), digits) if pd.notna(e50.loc[idx_t]) else None,
                    "vwap": round(float(vw.loc[idx_t]), digits) if pd.notna(vw.loc[idx_t]) else None,
                }
            )
        tick = await asyncio.to_thread(hub.get_tick, symbol)
        return {
            "symbol": hub._normalize_canonical(symbol),
            "broker_symbol": spec["broker_symbol"],
            "timeframe": tf.upper(),
            "digits": digits,
            "spec": spec,
            "feed_status": feed_status,
            "stale_note": stale_note,
            "tick": tick,
            "candles": candles,
        }

    # ---------- Analysis & AI Push Endpoints ----------

    @app.get("/api/analysis")
    async def get_analysis(symbol: str = "XAUUSD", tf: str = "M15"):
        key = (hub._normalize_canonical(symbol), tf.upper())
        existing = analysis_store.get(key)
        if existing is not None:
            age = time.time() - float(existing.get("_generated_epoch", 0))
            max_age = 900.0 if existing.get("source") == "ai_chat" else 25.0
            if age < max_age:
                return existing
        auto_payload = await asyncio.to_thread(_run_auto_analysis, symbol, tf)
        analysis_store[key] = auto_payload
        return auto_payload

    @app.post("/api/analysis/auto")
    async def trigger_auto_analysis(symbol: str = "XAUUSD", tf: str = "M15"):
        key = (hub._normalize_canonical(symbol), tf.upper())
        payload = await asyncio.to_thread(_run_auto_analysis, symbol, tf)
        analysis_store[key] = payload
        await ws_mgr.broadcast(
            {
                "type": "analysis_update",
                "symbol": key[0],
                "timeframe": key[1],
                "switch_view": False,
                "analysis": payload,
            }
        )
        return payload

    @app.post("/api/analysis/push")
    async def push_ai_analysis(req: AnalysisPushRequest):
        """Called directly from Antigravity chat to paint bespoke AI drawings live onto the web chart."""
        canonical = hub._normalize_canonical(req.symbol)
        tf_u = req.timeframe.upper()
        key = (canonical, tf_u)

        base: Dict[str, Any] = {}
        if req.merge_auto_context:
            base = await asyncio.to_thread(_run_auto_analysis, canonical, tf_u)

        merged = {
            **base,
            "symbol": canonical,
            "timeframe": tf_u,
            "source": "ai_chat",
            "generated_at_wita": datetime.now(WITA_TZ).strftime("%Y-%m-%d %H:%M:%S WITA"),
            "bias": req.bias.upper(),
            "title": req.title or f"{canonical} {tf_u} — {req.bias.upper()} (Analisa AI)",
            "summary": req.summary or base.get("summary", ""),
            "notes": req.notes if req.notes else base.get("notes", []),
            "zones": req.zones if req.zones else base.get("zones", []),
            "structures": req.structures if req.structures else base.get("structures", []),
            "key_levels": req.key_levels if req.key_levels else base.get("key_levels", []),
            "quarterly": req.quarterly if req.quarterly is not None else base.get("quarterly"),
            "crt": req.crt if req.crt is not None else base.get("crt"),
            "ssmt": req.ssmt if req.ssmt is not None else base.get("ssmt"),
            "cup_handle": req.cup_handle if req.cup_handle is not None else base.get("cup_handle"),
            "ote_poc": req.ote_poc if req.ote_poc is not None else base.get("ote_poc"),
            "scenarios": req.scenarios if req.scenarios else base.get("scenarios", []),
            "rr_box": req.rr_box if req.rr_box is not None else base.get("rr_box"),
            "_generated_epoch": time.time(),
        }
        analysis_store[key] = merged
        await ws_mgr.broadcast(
            {
                "type": "analysis_update",
                "symbol": canonical,
                "timeframe": tf_u,
                "switch_view": req.switch_view,
                "analysis": merged,
            }
        )
        return {"ok": True, "broadcasted_to": len(ws_mgr.clients), "analysis": merged}

    @app.delete("/api/analysis")
    async def clear_analysis(symbol: str = "XAUUSD", tf: str = "M15"):
        key = (hub._normalize_canonical(symbol), tf.upper())
        analysis_store.pop(key, None)
        await ws_mgr.broadcast({"type": "analysis_cleared", "symbol": key[0], "timeframe": key[1]})
        return {"ok": True}

    # ---------- Manual Drawings ----------

    @app.get("/api/drawings")
    async def get_drawings(symbol: str = "XAUUSD"):
        return {"drawings": paper.list_drawings(hub._normalize_canonical(symbol))}

    @app.post("/api/drawings")
    async def create_drawing(req: ManualDrawingRequest):
        d = paper.save_drawing(hub._normalize_canonical(req.symbol), req.timeframe, req.kind, req.data)
        return d

    @app.delete("/api/drawings/{drawing_id}")
    async def remove_drawing(drawing_id: str):
        return {"deleted": paper.delete_drawing(drawing_id)}

    @app.delete("/api/drawings")
    async def remove_all_drawings(symbol: str = "XAUUSD"):
        count = paper.clear_drawings(hub._normalize_canonical(symbol))
        return {"deleted": count}

    # ---------- Paper Trading Demo API ----------

    @app.get("/api/paper/state")
    async def get_paper_state():
        return paper.get_state(_live_quotes_map())

    @app.post("/api/paper/calc-lot")
    async def calc_lot(req: CalcLotRequest):
        spec = await asyncio.to_thread(hub.get_spec, req.symbol)
        return paper.calculate_lot_for_risk(req.risk_pct, req.entry_price, req.sl_price, spec)

    @app.post("/api/paper/order")
    async def place_paper_order(req: OrderRequest):
        spec = await asyncio.to_thread(hub.get_spec, req.symbol)
        tick = await asyncio.to_thread(hub.get_tick, req.symbol)
        if tick is None:
            raise HTTPException(status_code=503, detail="Harga live belum tersedia.")
        try:
            pos, risk_info = paper.place_order(
                symbol=hub._normalize_canonical(req.symbol),
                side=req.side,
                order_type=req.order_type,
                volume=req.volume,
                bid=tick["bid"],
                ask=tick["ask"],
                spec=spec,
                trigger_price=req.trigger_price,
                sl=req.sl,
                tp=req.tp,
                setup_tag=req.setup_tag,
                notes=req.notes,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        p_state = paper.get_state(_live_quotes_map())
        await ws_mgr.broadcast({"type": "paper_update", "paper": p_state})
        return {"position": pos, "risk": risk_info, "paper": p_state}

    @app.post("/api/paper/position/{pos_id}/modify")
    async def modify_paper_position(pos_id: int, req: ModifyPositionRequest):
        state = paper.get_state(_live_quotes_map())
        target = next(
            (p for p in state["open_positions"] + state["pending_orders"] if p["id"] == pos_id), None
        )
        if target is None:
            raise HTTPException(status_code=404, detail="Posisi tidak ditemukan.")
        tick = await asyncio.to_thread(hub.get_tick, target["symbol"])
        try:
            pos = paper.modify_position(
                pos_id,
                sl=req.sl,
                tp=req.tp,
                current_bid=tick["bid"] if tick else None,
                current_ask=tick["ask"] if tick else None,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        p_state = paper.get_state(_live_quotes_map())
        await ws_mgr.broadcast({"type": "paper_update", "paper": p_state})
        return {"position": pos, "paper": p_state}

    @app.post("/api/paper/position/{pos_id}/breakeven")
    async def breakeven_paper_position(pos_id: int):
        state = paper.get_state(_live_quotes_map())
        target = next((p for p in state["open_positions"] if p["id"] == pos_id), None)
        if target is None:
            raise HTTPException(status_code=404, detail="Posisi aktif tidak ditemukan.")
        tick = await asyncio.to_thread(hub.get_tick, target["symbol"])
        if tick is None:
            raise HTTPException(status_code=503, detail="Harga live belum tersedia.")
        try:
            pos = paper.move_sl_to_breakeven(pos_id, tick["bid"], tick["ask"])
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        p_state = paper.get_state(_live_quotes_map())
        await ws_mgr.broadcast({"type": "paper_update", "paper": p_state})
        return {"position": pos, "paper": p_state}

    @app.post("/api/paper/position/{pos_id}/partial-close")
    async def partial_close_paper_position(pos_id: int, req: PartialCloseRequest):
        state = paper.get_state(_live_quotes_map())
        target = next((p for p in state["open_positions"] if p["id"] == pos_id), None)
        if target is None:
            raise HTTPException(status_code=404, detail="Posisi aktif tidak ditemukan.")
        tick = await asyncio.to_thread(hub.get_tick, target["symbol"])
        if tick is None:
            raise HTTPException(status_code=503, detail="Harga live belum tersedia.")
        try:
            pos = paper.partial_close(pos_id, req.fraction, tick["bid"], tick["ask"])
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        p_state = paper.get_state(_live_quotes_map())
        await ws_mgr.broadcast({"type": "paper_update", "paper": p_state})
        return {"position": pos, "paper": p_state}

    @app.post("/api/paper/position/{pos_id}/close")
    async def close_paper_position(pos_id: int):
        state = paper.get_state(_live_quotes_map())
        target = next((p for p in state["open_positions"] if p["id"] == pos_id), None)
        if target is None:
            raise HTTPException(status_code=404, detail="Posisi aktif tidak ditemukan.")
        tick = await asyncio.to_thread(hub.get_tick, target["symbol"])
        if tick is None:
            raise HTTPException(status_code=503, detail="Harga live belum tersedia.")
        try:
            pos = paper.close_position(pos_id, tick["bid"], tick["ask"], reason="MANUAL")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        p_state = paper.get_state(_live_quotes_map())
        await ws_mgr.broadcast({"type": "paper_update", "paper": p_state})
        return {"position": pos, "paper": p_state}

    @app.delete("/api/paper/pending/{pos_id}")
    async def cancel_paper_pending(pos_id: int):
        try:
            pos = paper.cancel_pending(pos_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        p_state = paper.get_state(_live_quotes_map())
        await ws_mgr.broadcast({"type": "paper_update", "paper": p_state})
        return {"position": pos, "paper": p_state}

    @app.post("/api/paper/close-all")
    async def close_all_paper_orders():
        state = paper.get_state(_live_quotes_map())
        closed_count = 0
        cancelled_count = 0
        total_pnl = 0.0
        for p in state["open_positions"]:
            tick = await asyncio.to_thread(hub.get_tick, p["symbol"])
            if tick is None:
                continue
            closed = paper.close_position(p["id"], tick["bid"], tick["ask"], reason="CLOSE_ALL")
            closed_count += 1
            total_pnl += float(closed.get("realized_pnl", 0.0))
        for o in state["pending_orders"]:
            paper.cancel_pending(o["id"])
            cancelled_count += 1
        p_state = paper.get_state(_live_quotes_map())
        await ws_mgr.broadcast({"type": "paper_update", "paper": p_state})
        return {
            "closed_count": closed_count,
            "cancelled_count": cancelled_count,
            "total_pnl": round(total_pnl, 2),
            "paper": p_state,
        }

    @app.post("/api/paper/reset")
    async def reset_paper_account(req: ResetAccountRequest):
        acc = paper.reset_account(req.balance, req.currency, req.leverage)
        p_state = paper.get_state(_live_quotes_map())
        await ws_mgr.broadcast({"type": "paper_update", "paper": p_state})
        return {"account": acc, "paper": p_state}

    @app.get("/api/paper/stats")
    async def get_paper_stats():
        return paper.get_stats()

    # ---------- Optional Read-Only Live MT5 Tab ----------

    @app.get("/api/live-mt5/readonly")
    async def get_live_mt5_readonly():
        return await asyncio.to_thread(hub.get_live_mt5_readonly)

    # ---------- WebSocket Realtime Endpoint ----------

    @app.websocket("/ws/live")
    async def ws_live(websocket: WebSocket):
        sym = websocket.query_params.get("symbol", "XAUUSD")
        tf = websocket.query_params.get("tf", "M15")
        await ws_mgr.connect(websocket, hub._normalize_canonical(sym), tf.upper())
        try:
            # Send immediate snapshot on connect
            await websocket.send_text(
                json.dumps(
                    {
                        "type": "hello",
                        "paper": paper.get_state(_live_quotes_map()),
                        "server_wita": datetime.now(WITA_TZ).strftime("%H:%M:%S"),
                    },
                    default=str,
                )
            )
            while True:
                raw = await websocket.receive_text()
                try:
                    msg = json.loads(raw)
                    if msg.get("action") == "subscribe":
                        ws_mgr.set_subscription(
                            websocket,
                            hub._normalize_canonical(msg.get("symbol", "XAUUSD")),
                            str(msg.get("tf", "M15")).upper(),
                        )
                except json.JSONDecodeError:
                    pass
        except WebSocketDisconnect:
            ws_mgr.disconnect(websocket)
        except Exception:
            ws_mgr.disconnect(websocket)

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("src.web.server:app", host="127.0.0.1", port=8000, reload=False, log_level="info")
