# Android Write on PC

Use **Microsoft Edge on Android** (zero Android app install required) as a thumb-friendly remote keyboard controller that types **anywhere on Windows** (Chrome, Word, Notepad, IDEs) with realistic human keystroke cadence.

- **Edge as Your Native Mobile UI:** Open the pairing link in Android Edge, tap **`⋯` → `Add to phone`** to pin a full-screen shortcut on your home screen, and use your regular Android keyboard's built-in **microphone button** for voice-to-text or standard copy-paste.
- **Zero Background Disconnects:** Stateless HTTP `POST` transfers whole paragraphs into a Windows-side queue in milliseconds—switch apps or lock your phone freely while Windows finishes typing.

---

## Zero-App Connection Options (No Manual IP Typing)

| Method | How to Launch on Windows | Works Across Different Networks (4G/5G)? | Bypasses Firewall & Router Blocks? | Best For |
| :--- | :--- | :---: | :---: | :--- |
| **Cloudflare Quick Tunnel + Tray QR** *(Most Reliable)* | Double-click **`start_tunnel_headless.bat`** (`server.py --tunnel --show-qr`) | **Yes** (phone on 4G/5G, PC on Wi-Fi) | **Yes** (outbound HTTPS `trycloudflare.com`, binds `127.0.0.1`) | Zero network/firewall setup anywhere (auto-protected by 4-digit PIN) |
| **Local Wi-Fi + Tray QR / `.local`** | Double-click **`start_headless.bat`** (right-click tray → `Show QR Code`) | No (same Wi-Fi / hotspot) | Needs 1-time `setup_firewall.bat` | Daily home Wi-Fi (`http://<pc>.local:8000` fixed bookmark) |
| **USB Cable (`adb reverse`)** | Double-click **`start_usb_adb.bat`** → open `http://localhost:8000` in Edge | N/A (wired USB) | **Yes** (loopback tunnel) | 100% wired reliability with USB Debugging |

---

## Quick Start (Windows — One-Click Setup)

### 1. Double-Click **`install_windows.bat`** (One-Time)

This automatically:
1. Detects real **Python 3.9+** (ignoring Microsoft Store stubs) and offers to install Python 3.12 via `winget` if missing.
2. Creates `.venv` and installs `pynput`, `pystray`, `Pillow`, and `qrcode`.
3. Downloads standalone **`cloudflared.exe`** directly into `.\bin\` (zero Admin UAC / zero WinGet / zero Cloudflare account needed).
4. Optionally creates a **Desktop shortcut** (`Keyboard Bridge (QR Tunnel)`) and adds the **Windows Firewall rule** for local Wi-Fi mode.
5. Runs `server.py --self-test` to verify everything works before you launch.

*(Skipping straight to `start_tunnel_headless.bat`, `start_headless.bat`, or `start_usb_adb.bat` on a fresh PC also auto-launches `install_windows.bat` for you!)*

### 2. Launch Headless & Scan QR

- **Cloudflare Quick Tunnel Mode (Works on 4G/5G & Isolated Wi-Fi):**
  Double-click **`start_tunnel_headless.bat`**.
  - `server.py` binds locally to `127.0.0.1:8000` (zero Windows Firewall prompt), starts `cloudflared tunnel --url http://127.0.0.1:8000` silently in the background, generates a random **4-digit security PIN**, and pops up the QR code (`https://<random>.trycloudflare.com/?pin=XXXX`).
  - Double-clicking `start_tunnel_headless.bat` again while it's already running simply **re-opens the QR popup** (no duplicate background processes!).
  - Scan with your Android camera → opens directly in Edge, unlocks with the PIN automatically, and **auto-closes the QR window on your PC** before screen sharing starts.

- **Local Wi-Fi Mode:**
  Double-click **`start_headless.bat`**, click the Windows taskbar overflow arrow (`^`), right-click **Keyboard Bridge** → **`Show QR Code`**, and scan.

