@echo off
setlocal
cd /d "%~dp0..\.." || exit /b 1
chcp 65001 >nul
if not exist ".venv\Scripts\python.exe" (
  echo Use the BeeBridge-Dev working copy.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -I -B -X utf8 tests\manual\run_transfer_practice.py
set "practice_rc=%ERRORLEVEL%"
if not "%practice_rc%"=="0" pause
exit /b %practice_rc%
