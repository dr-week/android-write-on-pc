@echo off
REM Forward Android USB port 8000 -> Windows localhost:8000 via ADB,
REM so Edge on Android can open http://localhost:8000 with zero Wi-Fi setup.

adb reverse tcp:8000 tcp:8000
if %ERRORLEVEL% EQU 0 (
    echo USB tunnel ready: open http://localhost:8000 in Edge on your Android phone.
) else (
    echo Failed to run adb reverse. Ensure USB debugging is enabled and adb is on PATH.
)
pause
