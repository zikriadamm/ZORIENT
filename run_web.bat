@echo off
cd /d d:\TRADING
set PYTHONPATH=d:\TRADING
echo Starting Antigravity Realtime Trading Desk on http://127.0.0.1:8000 ...
d:\TRADING\.venv\Scripts\python.exe -m uvicorn src.web.server:app --host 127.0.0.1 --port 8000
pause
