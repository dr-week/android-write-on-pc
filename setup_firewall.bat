@echo off
REM One-time setup: Add an inbound Windows Defender Firewall rule for TCP port 8000
REM across Private & Public profiles so Android Edge can always reach your PC over Wi-Fi/Hotspot.
REM Self-elevates via UAC if not already running as Administrator.

net session >nul 2>&1
if %ERRORLEVEL% NEQ 0 (
    echo Requesting Administrator permission to add Windows Firewall rule for port 8000...
    powershell -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)

netsh advfirewall firewall delete rule name="Android Write on PC (TCP 8000)" >nul 2>&1
netsh advfirewall firewall add rule name="Android Write on PC (TCP 8000)" dir=in action=allow protocol=TCP localport=8000 profile=private,public

if %ERRORLEVEL% EQU 0 (
    echo.
    echo [OK] Windows Defender Firewall now allows inbound TCP port 8000 (Private ^& Public).
) else (
    echo.
    echo [ERROR] Could not add firewall rule.
)
pause
