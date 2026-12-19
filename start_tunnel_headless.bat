@echo off
REM Most reliable zero-app setup:
REM Launches server.py 100% headless via pythonw.exe + background Cloudflare Quick Tunnel
REM (https://*.trycloudflare.com) + auto 4-digit PIN + auto-closing QR code popup.
REM Works across 4G/5G mobile data & strict Wi-Fi with zero Windows Firewall ports!

cd /d "%~dp0"

if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" server.py --tunnel --show-qr %*
) else (
    start "" pythonw server.py --tunnel --show-qr %*
)
