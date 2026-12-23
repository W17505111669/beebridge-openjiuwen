@echo off
setlocal
cd /d "%~dp0"
title BeeBridge 4.1 Environment Setup
set "PYTHONUTF8=1"
set "UNATTENDED=0"
if /I "%~1"=="--unattended" set "UNATTENDED=1"

echo ====================================================================
echo   BeeBridge 4.1 Portable Environment Setup
echo ====================================================================

set "SYS_PY="
py -3.12 --version >nul 2>&1
if not errorlevel 1 set "SYS_PY=py -3.12"
if not defined SYS_PY (
    py -3.11 --version >nul 2>&1
    if not errorlevel 1 set "SYS_PY=py -3.11"
)
if not defined SYS_PY (
    py -3.13 --version >nul 2>&1
    if not errorlevel 1 set "SYS_PY=py -3.13"
)
if not defined SYS_PY (
    python --version >nul 2>&1
    if not errorlevel 1 set "SYS_PY=python"
)
if not defined SYS_PY (
    echo [ERROR] Python 3.11 - 3.13 not found.
    echo Please install Python 3.12 from https://www.python.org/downloads/
    echo and check "Add Python to PATH", then run Setup-BeeBridge.bat again.
    pause
    exit /b 1
)

echo [1/4] Creating virtual environment with %SYS_PY%...
if not exist "%~dp0.venv\Scripts\python.exe" (
    %SYS_PY% -m venv "%~dp0.venv"
)
set "VENV_PY=%~dp0.venv\Scripts\python.exe"
if not exist "%VENV_PY%" (
    echo [ERROR] Failed to create .venv virtual environment.
    pause
    exit /b 1
)

echo [2/4] Upgrading pip and installing Python dependencies...
"%VENV_PY%" -m pip install --upgrade pip
if errorlevel 1 (
    echo [WARN] pip upgrade returned a non-zero exit code, continuing...
)
"%VENV_PY%" -m pip install -e ".[full]"
if errorlevel 1 (
    echo [ERROR] Dependency installation failed.
    pause
    exit /b 1
)
"%VENV_PY%" -c "import fastapi, uvicorn, httpx, playwright"
if errorlevel 1 (
    echo [ERROR] Core runtime packages failed verification.
    pause
    exit /b 1
)

echo [3/4] Installing Playwright Chromium browser runtime...
"%VENV_PY%" -m playwright install chromium
if errorlevel 1 (
    echo [WARN] Playwright Chromium install returned a non-zero exit code.
    echo You can retry later with: .venv\Scripts\python.exe -m playwright install chromium
)

echo [4/4] Checking .env configuration file...
if not exist "%~dp0.env" (
    if exist "%~dp0.env.example" (
        copy /Y "%~dp0.env.example" "%~dp0.env" >nul
        echo [INFO] Created .env from .env.example.
    )
)

echo.
echo [OK] BeeBridge 4.1 setup complete!
echo You can now run Start-BeeBridge.bat to launch the console.
if "%UNATTENDED%"=="0" pause
exit /b 0
