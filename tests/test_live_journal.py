from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from src.data.models import AccountSnapshot, ClosedTrade
from src.journal.analytics import build_dashboard_analytics, compute_cashflow_summary
from src.journal.mt5_sync import MT5JournalSyncService
from src.journal.server import create_journal_app
from src.journal.storage import JournalStorage


class _DummyMT5Client:
    is_connected = False

    def connect(self):
        return False, "MT5 offline in test"


def _sample_account(login: int = 998877) -> AccountSnapshot:
    return AccountSnapshot(
        login=login,
        server="Exness-MT5Trial",
        company="Exness Technologies",
        currency="USD",
        balance=1250.0,
        equity=1280.0,
        margin=50.0,
        free_margin=1230.0,
        margin_level=2560.0,
        leverage=500,
        trade_mode="DEMO",
    )


def _sample_trades() -> list[ClosedTrade]:
    now = datetime.now(timezone.utc)
    return [
        ClosedTrade(
            position_id=101,
            symbol="XAUUSD",
            side="BUY",
            volume=0.10,
            open_time_utc=now - timedelta(days=3, hours=2),
            close_time_utc=now - timedelta(days=3),
            open_price=2650.0,
            close_price=2665.0,
            commission=-0.7,
            swap=0.0,
            gross_profit=150.0,
            net_profit=149.3,
            duration_minutes=120.0,
        ),
        ClosedTrade(
            position_id=102,
            symbol="EURUSD",
            side="SELL",
            volume=0.20,
            open_time_utc=now - timedelta(days=1, hours=1),
            close_time_utc=now - timedelta(days=1),
            open_price=1.0850,
            close_price=1.0875,
            commission=-1.4,
            swap=-0.2,
            gross_profit=-50.0,
            net_profit=-51.6,
            duration_minutes=60.0,
        ),
        ClosedTrade(
            position_id=103,
            symbol="XAUUSD",
            side="BUY",
            volume=0.10,
            open_time_utc=now - timedelta(hours=3),
            close_time_utc=now - timedelta(hours=1),
            open_price=2660.0,
            close_price=2675.5,
            commission=-0.7,
            swap=0.0,
            gross_profit=153.0,
            net_profit=152.3,
            duration_minutes=120.0,
        ),
    ]


def test_cashflow_separation_and_growth():
    cashflows = [
        {"deal_ticket": 1, "deal_type": "DEPOSIT", "amount": 1000.0, "time_utc": "2026-12-01T00:00:00+00:00"},
        {"deal_ticket": 2, "deal_type": "WITHDRAWAL", "amount": -200.0, "time_utc": "2026-12-05T00:00:00+00:00"},
    ]
    cf = compute_cashflow_summary(cashflows, current_balance=1050.0, all_time_trading_profit=250.0)
    assert cf["total_deposits"] == 1000.0
    assert cf["total_withdrawals"] == 200.0
    assert cf["net_deposited"] == 800.0
    assert cf["growth_pct"] == 25.0


def test_storage_and_analytics_roundtrip(tmp_path: Path):
    store = JournalStorage(db_path=tmp_path / "journal.sqlite")
    acct = _sample_account()
    trades = _sample_trades()
    store.upsert_account(acct)
    store.upsert_closed_trades(acct.login, trades)
    store.upsert_cashflows(
        acct.login,
        [{"deal_ticket": 1, "deal_type": "DEPOSIT", "amount": 1000.0, "time_utc": datetime.now(timezone.utc)}],
    )
    store.upsert_trade_note(acct.login, 101, setup_tag="SMC FVG", emotion_tag="Tenang", rating=5, notes="Clean entry")

    saved_acct = store.get_latest_account()
    assert saved_acct is not None
    assert saved_acct["login"] == 998877

    dashboard = build_dashboard_analytics(
        account=saved_acct,
        all_trades=store.get_closed_trades(acct.login),
        cashflows=store.get_cashflows(acct.login),
        open_positions=[],
        notes_map=store.get_trade_notes_map(acct.login),
        equity_snapshots=[],
    )
    assert dashboard["summary"]["total_trades"] == 3
    assert dashboard["summary"]["wins_count"] == 2
    assert dashboard["summary"]["losses_count"] == 1
    assert dashboard["summary"]["all_time_growth_pct"] == 25.0
    assert len(dashboard["daily_pnl"]) >= 2
    t101 = next(t for t in dashboard["trades"] if t["position_id"] == 101)
    assert t101["setup_tag"] == "SMC FVG"
    assert t101["rating"] == 5


def test_journal_api_endpoints_and_pin_protection(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("JOURNAL_ADMIN_PIN", "4321")
    store = JournalStorage(db_path=tmp_path / "api_journal.sqlite")
    acct = _sample_account()
    store.upsert_account(acct)
    store.upsert_closed_trades(acct.login, _sample_trades())

    syncer = MT5JournalSyncService(storage=store, client=_DummyMT5Client())
    app = create_journal_app(storage=store, sync_service=syncer, enable_background_sync=False)
    client = TestClient(app)

    res_html = client.get("/")
    assert res_html.status_code == 200
    assert "Live Trading Documentation" in res_html.text

    res_health = client.get("/api/health")
    assert res_health.status_code == 200
    assert res_health.json()["status"] == "ok"

    res_dash = client.get("/api/dashboard")
    assert res_dash.status_code == 200
    data = res_dash.json()
    assert data["summary"]["total_trades"] == 3
    assert data["account"]["login"] == 998877

    # Wrong PIN rejected
    assert client.post("/api/auth/verify-pin", json={"pin": "0000"}).status_code == 403
    assert client.post("/api/auth/verify-pin", json={"pin": "4321"}).status_code == 200

    # Note save requires valid PIN
    res_unauth = client.post(
        "/api/trades/101/note",
        json={"setup_tag": "Breakout", "rating": 4, "notes": "test"},
    )
    assert res_unauth.status_code == 403

    res_ok = client.post(
        "/api/trades/101/note",
        headers={"X-Admin-Pin": "4321"},
        json={"setup_tag": "Breakout", "emotion_tag": "Tenang", "rating": 4, "notes": "Valid setup"},
    )
    assert res_ok.status_code == 200
    assert res_ok.json()["note"]["setup_tag"] == "Breakout"

    # Manual sync also requires valid PIN
    assert client.post("/api/sync").status_code == 403
    assert client.post("/api/sync", headers={"X-Admin-Pin": "0000"}).status_code == 403
    res_sync = client.post("/api/sync", headers={"X-Admin-Pin": "4321"})
    assert res_sync.status_code == 200
