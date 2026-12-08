from __future__ import annotations

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from src.analysis.ict_qt_crt import (
    build_auto_analysis_payload,
    compute_crt_projection,
    compute_order_flow_proxy,
    compute_quarterly_theory,
    compute_ssmt_divergence,
    detect_cup_and_handle,
)
from src.data.fallback_provider import generate_synthetic_forex_bars
from src.web.paper_engine import PaperTradingEngine
from src.web.server import create_app


def _make_df(rows, start="2026-12-01 05:00:00", freq="15min"):
    idx = pd.date_range(start=start, periods=len(rows), freq=freq, tz="UTC")
    return pd.DataFrame(rows, index=idx)


def test_crt_bullish_turtle_soup_detection():
    # HTF completed range candle (iloc[-2]): High 3650, Low 3600 (Mid 3625)
    df_htf = _make_df(
        [
            {"open": 3610.0, "high": 3650.0, "low": 3600.0, "close": 3640.0, "volume": 100.0},
            {"open": 3640.0, "high": 3642.0, "low": 3595.0, "close": 3615.0, "volume": 80.0},
        ],
        start="2026-12-01 04:00:00",
        freq="4h",
    )
    # LTF candle sweeps below CRL 3600 (to 3595) then closes back inside above 3600 (3612)
    df_ltf = _make_df(
        [
            {"open": 3620.0, "high": 3622.0, "low": 3602.0, "close": 3605.0, "volume": 20.0},
            {"open": 3605.0, "high": 3615.0, "low": 3595.0, "close": 3612.0, "volume": 40.0},
        ],
        start="2026-12-01 08:00:00",
        freq="15min",
    )
    crt = compute_crt_projection(df_ltf, df_htf, "H4")
    assert crt is not None
    assert crt.crh == 3650.0
    assert crt.crl == 3600.0
    assert crt.mid == 3625.0
    assert crt.sweep_status == "BULLISH_TURTLE_SOUP"
    assert crt.sweep_price == 3595.0


def test_quarterly_theory_and_bearish_ssmt():
    # 12 bars of M15 spanning London Q1 (05:00-06:30 UTC = 13:00-14:30 WITA) and Q2 (06:30-08:00 UTC = 14:30-16:00 WITA)
    xau_rows = []
    xag_rows = []
    for i in range(12):
        # Q1 (bars 0..5): XAU high=3640, XAG high=44.00
        # Q2 (bars 6..11): XAU sweeps HIGHER to 3655, but XAG fails at 43.90 -> BEARISH SSMT!
        if i < 6:
            xau_rows.append({"open": 3630.0, "high": 3640.0, "low": 3625.0, "close": 3635.0, "volume": 10.0})
            xag_rows.append({"open": 43.7, "high": 44.0, "low": 43.6, "close": 43.8, "volume": 10.0})
        else:
            xau_rows.append({"open": 3635.0, "high": 3655.0, "low": 3632.0, "close": 3648.0, "volume": 10.0})
            xag_rows.append({"open": 43.8, "high": 43.9, "low": 43.65, "close": 43.75, "volume": 10.0})

    df_xau = _make_df(xau_rows, start="2026-12-01 05:00:00", freq="15min")
    df_xag = _make_df(xag_rows, start="2026-12-01 05:00:00", freq="15min")

    qt = compute_quarterly_theory(df_xau, "M15")
    assert len(qt["blocks"]) == 2
    assert qt["blocks"][0]["quarter"] == "Q1"
    assert qt["blocks"][1]["quarter"] == "Q2"

    ssmt = compute_ssmt_divergence("XAUUSD", df_xau, "XAGUSD", df_xag, "M15", inverse=False)
    assert ssmt.status == "BEARISH_SSMT"


def test_cup_and_handle_bullish_detection():
    # Construct a clean U-shaped Cup (rim ~70.0, bottom ~65.5) + Handle pullback (~68.4) + Breakout (70.4)
    prices = (
        [69.0, 69.5, 70.0, 69.6, 68.8, 67.9, 67.0, 66.2, 65.7, 65.5, 65.6, 66.1, 66.9, 67.8, 68.7, 69.5, 70.05]
        + [69.6, 69.1, 68.6, 68.4, 68.9, 69.4, 69.9, 70.4]
    )
    rows = [
        {"open": p - 0.15, "high": p + 0.12, "low": p - 0.2, "close": p, "volume": 20.0}
        for p in prices
    ]
    df = _make_df(rows, start="2026-12-01 05:00:00", freq="15min")
    # Pad initial bars so len >= 30
    pad_rows = [{"open": 68.5, "high": 68.8, "low": 68.2, "close": 68.6, "volume": 10.0} for _ in range(10)]
    df_full = _make_df(pad_rows + rows, start="2026-12-01 02:30:00", freq="15min")

    pat = detect_cup_and_handle(df_full, digits=2)
    assert pat is not None
    assert pat.direction == "BULLISH"
    assert pat.status == "BREAKOUT"
    assert pat.target_100 > pat.neckline + 3.5
    assert pat.sl < pat.entry


