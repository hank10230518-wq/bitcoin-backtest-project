@echo off
setlocal
if not exist "%~dp0btc_exhaustive_backtest.py" (
    echo ERROR: btc_exhaustive_backtest.py was not found beside this file.
    pause
    exit /b 1
)
start "" notepad.exe "%~dp0btc_exhaustive_backtest.py"
endlocal
