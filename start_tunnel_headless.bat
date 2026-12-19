@echo off
setlocal
cd /d "%~dp0"

set "PYW=%~dp0.venv\Scripts\pythonw.exe"
set "SRV=%~dp0server.py"

if not exist "%PYW%" (
    echo First-time setup needed. Running install_windows.bat...
    call "%~dp0install_windows.bat"
    if not exist "%PYW%" exit /b 1
)

start "" "%PYW%" "%SRV%" --tunnel --show-qr %*
