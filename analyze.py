from __future__ import annotations

import argparse
from datetime import datetime, timezone
import sys
from typing import List
from zoneinfo import ZoneInfo

from config.settings import (
    ACCOUNT_PRESETS,
    DEFAULT_PAIRS,
    INTERMARKET_PANEL_SYMBOLS,
    get_settings,
)
from src.analysis.correlation import (
    analyze_intermarket_panel,
    compute_correlation_matrix,
    detect_smt_divergence,
)
from src.analysis.indicators import add_all_indicators
from src.analysis.news_guard import (
    CPI_CHECKLIST,
    evaluate_news_window,
    fetch_public_weekly_calendar,
    load_saved_events,
    save_news_event,
)
from src.analysis.sessions import classify_market_regime, classify_session, session_volatility_stats
from src.analysis.smc import analyze_smc
from src.backtest.costs import BrokerCostModel
from src.backtest.engine import EventDrivenBacktester
from src.backtest.monte_carlo import MonteCarloSimulator
from src.backtest.strategies import STRATEGY_REGISTRY, generate_strategy_signals
from src.backtest.walk_forward import WalkForwardOptimizer
from src.data.data_manager import DataManager
from src.data.storage import SQLiteStorage
from src.risk.account_audit import audit_closed_trades
from src.risk.position_sizer import compute_position_size
from src.screener.engine import evaluate_pair_timeframe

WITA = ZoneInfo("Asia/Makassar")


def _fmt_wita(dt_like) -> str:
    if hasattr(dt_like, "to_pydatetime"):
        dt = dt_like.to_pydatetime()
    else:
        dt = dt_like
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(WITA).strftime("%Y-%m-%d %H:%M WITA")


def _connect_dm(allow_offline: bool = True) -> tuple[DataManager, SQLiteStorage, bool]:
    settings = get_settings()
    storage = SQLiteStorage()
    dm = DataManager(settings=settings, storage=storage)
    ok, msg = dm.mt5.connect()
    if ok:
        acc = dm.mt5.get_account_snapshot()
        print(f"[MT5] {msg}")
        if acc:
            print(
                f"[AKUN] {acc.trade_mode} | Saldo: {acc.balance:,.2f} {acc.currency} | "
                f"Equity: {acc.equity:,.2f} {acc.currency} | Leverage: 1:{acc.leverage}"
            )
    else:
        print(f"[MT5 OFFLINE] {msg} (pakai fallback Cache/CSV/yfinance={allow_offline})")
    return dm, storage, ok


