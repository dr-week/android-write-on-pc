# Android Write on PC

Turn **Microsoft Edge on Android** (voice-to-text, Gboard/SwiftKey swipe, or clipboard paste) into a thumb-friendly remote controller that types **anywhere on Windows** (Chrome, Word, Notepad, IDEs) with realistic human keystroke cadence.

---

## Highlights

### 1. Zero-Headache Phone Pairing
- **Auto-IP + Stealth Tray QR Code:** Right-click the Windows tray icon → **`Show QR Code`** → scan with your Android camera. Detects your active LAN IP on every launch and **auto-closes the QR popup** the instant your phone connects (or on a single click).
- **Fixed `.local` Bookmark (mDNS):** Save `http://<your-pc-name>.local:8000` once in Edge (shown in the QR window and top corner of the mobile UI) and pin it via Edge's **"Add to phone"** menu so it launches full-screen like a native app.
- **USB Cable Fallback (`adb reverse`):** Double-click `start_usb_adb.bat` and open `http://localhost:8000` in Android Edge when strict guest/office Wi-Fi isolates devices.

### 2. Thumb-Friendly Android Edge Controller
- **Live Connection Pill:** Top status pill (`Connected` in blue, `Connected · Typing` in orange, `Disconnected` in red) pings the PC every 3 seconds (and immediately on returning from another Android app).
- **One-Thumb Layout:** Large top `<textarea>` followed by three oversized buttons: **`Send to Queue`**, **`Pause / Resume`**, and **`Clear`**.
- **Plain Speed Presets:** One-tap toggles for **`Very Slow`** (reading/switching apps, 38 WPM), **`Human`** (steady natural pace, 65 WPM), and **`Quick`** (105 WPM), plus a collapsible custom WPM slider.
- **1-Line Live Queue Strip:** Shows the exact sentence currently being typed on Windows and how many characters remain—no need to glance at your PC screen.

### 3. Real-World Failure Guards
- **Windows Stealth Tray (`tray_qr.py`):** Minimal 4-item right-click menu (`Show QR Code`, `Pause / Resume`, `Emergency Clear`, `Exit`). Drag the icon inside Windows' hidden tray overflow (`^`) so nothing shows on your taskbar.
- **3-Second Focus Delay + Global Panic Hotkeys:** Default `3s Focus Delay` prevents accidental typing outside Chrome, backed by silent Windows hotkeys (`Ctrl+Alt+P` to pause/resume, `Ctrl+Alt+X` to clear).
- **Double-Tap Duplicate Protection:** Immediately clears the phone box on send, locks the Send button for 1 second, and deduplicates identical back-to-back payloads on the server.
- **Dirty-Text Cleaner:** Automatically converts curly quotes (`“` `”` `‘` `’`), em/en-dashes (`—` `–`), ellipses (`…`), bullets, and non-breaking spaces to clean physical keyboard characters, strips unsupported emojis, and maps line breaks cleanly to the `Enter` key.
- **Screen-Off Safe:** Entire paragraphs transfer to the Windows-side queue in milliseconds via stateless HTTP `POST`—lock your phone or switch apps freely while Windows finishes typing.

---

## Quick Start (Windows)

### 1. Install Dependencies & Firewall Rule (One-Time)

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

Double-click **`setup_firewall.bat`** once to allow inbound TCP port `8000` in Windows Defender Firewall across Private and Public networks.

### 2. Launch Headless

Double-click **`start_headless.bat`** (runs via `pythonw.exe` with zero console window or `Alt+Tab` entry):

1. Click the Windows taskbar overflow arrow (`^`), right-click the **Keyboard Bridge** icon → **`Show QR Code`** (and drag the icon inside `^` so it stays tucked away).
2. Scan the QR code with your Android camera to open Edge (the QR popup closes automatically as soon as Edge loads).
3. In Android Edge, tap the menu (**`⋯`**) → **`Add to phone`** to pin the full-screen controller to your home screen.

---

## Pre-Flight Check & Test Routine

1. **Verify Headless Startup & Tray Stealth** *(Before screen share)*
   - Launch `start_headless.bat` and drag the tray icon into the hidden taskbar overflow (`^`).
   - *Pass check:* No console window on the taskbar or in `Alt+Tab`; icon stays hidden inside `^`.

2. **Test Pairing & App-Switching Resilience** *(Android Edge)*
   - Scan the QR code (or open your `.local` home-screen shortcut), confirm the top pill reads **`Connected`**, switch to another phone app for 15 seconds, then switch back.
   - *Pass check:* Status pill reconnects automatically within ≤3 seconds without refreshing the page.

3. **Dirty-Text Stress Test in Notepad** *(2 min)*
   - Copy a multi-line paragraph with curly quotes (`“like this”`), an em-dash (`—`), emojis, and a blank line; paste into Edge and tap **`Send to Queue`** while focused in Windows Notepad.
   - *Pass check:* Every quote, dash, comma, and paragraph break types cleanly at your selected pace with zero dropped or mangled characters.

4. **Emergency Pause & Focus Recovery** *(1 min)*
   - Queue a long paragraph, wait for typing to begin, tap **`Pause / Resume`** on your phone (and test `Ctrl+Alt+P` on Windows), click back into your target text box, and resume.
   - *Pass check:* Typing freezes within ~25 ms on both triggers and resumes from the exact next character without duplicating or skipping words.

---

## CLI Options (`server.py`)

| Flag | Default | Description |
| :--- | :--- | :--- |
| `--host` | `0.0.0.0` | Bind interface (`0.0.0.0` for Wi-Fi + USB, `127.0.0.1` for USB-only) |
| `--port` | `8000` | HTTP port |
| `--wpm` | `65` | Initial typing speed in words per minute |
| `--pin` | *(none)* | Optional PIN (automatically embedded into the Tray QR code) |
| `--show-qr` | `False` | Pop up the auto-closing QR window immediately on startup |
| `--no-tray` | `False` | Run 100% icon-free (rely solely on bookmark + hotkeys) |
| `--no-hotkeys` | `False` | Disable global Windows hotkeys |
| `--pause-hotkey` | `<ctrl>+<alt>+p` | Global hotkey to toggle Pause / Resume |
| `--clear-hotkey` | `<ctrl>+<alt>+x` | Global hotkey for Emergency Clear |
| `--dry-run` | `False` | Capture keystrokes in memory without OS injection (for testing) |

---

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```
