@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
call Start-BeeBridge.bat --deepseek %*
exit /b %ERRORLEVEL%