def cmd_snapshot(args: argparse.Namespace) -> None:
    dm, storage, mt5_ok = _connect_dm()
    try:
        now_utc = datetime.now(timezone.utc)
        sess = classify_session(now_utc)
        print(
            f"[WAKTU] {_fmt_wita(now_utc)} | Sesi: {sess.primary_session} "
            f"(Aktif: {', '.join(sess.active_sessions) or 'CLOSED'} | Likuiditas: {sess.liquidity_grade})"
        )

        if args.sync_news:
            evs, err = fetch_public_weekly_calendar()
            if evs:
                for ev in evs:
                    save_news_event(storage, ev)
            elif err:
                print(f"[NEWS SYNC NOTE] {err}")

        news_events = load_saved_events(storage)
        pairs = [s.strip().upper() for s in args.pairs.split(",") if s.strip()]
        tfs = [t.strip().upper() for t in args.tfs.split(",") if t.strip()]

        print("\n=== SCREENER MULTI-TIMEFRAME ===")
        for sym in pairs:
            df_htf, _, _, _ = dm.get_bars(sym, "H1", count=350, prefer_mt5=mt5_ok)
            tick = dm.get_live_tick(sym) if mt5_ok else None
            spec = dm.get_symbol_spec(sym)
            ng = evaluate_news_window(now_utc, sym, news_events)
            quote_str = (
                f"Bid={tick.bid:.{spec.digits}f} Ask={tick.ask:.{spec.digits}f} Spread={tick.spread_pips}p"
                if tick
                else "Quote=Offline"
            )
            print(f"\n[{sym}] ({spec.broker_symbol}) | {quote_str} | News={ng.level}")
            for tf in tfs:
                df_ltf, spec_ltf, src_ltf, _ = dm.get_bars(sym, tf, count=350, prefer_mt5=mt5_ok)
                row = evaluate_pair_timeframe(
                    symbol=sym,
                    timeframe=tf,
                    df_ltf=df_ltf,
                    spec=spec_ltf,
                    df_htf=df_htf,
                    tick=tick,
                    max_spread_pips=args.max_spread,
                    news_events=news_events,
                    source=src_ltf,
                )
                sl_tp = f"SL={row.suggested_sl} TP={row.suggested_tp}" if row.suggested_sl else "SL/TP=-"
                print(
                    f"  {tf:3s}: {row.verdict:21s} | score={row.score:+4d} | px={row.last_price} | "
                    f"HTF={row.htf_bias:7s} | EMA={row.ema_trend:7s} | VWAP={row.vwap_pos:5s} | "
                    f"RSI={row.rsi_14:4.1f} ADX={row.adx_14:4.1f} ATR={row.atr_pips:5.1f}p | "
                    f"Zona={row.smc_zone} | Trigger={row.ltf_trigger} | {sl_tp}"
                )

        print("\n=== INTERMARKET MONITOR (24 BAR H1 TERAKHIR) ===")
        inter_bars, inter_src = {}, {}
        for isym in INTERMARKET_PANEL_SYMBOLS:
            idf, _, isrc, _ = dm.get_bars(isym, "H1", count=120, prefer_mt5=mt5_ok, allow_yfinance=True)
            inter_bars[isym] = idf
            inter_src[isym] = isrc
        for ins in analyze_intermarket_panel(inter_bars, inter_src, change_bars=24):
            print(
                f"  {ins.symbol:6s} ({ins.source:8s}): {ins.last_price:<10g} | 24h={ins.pct_change_window:+6.2f}% "
                f"| Bias={ins.trend_bias:4s} -> {ins.implication}"
            )

        # SMT Divergence quick check
        eu_h1, _, _, _ = dm.get_bars("EURUSD", "H1", count=150, prefer_mt5=mt5_ok)
        gu_h1, _, _, _ = dm.get_bars("GBPUSD", "H1", count=150, prefer_mt5=mt5_ok)
        xau_h1, _, _, _ = dm.get_bars("XAUUSD", "H1", count=150, prefer_mt5=mt5_ok)
        if not eu_h1.empty and not gu_h1.empty:
            print(f"  SMT EURUSD vs GBPUSD: {detect_smt_divergence(eu_h1, gu_h1, 'EURUSD', 'GBPUSD').description}")
        if not xau_h1.empty and not inter_bars.get("XAGUSD", xau_h1.iloc[0:0]).empty:
            print(
                f"  SMT XAUUSD vs XAGUSD: {detect_smt_divergence(xau_h1, inter_bars['XAGUSD'], 'XAUUSD', 'XAGUSD').description}"
            )
        if not eu_h1.empty and not inter_bars.get("DXY", eu_h1.iloc[0:0]).empty:
            print(
                f"  SMT EURUSD vs DXY:    {detect_smt_divergence(eu_h1, inter_bars['DXY'], 'EURUSD', 'DXY', inverse_correlation=True).description}"
            )

        _print_upcoming_news(news_events, now_utc)
    finally:
        if mt5_ok:
            dm.mt5.disconnect()


