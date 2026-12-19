"""Windows Stealth System Tray & Auto-Closing QR Code Popup.

Provides:
1. Minimal 4-option right-click tray menu via `pystray`:
   - Show QR Code
   - Pause / Resume
   - Emergency Clear
   - Exit
   Icon automatically stays in sync when paused via phone UI or Ctrl+Alt+P.
2. Auto-closing borderless QR code popup on a SINGLE dedicated Tkinter thread
   (prevents Windows Tcl/Tk multi-thread crashes when re-opening the QR window),
   with High-DPI awareness for crisp rendering on 125%/150%/200% laptop displays.
"""

from __future__ import annotations

import ctypes
import logging
import queue
import socket
import sys
import threading
from urllib.parse import quote
import webbrowser
from typing import Callable, Optional

logger = logging.getLogger("android_write_on_pc")


def detect_primary_lan_ip() -> str:
    """Detect the active outbound LAN IPv4 address on every call (handles Wi-Fi changes)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("10.255.255.255", 1))
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass

    try:
        _, _, addrs = socket.gethostbyname_ex(socket.gethostname())
        for addr in addrs:
            if addr and not addr.startswith("127."):
                return addr
    except OSError:
        pass

    return "127.0.0.1"


def get_mdns_hostname() -> str:
    """Return clean `<hostname>.local` mDNS address for one-tap daily bookmarking."""
    raw = socket.gethostname().strip()
    if not raw:
        return "mypc.local"
    base = raw.split(".")[0]
    return f"{base.lower()}.local"


def build_pairing_url(
    port: int,
    pin: Optional[str] = None,
    ip: Optional[str] = None,
    base_url: Optional[str] = None,
) -> str:
    """Construct the phone pairing URL (Cloudflare HTTPS tunnel or local LAN IP + URL-encoded PIN)."""
    if base_url:
        base = base_url.rstrip("/")
    else:
        host_ip = ip or detect_primary_lan_ip()
        base = f"http://{host_ip}:{port}"
    if pin:
        return f"{base}/?pin={quote(pin, safe='')}"
    return base


def build_qr_matrix(data: str) -> list[list[bool]]:
    """Generate a boolean 2D QR code matrix (True = dark module)."""
    import qrcode

    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=1,
        border=2,
    )
    qr.add_data(data)
    qr.make(fit=True)
    return qr.get_matrix()


def build_qr_svg(data: str, module_px: int = 8) -> str:
    """Render a crisp standalone SVG QR code string (zero external image deps needed)."""
    matrix = build_qr_matrix(data)
    size = len(matrix) * module_px
    rects: list[str] = []
    for r, row in enumerate(matrix):
        for c, cell in enumerate(row):
            if cell:
                rects.append(
                    f'<rect x="{c * module_px}" y="{r * module_px}" '
                    f'width="{module_px}" height="{module_px}" fill="#0b0f19"/>'
                )
    body = "".join(rects)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" '
        f'width="{size}" height="{size}" shape-rendering="crispEdges">'
        f'<rect width="{size}" height="{size}" fill="#ffffff" rx="10"/>'
        f"{body}</svg>"
    )


def build_tray_icon_image(paused: bool = False):
    """Create a subtle, neutral 64x64 monochrome-style tray icon via Pillow."""
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    bg = (245, 158, 11, 235) if paused else (30, 41, 59, 235)
    fg = (15, 23, 42, 255) if paused else (226, 232, 240, 255)
    draw.rounded_rectangle(
        (6, 12, 58, 52), radius=9, fill=bg, outline=(100, 116, 139, 220), width=2
    )

    for row_y in (22, 31):
        for col_x in (15, 25, 35, 45):
            draw.rectangle((col_x, row_y, col_x + 5, row_y + 5), fill=fg)
    draw.rectangle((20, 41, 44, 45), fill=fg)
    return img


def _enable_windows_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


class QRPopupController:
    """Single-thread Tkinter QR code popup controller (safe to re-open endlessly on Windows)."""

    def __init__(
        self,
        *,
        port: int,
        pin: Optional[str],
        get_pair_epoch: Callable[[], int],
        get_tunnel_url: Optional[Callable[[], Optional[str]]] = None,
        get_tunnel_error: Optional[Callable[[], Optional[str]]] = None,
        fallback_host: str = "127.0.0.1",
    ) -> None:
        self._port = port
        self._pin = pin
        self._get_pair_epoch = get_pair_epoch
        self._get_tunnel_url = get_tunnel_url or (lambda: None)
        self._get_tunnel_error = get_tunnel_error or (lambda: None)
        self._fallback_host = (
            "127.0.0.1" if fallback_host in ("0.0.0.0", "", "::") else fallback_host
        )
        self._cmd_queue: queue.Queue[str] = queue.Queue()
        self._lock = threading.Lock()
        self._ui_thread: Optional[threading.Thread] = None
        self._tk_failed = False

    def show(self) -> None:
        if self._tk_failed:
            self._open_browser_fallback()
            return
        with self._lock:
            if self._ui_thread is None or not self._ui_thread.is_alive():
                self._ui_thread = threading.Thread(
                    target=self._run_tk_owner_thread,
                    name="qr-tk-owner",
                    daemon=True,
                )
                self._ui_thread.start()
        self._cmd_queue.put("SHOW")

    def close(self) -> None:
        self._cmd_queue.put("HIDE")

    def shutdown(self) -> None:
        self._cmd_queue.put("QUIT")

    def _open_browser_fallback(self) -> None:
        try:
            webbrowser.open(f"http://{self._fallback_host}:{self._port}/qr")
        except Exception:
            pass

    def _run_tk_owner_thread(self) -> None:
        try:
            _enable_windows_dpi_awareness()
            import tkinter as tk

            root = tk.Tk()
            root.withdraw()
        except Exception as exc:
            logger.warning("Tkinter QR popup unavailable (%s); opening local /qr page.", exc)
            self._tk_failed = True
            self._open_browser_fallback()
            return

        active_win = {"win": None, "start_epoch": 0, "after_id": None}

        def close_active() -> None:
            after_id = active_win.get("after_id")
            if after_id is not None:
                try:
                    root.after_cancel(after_id)
                except Exception:
                    pass
                active_win["after_id"] = None
            win = active_win.get("win")
            if win is not None:
                active_win["win"] = None
                try:
                    win.destroy()
                except Exception:
                    pass

        def open_popup() -> None:
            close_active()
            tunnel_url = self._get_tunnel_url()
            tunnel_err = self._get_tunnel_error()
            qr_target_url = build_pairing_url(
                self._port, pin=self._pin, base_url=tunnel_url
            )
            display_url = tunnel_url or f"http://{detect_primary_lan_ip()}:{self._port}"
            sub_label = (
                f"Cloudflare HTTPS Tunnel • PIN: {self._pin}"
                if (tunnel_url and self._pin)
                else (
                    "Cloudflare HTTPS Tunnel (works on 4G/5G & any Wi-Fi)"
                    if tunnel_url
                    else f"Bookmarkable: http://{get_mdns_hostname()}:{self._port}"
                    + (f" • PIN: {self._pin}" if self._pin else "")
                )
            )
            active_win["start_epoch"] = self._get_pair_epoch()

            matrix = build_qr_matrix(qr_target_url)
            win = tk.Toplevel(root)
            win.title("Scan with Android Camera")
            win.configure(bg="#0b0f19")
            win.resizable(False, False)
            try:
                win.attributes("-topmost", True)
            except Exception:
                pass
            win.protocol("WM_DELETE_WINDOW", close_active)
            active_win["win"] = win

            container = tk.Frame(win, bg="#0b0f19", padx=22, pady=18)
            container.pack()

            heading = (
                "Scan to Pair (Cloudflare HTTPS)"
                if tunnel_url
                else "Scan to Pair Android Edge (Wi-Fi)"
            )
            widgets = [win, container]

            title_lbl = tk.Label(
                container,
                text=heading,
                fg="#f1f5f9",
                bg="#0b0f19",
                font=("Segoe UI", 13, "bold"),
            )
            title_lbl.pack(pady=(0, 8))
            widgets.append(title_lbl)

            if tunnel_err and not tunnel_url:
                warn_lbl = tk.Label(
                    container,
                    text="Tunnel offline — using local Wi-Fi fallback",
                    fg="#fbbf24",
                    bg="#0b0f19",
                    font=("Segoe UI", 9),
                )
                warn_lbl.pack(pady=(0, 6))
                widgets.append(warn_lbl)

            cell = 6 if len(matrix) > 37 else 7
            qr_px = len(matrix) * cell
            canvas = tk.Canvas(
                container,
                width=qr_px,
                height=qr_px,
                bg="#ffffff",
                highlightthickness=0,
            )
            canvas.pack(padx=4, pady=4)
            for r, row in enumerate(matrix):
                for c, dark in enumerate(row):
                    if dark:
                        x0, y0 = c * cell, r * cell
                        canvas.create_rectangle(
                            x0, y0, x0 + cell, y0 + cell, fill="#0b0f19", outline=""
                        )
            widgets.append(canvas)

            url_lbl = tk.Label(
                container,
                text=display_url,
                fg="#60a5fa",
                bg="#0b0f19",
                font=("Consolas", 9, "bold"),
            )
            url_lbl.pack(pady=(10, 2))
            widgets.append(url_lbl)

            sub_lbl = tk.Label(
                container,
                text=sub_label,
                fg="#94a3b8",
                bg="#0b0f19",
                font=("Segoe UI", 9),
            )
            sub_lbl.pack(pady=(0, 8))
            widgets.append(sub_lbl)

            hint_lbl = tk.Label(
                container,
                text="Auto-closes when phone connects • Click anywhere to dismiss",
                fg="#64748b",
                bg="#0b0f19",
                font=("Segoe UI", 8),
            )
            hint_lbl.pack()
            widgets.append(hint_lbl)

            for w_item in widgets:
                w_item.bind("<Button-1>", lambda _e: close_active())
            win.bind("<Escape>", lambda _e: close_active())

            win.update_idletasks()
            ww = win.winfo_width()
            wh = win.winfo_height()
            sw = win.winfo_screenwidth()
            sh = win.winfo_screenheight()
            win.geometry(f"{ww}x{wh}+{(sw - ww) // 2}+{(sh - wh) // 2}")
            try:
                win.lift()
                win.focus_force()
            except Exception:
                pass

            def poll_paired() -> None:
                if active_win.get("win") is None:
                    return
                if self._get_pair_epoch() > active_win["start_epoch"]:
                    logger.info("Phone connected — auto-closing QR window.")
                    close_active()
                    return
                try:
                    active_win["after_id"] = root.after(200, poll_paired)
                except Exception:
                    pass

            active_win["after_id"] = root.after(200, poll_paired)

        def pump_commands() -> None:
            try:
                while True:
                    cmd = self._cmd_queue.get_nowait()
                    if cmd == "SHOW":
                        try:
                            open_popup()
                        except Exception as exc:
                            logger.warning("QR popup render failed (%s); opening /qr", exc)
                            self._open_browser_fallback()
                    elif cmd == "HIDE":
                        close_active()
                    elif cmd == "QUIT":
                        close_active()
                        try:
                            root.quit()
                            root.destroy()
                        except Exception:
                            pass
                        return
            except queue.Empty:
                pass
            try:
                root.after(120, pump_commands)
            except Exception:
                return

        root.after(60, pump_commands)
        try:
            root.mainloop()
        except Exception:
            logger.debug("Tkinter owner loop exited", exc_info=True)


class StealthTrayManager:
    """Windows system tray controller with 4 clean menu actions."""

    def __init__(
        self,
        *,
        engine,
        qr_popup: QRPopupController,
        on_exit: Callable[[], None],
    ) -> None:
        self._engine = engine
        self._qr_popup = qr_popup
        self._on_exit = on_exit
        self._icon = None

    def sync_paused(self, paused: bool) -> None:
        """Keep tray icon color synced when paused from phone UI or global hotkey."""
        if self._icon is None:
            return
        try:
            self._icon.icon = build_tray_icon_image(paused=paused)
        except Exception:
            pass

    def start(self) -> bool:
        """Start system tray icon on a background thread. Returns False if unavailable."""
        try:
            import pystray
            from pystray import Menu, MenuItem
        except Exception as exc:
            logger.warning("System tray unavailable (%s); running headless without tray.", exc)
            return False

        def on_show_qr(_icon, _item) -> None:
            self._qr_popup.show()

        def on_toggle_pause(_icon, _item) -> None:
            st = self._engine.set_paused(None)
            self.sync_paused(bool(st["paused"]))

        def on_emergency_clear(_icon, _item) -> None:
            self._engine.clear()
            self.sync_paused(False)

        def on_quit(icon, _item) -> None:
            try:
                icon.stop()
            finally:
                self._on_exit()

        def pause_label(_item) -> str:
            return "Resume Typing" if self._engine.status()["paused"] else "Pause / Resume"

        menu = Menu(
            MenuItem("Show QR Code", on_show_qr, default=True),
            MenuItem(pause_label, on_toggle_pause),
            MenuItem("Emergency Clear", on_emergency_clear),
            MenuItem("Exit", on_quit),
        )

        try:
            self._icon = pystray.Icon(
                "android_write_on_pc",
                build_tray_icon_image(paused=bool(self._engine.status()["paused"])),
                "Keyboard Bridge",
                menu,
            )
            self._engine.add_pause_listener(self.sync_paused)
            self._icon.run_detached()
            return True
        except Exception as exc:
            logger.warning("Failed to start system tray icon (%s); continuing headless.", exc)
            self._icon = None
            return False

    def stop(self) -> None:
        if self._icon is not None:
            try:
                self._icon.stop()
            except Exception:
                pass
            self._icon = None
