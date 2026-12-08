from __future__ import annotations

from datetime import datetime, timezone

from config.settings import get_settings
from src.analysis.smc import analyze_smc
from src.data.data_manager import DataManager, convert_df_timezone
from src.data.fallback_provider import generate_synthetic_forex_bars
from src.data.storage import SQLiteStorage
from src.notifications.notifier import AlertNotifier
from src.screener.engine import evaluate_pair_timeframe


def test_parquet_cache_sqlite_and_timezone_conversion(tmp_path):
    storage = SQLiteStorage(db_path=tmp_path / "test.sqlite")
    dm = DataManager(cache_dir=tmp_path / "cache", storage=storage)

    df, spec = generate_synthetic_forex_bars("EURUSD", "M5", bars=120, seed=8)
    dm.save_parquet_cache("EURUSD", "M5", df)
    loaded = dm.load_parquet_cache("EURUSD", "M5", count=120)
    assert len(loaded) == 120

    df_wita = convert_df_timezone(loaded, "Asia/Makassar")
    assert str(df_wita.index.tz) == "Asia/Makassar"

    df_srv = convert_df_timezone(loaded, "MT5_SERVER", mt5_server_offset_seconds=7200)
    assert df_srv.index.tz is None

    run_id = storage.save_backtest_run(
        strategy_name="SMC FVG + Trend",
        symbol="EURUSD",
        timeframe="M5",
        account_preset="ECN / Raw",
        params={"rr_ratio": 2.0},
        metrics={"total_return_pct": 12.5},
    )
    assert run_id >= 1
    assert len(storage.list_backtest_runs()) == 1

    # Cooldown test
    assert storage.can_send_alert("EURUSD_M5_STRONG BUY", cooldown_seconds=300, now_ts=1000.0)
    storage.record_alert_sent("EURUSD_M5_STRONG BUY", "msg", now_ts=1000.0)
    assert not storage.can_send_alert("EURUSD_M5_STRONG BUY", cooldown_seconds=300, now_ts=1100.0)
    assert storage.can_send_alert("EURUSD_M5_STRONG BUY", cooldown_seconds=300, now_ts=1301.0)


def test_screener_and_plotly_chart_and_notifier(tmp_path):
    df_ltf, spec = generate_synthetic_forex_bars("XAUUSD", "M5", bars=200, seed=33)
    df_htf, _ = generate_synthetic_forex_bars("XAUUSD", "H1", bars=120, seed=34)

    sig = evaluate_pair_timeframe(
        symbol="XAUUSD",
        timeframe="M5",
        df_ltf=df_ltf,
        spec=spec,
        df_htf=df_htf,
        max_spread_pips=4.0,
        source="synthetic_demo",
    )
    assert -100 <= sig.score <= 100
    assert sig.verdict in (
        "STRONG BUY",
        "BUY SETUP",
        "STRONG SELL",
        "SELL SETUP",
        "WAIT",
        "CAUTION (SPREAD/NEWS)",
    )

    smc = analyze_smc(df_ltf)
    df_disp = convert_df_timezone(df_ltf, "Asia/Makassar")
    assert len(df_disp) == len(df_ltf)
    assert smc.current_bias in ("BULLISH", "BEARISH", "NEUTRAL")

    storage = SQLiteStorage(db_path=tmp_path / "notif.sqlite")
    notifier = AlertNotifier(get_settings(), storage)
    msg = notifier.format_signal_message(sig)
    assert "XAUUSD" in msg


def test_mt5_resolve_symbol_skips_stocks_and_prefers_tradable(monkeypatch):
    from types import SimpleNamespace
    import src.data.mt5_client as mt5_mod

    fake_symbols = [
        SimpleNamespace(name="XAUUSD.crp", path="Forex\\Disabled", trade_mode=0, visible=False),
        SimpleNamespace(name="XAUUSD-STDc", path="Metals\\Cent", trade_mode=4, visible=True),
        SimpleNamespace(name="CL", path="Stocks\\US\\NYSE\\CL", trade_mode=4, visible=True),
        SimpleNamespace(name="USOUSD.c", path="Commodities\\Energies", trade_mode=4, visible=True),
        SimpleNamespace(name="DXC", path="Stocks\\US\\NYSE\\DXC", trade_mode=4, visible=True),
        SimpleNamespace(name="USDX.", path="Indices\\Dollar", trade_mode=4, visible=True),
    ]

    fake_mt5 = SimpleNamespace(
        symbols_get=lambda: fake_symbols,
        symbol_select=lambda sym, enable: True,
    )
    monkeypatch.setattr(mt5_mod, "mt5", fake_mt5)
    client = mt5_mod.MT5ReadOnlyClient()
    client._connected = True

    assert client.resolve_symbol("XAUUSD") == "XAUUSD-STDc"
    assert client.resolve_symbol("USOIL") == "USOUSD.c"
    assert client.resolve_symbol("DXY") == "USDX."