def cmd_pair(args: argparse.Namespace) -> None:
    dm, storage, mt5_ok = _connect_dm()
    try:
        sym = args.symbol.upper().strip()
        tfs = [t.strip().upper() for t in args.tfs.split(",") if t.strip()]
        now_utc = datetime.now(timezone.utc)
        news_events = load_saved_events(storage)

        tick = dm.get_live_tick(sym) if mt5_ok else None
        spec = dm.get_symbol_spec(sym)
        print(
            f"\n=== DEEP DIVE {sym} ({spec.broker_symbol}) | "
            f"Bid={tick.bid if tick else '-'} Ask={tick.ask if tick else '-'} Spread={tick.spread_pips if tick else spec.spread_pips}p ==="
        )
        print(f"News Guard: {evaluate_news_window(now_utc, sym, news_events).message}")

        df_htf, _, _, _ = dm.get_bars(sym, "H1", count=400, prefer_mt5=mt5_ok)
        for tf in tfs:
            df, spec_tf, src, err = dm.get_bars(sym, tf, count=450, prefer_mt5=mt5_ok)
            if df.empty:
                print(f"\n[{tf}] Kosong: {err}")
                continue
            ind = add_all_indicators(df)
            smc = analyze_smc(df, swing_left=3, swing_right=3)
            reg = classify_market_regime(df, spec_tf)
            row = evaluate_pair_timeframe(sym, tf, df, spec_tf, df_htf=df_htf, tick=tick, max_spread_pips=args.max_spread, news_events=news_events, source=src)
            last = ind.iloc[-1]

            print(
                f"\n--- {sym} {tf} (src={src}, {len(df)} bars, last={_fmt_wita(df.index[-1])}) ---"
            )
            print(
                f"Verdict: {row.verdict} (Score {row.score:+d}) | Regime: {reg.regime} | "
                f"SMC Bias: {smc.current_bias} | HTF H1 Bias: {row.htf_bias}"
            )
            print(
                f"Close={last['close']:.{spec_tf.digits}f} | EMA9={last['ema_9']:.{spec_tf.digits}f} "
                f"EMA21={last['ema_21']:.{spec_tf.digits}f} EMA50={last['ema_50']:.{spec_tf.digits}f} "
                f"EMA200={last['ema_200']:.{spec_tf.digits}f} VWAP={last['vwap']:.{spec_tf.digits}f}"
            )
            med_spread = (
                float(df["spread_pips"].tail(30).median())
                if "spread_pips" in df.columns
                else float(spec_tf.spread_pips)
            )
            print(
                f"RSI14={last['rsi_14']:.1f} | ADX14={last['adx_14']:.1f} (+DI={last['plus_di']:.1f}, -DI={last['minus_di']:.1f}) | "
                f"ATR14={row.atr_pips:.2f} pips | MedBarSpread={med_spread:.2f}p"
            )
            sl_tp_pair = (
                f"SL={row.suggested_sl} | TP={row.suggested_tp}"
                if row.suggested_sl is not None
                else "SL/TP=-"
            )
            print(
                f"Trigger={row.ltf_trigger} | Zona={row.smc_zone} | {sl_tp_pair} | Alasan: {row.reason}"
            )

            if smc.session_ranges:
                last_asian = [r for r in smc.session_ranges if r.session_name == "ASIAN"]
                last_lon = [r for r in smc.session_ranges if r.session_name == "LONDON"]
                if last_asian:
                    ar = last_asian[-1]
                    print(f"Asian Range ({ar.date_utc}): High={ar.high:.{spec_tf.digits}f} | Low={ar.low:.{spec_tf.digits}f}")
                if last_lon:
                    lr = last_lon[-1]
                    print(f"London Range ({lr.date_utc}): High={lr.high:.{spec_tf.digits}f} | Low={lr.low:.{spec_tf.digits}f}")

            highs = [s for s in smc.swings if s.kind == "HIGH"][-3:]
            lows = [s for s in smc.swings if s.kind == "LOW"][-3:]
            if highs:
                print("Swing High terakhir: " + ", ".join(f"{h.price:.{spec_tf.digits}f} ({_fmt_wita(h.time)})" for h in highs))
            if lows:
                print("Swing Low terakhir:  " + ", ".join(f"{l.price:.{spec_tf.digits}f} ({_fmt_wita(l.time)})" for l in lows))

            if smc.active_bullish_fvgs:
                print("Bullish FVG aktif: " + ", ".join(f"[{f.bottom:.{spec_tf.digits}f} - {f.top:.{spec_tf.digits}f}]" for f in smc.active_bullish_fvgs[-4:]))
            if smc.active_bearish_fvgs:
                print("Bearish FVG aktif: " + ", ".join(f"[{f.bottom:.{spec_tf.digits}f} - {f.top:.{spec_tf.digits}f}]" for f in smc.active_bearish_fvgs[-4:]))

            bull_obs = [ob for ob in smc.active_order_blocks if ob.direction == "BULLISH"][-3:]
            bear_obs = [ob for ob in smc.active_order_blocks if ob.direction == "BEARISH"][-3:]
            if bull_obs:
                print("Bullish OB aktif:  " + ", ".join(f"[{o.bottom:.{spec_tf.digits}f} - {o.top:.{spec_tf.digits}f}]" for o in bull_obs))
            if bear_obs:
                print("Bearish OB aktif:  " + ", ".join(f"[{o.bottom:.{spec_tf.digits}f} - {o.top:.{spec_tf.digits}f}]" for o in bear_obs))

            if smc.structure_events:
                print("Struktur terakhir: " + "; ".join(f"{ev.direction} {ev.event_type}@{ev.broken_level:.{spec_tf.digits}f} ({_fmt_wita(ev.time)})" for ev in smc.structure_events[-4:]))
            if smc.sweeps:
                print("Sweep terakhir:    " + "; ".join(f"{sw.direction}@{sw.swept_level:.{spec_tf.digits}f} wick={sw.wick_extreme:.{spec_tf.digits}f} ({_fmt_wita(sw.time)})" for sw in smc.sweeps[-3:]))

        if not df_htf.empty:
            print("\nStatistik Volatilitas per Sesi (H1):")
            print(session_volatility_stats(df_htf, spec).to_string(index=False))
    finally:
        if mt5_ok:
            dm.mt5.disconnect()


