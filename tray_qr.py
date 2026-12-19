"""Windows Stealth System Tray & Auto-Closing QR Code Popup.

Provides:
1. Minimal 4-option right-click tray menu via `pystray`:
   - Show QR Code
   - Pause / Resume
   - Emergency Clear
   - Exit
2. Auto-closing borderless QR code popup via built-in `tkinter` + `qrcode`:
   - Prefers the live Cloudflare Quick Tunnel HTTPS URL (`https://*.trycloudflare.com`)
     when `--tunnel` is active so Android Edge connects across 4G/5G or isolated Wi-Fi
     with zero firewall setup; otherwise detects current LAN IP dynamically on every open.
   - Embeds the 4-digit PIN (`/?pin=XXXX`) directly in the QR code so scanning unlocks
     Edge automatically while blocking any unauthorized internet visitors.
   - Closes automatically the instant the Android phone loads the page
     (tracks pairing counter on the HTTP server) OR on a single click / Esc.
"""

from __future__ import annotations

import logging
import socket
import threading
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
    """Construct the phone pairing URL (Cloudflare HTTPS tunnel or local LAN IP + PIN)."""
    if base_url:
        base = base_url.rstrip("/")
    else:
        host_ip = ip or detect_primary_lan_ip()
        base = f"http://{host_ip}:{port}"
    if pin:
        return f"{base}/?pin={pin}"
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


class QRPopupController:
    """Thread-safe auto-closing QR code popup window."""

    def __init__(
        self,
        *,
        port: int,
        pin: Optional[str],
        get_pair_epoch: Callable[[], int],
        get_tunnel_url: Optional[Callable[[], Optional[str]]] = None,
    ) -> None:
        self._port = port
        self._pin = pin
        self._get_pair_epoch = get_pair_epoch
        self._get_tunnel_url = get_tunnel_url or (lambda: None)
        self._lock = threading.Lock()
        self._is_open = False

    def show(self) -> None:
        with self._lock:
            if self._is_open:
                return
            self._is_open = True

        thread = threading.Thread(target=self._run_window, name="qr-popup-ui", daemon=True)
        thread.start()

    def _run_window(self) -> None:
        tunnel_url = self._get_tunnel_url()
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
        start_epoch = self._get_pair_epoch()

        try:
            import tkinter as tk

            matrix = build_qr_matrix(qr_target_url)
            root = tk.Tk()
            root.title("Scan with Android Camera")
            root.configure(bg="#0b0f19")
            root.resizable(False, False)
            try:
                root.attributes("-topmost", True)
            except Exception:
                pass

            container = tk.Frame(root, bg="#0b0f19", padx=22, pady=18)
            container.pack()

            heading = (
                "Scan to Pair (Cloudflare HTTPS)"
                if tunnel_url
                else "Scan to Pair Android Edge"
            )
            title_lbl = tk.Label(
                container,
                text=heading,
                fg="#f1f5f9",
                bg="#0b0f19",
                font=("Segoe UI", 13, "bold"),
            )
            title_lbl.pack(pady=(0, 10))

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

            url_lbl = tk.Label(
                container,
                text=display_url,
                fg="#60a5fa",
                bg="#0b0f19",
                font=("Consolas", 9, "bold"),
            )
            url_lbl.pack(pady=(10, 2))

            sub_lbl = tk.Label(
                container,
                text=sub_label,
                fg="#94a3b8",
                bg="#0b0f19",
                font=("Segoe UI", 9),
            )
            sub_lbl.pack(pady=(0, 8))

            hint_lbl = tk.Label(
                container,
                text="Auto-closes when phone connects • Click anywhere to dismiss",
                fg="#64748b",
                bg="#0b0f19",
                font=("Segoe UI", 8),
            )
            hint_lbl.pack()

            def close_popup(_event=None) -> None:
                try:
                    root.destroy()
                except Exception:
                    pass

            for widget in (root, container, title_lbl, canvas, url_lbl, sub_lbl, hint_lbl):
                widget.bind("<Button-1>", close_popup)
            root.bind("<Escape>", close_popup)

            def check_phone_connected() -> None:
                if self._get_pair_epoch() > start_epoch:
                    logger.info("Phone connected — auto-closing QR window.")
                    close_popup()
                    return
                root.after(200, check_phone_connected)

            root.update_idletasks()
            w = root.winfo_width()
            h = root.winfo_height()
            sw = root.winfo_screenwidth()
            sh = root.winfo_screenheight()
            root.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")

            root.after(200, check_phone_connected)
            root.mainloop()
        except Exception as exc:
            logger.warning("Tkinter QR popup unavailable (%s); opening local /qr page.", exc)
            try:
                webbrowser.open(f"http://127.0.0.1:{self._port}/qr")
            except Exception:
                pass
        finally:
            with self._lock:
                self._is_open = False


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

        def on_toggle_pause(icon, _item) -> None:
            st = self._engine.set_paused(None)
            try:
                icon.icon = build_tray_icon_image(paused=st["paused"])
            except Exception:
                pass

        def on_emergency_clear(icon, _item) -> None:
            self._engine.clear()
            try:
                icon.icon = build_tray_icon_image(paused=False)
            except Exception:
                pass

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
                build_tray_icon_image(paused=False),
                "Keyboard Bridge",
                menu,
            )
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
