@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
title BeeBridge 4.1 orders
set "PYTHONUTF8=1"
set "BB_PAUSE=1"
for %%A in (%*) do if /I "%%~A"=="--unattended" set "BB_PAUSE="
if exist "runtime\python.exe" goto bundled
if exist "SHA256SUMS.txt" goto missing
if exist ".venv\Scripts\python.exe" goto dev
:missing
echo [ERROR] Missing bundled Python 3.11 x64. Extract the complete ZIP and run Setup-BeeBridge.bat.
set "RC=1"
goto finish
:dev
".venv\Scripts\python.exe" -I -B -X utf8 "scripts\portable_env.py" orders %*
goto result
:bundled
"runtime\python.exe" -I -B -X utf8 "scripts\portable_env.py" orders %*
:result
set "RC=%ERRORLEVEL%"
:finish
if "%RC%"=="0" set "BB_PAUSE="
if defined BB_PAUSE pause
exit /b %RC%
