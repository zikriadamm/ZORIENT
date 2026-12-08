# ZORIENT — Live Trading Documentation & Forex Quant Analyzer

Aplikasi **100% Read-Only** berbasis **Python** untuk membaca akun **MetaTrader 5** di Windows secara langsung, terdiri dari:
1. **ZORIENT Live Trading Journal Web** (`src/journal/server.py`) — Dashboard dokumentasi live hasil trading (Equity & Growth Curve, Posisi Terbuka real-time via WebSocket, Kalender P&L harian, pemisahan Deposit/Withdrawal, breakdown Pair/Sesi, catatan jurnal ber-PIN Admin, dan Mode Privasi publik).
2. **Forex Quant Analyzer CLI** (`analyze.py`) — Screener SMC/ICT multi-timeframe (`M1`, `M5`, `M15`, `H1`), Intermarket Monitor & News Guard, Backtester konservatif (Walk-Forward & Monte Carlo), serta Risk/Lot Calculator.

---

## Prasyarat

- **Windows 10/11** (package Python `MetaTrader5` membutuhkan terminal MT5 lokal di Windows)
- **MetaTrader 5** terpasang dan sudah login ke akun broker (Demo / Real / Cent `USC` / Standard `USD`)
- **Python 3.11+**

---

## Instalasi Cepat

```powershell
# 1. Clone repository
git clone https://github.com/zikriadamm/ZORIENT.git
cd ZORIENT

# 2. Buat & aktifkan virtual environment
python -m venv .venv
.venv\Scripts\activate

# 3. Install dependencies
pip install -e .

# 4. Salin konfigurasi environment
copy .env.example .env
```

Buka file `.env` lalu sesuaikan minimal:
- `JOURNAL_ADMIN_PIN` — **wajib ganti** dari default `1234` sebelum membagikan dashboard ke publik.
- `JOURNAL_TITLE` — judul halaman (default: `Live Trading Documentation`).
- `DEFAULT_TIMEZONE` — zona waktu tampilan (default: `Asia/Makassar`).

---

## Menjalankan ZORIENT Live Trading Journal

1. Pastikan aplikasi **MetaTrader 5** terbuka dan login ke akun Anda.
2. Jalankan `run_journal.bat` (klik ganda atau lewat terminal):
   ```powershell
   .\run_journal.bat
   ```
   Atau jalankan langsung via `uvicorn`:
   ```powershell
   .venv\Scripts\python.exe -m uvicorn src.journal.server:app --host 127.0.0.1 --port 8080
   ```
3. Buka di browser:
   - **Mode Normal**: `http://127.0.0.1:8080`
   - **Mode Privasi (siap share)**: `http://127.0.0.1:8080/?public=1` (menyembunyikan saldo, nominal uang, dan nomor akun/broker)

### Membagikan ke Publik (Read-Only)
Anda dapat mengekspos port `8080` menggunakan **Cloudflare Tunnel** atau **Ngrok**:
```powershell
cloudflared tunnel --url http://127.0.0.1:8080
```
- Pengunjung publik hanya dapat melihat data secara read-only.
- Edit catatan jurnal (`POST /api/trades/{id}/note`) dan sinkronisasi manual (`POST /api/sync`) dilindungi **PIN Admin** (`JOURNAL_ADMIN_PIN`).
- Saat terminal MT5 ditutup, dashboard tetap menampilkan snapshot terakhir dari database lokal `data/live_journal.sqlite`.

---

## Fitur CLI (`analyze.py`)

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

---

## Menjalankan Unit Tests

```powershell
.venv\Scripts\python.exe -m pytest -v
```
