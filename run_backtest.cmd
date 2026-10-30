@echo off
setlocal
chcp 65001 >nul
title BTC Backtest - keep this window open
cd /d "%~dp0"
if errorlevel 1 goto directory_error

set "BACKTEST_LAUNCH_PYTHON=%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
set "BACKTEST_LAUNCH_OPTIONS="
if exist "%BACKTEST_LAUNCH_PYTHON%" goto run

where python >nul 2>&1
if not errorlevel 1 (
    set "BACKTEST_LAUNCH_PYTHON=python"
    goto run
)
where py >nul 2>&1
if not errorlevel 1 (
    set "BACKTEST_LAUNCH_PYTHON=py"
    set "BACKTEST_LAUNCH_OPTIONS=-3"
    goto run
)
echo ERROR: Python was not found. Install Python 3 or restore the bundled runtime.
set "BACKTEST_LAUNCH_RC=1"
goto finish

:run
echo Running the current 45-strategy backtest using the local CSV.
echo Default reports: %~dp0outputs\automatic_backtest
echo Excel export and a Downloads copy are enabled unless explicitly disabled.
echo Execution logs: %~dp0outputs\launcher_logs
echo Please wait for SUCCESS before closing this window.
"%BACKTEST_LAUNCH_PYTHON%" %BACKTEST_LAUNCH_OPTIONS% -X utf8 -u "%~dp0launch_backtest.py" --csv "%~dp0BTC_USDT_OKX_1h_6y_2026-10-01.csv" --strategy all --output-dir "%~dp0outputs\automatic_backtest" %*
set "BACKTEST_LAUNCH_RC=%ERRORLEVEL%"
if not "%BACKTEST_LAUNCH_RC%"=="0" goto run_error
echo.
echo SUCCESS: Command completed. If a backtest ran, see the output paths above.
echo Check excel_export.json for Excel report and copy locations when export is enabled.
goto finish

:run_error
echo.
echo ERROR: Backtest or export failed. Exit code: %BACKTEST_LAUNCH_RC%
echo Read the error above. Existing CSV results may still be available.
echo If Python started, its error details were saved in outputs\launcher_logs.
goto finish

:directory_error
echo ERROR: Could not open the project directory.
set "BACKTEST_LAUNCH_RC=1"

:finish
if "%~1"=="" pause
endlocal & exit /b %BACKTEST_LAUNCH_RC%
