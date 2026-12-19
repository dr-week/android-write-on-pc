<#
.SYNOPSIS
    One-click Windows installer for Android Write on PC.
    - Detects real Python 3.9+ (filters out Microsoft Store App Execution Alias stubs)
    - Creates .venv and installs requirements.txt (pynput, pystray, Pillow, qrcode)
    - Downloads standalone cloudflared.exe into .\bin\ (zero Admin / zero WinGet needed)
    - Optionally downloads standalone adb.exe (platform-tools) for USB mode
    - Optionally creates a Desktop shortcut and Windows Firewall rule
    - Runs server.py --self-test to verify everything works
#>
param(
    [switch]$InstallAdb,
    [switch]$CreateShortcut,
    [switch]$SetupFirewall,
    [switch]$NonInteractive
)

$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$VenvDir = Join-Path $RepoRoot ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
$BinDir = Join-Path $RepoRoot "bin"

Write-Host ""
Write-Host "=====================================================" -ForegroundColor Cyan
Write-Host "   Android Write on PC - Windows One-Click Setup" -ForegroundColor Cyan
Write-Host "=====================================================" -ForegroundColor Cyan
Write-Host "Folder: $RepoRoot" -ForegroundColor DarkGray
Write-Host ""

function Test-RealPython {
    param([string]$ExePath, [string[]]$ArgsPrefix = @())
    if (-not $ExePath) { return $null }
    try {
        $checkArgs = $ArgsPrefix + @("-c", "import sys; assert sys.version_info >= (3, 9); print(sys.executable)")
        $out = & $ExePath @checkArgs 2>$null
        if ($LASTEXITCODE -eq 0 -and $out) {
            $resolved = ($out | Select-Object -Last 1).Trim()
            if ($resolved -and (Test-Path $resolved)) {
                return $resolved
            }
        }
    } catch { }
    return $null
}

function Find-SystemPython {
    # 1. Python launcher (works even when "Add to PATH" was unchecked)
    $pyCmd = Get-Command py -ErrorAction SilentlyContinue
    if ($pyCmd) {
        $found = Test-RealPython -ExePath $pyCmd.Source -ArgsPrefix @("-3")
        if ($found) { return $found }
    }

    # 2. python on PATH (skip Microsoft Store WindowsApps stub alias)
    $pythonCmd = Get-Command python -ErrorAction SilentlyContinue
    if ($pythonCmd -and ($pythonCmd.Source -notmatch "WindowsApps")) {
        $found = Test-RealPython -ExePath $pythonCmd.Source
        if ($found) { return $found }
    }

    # 3. Standard per-user and system Python install directories
    $searchGlobs = @(
        "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe",
        "$env:ProgramFiles\Python3*\python.exe",
        "${env:ProgramFiles(x86)}\Python3*\python.exe"
    )
    foreach ($glob in $searchGlobs) {
        $hits = Get-ChildItem -Path $glob -ErrorAction SilentlyContinue | Sort-Object FullName -Descending
        foreach ($hit in $hits) {
            $found = Test-RealPython -ExePath $hit.FullName
            if ($found) { return $found }
        }
    }
    return $null
}

# Step 1: Locate real Python 3.9+
Write-Host "[1/5] Checking Python 3.9+..." -ForegroundColor Yellow
$SysPython = Find-SystemPython
if (-not $SysPython) {
    Write-Host "  Real Python 3.9+ was not found on this PC." -ForegroundColor Red
    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if ($winget -and -not $NonInteractive) {
        $ans = Read-Host "  Install Python 3.12 automatically via winget? [Y/n]"
        if ($ans -eq "" -or $ans -match "^[Yy]") {
            & winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
            $SysPython = Find-SystemPython
        }
    }
    if (-not $SysPython) {
        Write-Host ""
        Write-Host "  Please install Python 3.12 from https://www.python.org/downloads/windows/" -ForegroundColor Yellow
        Write-Host "  IMPORTANT: Check 'Add python.exe to PATH' during setup, then re-run install_windows.bat." -ForegroundColor Yellow
        exit 1
    }
}
$PyVer = & $SysPython --version 2>&1
Write-Host "  [OK] Using $PyVer ($SysPython)" -ForegroundColor Green