def test_stale_parquet_cache_refreshes_yfinance_when_allowed(tmp_path, monkeypatch):
    import pandas as pd

    storage = SQLiteStorage(db_path=tmp_path / "stale.sqlite")
    dm = DataManager(cache_dir=tmp_path / "cache", storage=storage)

    stale_df, spec = generate_synthetic_forex_bars("US10Y", "H1", bars=30, seed=7)
    # Shift cache index far into the past so it counts as stale
    stale_df.index = stale_df.index - pd.Timedelta(days=10)
    dm.save_parquet_cache("US10Y", "H1", stale_df)

    fresh_df, _ = generate_synthetic_forex_bars("US10Y", "H1", bars=40, seed=9)
    calls = {"n": 0}

    def fake_fetch(canonical: str, timeframe: str, count: int = 500):
        calls["n"] += 1
        return fresh_df, spec, None

    monkeypatch.setattr(dm.fallback, "fetch_yfinance", fake_fetch)

    out_df, _, src, _ = dm.get_bars("US10Y", "H1", count=40, prefer_mt5=False, allow_yfinance=True)
    assert src == "yfinance"
    assert calls["n"] == 1
    assert len(out_df) == 40

    # Immediate repeat call within cooldown returns cached data without extra Yahoo hits
    out_df2, _, src2, _ = dm.get_bars("US10Y", "H1", count=40, prefer_mt5=False, allow_yfinance=True)
    assert calls["n"] == 1
    assert not out_df2.empty
    assert src2 in ("parquet_cache", "yfinance")


def test_analyze_cli_parser_commands():
    import analyze

    parser = analyze.build_parser()
    args_snap = parser.parse_args(["snapshot", "--pairs", "XAUUSD,EURUSD"])
    assert args_snap.command == "snapshot"
    args_pair = parser.parse_args(["pair", "XAUUSD", "--tfs", "M5,M15"])
    assert args_pair.symbol == "XAUUSD"
    args_risk = parser.parse_args(["risk", "EURUSD", "--sl-pips", "15"])
    assert args_risk.sl_pips == 15.0


def test_analyze_cli_commands_end_to_end_offline(tmp_path, monkeypatch, capsys):
    import analyze

    storage = SQLiteStorage(db_path=tmp_path / "cli.sqlite")
    dm = DataManager(cache_dir=tmp_path / "cache", storage=storage)
    for sym in ("XAUUSD", "EURUSD"):
        for tf, bars in (("M5", 650), ("M15", 450), ("H1", 400)):
            df, _ = generate_synthetic_forex_bars(sym, tf, bars=bars, seed=11)
            dm.save_parquet_cache(sym, tf, df)

    monkeypatch.setattr(analyze, "SQLiteStorage", lambda: storage)
    monkeypatch.setattr(analyze, "_connect_dm", lambda allow_offline=True: (dm, storage, False))

    assert analyze.main(["pair", "XAUUSD", "--tfs", "M15,H1"]) == 0
    out_pair = capsys.readouterr().out
    assert "DEEP DIVE XAUUSD" in out_pair
    assert "+DI=" in out_pair and "-DI=" in out_pair

    assert analyze.main(["risk", "EURUSD", "--entry", "1.1200", "--sl-pips", "20", "--balance", "10000"]) == 0
    out_risk = capsys.readouterr().out
    assert "RISK / LOT PLAN EURUSD" in out_risk

    assert analyze.main(["backtest", "XAUUSD", "--tf", "M5", "--bars", "650", "--wfo"]) == 0
    out_bt = capsys.readouterr().out
    assert "BACKTEST XAUUSD (M5)" in out_bt
    assert "Walk-Forward OOS" in out_bt

    assert analyze.main(["news"]) == 0
    out_news = capsys.readouterr().out
    assert "Checklist Membaca US CPI:" in out_news