def cmd_backtest(args: argparse.Namespace) -> None:
    dm, storage, mt5_ok = _connect_dm()
    try:
        sym = args.symbol.upper().strip()
        tf = args.tf.upper().strip()
        df, spec, src, err = dm.get_bars(sym, tf, count=args.bars, prefer_mt5=mt5_ok)
        if df.empty:
            print(f"[ERROR] Data {sym} {tf} kosong: {err}")
            return

        preset_name = args.preset
        if preset_name == "auto":
            preset_name = "Standard" if spec.account_currency == "USC" else "ECN / Raw"
        cost_model = BrokerCostModel.from_preset(preset_name)
        signals = generate_strategy_signals(df, spec, args.strategy)
        bt = EventDrivenBacktester(
            spec=spec,
            cost_model=cost_model,
            initial_capital=args.capital,
            risk_per_trade_pct=args.risk,
            max_spread_pips=args.max_spread,
            timeframe=tf,
            news_events=load_saved_events(storage),
            block_news_window=True,
        )
        res = bt.run(df, signals)
        m = res.metrics
        curr = spec.account_currency
        print(
            f"\n=== BACKTEST {sym} ({tf}) | Strategi: {args.strategy} | Preset: {preset_name} | src={src} ({len(df)} bars) ==="
        )
        print(
            f"Modal: {m['initial_capital']:,.2f} {curr} -> Final: {m['final_equity']:,.2f} {curr} "
            f"({m['total_return_pct']:+.2f}%)"
        )
        print(
            f"Trades: {m['num_trades']} | Win Rate: {m['win_rate_pct']}% | Profit Factor: {m['profit_factor']} | "
            f"Expectancy: {m['expectancy_usd']:+.2f} {curr}"
        )
        print(
            f"Max DD: {m['max_drawdown_pct']}% (-{m['max_drawdown_usd']:,.2f} {curr}) | "
            f"Sharpe: {m['sharpe_ratio']} | Sortino: {m['sortino_ratio']} | Avg RR: {m['avg_rr']}"
        )
        print(
            f"Konservatif Log: skipped_spread={res.skipped_spread_count} | skipped_news={res.skipped_news_count} | "
            f"ambiguous_sl_first={res.ambiguous_bars_sl_first} | total_comm={m['total_commission_usd']} {curr}"
        )

        if not res.trades.empty:
            mc = MonteCarloSimulator(n_simulations=1000, ruin_dd_threshold_pct=20.0).run_from_trades(
                res.trades, initial_capital=args.capital
            )
            print(
                f"Monte Carlo (1000 runs): Expected={mc.expected_final_equity:,.2f} {curr} | "
                f"95% Worst DD={mc.worst_95_dd_pct:.2f}% | Prob Loss={mc.probability_of_loss_pct:.1f}% | "
                f"Prob DD>=20%={mc.probability_of_ruin_pct:.1f}%"
            )

        if args.wfo and len(df) >= 600:
            wfo = WalkForwardOptimizer(train_bars=450, test_bars=150, anchored=False, min_train_trades=2)
            wf = wfo.optimize(
                df=df,
                spec=spec,
                cost_model=cost_model,
                strategy_name=args.strategy,
                param_grid={"rr_ratio": [1.5, 2.0, 2.5]},
                base_params={},
                initial_capital=args.capital,
                risk_per_trade_pct=args.risk,
                max_spread_pips=args.max_spread,
                timeframe=tf,
            )
            om = wf.combined_oos_metrics
            print(
                f"Walk-Forward OOS ({len(wf.splits)} split): Return={om['total_return_pct']:+.2f}% | "
                f"Max DD={om['max_drawdown_pct']}% | PF={om['profit_factor']} | Trades={om['num_trades']}"
            )
    finally:
        if mt5_ok:
            dm.mt5.disconnect()


