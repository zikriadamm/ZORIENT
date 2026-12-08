@echo off
cd /d d:\TRADING
set PYTHONPATH=d:\TRADING
echo Starting Live Trading Documentation (MT5 Read-Only) on http://127.0.0.1:8080 ...
d:\TRADING\.venv\Scripts\python.exe -m uvicorn src.journal.server:app --host 127.0.0.1 --port 8080
pause
