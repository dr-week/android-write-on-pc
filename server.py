"""Headless local HTTP server for Android Edge -> Windows keyboard typing.

Supports three zero-app Android Edge pairing methods out of the box:
1. Cloudflare Quick Tunnel (`--tunnel` + Tray QR): Launches `cloudflared tunnel`
   in the background (zero Cloudflare account, zero firewall ports), generates
   a 4-digit security PIN automatically, and turns the `https://*.trycloudflare.com`
   URL into the Tray QR code—works even when your phone is on 4G/5G mobile data.
2. Local Wi-Fi + Tray QR (or fixed `http://<pc>.local:8000` mDNS bookmark).
3. USB Cable (`adb reverse tcp:8000 tcp:8000` -> `http://localhost:8000`).
"""

from __future__ import annotations

import argparse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from pathlib import Path
import secrets
import socket
import sys
import threading
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

from tray_qr import (
    QRPopupController,
    StealthTrayManager,
    build_pairing_url,
    build_qr_svg,
    detect_primary_lan_ip,
    get_mdns_hostname,
)
from tunnel import CloudflareQuickTunnel, generate_random_pin
from typing_engine import (
    DryRunKeyboardBackend,
    PynputKeyboardBackend,
    TypingEngine,
    start_global_hotkeys,
)

logger = logging.getLogger("android_write_on_pc")

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
STATIC_INDEX = STATIC_DIR / "index.html"
STATIC_MANIFEST = STATIC_DIR / "manifest.json"
STATIC_ICON = STATIC_DIR / "icon.svg"
MAX_BODY_BYTES = 512 * 1024  # 512 KB per POST payload


def detect_lan_ips() -> list[str]:
    """Discover non-loopback IPv4 addresses for easy phone connection."""
    ips: list[str] = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("10.255.255.255", 1))
            primary = sock.getsockname()[0]
            if primary and not primary.startswith("127."):
                ips.append(primary)
    except OSError:
        pass

    try:
        _, _, addr_list = socket.gethostbyname_ex(socket.gethostname())
        for addr in addr_list:
            if addr and not addr.startswith("127.") and addr not in ips:
                ips.append(addr)
    except OSError:
        pass

    return ips


class ControllerHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer carrying typing engine state, PIN, tunnel URL, and pairing epoch."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        engine: TypingEngine,
        *,
        pin: Optional[str] = None,
        tunnel_url: Optional[str] = None,
        quiet_requests: bool = True,
    ) -> None:
        self.engine = engine
        self.pin = pin or None
        self._tunnel_url = tunnel_url
        self.quiet_requests = quiet_requests
        self._pair_lock = threading.Lock()
        self._pair_epoch = 0
        super().__init__(server_address, ControllerRequestHandler)

    @property
    def tunnel_url(self) -> Optional[str]:
        with self._pair_lock:
            return self._tunnel_url

    @tunnel_url.setter
    def tunnel_url(self, value: Optional[str]) -> None:
        with self._pair_lock:
            self._tunnel_url = value

    @property
    def pair_epoch(self) -> int:
        with self._pair_lock:
            return self._pair_epoch

    def notify_client_paired(
        self,
        client_ip: str,
        user_agent: str = "",
        forwarded_for: str = "",
    ) -> None:
        """Increment pairing counter when a phone (via Wi-Fi, Cloudflare Tunnel, or USB) connects.

        Note: `cloudflared` connects from `127.0.0.1` locally while forwarding
        `CF-Connecting-IP` / `X-Forwarded-For` headers from Android Edge.
        """
        is_local = client_ip in ("127.0.0.1", "::1") and not forwarded_for
        is_mobile_ua = any(
            tok in user_agent.lower() for tok in ("android", "mobile", "edga", "iphone")
        )
        if not is_local or is_mobile_ua:
            with self._pair_lock:
                self._pair_epoch += 1