def cmd_risk(args: argparse.Namespace) -> None:
    dm, _, mt5_ok = _connect_dm()
    try:
        sym = args.symbol.upper().strip()
        spec = dm.get_symbol_spec(sym)
        tick = dm.get_live_tick(sym) if mt5_ok else None
        acc = dm.mt5.get_account_snapshot() if mt5_ok else None

        entry = args.entry if args.entry is not None else (tick.bid if tick else None)
        if entry is None:
            print("[ERROR] Harga entry wajib diisi jika MT5 offline.")
            return
        sl = args.sl
        if sl is None:
            if args.sl_pips is None:
                print("[ERROR] Berikan --sl atau --sl-pips.")
                return
            delta = args.sl_pips * spec.pip_size
            sl = entry - delta if args.side.upper() == "BUY" else entry + delta

        bal = args.balance if args.balance is not None else (acc.balance if acc and acc.balance >= 10.0 else 10_000.0)
        lev = args.leverage if args.leverage is not None else (acc.leverage if acc else 100)
        plan = compute_position_size(
            balance=bal,
            risk_pct=args.risk,
            entry_price=entry,
            sl_price=sl,
            spec=spec,
            leverage=lev,
            side=args.side.upper(),
        )
        curr = spec.account_currency
        print(f"\n=== RISK / LOT PLAN {sym} ({spec.broker_symbol}) ===")
        print(
            f"Saldo: {bal:,.2f} {curr} | Risiko: {args.risk}% ({plan.risk_amount_usd} {curr}) | Leverage: 1:{lev}"
        )
        print(
            f"Arah: {plan.side} | Entry: {plan.entry_price} | SL: {plan.sl_price} ({plan.sl_pips} pips)"
        )
        print(
            f"Lot Rekomendasi: {plan.recommended_lots} lot | Risiko Aktual: {plan.actual_risk_usd} {curr} | "
            f"Pip Value/Lot: {plan.pip_value_per_lot} {curr}"
        )
        print(
            f"Est. Margin: {plan.estimated_margin_usd} {curr} | Biaya Spread: {plan.spread_cost_usd} {curr} | "
            f"TP: 1.5R={plan.tp_1r5} | 2.0R={plan.tp_2r0} | 3.0R={plan.tp_3r0}"
        )
    finally:
        if mt5_ok:
            dm.mt5.disconnect()


def cmd_audit(args: argparse.Namespace) -> None:
    dm, _, mt5_ok = _connect_dm()
    try:
        if not mt5_ok:
            print("[ERROR] Audit akun membutuhkan MT5 terhubung.")
            return
        acc = dm.mt5.get_account_snapshot()
        trades = dm.mt5.get_closed_trades(days=args.days)
        curr = acc.currency if acc else "USD"
        if not trades:
            print(f"Tidak ada posisi tertutup dalam {args.days} hari terakhir.")
            return
        total_pnl = sum(t.net_profit for t in trades)
        bal_base = (
            acc.balance
            if (acc and acc.balance >= 10.0)
            else max(100.0, round((acc.balance if acc else 0.0) - total_pnl, 2))
        )
        rep = audit_closed_trades(trades, starting_balance=bal_base)
        s = rep.summary
        print(f"\n=== AUDIT HISTORI AKUN MT5 ({args.days} hari terakhir | Mata uang: {curr}) ===")
        print(
            f"Total Trades: {s['total_trades']} | Net Profit: {s['net_profit']:+,.2f} {curr} | "
            f"Win Rate: {s['win_rate_pct']}% | Profit Factor: {s['profit_factor']} | "
            f"Expectancy/trade: {s['expectancy_usd']:+.2f} {curr}"
        )
        print(
            f"Total Komisi: {s['total_commission']:+.2f} {curr} | Total Swap: {s['total_swap']:+.2f} {curr} | "
            f"Rata-rata Durasi: {s['avg_duration_min']} menit"
        )
        print("\nPerforma per Simbol:")
        print(rep.by_symbol.to_string(index=False))
        print("\nPerforma per Sesi:")
        print(rep.by_session.to_string(index=False))
        print("\n5 Trade Terakhir:")
        for t in trades[:5]:
            print(
                f"  {_fmt_wita(t.close_time_utc)} | {t.symbol:12s} {t.side:4s} {t.volume:5.2f} | "
                f"Net={t.net_profit:+8.2f} {curr} | Durasi={t.duration_minutes:.1f}m"
            )
    finally:
        if mt5_ok:
            dm.mt5.disconnect()


