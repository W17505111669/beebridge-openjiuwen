@echo off
setlocal
cd /d "%~dp0..\.." || exit /b 1
chcp 65001 >nul
if not exist ".venv\Scripts\python.exe" (
  echo Missing BeeBridge development environment. Use the BeeBridge-Dev working copy.
  pause
  exit /b 1
)
echo BeeBridge D1.4 - local Excel workflow practice only.
echo Open http://127.0.0.1:8778 after startup. Use the generated qa-orders.xlsx below.
echo Keep this window open. Press Ctrl+C to stop.
".venv\Scripts\python.exe" -I -B -X utf8 tests\manual\run_order_console.py --plans --port 8778
set "practice_rc=%ERRORLEVEL%"
if not "%practice_rc%"=="0" pause
exit /b %practice_rc%
