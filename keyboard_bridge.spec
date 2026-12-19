# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for single-file windowed Windows executable: KeyboardBridge.exe."""

from pathlib import Path

ROOT = Path(SPECPATH).resolve()

datas = [
    (str(ROOT / "static"), "static"),
]

# Bundle standalone cloudflared.exe if present (downloaded automatically in CI)
cf_bin = ROOT / "bin" / "cloudflared.exe"
if cf_bin.is_file():
    datas.append((str(cf_bin), "bin"))

icon_file = ROOT / "build" / "icon.ico"
icon_arg = str(icon_file) if icon_file.is_file() else None

hiddenimports = [
    "pynput.keyboard._win32",
    "pynput.mouse._win32",
    "pystray._win32",
    "PIL._tkinter_finder",
]

a = Analysis(
    [str(ROOT / "server.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "numpy", "scipy", "matplotlib"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="KeyboardBridge",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,  # Avoid false-positive antivirus warnings on UPX-packed binaries
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,  # 100% headless: no black console window or taskbar entry
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=icon_arg,
)