def _print_upcoming_news(news_events: list, now_utc: datetime) -> None:
    print("\n=== KALENDER HIGH/MEDIUM IMPACT (WITA / UTC+8) ===")
    relevant = [
        e
        for e in news_events
        if (e.time_utc - now_utc).total_seconds() >= -6 * 3600
    ][:15]
    if not relevant:
        print("  Belum ada event tersimpan (jalankan `.venv\\Scripts\\python.exe analyze.py news --sync` untuk tarik kalender minggu ini).")
        return
    for e in relevant:
        diff_min = (e.time_utc - now_utc).total_seconds() / 60.0
        eta = f"+{diff_min/60:.1f}j" if diff_min >= 60 else (f"+{diff_min:.0f}m" if diff_min >= 0 else f"{abs(diff_min):.0f}m lalu")
        print(
            f"  {_fmt_wita(e.time_utc)} ({eta:>8s}) | {e.currency:3s} | {e.impact:6s} | {e.title} "
            f"[Fc:{e.forecast or '-'} / Prev:{e.previous or '-'} / Act:{e.actual or '-'}]"
        )


def cmd_news(args: argparse.Namespace) -> None:
    storage = SQLiteStorage()
    if args.sync:
        evs, err = fetch_public_weekly_calendar()
        if evs:
            for ev in evs:
                save_news_event(storage, ev)
            print(f"[NEWS] {len(evs)} event kalender minggu ini tersimpan.")
        elif err:
            print(f"[NEWS NOTE] {err}")
    now_utc = datetime.now(timezone.utc)
    _print_upcoming_news(load_saved_events(storage), now_utc)
    print("\nChecklist Membaca US CPI:")
    for item in CPI_CHECKLIST:
        print(f"  - {item}")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Forex Quant Analyzer CLI (100% Read-Only MT5 • untuk analisis via chat / terminal)"
    )
    sub = p.add_subparsers(dest="command")

    p_snap = sub.add_parser("snapshot", help="Ringkasan pasar live MT5, screener, intermarket & news")
    p_snap.add_argument("--pairs", default=",".join(DEFAULT_PAIRS))
    p_snap.add_argument("--tfs", default="M5,M15,H1")
    p_snap.add_argument("--max-spread", type=float, default=4.5)
    p_snap.add_argument("--sync-news", action="store_true")

    p_pair = sub.add_parser("pair", help="Analisis SMC + Indikator lengkap untuk 1 pair")
    p_pair.add_argument("symbol")
    p_pair.add_argument("--tfs", default="M5,M15,H1")
    p_pair.add_argument("--max-spread", type=float, default=4.5)

    p_bt = sub.add_parser("backtest", help="Jalankan backtest konservatif + Monte Carlo / Walk-Forward")
    p_bt.add_argument("symbol")
    p_bt.add_argument("--tf", default="M5")
    p_bt.add_argument("--strategy", default="SMC FVG + Trend", choices=list(STRATEGY_REGISTRY.keys()))
    p_bt.add_argument("--bars", type=int, default=1500)
    p_bt.add_argument("--preset", default="auto", choices=["auto"] + list(ACCOUNT_PRESETS.keys()))
    p_bt.add_argument("--capital", type=float, default=10_000.0)
    p_bt.add_argument("--risk", type=float, default=1.0)
    p_bt.add_argument("--max-spread", type=float, default=4.5)
    p_bt.add_argument("--wfo", action="store_true")

    p_risk = sub.add_parser("risk", help="Hitung ukuran lot, margin, & level TP")
    p_risk.add_argument("symbol")
    p_risk.add_argument("--side", default="BUY", choices=["BUY", "SELL"])
    p_risk.add_argument("--entry", type=float, default=None)
    p_risk.add_argument("--sl", type=float, default=None)
    p_risk.add_argument("--sl-pips", type=float, default=None)
    p_risk.add_argument("--balance", type=float, default=None)
    p_risk.add_argument("--risk", type=float, default=1.0)
    p_risk.add_argument("--leverage", type=int, default=None)

    p_aud = sub.add_parser("audit", help="Audit histori trade akun MT5")
    p_aud.add_argument("--days", type=int, default=90)

    p_news = sub.add_parser("news", help="Lihat kalender ekonomi High/Medium impact (WITA) & checklist CPI")
    p_news.add_argument("--sync", action="store_true")

    return p


def main(argv: List[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cmd = args.command or "snapshot"
    if cmd == "snapshot":
        if not hasattr(args, "pairs"):
            args = parser.parse_args(["snapshot"])
        cmd_snapshot(args)
    elif cmd == "pair":
        cmd_pair(args)
    elif cmd == "backtest":
        cmd_backtest(args)
    elif cmd == "risk":
        cmd_risk(args)
    elif cmd == "audit":
        cmd_audit(args)
    elif cmd == "news":
        cmd_news(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
