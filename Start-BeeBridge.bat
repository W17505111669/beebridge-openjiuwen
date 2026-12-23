@echo off
setlocal
cd /d "%~dp0"
title BeeBridge 4.1 Desktop Console
set "PYTHONUTF8=1"

if not exist "%~dp0.env" (
    if exist "%~dp0.env.example" (
        copy /Y "%~dp0.env.example" "%~dp0.env" >nul
    )
)

set "VENV_PY=%~dp0.venv\Scripts\python.exe"
set "NEED_SETUP=0"
if not exist "%VENV_PY%" (
    set "NEED_SETUP=1"
) else (
    "%VENV_PY%" -c "import fastapi, uvicorn, httpx" >nul 2>&1
    if errorlevel 1 set "NEED_SETUP=1"
)

if "%NEED_SETUP%"=="1" (
    if /I not "%~1"=="--no-setup" (
        if exist "%~dp0Setup-BeeBridge.bat" (
            echo [BeeBridge] Incomplete or missing .venv detected, running Setup-BeeBridge.bat...
            call "%~dp0Setup-BeeBridge.bat" --unattended
            if errorlevel 1 (
                echo [BeeBridge] Environment setup failed.
                pause
                exit /b 1
            )
        )
    )
)

if exist "%VENV_PY%" (
    "%VENV_PY%" "%~dp0scripts\launch_beebridge.py" %*
) else (
    echo [BeeBridge] .venv not found, trying system python...
    python "%~dp0scripts\launch_beebridge.py" %*
)
set "EXIT_CODE=%ERRORLEVEL%"

if not "%EXIT_CODE%"=="0" (
    echo.
    echo [BeeBridge] Exited with error code %EXIT_CODE%.
    pause
)
exit /b %EXIT_CODE%
