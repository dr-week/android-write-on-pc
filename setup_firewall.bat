@echo off
setlocal
cd /d "%~dp0"

net session >nul 2>&1
if %ERRORLEVEL% NEQ 0 (
    echo Requesting Administrator permission to add Windows Firewall rule for port 8000...
    set "SELF_PATH=%~f0"
    powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath $env:SELF_PATH -Verb RunAs"
    exit /b %ERRORLEVEL%
)

netsh advfirewall firewall delete rule name="Android Write on PC (TCP 8000)" >nul 2>&1
netsh advfirewall firewall add rule name="Android Write on PC (TCP 8000)" dir=in action=allow protocol=TCP localport=8000 profile=private,public

if %ERRORLEVEL% EQU 0 (
    echo.
    echo [OK] Windows Defender Firewall now allows inbound TCP port 8000 ^(Private ^& Public^).
) else (
    echo.
    echo [ERROR] Could not add firewall rule.
)
echo.
pause