def test_order_flow_proxy_delta_and_absorption():
    rows = [
        {"open": 3600.0, "high": 3602.0, "low": 3599.0, "close": 3601.5, "volume": 100.0}
        for _ in range(18)
    ]
    # Add a huge bullish absorption candle: 3x volume spike, long lower wick, closes near top
    rows.append({"open": 3601.0, "high": 3603.0, "low": 3590.0, "close": 3602.5, "volume": 320.0})
    df = _make_df(rows, start="2026-12-01 05:00:00", freq="15min")
    of = compute_order_flow_proxy(df)
    assert of["buy_pressure_pct"] > 60.0
    assert of["status"] == "BUYER_DOMINANT"
    assert len(of["absorptions"]) == 1
    assert of["absorptions"][0]["direction"] == "BULLISH"


def test_ote_and_frvp_poc_in_auto_payload():
    df_m15, _ = generate_synthetic_forex_bars("XAUUSD", "M15", bars=180, seed=51)
    payload = build_auto_analysis_payload("XAUUSD", "M15", df_m15, digits=2)
    op = payload["ote_poc"]
    assert op is not None
    assert len(op["bins"]) == 20
    assert min(op["origin"], op["extreme"]) <= op["fib_705"] <= max(op["origin"], op["extreme"])
    assert min(op["origin"], op["extreme"]) <= op["poc"] <= max(op["origin"], op["extreme"])


def test_auto_analysis_payload_complete():
    df_m15, spec = generate_synthetic_forex_bars("XAUUSD", "M15", bars=180, seed=42)
    df_h4, _ = generate_synthetic_forex_bars("XAUUSD", "H4", bars=40, seed=43)
    df_xag, _ = generate_synthetic_forex_bars("XAGUSD", "M15", bars=180, seed=44)
    payload = build_auto_analysis_payload(
        "XAUUSD", "M15", df_m15, df_htf=df_h4, htf_timeframe="H4", pair_symbol="XAGUSD", df_pair=df_xag, digits=2
    )
    assert payload["bias"] in ("BULLISH", "BEARISH", "NEUTRAL")
    assert payload["quarterly"]["blocks"]
    assert payload["crt"] is not None
    assert payload["ssmt"] is not None
    assert len(payload["scenarios"]) >= 2