# Step 2: Create .venv & install requirements.txt
Write-Host ""
Write-Host "[2/5] Setting up virtual environment & Python packages..." -ForegroundColor Yellow
if (-not (Test-Path $VenvPython)) {
    & $SysPython -m venv $VenvDir
    if ($LASTEXITCODE -ne 0) { throw "Failed to create virtual environment." }
}
& $VenvPython -m pip install --quiet --upgrade pip
& $VenvPython -m pip install --quiet -r (Join-Path $RepoRoot "requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "Failed to install Python dependencies from requirements.txt." }
Write-Host "  [OK] Installed pynput, pystray, Pillow, and qrcode." -ForegroundColor Green

# Step 3: Check or auto-download standalone cloudflared.exe (zero Admin / zero WinGet needed)
Write-Host ""
Write-Host "[3/5] Checking Cloudflare Tunnel (cloudflared.exe)..." -ForegroundColor Yellow
$CfExe = $null
$cfCandidates = @(
    (Join-Path $BinDir "cloudflared.exe"),
    (Join-Path $RepoRoot "cloudflared.exe"),
    "$env:ProgramFiles\cloudflared\cloudflared.exe",
    "${env:ProgramFiles(x86)}\cloudflared\cloudflared.exe",
    "$env:LOCALAPPDATA\Microsoft\WinGet\Links\cloudflared.exe"
)
foreach ($c in $cfCandidates) {
    if ($c -and (Test-Path $c)) { $CfExe = $c; break }
}
if (-not $CfExe) {
    $cfOnPath = Get-Command cloudflared -ErrorAction SilentlyContinue
    if ($cfOnPath) { $CfExe = $cfOnPath.Source }
}

if (-not $CfExe) {
    New-Item -ItemType Directory -Force -Path $BinDir | Out-Null
    $arch = if ([Environment]::Is64BitOperatingSystem) { "amd64" } else { "386" }
    $cfUrl = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-$arch.exe"
    $cfDest = Join-Path $BinDir "cloudflared.exe"
    Write-Host "  Downloading standalone cloudflared ($arch) from official Cloudflare GitHub release..." -ForegroundColor DarkCyan
    try {
        Invoke-WebRequest -Uri $cfUrl -OutFile $cfDest -UseBasicParsing
        if (Test-Path $cfDest) {
            $CfExe = $cfDest
            Write-Host "  [OK] Saved to $cfDest" -ForegroundColor Green
        }
    } catch {
        Write-Host "  [WARN] Could not download cloudflared.exe ($($_.Exception.Message))." -ForegroundColor Yellow
        Write-Host "         Local Wi-Fi and USB modes will still work normally." -ForegroundColor DarkGray
    }
} else {
    Write-Host "  [OK] Found $CfExe" -ForegroundColor Green
}

# Step 4: Optional standalone adb.exe (Android Platform-Tools)
Write-Host ""
Write-Host "[4/5] Optional tools & shortcuts..." -ForegroundColor Yellow
if ($InstallAdb) {
    $adbDest = Join-Path $BinDir "platform-tools\adb.exe"
    if (-not (Test-Path $adbDest)) {
        New-Item -ItemType Directory -Force -Path $BinDir | Out-Null
        $zipPath = Join-Path $env:TEMP "awopc-platform-tools.zip"
        Write-Host "  Downloading official Android platform-tools (adb.exe)..." -ForegroundColor DarkCyan
        Invoke-WebRequest -Uri "https://dl.google.com/android/repository/platform-tools-latest-windows.zip" -OutFile $zipPath -UseBasicParsing
        Expand-Archive -Path $zipPath -DestinationPath $BinDir -Force
        Remove-Item $zipPath -Force -ErrorAction SilentlyContinue
        Write-Host "  [OK] Installed $adbDest" -ForegroundColor Green
    } else {
        Write-Host "  [OK] adb.exe already present at $adbDest" -ForegroundColor Green
    }
}

$wantShortcut = $CreateShortcut.IsPresent
if (-not $NonInteractive -and -not $wantShortcut) {
    $ans = Read-Host "  Create a Desktop shortcut 'Keyboard Bridge (QR Tunnel)'? [Y/n]"
    $wantShortcut = ($ans -eq "" -or $ans -match "^[Yy]")
}
if ($wantShortcut) {
    try {
        $desktop = [Environment]::GetFolderPath("Desktop")
        $lnkPath = Join-Path $desktop "Keyboard Bridge (QR Tunnel).lnk"
        $wsh = New-Object -ComObject WScript.Shell
        $sc = $wsh.CreateShortcut($lnkPath)
        $sc.TargetPath = Join-Path $RepoRoot "start_tunnel_headless.bat"
        $sc.WorkingDirectory = $RepoRoot
        $sc.Description = "Launch Android Write on PC (Headless + Cloudflare QR Tunnel)"
        $sc.Save()
        Write-Host "  [OK] Created Desktop shortcut: $lnkPath" -ForegroundColor Green
    } catch {
        Write-Host "  [WARN] Could not create Desktop shortcut: $($_.Exception.Message)" -ForegroundColor Yellow
    }
}

$wantFw = $SetupFirewall.IsPresent
if (-not $NonInteractive -and -not $wantFw) {
    $ans = Read-Host "  Add local Wi-Fi Windows Firewall rule for port 8000? (Not needed for Cloudflare Tunnel) [y/N]"
    $wantFw = ($ans -match "^[Yy]")
}
if ($wantFw) {
    $fwBat = Join-Path $RepoRoot "setup_firewall.bat"
    Start-Process -FilePath $fwBat -Wait
}

# Step 5: Built-in self-test
Write-Host ""
Write-Host "[5/5] Running quick self-test..." -ForegroundColor Yellow
& $VenvPython (Join-Path $RepoRoot "server.py") --self-test
if ($LASTEXITCODE -ne 0) { throw "Self-test failed." }

Write-Host ""
Write-Host "=====================================================" -ForegroundColor Green
Write-Host "   READY! Setup Complete." -ForegroundColor Green
Write-Host "=====================================================" -ForegroundColor Green
Write-Host "  1. Double-click  start_tunnel_headless.bat  (Recommended: works on 4G/5G & any Wi-Fi)"
Write-Host "  2. Scan the QR code with your Android camera to open Edge"
Write-Host "  3. Double-click  stop.bat  anytime to shut down cleanly"
Write-Host ""