- **USB Cable Mode:**
  Double-click **`start_usb_adb.bat`** (auto-discovers or downloads Google `adb.exe`, starts the headless server, and runs `adb reverse tcp:8000 tcp:8000`).

- **Clean Shutdown Anytime:**
  Double-click **`stop.bat`** (gracefully stops the HTTP server, tray icon, global hotkeys, and `cloudflared.exe`).

---

## User-Friendly Polish & Failure Guards

- **Live Connection Pill:** Status dot at the top of Android Edge (`Connected` in blue, `Connected · Typing` in orange, `Disconnected` in red) pings the PC every 3 seconds (and immediately on returning to Edge).
- **One-Thumb Layout:** Large top text box followed by three oversized buttons: **`Send to Queue`**, **`Pause / Resume`**, and **`Clear`**.
- **Plain Speed Toggles:** **`Very Slow`** (38 WPM, reading/switching apps), **`Human`** (65 WPM, steady natural pace), and **`Quick`** (105 WPM), plus a collapsible custom WPM slider.
- **1-Line Live Queue Strip:** Shows the active sentence being typed on Windows and remaining character count so you never need to glance at your PC screen.
- **Windows Stealth Tray (`tray_qr.py`):** Minimal 4-option right-click menu (`Show QR Code`, `Pause / Resume`, `Emergency Clear`, `Exit`). Drag the icon inside Windows' hidden `^` tray overflow.
- **3s Focus Delay & Panic Hotkeys:** Default 3-second start delay plus silent global hotkeys (`Ctrl+Alt+P` to pause/resume, `Ctrl+Alt+X` to clear).
- **Double-Tap Duplicate Guard:** Clears the phone text box immediately on send, locks the Send button for 1 second, and deduplicates identical back-to-back payloads on the server.
- **Smart Dirty-Text Cleaner:** Converts curly quotes (`“` `”` `‘` `’`), em/en-dashes (`—` `–`), ellipses (`…`), bullets, accented letters, and non-breaking spaces to clean keyboard characters, strips unsupported emojis, and maps line breaks cleanly to `Enter`.

---

## Pre-Flight Check & Test Routine

1. **Verify Headless Startup & Tray Stealth** *(Before screen share)*
   - Launch `start_tunnel_headless.bat` (or `start_headless.bat`) and drag the tray icon into the hidden taskbar overflow (`^`).
   - *Verification:* No console window appears on the taskbar or in `Alt+Tab`, and the icon stays hidden unless you click `^`.

2. **Test Pairing & App-Switching Resilience** *(Android Edge)*
   - Scan the QR code in Android Edge, verify the status pill shows **`Connected`**, switch to another phone app for 15 seconds, then switch back.
   - *Verification:* The QR window auto-closed on your PC upon scan, and Edge's status pill reconnects automatically within 3 seconds without a page refresh.

3. **Run a Dirty-Text Stress Test in Notepad** *(2 min)*
   - Copy a multi-line paragraph with curly quotes, an em-dash, emojis, and a blank line from another phone app, paste into Edge, and tap **`Send to Queue`** while focused in Windows Notepad.
   - *Verification:* Every line break, comma, dash, and quote types cleanly at your chosen pace with natural pauses and zero skipped characters.

4. **Test Emergency Pause & Focus Recovery** *(1 min)*
   - Queue a long paragraph, wait for typing to start in Chrome, tap **`Pause / Resume`** on your phone (and separately test `Ctrl+Alt+P` on Windows), click back into the target box, and tap Resume.
   - *Verification:* Typing freezes immediately on both triggers and resumes from the exact next character without duplicating or losing words.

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
| `--no-tray` | `False` | Disable Windows system tray icon |
| `--no-hotkeys` | `False` | Disable global Windows hotkeys (`Ctrl+Alt+P`, `Ctrl+Alt+X`) |
| `--dry-run` | `False` | Capture keystrokes in memory without OS injection (for testing) |

---

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```