def test_paper_engine_full_lifecycle_and_auto_triggers(tmp_path):
    engine = PaperTradingEngine(db_path=tmp_path / "paper.sqlite")
    cent_xau = {
        "broker_symbol": "XAUUSD-STDc",
        "digits": 2,
        "point": 0.01,
        "pip_size": 0.10,
        "contract_size": 1.0,
        "tick_size": 0.01,
        "tick_value": 1.0,
        "volume_min": 0.01,
        "volume_max": 100.0,
        "volume_step": 0.01,
        "account_currency": "USC",
    }

    # 1. Risk calculator: 1000 USC * 1% = 10 USC risk, SL distance $10 (100 pips) -> 0.01 lot
    calc = engine.calculate_lot_for_risk(1.0, 3600.0, 3590.0, cent_xau)
    assert calc["recommended_lot"] == 0.01
    assert calc["actual_risk_amount"] == 10.0

    # 2. Place Market BUY with high risk (0.10 lot, SL $10 -> 100 USC = 10% risk): soft warning triggers, order still succeeds!
    pos, risk = engine.place_order(
        symbol="XAUUSD",
        side="BUY",
        order_type="MARKET",
        volume=0.10,
        bid=3600.00,
        ask=3600.40,
        spec=cent_xau,
        sl=3590.00,
        tp=3620.40,
        setup_tag="CRT Turtle Soup",
    )
    assert pos["status"] == "OPEN"
    assert pos["open_price"] == 3600.40
    assert any("melebihi batas aman 2%" in w for w in risk["warnings"])

    # 3. Move SL to Breakeven once in profit
    be_pos = engine.move_sl_to_breakeven(pos["id"], current_bid=3605.00, current_ask=3605.40, buffer_pips=1.0)
    assert be_pos["sl"] == 3600.50

    # 4. Partial close 50% (0.05 lot) at Bid 3610.40 -> +$10 * 0.05 * 100 = +50.00 USC
    rem = engine.partial_close(pos["id"], 0.5, bid=3610.40, ask=3610.80)
    assert rem["volume"] == 0.05
    assert engine.get_account()["balance"] == 1050.0

    # 5. Auto-TP hit via process_tick on remaining 0.05 lot at Bid 3620.40 -> +100.00 USC -> balance 1150.0
    events = engine.process_tick("XAUUSD", bid=3620.50, ask=3620.90)
    assert len(events) == 1
    assert events[0]["event"] == "TP_HIT"
    assert engine.get_account()["balance"] == 1150.0

    # 6. Pending SELL_LIMIT auto-fill and SL hit
    pend, _ = engine.place_order(
        symbol="XAUUSD",
        side="SELL",
        order_type="SELL_LIMIT",
        volume=0.02,
        bid=3620.0,
        ask=3620.4,
        spec=cent_xau,
        trigger_price=3630.0,
        sl=3640.0,
        tp=3610.0,
        setup_tag="SSMT Divergence",
    )
    assert pend["status"] == "PENDING"
    ev_fill = engine.process_tick("XAUUSD", bid=3630.2, ask=3630.6)
    assert ev_fill[0]["event"] == "PENDING_FILLED"
    ev_sl = engine.process_tick("XAUUSD", bid=3639.8, ask=3640.2)
    assert ev_sl[0]["event"] == "SL_HIT"

    # 7. Journal stats & Reset
    stats = engine.get_stats()
    assert stats["total_trades"] == 3  # partial + TP + SL
    assert stats["wins"] == 2
    assert stats["losses"] == 1
    assert len(stats["equity_curve"]) >= 4

    reset_acc = engine.reset_account(10_000.0, "USD", 500)
    assert reset_acc["balance"] == 10_000.0
    assert reset_acc["currency"] == "USD"
    assert engine.get_stats()["total_trades"] == 0


def test_fastapi_rest_and_websocket_ai_push(tmp_path):
    app = create_app(db_path=tmp_path / "web_test.sqlite", allow_mt5=False, enable_background_loop=False)
    client = TestClient(app)

    assert client.get("/").status_code == 200
    health = client.get("/api/health").json()
    assert health["ok"] is True
    assert health["read_only_mt5"] is True

    candles = client.get("/api/candles?symbol=XAUUSD&tf=M15&count=120").json()
    assert len(candles["candles"]) == 120
    assert candles["tick"] is not None

    auto_an = client.post("/api/analysis/auto?symbol=XAUUSD&tf=M15").json()
    assert auto_an["bias"] in ("BULLISH", "BEARISH", "NEUTRAL")

    # Test real-time AI Push broadcast over WebSocket
    with client.websocket_connect("/ws/live?symbol=XAUUSD&tf=M15") as ws:
        hello = ws.receive_json()
        assert hello["type"] == "hello"

        push_resp = client.post(
            "/api/analysis/push",
            json={
                "symbol": "XAUUSD",
                "timeframe": "M15",
                "bias": "BULLISH",
                "title": "XAUUSD M15 — CRT + QT Q3 Ekspansi",
                "notes": ["CRT Sweep CRL berhasil", "Target 3661"],
                "switch_view": True,
                "merge_auto_context": True,
            },
        )
        assert push_resp.status_code == 200
        assert push_resp.json()["broadcasted_to"] == 1

        ws_msg = ws.receive_json()
        assert ws_msg["type"] == "analysis_update"
        assert ws_msg["analysis"]["source"] == "ai_chat"
        assert ws_msg["analysis"]["title"] == "XAUUSD M15 — CRT + QT Q3 Ekspansi"

    # Test Demo Order placement & close via REST
    ord_res = client.post(
        "/api/paper/order",
        json={"symbol": "XAUUSD", "side": "BUY", "order_type": "MARKET", "volume": 0.02, "setup_tag": "QT Q3 Ekspansi"},
    )
    assert ord_res.status_code == 200
    pos_id = ord_res.json()["position"]["id"]

    close_res = client.post(f"/api/paper/position/{pos_id}/close")
    assert close_res.status_code == 200
    assert close_res.json()["position"]["status"] == "CLOSED"

    # Test Manual Drawings save & list
    dr = client.post("/api/drawings", json={"symbol": "XAUUSD", "timeframe": "M15", "kind": "hline", "data": {"price": 3642.0}})
    assert dr.status_code == 200
    dlist = client.get("/api/drawings?symbol=XAUUSD").json()["drawings"]
    assert len(dlist) == 1
