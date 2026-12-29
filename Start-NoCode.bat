@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
title BeeBridge 4.1 NoCode
if not exist ".venv\Scripts\python.exe" (
  echo [ERROR] Run Setup-BeeBridge.bat first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -I -B -X utf8 scripts\nocode_console.py
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" pause
exit /b %RC%
