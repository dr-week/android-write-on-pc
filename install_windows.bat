@echo off
setlocal
cd /d "%~dp0"
set "INSTALL_PS1=%~dp0scripts\install.ps1"

powershell -NoProfile -ExecutionPolicy Bypass -File "%INSTALL_PS1%" %*
set "RC=%ERRORLEVEL%"

if %RC% NEQ 0 (
    echo.
    echo [ERROR] Setup encountered a problem ^(exit code %RC%^).
    pause
    exit /b %RC%
)

echo.
pause
