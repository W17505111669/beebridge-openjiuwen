@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
chcp 65001 >nul
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" (
    echo Missing local Python environment. See WINDOWS_VISION.md.
    pause
    exit /b 1
)
set "HF_HUB_OFFLINE=1"
set "JIUWENSWARM_DATA_DIR=%CD%\.venv\vision-lab-agent"
echo BeeBridge ^| Windows vision pilot
echo.
echo 1  LineItems - new isolated practice / 新建两行明细练习
echo 2  NoCode-Inbox - isolated test copies / 隔离测试副本
echo 3  Registered desktop window - inspect and fill only / 已登记的测试窗口
echo Q  Exit / 退出
echo.
echo Test forms only. Never enter an API key in this window.
echo 仅用于空白测试表单。请勿在命令窗口输入密钥。
choice /c 123Q /n /m "1 / 2 / 3 / Q > "
if errorlevel 4 exit /b 0
if errorlevel 3 goto installed
if errorlevel 2 goto isolated
if errorlevel 1 goto practice
exit /b 1
:practice
"%PY%" -I -B -X utf8 tests\manual\windows_vlm_cua\native_practice.py --interactive
goto finish
:isolated
"%PY%" -I -B -X utf8 scripts\windows_vision_lab.py isolated
goto finish
:installed
"%PY%" -I -B -X utf8 scripts\windows_vision_lab.py installed
:finish
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" pause
exit /b %RC%
