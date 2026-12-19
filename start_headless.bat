@echo off
REM Launch Android-Write-on-PC 100% headless (no console window or taskbar entry).
REM Silent Windows hotkeys while running:
REM   Ctrl + Alt + P  -> Pause / Resume typing
REM   Ctrl + Alt + X  -> Stop & clear queue

cd /d "%~dp0"

if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" server.py %*
) else (
    start "" pythonw server.py %*
)
