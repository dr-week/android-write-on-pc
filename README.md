# Android Write on PC

Type **anywhere on Windows** (Chrome, Word, Notepad, VS Code) straight from **Microsoft Edge on Android** — with **zero Android app install**, realistic human typing cadence, voice-to-text (via your phone keyboard mic), copy-paste, and a QR code that works even when your phone is on 4G/5G mobile data.

---

## Easiest Install: Single `.exe` App *(Recommended — 1 File)*

No Python, no `.venv`, no `.bat` files, no `stop.bat`!

1. Open **[GitHub Releases](https://github.com/dr-week/android-write-on-pc/releases)** and download **`KeyboardBridge.exe`** (includes built-in Cloudflare HTTPS Tunnel).
2. **Open:** Double-click **`KeyboardBridge.exe`** → a QR code pops up automatically (if SmartScreen shows *"Windows protected your PC"*, click **`More info` → `Run anyway`**).
3. **Connect:** Scan the QR code with your Android camera → opens directly in **Microsoft Edge** (works over 4G/5G & any Wi-Fi).
4. **Close:** Right-click the **Keyboard Bridge** icon inside the Windows `^` tray overflow → **`Exit`**.

*(Double-clicking `KeyboardBridge.exe` again while it's running simply re-opens the QR code popup. Pass `--no-tunnel` if you want local Wi-Fi-only mode.)*

---

## Alternative: Run from Source / `.bat` Scripts

### Step 1 — Get the Project on Windows

**Option A: Download ZIP (No Git needed)**
1. Open [github.com/dr-week/android-write-on-pc](https://github.com/dr-week/android-write-on-pc).
2. Click the green **`<> Code`** button → **`Download ZIP`**.
3. Right-click the downloaded ZIP → **`Extract All...`** (extract to a normal folder like `Desktop\android-write-on-pc`).

**Option B: Git Clone**
```powershell
git clone https://github.com/dr-week/android-write-on-pc.git
cd android-write-on-pc
```

### Step 2 — Run the One-Click Installer

1. Double-click **`install_windows.bat`**.
2. Wait ~30 seconds — it automatically:
   - Finds real **Python 3.9+** (skips Microsoft Store stubs, and offers to install Python 3.12 via `winget` if missing).
   - Creates `.venv` and installs `pynput`, `pystray`, `Pillow`, and `qrcode`.
   - Downloads standalone **`cloudflared.exe`** into `.\bin\` (no Admin UAC, no WinGet, no Cloudflare account needed).
   - Optionally creates a **Desktop shortcut** (`Keyboard Bridge (QR Tunnel)`) and adds the Windows Firewall rule (only needed for local Wi-Fi mode).
   - Runs a quick self-test (`server.py --self-test`) to confirm everything is ready.

> **SmartScreen popup?** If Windows shows *"Windows protected your PC"*, click **`More info` → `Run anyway`**.

### Step 3 — Start & Pair Your Android Phone (Zero Android App)

1. Double-click **`start_tunnel_headless.bat`** *(recommended — works on 4G/5G & any Wi-Fi)*.
   - A QR code window pops up automatically (runs silently via `pythonw.exe` with no console window).
   - Double-clicking `start_tunnel_headless.bat` again while it's running simply **re-opens the QR code**.
2. Point your **Android camera** at the QR code and tap the link to open it in **Microsoft Edge**.
   - It unlocks automatically with your session's **4-digit PIN**, and the QR window on your PC **closes itself** as soon as your phone connects.
3. *(Optional)* In Android Edge, tap **`⋯` → `Add to phone`** to pin a full-screen shortcut on your home screen.

### Step 4 — Stop Anytime

Double-click **`stop.bat`** (or right-click the **Keyboard Bridge** icon inside the Windows `^` tray overflow → **`Exit`**). This cleanly stops the server, tray icon, global hotkeys, and `cloudflared.exe`.

---

## Which Launcher Should I Use?

| Script | Mode | Works on 4G/5G Mobile Data? | Needs Firewall Rule? | Notes |
| :--- | :--- | :---: | :---: | :--- |
| **`start_tunnel_headless.bat`** *(Recommended)* | Cloudflare Quick Tunnel + QR | **Yes** | **No** (binds `127.0.0.1`) | Auto 4-digit PIN, bypasses router/firewall blocks |
| **`start_headless.bat`** | Local Wi-Fi + QR / `.local` | No (same Wi-Fi / hotspot) | Yes (run **`setup_firewall.bat`** once) | Fixed bookmark: `http://<pc-name>.local:8000` |
| **`start_usb_adb.bat`** | Wired USB (`adb reverse`) | N/A (USB cable) | **No** | Auto-downloads `adb.exe` & opens `http://localhost:8000` |
| **`stop.bat`** | Clean shutdown | — | — | Stops `pythonw.exe`, tray icon, & `cloudflared.exe` |

---

## Features & Controls

### Android Edge Mobile UI
- **Live Connection Pill:** Blue (`Connected`), orange (`Connected · Typing` / `Paused` / `Starting 3.0s`), red (`Disconnected`). Pings every 3 seconds and reconnects immediately when you switch back from another app.
- **One-Thumb Layout:** Large top text box (tap for paste or Android keyboard mic dictation) + oversized **`Send to Queue`**, **`Pause / Resume`**, and **`Clear`** buttons.
- **Plain Speed Presets:** **`Very Slow`** (`38 WPM`), **`Human`** (`65 WPM`), and **`Quick`** (`105 WPM`), plus a custom WPM slider (`25–220 WPM`) in **`Quick PC Keys & Fine-Tune`**.
- **1-Line Live Queue Strip:** Displays the exact sentence currently being typed on Windows and remaining character count.
- **Chat App Support:** Toggle **`Shift+Enter Lines (Chat Apps)`** so newlines inside ChatGPT, Slack, Teams, or Discord don't submit early.

### Windows Stealth & Safety Guards
- **Hidden Tray Icon:** Right-click menu has 4 plain items: **`Show QR Code`**, **`Pause / Resume`**, **`Emergency Clear`**, and **`Exit`**. Drag it into Windows' `^` tray overflow.
- **Silent Global Hotkeys:** `Ctrl + Alt + P` (pause/resume) and `Ctrl + Alt + X` (emergency stop & clear).
- **3-Second Focus Delay:** Gives you time to click into Chrome/Word/Notepad after tapping Send.
- **Double-Tap Duplicate Guard:** Clears the phone text box on send, locks the Send button for 1 second, and deduplicates identical back-to-back requests server-side.
- **Smart Text Cleaner:** Converts curly quotes (`“` `”` `‘` `’`), em/en-dashes (`—` `–`), fractions (`½` → `1/2`), math symbols (`≠` → `!=`, `≤`, `≥`, `×`, `÷`, `→`), currency, accented/European letters (`ß`, `ø`, `ł`), and non-breaking spaces to clean keyboard characters; strips unsupported emojis; maps line breaks cleanly to `Enter`.
- **Screen-Off Safe:** Stateless HTTP `POST` transfers whole paragraphs to the Windows queue immediately — lock your phone or switch apps freely while Windows finishes typing.

---

## Troubleshooting

| Problem | Fix |
| :--- | :--- |
| **Nothing happens when double-clicking `start_*.bat`** | Check `logs\server.log` inside the repo folder, or re-run `install_windows.bat`. |
| **Phone can't connect in Local Wi-Fi mode** | Run **`setup_firewall.bat`** once, or switch to **`start_tunnel_headless.bat`** (works over 4G/5G and isolated Wi-Fi). |
| **Typing does nothing inside a window** | Windows blocks non-Admin apps from typing into Administrator windows (UIPI). Run Chrome/Notepad as a standard (non-Admin) user. |
| **Want to re-open the QR code** | Double-click `start_tunnel_headless.bat` again, or right-click the tray icon inside `^` → **`Show QR Code`**. |
| **USB mode says `device unauthorized`** | Unlock your phone, confirm **Developer Options → USB Debugging** is ON, and tap **Allow** on the prompt. |

---

## Pre-Flight Check & Test Routine

1. **Verify Headless Startup & Tray Stealth** — Launch `start_tunnel_headless.bat` and drag the icon into Windows' hidden `^` tray overflow. Confirm no console window appears on the taskbar or in `Alt+Tab`.
2. **Test Pairing & App Switching** — Scan the QR code in Android Edge, verify **`Connected`**, switch to another app for 15 seconds, and return. Confirm the QR window auto-closed and Edge reconnects within 3 seconds.
3. **Dirty-Text Stress Test in Notepad** — Copy a multi-line paragraph containing curly quotes, `—`, `½`, `≠`, `→`, emojis, and a blank line; paste into Edge and send to Notepad. Confirm clean spacing, quotes, symbols, and line breaks.
4. **Pause & Hotkey Recovery** — Start typing a long paragraph, hit **`Pause / Resume`** on your phone (and test `Ctrl+Alt+P` on Windows), refocus your target box, and resume from the exact next character.

---

## CLI Options (`server.py`)

| Flag | Default | Description |
| :--- | :--- | :--- |
| `--tunnel` | `False` | Start headless `cloudflared` Quick Tunnel (`trycloudflare.com` HTTPS) + auto 4-digit PIN |
| `--pin` | *(auto on `--tunnel`)* | Custom 4-digit PIN required by web UI & API (embedded into Tray QR code) |
| `--no-pin` | `False` | Disable automatic PIN generation when `--tunnel` is active |
| `--host` | `127.0.0.1` (`--tunnel`) / `0.0.0.0` | Bind address (`127.0.0.1` avoids Windows Firewall prompts in tunnel/USB mode) |
| `--port` | `8000` | Local HTTP port |
| `--wpm` | `65` | Initial typing speed in words per minute |
| `--show-qr` | `False` | Pop up the auto-closing QR code window immediately on launch |
| `--replace` | `False` | Replace any already-running instance on the same port |
| `--no-tray` | `False` | Disable Windows system tray icon |
| `--no-hotkeys` | `False` | Disable global Windows hotkeys (`Ctrl+Alt+P`, `Ctrl+Alt+X`) |
| `--self-test` | `False` | Run fast built-in verification check and exit |
| `--dry-run` | `False` | Capture keystrokes in memory without OS injection (for testing) |

---

## Control via MCP (Claude Desktop / Cursor / VS Code / Antigravity)

The repo includes a zero-dependency **Model Context Protocol (MCP)** stdio server ([`mcp_server.py`](mcp_server.py)) that lets AI agents control typing, speed, pause/resume, clear, special keys, status, and the QR code popup directly.

**Available MCP Tools:**
- `get_status` — Live state (`idle` / `countdown` / `typing` / `paused`), WPM, remaining chars, and sentence preview
- `type_text` — Queue text with human cadence (`text`, `wpm`, `countdown`, `punctuation_pauses`, `typo_rate`, `clean_text`, `shift_enter_newlines`, `append_newline`)
- `pause_or_resume` — Pause, resume, or toggle typing
- `clear_queue` — Abort typing and clear all queued jobs
- `update_settings` — Live-adjust typing cadence mid-stream
- `press_key` — Send special keys (`backspace`, `enter`, `tab`, `space`, `esc`, arrows, etc.)
- `show_qr_code` — Pop open the local PC QR pairing window

**Example MCP Client Config (`claude_desktop_config.json` / `.cursor/mcp.json` / MCP settings):**

```json
{
  "mcpServers": {
    "android-write-on-pc": {
      "command": "C:\\path\\to\\android-write-on-pc\\.venv\\Scripts\\python.exe",
      "args": [
        "C:\\path\\to\\android-write-on-pc\\mcp_server.py",
        "--url",
        "http://127.0.0.1:8000"
      ]
    }
  }
}
```
*(If using `--tunnel` or `--pin`, add `"--pin", "1234"` to `args` or set `AWOPC_PIN` in `env`.)*

---

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```
