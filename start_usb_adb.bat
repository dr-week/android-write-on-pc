@echo off
setlocal
cd /d "%~dp0"

set "PYW=%~dp0.venv\Scripts\pythonw.exe"
set "SRV=%~dp0server.py"
set "ADB_EXE="

REM Ensure Python server is installed
if not exist "%PYW%" (
    echo First-time setup needed. Running install_windows.bat...
    call "%~dp0install_windows.bat" -InstallAdb
    if not exist "%PYW%" exit /b 1
)

REM Locate adb.exe across local folder, PATH, Android SDK, and WinGet
if exist "%~dp0bin\platform-tools\adb.exe" set "ADB_EXE=%~dp0bin\platform-tools\adb.exe"
if not defined ADB_EXE if exist "%~dp0platform-tools\adb.exe" set "ADB_EXE=%~dp0platform-tools\adb.exe"
if not defined ADB_EXE if exist "%~dp0adb.exe" set "ADB_EXE=%~dp0adb.exe"
if not defined ADB_EXE for /f "delims=" %%I in ('where adb 2^>nul') do if not defined ADB_EXE set "ADB_EXE=%%I"
if not defined ADB_EXE if exist "%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe" set "ADB_EXE=%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe"

if not defined ADB_EXE (
    echo adb.exe not found. Downloading Google Android platform-tools into .\bin\platform-tools\ ...
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\install.ps1" -InstallAdb -NonInteractive
    if exist "%~dp0bin\platform-tools\adb.exe" set "ADB_EXE=%~dp0bin\platform-tools\adb.exe"
)

if not defined ADB_EXE (
    echo [ERROR] Could not locate or download adb.exe.
    pause
    exit /b 1
)

REM Auto-start headless server if not already running on port 8000
powershell -NoProfile -Command "try { $r = Invoke-RestMethod 'http://127.0.0.1:8000/healthz' -TimeoutSec 1; exit 0 } catch { exit 1 }"
if %ERRORLEVEL% NEQ 0 (
    echo Starting Keyboard Bridge server on 127.0.0.1:8000...
    start "" "%PYW%" "%SRV%" --host 127.0.0.1
    timeout /t 2 /nobreak >nul
)

echo Checking connected Android device...
"%ADB_EXE%" devices
echo.
"%ADB_EXE%" reverse tcp:8000 tcp:8000

if %ERRORLEVEL% EQU 0 (
    echo.
    echo [OK] USB tunnel ready!
    echo      Open  http://localhost:8000  in Edge on your Android phone.
) else (
    echo.
    echo [ERROR] adb reverse failed.
    echo   1. Plug in your Android phone via USB cable (data cable, not charge-only).
    echo   2. Enable Developer Options -^> USB Debugging on your phone.
    echo   3. Unlock your phone and tap "Allow" on the USB Debugging prompt.
)
echo.
pause
