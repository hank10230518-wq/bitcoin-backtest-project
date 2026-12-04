@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
if errorlevel 1 goto directory_error
set "BACKTEST_LAUNCH_PYTHON="
set "BACKTEST_LAUNCH_OPTIONS="
where py >nul 2>&1
if not errorlevel 1 (
    set "BACKTEST_LAUNCH_PYTHON=py"
    set "BACKTEST_LAUNCH_OPTIONS=-3"
    goto run
)
where python >nul 2>&1
if not errorlevel 1 (
    set "BACKTEST_LAUNCH_PYTHON=python"
    goto run
)
echo ERROR: Python was not found. See README.md for setup.
set "BACKTEST_LAUNCH_RC=1"
goto finish
:run
echo Running 45 strategies and retrospective walk-forward using the local CSV.
echo Output: %~dp0outputsesearch
"%BACKTEST_LAUNCH_PYTHON%" %BACKTEST_LAUNCH_OPTIONS% -X utf8 -u "%~dp0launch_backtest.py" --csv "%~dp0BTC_USDT_OKX_1h_6y_2026-10-01.csv" --strategy all --output-dir "%~dp0outputsesearch" %*
set "BACKTEST_LAUNCH_RC=%ERRORLEVEL%"
if not "%BACKTEST_LAUNCH_RC%"=="0" goto run_error
echo SUCCESS: Research and report export completed.
goto finish
:run_error
echo ERROR: Exit code %BACKTEST_LAUNCH_RC%. See the error and launcher log.
goto finish
:directory_error
echo ERROR: Could not open the project directory.
set "BACKTEST_LAUNCH_RC=1"
:finish
if "%~1"=="" pause
endlocal & exit /b %BACKTEST_LAUNCH_RC%
