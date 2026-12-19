@echo off
setlocal
cd /d "%~dp0"

echo Stopping Keyboard Bridge...

REM 1. Graceful shutdown via localhost-only API (closes tray icon, hotkeys, and cloudflared cleanly)
powershell -NoProfile -Command "try { Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8000/api/local/shutdown' -ContentType 'application/json' -Body '{}' -TimeoutSec 2 | Out-Null; Write-Host '[OK] Sent graceful shutdown signal.' } catch { Write-Host '[INFO] No active server answered on port 8000.' }"

timeout /t 1 /nobreak >nul

REM 2. Fallback: stop recorded PID from .runtime\instance.json if still alive
if exist "%~dp0.runtime\instance.json" (
    powershell -NoProfile -Command "try { $j = Get-Content '.runtime\instance.json' -Raw | ConvertFrom-Json; if ($j.pid) { Stop-Process -Id $j.pid -Force -ErrorAction SilentlyContinue } } catch { }"
    del /q "%~dp0.runtime\instance.json" >nul 2>&1
)

REM 3. Clean up any stray cloudflared.exe launched from this repo's bin folder
powershell -NoProfile -Command "Get-Process -Name cloudflared -ErrorAction SilentlyContinue | Where-Object { $_.Path -like '*android-write-on-pc*' } | Stop-Process -Force -ErrorAction SilentlyContinue"

echo [OK] Done.
timeout /t 2 /nobreak >nul
