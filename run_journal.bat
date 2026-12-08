@echo off
setlocal
cd /d "%~dp0"
set "PYTHONPATH=%~dp0"
if "%PORT%"=="" set "PORT=8080"

set "PY_BIN=%~dp0.venv\Scripts\python.exe"
if not exist "%PY_BIN%" set "PY_BIN=python"

echo Starting ZORIENT Live Trading Documentation (MT5 Read-Only) on http://127.0.0.1:%PORT% ...
"%PY_BIN%" -m uvicorn src.journal.server:app --host 127.0.0.1 --port %PORT%
pause