class ControllerRequestHandler(BaseHTTPRequestHandler):
    """Stateless HTTP handler designed for mobile browser reliability."""

    server: ControllerHTTPServer  # type: ignore[assignment]

    def log_message(self, fmt: str, *args: Any) -> None:
        if not self.server.quiet_requests:
            logger.info("%s - %s", self.address_string(), fmt % args)

    def _is_direct_localhost(self) -> bool:
        """Return True ONLY for genuine local PC requests (never proxied tunnel requests)."""
        client_ip = self.client_address[0] if self.client_address else ""
        if client_ip not in ("127.0.0.1", "::1"):
            return False
        # Cloudflare Tunnel connects via 127.0.0.1 but sets CF-Connecting-IP / X-Forwarded-For
        if self.headers.get("CF-Connecting-IP") or self.headers.get("X-Forwarded-For"):
            return False
        return True

    def _send_bytes(
        self,
        content: bytes,
        content_type: str,
        status: int = HTTPStatus.OK,
        cache: str = "no-cache",
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        self.wfile.write(content)

    def _send_json(self, payload: dict[str, Any], status: int = HTTPStatus.OK) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self._send_bytes(
            raw,
            "application/json; charset=utf-8",
            status=status,
            cache="no-store",
        )

    def _check_pin(self, body: Optional[dict[str, Any]] = None) -> bool:
        expected = self.server.pin
        if not expected:
            return True
        provided = self.headers.get("X-Auth-Pin", "")
        if not provided and body and isinstance(body.get("pin"), str):
            provided = body["pin"]
        if not provided:
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            provided = (qs.get("pin") or [""])[0]
        if provided and secrets.compare_digest(provided, expected):
            return True
        self._send_json(
            {"ok": False, "error": "Invalid or missing 4-digit PIN", "pin_required": True},
            status=HTTPStatus.UNAUTHORIZED,
        )
        return False

    def _read_json_body(self) -> Optional[dict[str, Any]]:
        length_str = self.headers.get("Content-Length", "0")
        try:
            length = int(length_str)
        except ValueError:
            self._send_json(
                {"ok": False, "error": "Invalid Content-Length"},
                status=HTTPStatus.BAD_REQUEST,
            )
            return None

        if length < 0 or length > MAX_BODY_BYTES:
            self._send_json(
                {"ok": False, "error": f"Payload exceeds {MAX_BODY_BYTES} bytes"},
                status=HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
            )
            return None

        if length == 0:
            return {}

        raw = self.rfile.read(length)
        content_type = self.headers.get("Content-Type", "")
        try:
            if "application/x-www-form-urlencoded" in content_type:
                parsed_form = parse_qs(raw.decode("utf-8"), keep_blank_values=True)
                return {k: v[0] if len(v) == 1 else v for k, v in parsed_form.items()}
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("JSON root must be an object")
            return data
        except Exception as exc:
            self._send_json(
                {"ok": False, "error": f"Malformed request body: {exc}"},
                status=HTTPStatus.BAD_REQUEST,
            )
            return None

    def _serve_qr_html(self) -> None:
        port = self.server.server_address[1]
        tunnel_url = self.server.tunnel_url
        pair_url = build_pairing_url(port, pin=self.server.pin, base_url=tunnel_url)
        display_url = tunnel_url or f"http://{detect_primary_lan_ip()}:{port}"
        sub_text = (
            f"Cloudflare HTTPS Tunnel • 4-Digit PIN: {self.server.pin}"
            if (tunnel_url and self.server.pin)
            else f"Fixed Wi-Fi bookmark: http://{get_mdns_hostname()}:{port}"
            + (f" • PIN: {self.server.pin}" if self.server.pin else "")
        )
        start_epoch = self.server.pair_epoch
        try:
            svg = build_qr_svg(pair_url, module_px=7)
        except Exception as exc:
            self._send_json(
                {"ok": False, "error": f"QR generator unavailable: {exc}"},
                status=HTTPStatus.INTERNAL_SERVER_ERROR,
            )
            return

        page = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<title>Scan with Android Camera</title>
<style>
  body {{ margin:0; min-height:100vh; display:flex; align-items:center; justify-content:center;
         background:#0b0f19; color:#f1f5f9; font-family:Segoe UI, system-ui, sans-serif; cursor:pointer; }}
  .card {{ background:#131a2a; border:1px solid #28344f; border-radius:18px; padding:26px 30px;
           text-align:center; box-shadow:0 20px 50px rgba(0,0,0,.5); max-width:410px; }}
  h1 {{ font-size:1.15rem; margin:0 0 14px; }}
  .qr {{ display:inline-block; padding:10px; background:#fff; border-radius:12px; }}
  .url {{ margin-top:14px; font-family:Consolas, monospace; color:#60a5fa; font-weight:700; font-size:.9rem; word-break:break-all; }}
  .mdns {{ margin-top:6px; color:#94a3b8; font-size:.83rem; }}
  .hint {{ margin-top:12px; color:#64748b; font-size:.78rem; }}
</style>
</head>
<body onclick="window.close()">
  <div class="card">
    <h1>Scan to Pair Android Edge</h1>
    <div class="qr">{svg}</div>
    <div class="url">{display_url}</div>
    <div class="mdns">{sub_text}</div>
    <div class="hint">Auto-closes when phone connects • Click anywhere to close</div>
  </div>
  <script>
    const startEpoch = {start_epoch};
    setInterval(async () => {{
      try {{
        const r = await fetch('/healthz', {{cache:'no-store'}});
        const d = await r.json();
        if (d.pair_epoch > startEpoch) {{
          window.close();
          document.body.innerHTML = '<div class="card"><h1>Phone Connected ✓</h1><div class="mdns">You can close this tab.</div></div>';
        }}
      }} catch (_) {{}}
    }}, 400);
  </script>
</body>
</html>"""
        self._send_bytes(page.encode("utf-8"), "text/html; charset=utf-8")

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        client_ip = self.client_address[0] if self.client_address else ""
        ua = self.headers.get("User-Agent", "")
        fwd = self.headers.get("CF-Connecting-IP") or self.headers.get("X-Forwarded-For", "")

        if path in ("/", "/index.html"):
            if not STATIC_INDEX.is_file():
                self._send_json(
                    {"ok": False, "error": "static/index.html not found"},
                    status=HTTPStatus.INTERNAL_SERVER_ERROR,
                )
                return
            # Only auto-close the QR popup once an authorized request (or PIN-included QR scan) arrives
            if not self.server.pin or self._has_valid_query_or_header_pin():
                self.server.notify_client_paired(client_ip, ua, forwarded_for=fwd)
            self._send_bytes(STATIC_INDEX.read_bytes(), "text/html; charset=utf-8")
            return

        if path == "/manifest.json" and STATIC_MANIFEST.is_file():
            self._send_bytes(
                STATIC_MANIFEST.read_bytes(),
                "application/manifest+json; charset=utf-8",
            )
            return

        if path == "/icon.svg" and STATIC_ICON.is_file():
            self._send_bytes(
                STATIC_ICON.read_bytes(),
                "image/svg+xml; charset=utf-8",
                cache="public, max-age=3600",
            )
            return

        # SECURITY: Never expose /qr (which embeds the PIN) to remote/tunnel visitors without PIN auth
        if path == "/qr":
            if not self._is_direct_localhost() and not self._check_pin():
                return
            self._serve_qr_html()
            return

        if path == "/qr.svg":
            if not self._is_direct_localhost() and not self._check_pin():
                return
            port = self.server.server_address[1]
            url = build_pairing_url(
                port, pin=self.server.pin, base_url=self.server.tunnel_url
            )
            svg = build_qr_svg(url, module_px=7)
            self._send_bytes(svg.encode("utf-8"), "image/svg+xml; charset=utf-8")
            return

        if path in ("/api/status", "/status"):
            if not self._check_pin():
                return
            self.server.notify_client_paired(client_ip, ua, forwarded_for=fwd)
            status = self.server.engine.status()
            status["ok"] = True
            status["pin_required"] = bool(self.server.pin)
            status["tunnel_active"] = bool(self.server.tunnel_url)
            status["mdns_host"] = (
                "Cloudflare HTTPS"
                if self.server.tunnel_url
                else f"{get_mdns_hostname()}:{self.server.server_address[1]}"
            )
            self._send_json(status)
            return

        if path == "/healthz":
            self._send_json({"ok": True, "pair_epoch": self.server.pair_epoch})
            return

        self._send_json({"ok": False, "error": "Not found"}, status=HTTPStatus.NOT_FOUND)

    def _has_valid_query_or_header_pin(self) -> bool:
        expected = self.server.pin
        if not expected:
            return True
        provided = self.headers.get("X-Auth-Pin", "")
        if not provided:
            qs = parse_qs(urlparse(self.path).query)
            provided = (qs.get("pin") or [""])[0]
        return bool(provided and secrets.compare_digest(provided, expected))

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        body = self._read_json_body()
        if body is None:
            return
        if not self._check_pin(body):
            return

        try:
            if path in ("/type", "/api/type"):
                text = body.get("text", "")
                if not isinstance(text, str):
                    self._send_json(
                        {"ok": False, "error": "`text` must be a string"},
                        status=HTTPStatus.BAD_REQUEST,
                    )
                    return
                if body.get("append_newline"):
                    text = text + "\n"
                elif body.get("append_space"):
                    text = text + " "

                status = self.server.engine.enqueue(
                    text,
                    wpm=_opt_int(body.get("wpm")),
                    countdown_sec=_opt_float(body.get("countdown"), default=0.0),
                    punctuation_pauses=_opt_bool(body.get("punctuation_pauses")),
                    typo_rate=_opt_float_or_none(body.get("typo_rate")),
                    clean_text=_opt_bool(body.get("clean_text")),
                )
                self._send_json({"ok": True, **status})
                return

            if path in ("/pause", "/api/pause"):
                paused_arg = _opt_bool(body.get("paused"))
                status = self.server.engine.set_paused(paused_arg)
                self._send_json({"ok": True, **status})
                return

            if path in ("/clear", "/api/clear"):
                status = self.server.engine.clear()
                self._send_json({"ok": True, **status})
                return

            if path in ("/settings", "/api/settings"):
                status = self.server.engine.update_settings(
                    wpm=_opt_int(body.get("wpm")),
                    punctuation_pauses=_opt_bool(body.get("punctuation_pauses")),
                    typo_rate=_opt_float_or_none(body.get("typo_rate")),
                    clean_text=_opt_bool(body.get("clean_text")),
                )
                self._send_json({"ok": True, **status})
                return

            if path in ("/key", "/api/key"):
                key_name = str(body.get("key", "")).strip().lower()
                count = _opt_int(body.get("count")) or 1
                if not key_name:
                    self._send_json(
                        {"ok": False, "error": "`key` is required"},
                        status=HTTPStatus.BAD_REQUEST,
                    )
                    return
                status = self.server.engine.press_special_key(key_name, count=count)
                self._send_json({"ok": True, **status})
                return

            self._send_json(
                {"ok": False, "error": f"Unknown endpoint: {path}"},
                status=HTTPStatus.NOT_FOUND,
            )
        except ValueError as exc:
            self._send_json(
                {"ok": False, "error": str(exc)},
                status=HTTPStatus.BAD_REQUEST,
            )


def _opt_int(val: Any) -> Optional[int]:
    if val is None or val == "":
        return None
    return int(float(val))


def _opt_float(val: Any, default: float = 0.0) -> float:
    if val is None or val == "":
        return default
    return float(val)


def _opt_float_or_none(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    return float(val)


def _opt_bool(val: Any) -> Optional[bool]:
    if val is None or val == "":
        return None
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    s = str(val).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off"):
        return False
    return None


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Headless Windows HTTP server + Cloudflare Quick Tunnel + Stealth Tray QR for Android Edge."
    )
    parser.add_argument(
        "--host",
        default=None,
        help="Bind address (defaults to 127.0.0.1 when --tunnel is active, otherwise 0.0.0.0).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8000,
        help="HTTP port to listen on (default: 8000).",
    )
    parser.add_argument(
        "--wpm",
        type=int,
        default=65,
        help="Initial typing speed in words per minute (default: 65).",
    )
    parser.add_argument(
        "--tunnel",
        action="store_true",
        help="Start a background Cloudflare Quick Tunnel (`trycloudflare.com` HTTPS) + auto 4-digit PIN.",
    )
    parser.add_argument(
        "--cloudflared-bin",
        default=None,
        help="Optional explicit path to `cloudflared` / `cloudflared.exe`.",
    )
    parser.add_argument(
        "--pin",
        default=None,
        help="4-digit security PIN (auto-generated automatically when --tunnel is enabled).",
    )
    parser.add_argument(
        "--no-pin",
        action="store_true",
        help="Disable automatic PIN generation even when --tunnel is used (not recommended).",
    )
    parser.add_argument(
        "--no-tray",
        action="store_true",
        help="Disable the Windows system tray icon (100%% zero-icon background mode).",
    )
    parser.add_argument(
        "--show-qr",
        action="store_true",
        help="Pop up the auto-closing QR code window immediately on launch.",
    )
    parser.add_argument(
        "--no-hotkeys",
        action="store_true",
        help="Disable global Windows hotkeys (Ctrl+Alt+P pause, Ctrl+Alt+X clear).",
    )
    parser.add_argument(
        "--pause-hotkey",
        default="<ctrl>+<alt>+p",
        help="Global pause/resume hotkey in pynput format (default: <ctrl>+<alt>+p).",
    )
    parser.add_argument(
        "--clear-hotkey",
        default="<ctrl>+<alt>+x",
        help="Global clear/stop hotkey in pynput format (default: <ctrl>+<alt>+x).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Capture keystrokes in memory instead of injecting OS keyboard events.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Log HTTP requests and debug details to stdout/log file.",
    )
    parser.add_argument(
        "--log-file",
        default=None,
        help="Optional log file path (useful when running headless under pythonw.exe).",
    )
    return parser


def configure_logging(verbose: bool = False, log_file: Optional[str] = None) -> None:
    handlers: list[logging.Handler] = []
    if log_file:
        handlers.append(logging.FileHandler(log_file, encoding="utf-8"))
    if sys.stdout is not None:
        handlers.append(logging.StreamHandler(sys.stdout))
    if not handlers:
        handlers.append(logging.NullHandler())

    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
        handlers=handlers,
    )


def main(argv: Optional[list[str]] = None) -> int:
    args = build_arg_parser().parse_args(argv)
    configure_logging(verbose=args.verbose, log_file=args.log_file)

    # When using Cloudflare Quick Tunnel, default bind host to 127.0.0.1 so zero Windows Firewall prompt occurs!
    bind_host = args.host if args.host is not None else ("127.0.0.1" if args.tunnel else "0.0.0.0")

    # Enforce 4-digit security PIN automatically when exposing a public trycloudflare.com tunnel
    effective_pin = args.pin
    if args.tunnel and not effective_pin and not args.no_pin:
        effective_pin = generate_random_pin(4)

    if args.dry_run:
        backend = DryRunKeyboardBackend()
        logger.info("Running in --dry-run mode (no OS keystrokes will be injected).")
    else:
        try:
            backend = PynputKeyboardBackend()
        except Exception as exc:
            logger.error(
                "Failed to initialize pynput keyboard controller (%s). "
                "Ensure dependencies are installed (`pip install -r requirements.txt`).",
                exc,
            )
            return 1

    engine = TypingEngine(backend=backend)
    engine.update_settings(wpm=args.wpm)

    hotkey_listener = None
    if not args.no_hotkeys and not args.dry_run:
        hotkey_listener = start_global_hotkeys(
            engine,
            pause_hotkey=args.pause_hotkey,
            clear_hotkey=args.clear_hotkey,
        )

    httpd = ControllerHTTPServer(
        (bind_host, args.port),
        engine,
        pin=effective_pin,
        quiet_requests=not args.verbose,
    )

    actual_port = httpd.server_address[1]
    tunnel_mgr: Optional[CloudflareQuickTunnel] = None
    if args.tunnel:
        tunnel_mgr = CloudflareQuickTunnel(
            actual_port, binary_path=args.cloudflared_bin
        )
        t_url = tunnel_mgr.start(wait_timeout=15.0)
        if t_url:
            httpd.tunnel_url = t_url
        else:
            logger.warning(
                "Cloudflare Quick Tunnel failed to start (%s); falling back to local LAN/USB access.",
                tunnel_mgr.last_error,
            )

    qr_popup = QRPopupController(
        port=actual_port,
        pin=effective_pin,
        get_pair_epoch=lambda: httpd.pair_epoch,
        get_tunnel_url=lambda: httpd.tunnel_url,
    )

    tray_mgr: Optional[StealthTrayManager] = None
    if not args.no_tray and not args.dry_run:
        tray_mgr = StealthTrayManager(
            engine=engine,
            qr_popup=qr_popup,
            on_exit=lambda: threading.Thread(target=httpd.shutdown, daemon=True).start(),
        )
        if tray_mgr.start():
            logger.info(
                "Stealth tray icon started (drag into Windows '^' tray overflow; right-click -> Show QR Code)."
            )

    if args.show_qr:
        qr_popup.show()

    lan_ips = detect_lan_ips()
    mdns_name = get_mdns_hostname()
    logger.info("Android-Write-on-PC listening on %s:%d", bind_host, actual_port)
    if httpd.tunnel_url:
        logger.info("  Cloudflare HTTPS Tunnel:   %s", httpd.tunnel_url)
    if effective_pin:
        logger.info("  Active 4-Digit PIN:        %s (embedded in Tray QR code)", effective_pin)
    if lan_ips and bind_host in ("0.0.0.0", ""):
        for ip in lan_ips:
            logger.info("  Wi-Fi URL (Android Edge):  http://%s:%d", ip, actual_port)
        logger.info("  Fixed .local Bookmark:     http://%s:%d", mdns_name, actual_port)
    logger.info(
        "  USB ADB URL (`adb reverse tcp:%d tcp:%d`): http://localhost:%d",
        actual_port,
        actual_port,
        actual_port,
    )
    if hotkey_listener is not None:
        logger.info(
            "  Global Panic Hotkeys: Pause/Resume=%s | Emergency Clear=%s",
            args.pause_hotkey,
            args.clear_hotkey,
        )

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        logger.info("Shutting down...")
    finally:
        httpd.server_close()
        if tunnel_mgr is not None:
            tunnel_mgr.stop()
        if tray_mgr is not None:
            tray_mgr.stop()
        if hotkey_listener is not None:
            try:
                hotkey_listener.stop()
            except Exception:
                pass
        engine.shutdown()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
