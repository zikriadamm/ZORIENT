# Forex Quant Analyzer (100% Read-Only • Chat & CLI Engine)

Engine analisis Forex & Gold (`EURUSD`, `GBPUSD`, `USDJPY`, `XAUUSD`) berbasis **Python 3.13** yang terhubung langsung (secara **100% Read-Only**) ke terminal **MetaTrader 5** di Windows, dirancang untuk dipakai langsung lewat **chat Antigravity** atau terminal lewat `analyze.py` (tanpa website/browser).

## Kemampuan Utama

1. **Screener & Analisis SMC/ICT Multi-Timeframe (`M1`, `M5`, `M15`, `H1`)**
   - Quote Bid/Ask, spread live, dan candle langsung dari MT5 (`MetaTrader5` Python), otomatis menyelesaikan suffix broker (`-STDc`, `.c`, `.`, dll.).
   - Deteksi **BOS / CHoCH**, **Order Block**, **Fair Value Gap (FVG)**, **Liquidity Sweep**, **Asian/London Session High-Low**, plus **EMA 9/21/50/200**, **Session VWAP**, **RSI**, **ATR**, dan **ADX**.
2. **Intermarket Monitor & News Guard (CPI / NFP / FOMC)**
   - Memantau **`USOIL`**, **`DXY`**, **`US10Y`**, **`US500`**, **`XAGUSD`**, korelasi antar pair, dan **SMT Divergence** (`EURUSD vs GBPUSD`, `XAUUSD vs XAGUSD`, `EURUSD vs DXY`).
   - Sinkronisasi kalender ekonomi mingguan (waktu **WITA / UTC+8**) & checklist **US CPI**.
3. **Backtesting Konservatif, Walk-Forward & Monte Carlo**
   - Menggunakan spread historis per bar MT5, bebas *look-ahead bias* (sinyal bar `i` masuk di open bar `i+1`), preset **Standard** (`0` komisi) / **ECN Raw** (`7/lot`), dan aturan **SL-first** jika SL & TP sama-sama tersentuh di 1 candle.
4. **Risk/Lot Calculator & Audit Histori Trade MT5**
   - Hitung ukuran lot, estimasi margin (mendukung akun **Cent `USC`** maupun **Standard `USD`**), serta audit histori trade per pair & per sesi.

## Contoh Perintah CLI (`analyze.py`)

```powershell
# Ringkasan pasar live MT5 + Intermarket + Kalender News
.venv\Scripts\python.exe analyze.py snapshot --sync-news

# Analisis mendalam 1 pair (level SMC, FVG, OB, EMA, VWAP, sesi)
.venv\Scripts\python.exe analyze.py pair XAUUSD --tfs M5,M15,H1

# Hitung lot & risk plan otomatis dari harga live MT5
.venv\Scripts\python.exe analyze.py risk XAUUSD --side SELL --sl-pips 25 --balance 10000 --risk 1.0

# Backtest konservatif + Monte Carlo + Walk-Forward
.venv\Scripts\python.exe analyze.py backtest XAUUSD --tf M5 --strategy "SMC FVG + Trend" --wfo

# Audit histori trade akun MT5
.venv\Scripts\python.exe analyze.py audit --days 90
```

## Menjalankan Unit Tests

```powershell
.venv\Scripts\python.exe -m pytest -v
```
