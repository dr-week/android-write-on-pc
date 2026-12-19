# Android Write on PC

Use **Microsoft Edge on Android** (including voice-to-text, Gboard/SwiftKey swipe, or clipboard paste) as a remote keyboard controller that types **anywhere on Windows** (Chrome, Word, Notepad, IDEs) with realistic human keystroke cadence.

Built with Python's standard `ThreadingHTTPServer` + [`pynput`](https://pypi.org/project/pynput/) (only **1 dependency**), combining the human-cadence typing model from [`pc-style/typesim`](https://github.com/pc-style/typesim) with a stateless mobile HTTP architecture inspired by [`MarmadileManteater/SimpleRemoteKeyboardAndMouse`](https://github.com/MarmadileManteater/SimpleRemoteKeyboardAndMouse).

---

## Key Features

- **OS-Level Hardware-Equivalent Keystrokes:** Uses `pynput` to emit native Windows keyboard events directly into whichever window currently has cursor focus (`isTrusted: true` in Chrome and desktop apps).
- **Realistic Human Cadence:**
  - Live WPM slider (`25–220 WPM` + `45 Slow`, `65 Natural`, `95 Fast`, and `Burst` presets).
  - Randomized inter-key flight times, uppercase/symbol shift timing, word-boundary micro-rhythm, and natural thinking pauses at commas/clauses, sentence endings (`.` `!` `?`—smartly skipping decimals like `3.14`), and paragraph breaks.
  - Optional subtle QWERTY-neighbor typos (`2%`) with automatic backspace corrections.
- **Zero WebSockets (App-Switch Safe):** Uses stateless HTTP `POST` requests (`/type`, `/pause`, `/clear`, `/settings`, `/key`) and `localStorage` draft autosave so switching Android apps to copy text never drops your connection.
- **100% Headless Windows Mode:** Run silently via `pythonw.exe` (`start_headless.bat`) with zero visible windows on your PC screen and silent global hotkeys:
  - `Ctrl + Alt + P` — Pause / Resume typing
  - `Ctrl + Alt + X` — Stop immediately & clear queue
- **Focus-Loss Protection:** Optional **3-second Focus Delay** toggle on the mobile webpage so you have time to click into the target Chrome tab or Windows window before typing starts.
- **Wi-Fi or Zero-Network USB (`adb reverse`):** Works over local Wi-Fi or over a USB cable when router client isolation blocks phone-to-PC traffic.

---

## Quick Start (Windows)

### 1. Install Dependency

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

### 2. Start the Server

**Interactive console (shows your Wi-Fi IP address):**
```powershell
.venv\Scripts\python server.py
```

**100% Headless (no console window or taskbar entry):**
Double-click `start_headless.bat`, or run:
```powershell
start "" .venv\Scripts\pythonw.exe server.py
```

*(Optional)* Add a PIN when on shared Wi-Fi:
```powershell
.venv\Scripts\python server.py --pin 2468
```

### 3. Connect from Edge on Android

#### Option A: Same Wi-Fi Network
Open the Wi-Fi URL printed by `server.py` in Android Edge, e.g.:
```text
http://192.168.1.42:8000
```
*(If Windows Defender Firewall prompts on first run, allow Python on **Private networks**.)*

#### Option B: USB Cable via `adb reverse` (Bypasses Wi-Fi Isolation)
1. Plug your Android phone into your PC with USB Debugging enabled.
2. Double-click `start_usb_adb.bat` (or run `adb reverse tcp:8000 tcp:8000`).
3. Open **`http://localhost:8000`** in Edge on Android.
4. For USB-only security, you can bind the PC server solely to loopback:
   ```powershell
   .venv\Scripts\pythonw.exe server.py --host 127.0.0.1
   ```

---

## CLI Options (`server.py`)

| Flag | Default | Description |
| :--- | :--- | :--- |
| `--host` | `0.0.0.0` | Bind interface (`0.0.0.0` for Wi-Fi + USB, `127.0.0.1` for USB-only) |
| `--port` | `8000` | HTTP port |
| `--wpm` | `65` | Initial typing speed in words per minute |
| `--pin` | *(none)* | Optional PIN required by mobile UI & API endpoints |
| `--no-hotkeys` | `False` | Disable global Windows hotkeys |
| `--pause-hotkey` | `<ctrl>+<alt>+p` | Global hotkey to toggle Pause / Resume |
| `--clear-hotkey` | `<ctrl>+<alt>+x` | Global hotkey to immediately Stop & Clear queue |
| `--log-file` | *(none)* | Write logs to file (useful under `pythonw.exe`) |
| `--dry-run` | `False` | Run server without injecting OS keystrokes (for testing) |

---

## HTTP API Reference

All `POST` endpoints accept JSON (and `X-Auth-Pin` header if `--pin` is enabled):

- `GET /` — Mobile Edge controller UI (`static/index.html`)
- `GET /api/status` — Live queue, countdown, pause state, and WPM configuration
- `POST /type` — Enqueue text:
  ```json
  {
    "text": "Paragraph typed naturally into Chrome on Windows.",
    "wpm": 65,
    "countdown": 3.0,
    "punctuation_pauses": true,
    "typo_rate": 0.0,
    "append_newline": false
  }
  ```
- `POST /pause` — Toggle or explicitly set pause (`{"paused": true}`)
- `POST /clear` — Immediately abort active typing and clear queued jobs
- `POST /settings` — Live-update `wpm`, `punctuation_pauses`, or `typo_rate` mid-stream
- `POST /key` — Press a special key (`{"key": "backspace", "count": 1}`, `enter`, `tab`, `space`)

---

## Limitations of Software Keystroke Injection

Software-level injection (`pynput`) works across normal desktop apps and browsers, **except**:
- Windows Lock Screen (`Win + L`)
- UAC elevation prompts / elevated Administrator windows (unless Python itself is run as Administrator)
- Kernel-level anti-cheat environments

For those hardware-restricted contexts, use a Bluetooth HID Android app (such as `ShubhamJ010/ghost-hid`).

---

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```
