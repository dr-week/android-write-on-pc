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
import ctypes
import html
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import math
import os
from pathlib import Path
import secrets
import socket
import sys
import threading
import time
import traceback
from typing import Any, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen

IS_FROZEN = bool(getattr(sys, "frozen", False))
RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
APP_DIR = Path(sys.executable).resolve().parent if IS_FROZEN else Path(__file__).resolve().parent

BASE_DIR = APP_DIR
STATIC_DIR = RESOURCE_DIR / "static"
STATIC_INDEX = STATIC_DIR / "index.html"
STATIC_MANIFEST = STATIC_DIR / "manifest.json"
STATIC_ICON = STATIC_DIR / "icon.svg"
RUNTIME_DIR = APP_DIR / ".runtime"
INSTANCE_FILE = RUNTIME_DIR / "instance.json"
DEFAULT_LOG_FILE = APP_DIR / "logs" / "server.log"
MAX_BODY_BYTES = 512 * 1024  # 512 KB per POST payload

logger = logging.getLogger("android_write_on_pc")


def _show_windows_error_box(title: str, message: str) -> None:
    """Display a native Windows error dialog when running headless under pythonw.exe."""
    if sys.platform != "win32":
        return
    try:
        # Only pop dialog when stderr is detached (pythonw.exe)
        if sys.stderr is None:
            ctypes.windll.user32.MessageBoxW(0, message, title, 0x10)  # MB_ICONERROR
    except Exception:
        pass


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


def _normalize_ip(ip: str) -> str:
    if ip.startswith("::ffff:"):
        return ip[len("::ffff:") :]
    return ip


def _safe_compare_secret(provided: str, expected: str) -> bool:
    """Constant-time comparison safe against non-ASCII strings (no TypeError)."""
    a = provided.encode("utf-8", errors="surrogatepass")
    b = expected.encode("utf-8", errors="surrogatepass")
    return secrets.compare_digest(a, b)


class _PinRateLimiter:
    """Per-IP PIN brute-force throttle (5 failures -> 10s lockout)."""

    def __init__(self, max_failures: int = 5, lockout_sec: float = 10.0) -> None:
        self._max_failures = max_failures
        self._lockout_sec = lockout_sec
        self._lock = threading.Lock()
        self._state: dict[str, tuple[int, float]] = {}  # ip -> (failures, locked_until)

    def check_locked(self, ip: str) -> float:
        now = time.monotonic()
        with self._lock:
            entry = self._state.get(ip)
            if not entry:
                return 0.0
            _, locked_until = entry
            return max(0.0, locked_until - now)

    def record_failure(self, ip: str) -> float:
        now = time.monotonic()
        with self._lock:
            fails, _ = self._state.get(ip, (0, 0.0))
            fails += 1
            locked_until = now + self._lockout_sec if fails >= self._max_failures else 0.0
            self._state[ip] = (fails if locked_until == 0.0 else 0, locked_until)
            return max(0.0, locked_until - now)

    def record_success(self, ip: str) -> None:
        with self._lock:
            self._state.pop(ip, None)


class ControllerHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer with Windows port exclusivity, PIN throttling, and pairing epoch."""

    allow_reuse_address = sys.platform != "win32"
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        engine,
        *,
        pin: Optional[str] = None,
        tunnel_url: Optional[str] = None,
        tunnel_error: Optional[str] = None,
        quiet_requests: bool = True,
        on_show_qr=None,
        on_shutdown_requested=None,
    ) -> None:
        self.engine = engine
        self.pin = pin or None
        self._tunnel_url = tunnel_url
        self._tunnel_error = tunnel_error
        self.quiet_requests = quiet_requests
        self.on_show_qr = on_show_qr
        self.on_shutdown_requested = on_shutdown_requested
        self.pin_limiter = _PinRateLimiter()
        self._pair_lock = threading.Lock()
        self._pair_epoch = 0
        super().__init__(server_address, ControllerRequestHandler)

    def server_bind(self) -> None:
        if sys.platform == "win32":
            exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
            if exclusive is not None:
                try:
                    self.socket.setsockopt(socket.SOL_SOCKET, exclusive, 1)
                except OSError:
                    pass
        super().server_bind()

    def handle_error(self, request, client_address) -> None:
        exc = sys.exc_info()[1]
        if isinstance(
            exc,
            (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError, socket.timeout),
        ):
            logger.debug("Transient client disconnect from %s: %s", client_address, exc)
            return
        logger.exception("Unhandled error handling request from %s", client_address)

    @property
    def tunnel_url(self) -> Optional[str]:
        with self._pair_lock:
            return self._tunnel_url

    @tunnel_url.setter
    def tunnel_url(self, value: Optional[str]) -> None:
        with self._pair_lock:
            self._tunnel_url = value

    @property
    def tunnel_error(self) -> Optional[str]:
        with self._pair_lock:
            return self._tunnel_error

    @tunnel_error.setter
    def tunnel_error(self, value: Optional[str]) -> None:
        with self._pair_lock:
            self._tunnel_error = value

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
        """Increment pairing counter when a phone (Wi-Fi, Cloudflare Tunnel, or USB) connects."""
        norm_ip = _normalize_ip(client_ip)
        is_local = norm_ip in ("127.0.0.1", "::1") and not forwarded_for
        is_mobile_ua = any(
            tok in user_agent.lower() for tok in ("android", "mobile", "edga", "iphone")
        )
        if not is_local or is_mobile_ua:
            with self._pair_lock:
                self._pair_epoch += 1


class ControllerRequestHandler(BaseHTTPRequestHandler):
    """Stateless HTTP handler hardened for mobile reliability and CSRF protection."""

    server: ControllerHTTPServer  # type: ignore[assignment]
    timeout = 10  # prevent hung threads on half-open Wi-Fi sockets

    def log_message(self, fmt: str, *args: Any) -> None:
        if not self.server.quiet_requests:
            logger.info("%s - %s", self.address_string(), fmt % args)

    def _client_key(self) -> str:
        fwd = self.headers.get("CF-Connecting-IP") or self.headers.get("X-Forwarded-For", "")
        if fwd:
            return fwd.split(",")[0].strip()
        raw = self.client_address[0] if self.client_address else "unknown"
        return _normalize_ip(raw)

    def _is_direct_localhost(self) -> bool:
        """Return True ONLY for genuine local PC requests (never proxied tunnel requests)."""
        client_ip = _normalize_ip(self.client_address[0] if self.client_address else "")
        if client_ip not in ("127.0.0.1", "::1"):
            return False
        if self.headers.get("CF-Connecting-IP") or self.headers.get("X-Forwarded-For"):
            return False
        return True

    def _check_same_origin(self) -> bool:
        """Block cross-site CSRF drive-by POSTs from unrelated browser tabs."""
        sec_fetch = self.headers.get("Sec-Fetch-Site", "").strip().lower()
        if sec_fetch == "cross-site":
            self._send_json(
                {"ok": False, "error": "Cross-site POST rejected"},
                status=HTTPStatus.FORBIDDEN,
            )
            return False

        origin = self.headers.get("Origin", "").strip()
        if origin:
            origin_host = urlparse(origin).netloc.lower()
            req_host = self.headers.get("Host", "").strip().lower()
            allowed_hosts = {req_host} if req_host else set()
            if self.server.tunnel_url:
                allowed_hosts.add(urlparse(self.server.tunnel_url).netloc.lower())
            if not origin_host or origin_host not in allowed_hosts:
                self._send_json(
                    {"ok": False, "error": "Origin mismatch rejected"},
                    status=HTTPStatus.FORBIDDEN,
                )
                return False
        return True

    def _send_bytes(
        self,
        content: bytes,
        content_type: str,
        status: int = HTTPStatus.OK,
        cache: str = "no-cache",
    ) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(content)
        except (
            BrokenPipeError,
            ConnectionResetError,
            ConnectionAbortedError,
            TimeoutError,
            socket.timeout,
        ) as exc:
            logger.debug("Client closed socket before response completed: %s", exc)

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

        client_key = self._client_key()
        locked_for = self.server.pin_limiter.check_locked(client_key)
        if locked_for > 0:
            self._send_json(
                {
                    "ok": False,
                    "error": f"Too many wrong PIN attempts. Retry in {int(math.ceil(locked_for))}s.",
                    "pin_required": True,
                },
                status=HTTPStatus.TOO_MANY_REQUESTS,
            )
            return False

        provided = self.headers.get("X-Auth-Pin", "")
        if not provided and body and isinstance(body.get("pin"), str):
            provided = body["pin"]
        if not provided:
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            provided = (qs.get("pin") or [""])[0]

        if provided and _safe_compare_secret(provided, expected):
            self.server.pin_limiter.record_success(client_key)
            return True

        if provided:
            self.server.pin_limiter.record_failure(client_key)
        self._send_json(
            {"ok": False, "error": "Invalid or missing 4-digit PIN", "pin_required": True},
            status=HTTPStatus.UNAUTHORIZED,
        )
        return False

    def _has_valid_query_or_header_pin(self) -> bool:
        expected = self.server.pin
        if not expected:
            return True
        provided = self.headers.get("X-Auth-Pin", "")
        if not provided:
            qs = parse_qs(urlparse(self.path).query)
            provided = (qs.get("pin") or [""])[0]
        return bool(provided and _safe_compare_secret(provided, expected))

    def _read_json_body(self) -> Optional[dict[str, Any]]:
        if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
            self._send_json(
                {"ok": False, "error": "Chunked Transfer-Encoding is not supported"},
                status=HTTPStatus.BAD_REQUEST,
            )
            return None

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

        # Require application/json to block browser CORS simple-request CSRF (text/plain / form-urlencoded)
        content_type = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if content_type != "application/json":
            self._send_json(
                {"ok": False, "error": "Content-Type must be application/json"},
                status=HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
            )
            return None

        try:
            raw = self.rfile.read(length)
        except (
            BrokenPipeError,
            ConnectionResetError,
            ConnectionAbortedError,
            TimeoutError,
            socket.timeout,
        ):
            return None

        try:
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("JSON root must be an object")
            return data
        except Exception as exc:
            self._send_json(
                {"ok": False, "error": f"Malformed JSON body: {exc}"},
                status=HTTPStatus.BAD_REQUEST,
            )
            return None

    def _serve_qr_html(self) -> None:
        from tray_qr import build_pairing_url, build_qr_svg, detect_primary_lan_ip, get_mdns_hostname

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

        escaped_url = html.escape(display_url, quote=True)
        escaped_sub = html.escape(sub_text, quote=True)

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
    <div class="url">{escaped_url}</div>
    <div class="mdns">{escaped_sub}</div>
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
        from tray_qr import build_pairing_url, build_qr_svg, get_mdns_hostname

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
            self._send_json(
                {
                    "ok": True,
                    "app": "android-write-on-pc",
                    "pair_epoch": self.server.pair_epoch,
                    "tunnel_active": bool(self.server.tunnel_url),
                }
            )
            return

        self._send_json({"ok": False, "error": "Not found"}, status=HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        path = urlparse(self.path).path

        if not self._check_same_origin():
            return

        # Direct-localhost-only lifecycle endpoints (never accessible via LAN or Cloudflare Tunnel)
        if path in ("/api/local/show-qr", "/api/local/shutdown"):
            if not self._is_direct_localhost():
                self._send_json(
                    {"ok": False, "error": "Localhost only"},
                    status=HTTPStatus.FORBIDDEN,
                )
                return
            if path == "/api/local/show-qr":
                if self.server.on_show_qr is not None:
                    self.server.on_show_qr()
                self._send_json({"ok": True, "action": "shown"})
                return
            if path == "/api/local/shutdown":
                self._send_json({"ok": True, "action": "shutting_down"})
                if self.server.on_shutdown_requested is not None:
                    self.server.on_shutdown_requested()
                else:
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                return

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
                    shift_enter_newlines=_opt_bool(body.get("shift_enter_newlines")),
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
                    shift_enter_newlines=_opt_bool(body.get("shift_enter_newlines")),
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
        except (ValueError, TypeError, OverflowError) as exc:
            self._send_json(
                {"ok": False, "error": f"Invalid parameter: {exc}"},
                status=HTTPStatus.BAD_REQUEST,
            )


def _opt_int(val: Any) -> Optional[int]:
    if val is None or val == "":
        return None
    if isinstance(val, bool):
        raise ValueError("Expected integer, got boolean")
    num = float(val)
    if not math.isfinite(num):
        raise ValueError("Numeric value must be finite")
    return int(num)


def _opt_float(val: Any, default: float = 0.0) -> float:
    if val is None or val == "":
        return default
    if isinstance(val, bool):
        raise ValueError("Expected number, got boolean")
    num = float(val)
    if not math.isfinite(num):
        raise ValueError("Numeric value must be finite")
    return num


def _opt_float_or_none(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    return _opt_float(val)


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


def _probe_existing_instance(port: int) -> Optional[dict[str, Any]]:
    try:
        with urlopen(f"http://127.0.0.1:{port}/healthz", timeout=0.6) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if data.get("app") == "android-write-on-pc":
                return data
    except Exception:
        return None
    return None


def _post_local_action(port: int, endpoint: str) -> bool:
    req = Request(
        f"http://127.0.0.1:{port}{endpoint}",
        data=b"{}",
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(req, timeout=1.5) as resp:
            return resp.status == 200
    except (HTTPError, URLError, OSError):
        return False


def _write_instance_file(port: int, host: str, tunnel: bool) -> None:
    try:
        RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
        INSTANCE_FILE.write_text(
            json.dumps(
                {
                    "pid": os.getpid(),
                    "port": port,
                    "host": host,
                    "tunnel": tunnel,
                }
            ),
            encoding="utf-8",
        )
    except OSError:
        pass


def _remove_instance_file() -> None:
    try:
        if INSTANCE_FILE.is_file():
            data = json.loads(INSTANCE_FILE.read_text(encoding="utf-8"))
            if data.get("pid") == os.getpid():
                INSTANCE_FILE.unlink(missing_ok=True)
    except OSError:
        pass


def run_self_test() -> int:
    """Fast self-check used by install_windows.bat to verify all modules work."""
    from tray_qr import build_pairing_url, build_qr_svg, build_tray_icon_image
    from tunnel import find_cloudflared_binary
    from typing_engine import DryRunKeyboardBackend, TypingEngine, sanitize_text_for_keyboard

    assert sanitize_text_for_keyboard("“Hi” — ½ ≠ 1 🚀") == '"Hi" -- 1/2 != 1 '
    svg = build_qr_svg(build_pairing_url(8000, pin="1234", ip="127.0.0.1"))
    assert "<svg" in svg
    img = build_tray_icon_image(False)
    assert img.size == (64, 64)

    backend = DryRunKeyboardBackend()
    engine = TypingEngine(backend=backend, sleep_fn=lambda _: None)
    engine.enqueue("Self-test OK!", wpm=220)
    deadline = time.monotonic() + 2.0
    while engine.status()["state"] != "idle" and time.monotonic() < deadline:
        time.sleep(0.01)
    engine.shutdown()
    assert backend.rendered_text() == "Self-test OK!"

    cf_bin = find_cloudflared_binary()
    print(f"[OK] Core engine, QR generator, and tray icon verified.")
    print(
        f"[OK] cloudflared: {cf_bin}"
        if cf_bin
        else "[INFO] cloudflared not found (local Wi-Fi & USB modes still work)."
    )
    return 0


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
        "--no-tunnel",
        action="store_true",
        help="Disable Cloudflare Quick Tunnel (local Wi-Fi / USB mode; overrides frozen .exe default).",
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
        "--replace",
        action="store_true",
        help="Stop any already-running instance on this port before starting.",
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
        "--self-test",
        action="store_true",
        help="Run a fast built-in verification check and exit.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Log HTTP requests and debug details to stdout/log file.",
    )
    parser.add_argument(
        "--log-file",
        default=None,
        help="Optional log file path (auto-defaults to logs/server.log under pythonw.exe).",
    )
    return parser


def configure_logging(verbose: bool = False, log_file: Optional[str] = None) -> None:
    handlers: list[logging.Handler] = []
    effective_log = log_file
    if not effective_log and sys.stderr is None:
        DEFAULT_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        effective_log = str(DEFAULT_LOG_FILE)
    if effective_log:
        Path(effective_log).parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(effective_log, encoding="utf-8"))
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

    # When double-clicking the packaged KeyboardBridge.exe with no flags,
    # launch straight into Cloudflare Quick Tunnel + auto-closing QR popup.
    if (
        IS_FROZEN
        and not args.tunnel
        and not args.no_tunnel
        and not args.self_test
        and not args.dry_run
        and args.host is None
    ):
        args.tunnel = True
        args.show_qr = True

    configure_logging(verbose=args.verbose, log_file=args.log_file)

    if args.self_test:
        return run_self_test()

    # Smart single-instance guard:
    # - Double-clicking the same launcher twice pops open the existing QR window!
    # - Switching modes (e.g. Wi-Fi <-> Cloudflare Tunnel) or --replace cleanly restarts it.
    if args.port != 0 and not args.dry_run:
        existing = _probe_existing_instance(args.port)
        if existing is not None:
            mode_mismatch = bool(existing.get("tunnel_active")) != bool(args.tunnel)
            if args.replace or mode_mismatch:
                logger.info("Replacing existing instance on port %d...", args.port)
                _post_local_action(args.port, "/api/local/shutdown")
                for _ in range(20):
                    if _probe_existing_instance(args.port) is None:
                        break
                    time.sleep(0.1)
            else:
                logger.info("Already running on port %d — opening QR popup.", args.port)
                _post_local_action(args.port, "/api/local/show-qr")
                return 0

    from tray_qr import QRPopupController, StealthTrayManager, get_mdns_hostname
    from tunnel import CloudflareQuickTunnel, find_cloudflared_binary, generate_random_pin
    from typing_engine import (
        DryRunKeyboardBackend,
        PynputKeyboardBackend,
        TypingEngine,
        start_global_hotkeys,
    )

    # Check cloudflared availability BEFORE choosing bind host so fallback LAN Wi-Fi always binds 0.0.0.0
    want_tunnel = bool(args.tunnel)
    tunnel_error: Optional[str] = None
    if want_tunnel and not find_cloudflared_binary(args.cloudflared_bin):
        tunnel_error = (
            "cloudflared.exe not found; falling back to local Wi-Fi. "
            "Run install_windows.bat to download it automatically."
        )
        logger.warning(tunnel_error)

    if args.host is not None:
        bind_host = args.host
    elif want_tunnel and tunnel_error is None:
        bind_host = "127.0.0.1"
    else:
        bind_host = "0.0.0.0"

    effective_pin = args.pin
    if want_tunnel and not effective_pin and not args.no_pin:
        effective_pin = generate_random_pin(4)

    if args.dry_run:
        backend = DryRunKeyboardBackend()
        logger.info("Running in --dry-run mode (no OS keystrokes will be injected).")
    else:
        try:
            backend = PynputKeyboardBackend()
        except Exception as exc:
            msg = (
                f"Failed to initialize pynput keyboard controller: {exc}\n\n"
                "Please double-click install_windows.bat to install all dependencies."
            )
            logger.error(msg)
            _show_windows_error_box("Keyboard Bridge — Setup Error", msg)
            return 1

    engine = TypingEngine(backend=backend)
    engine.update_settings(wpm=args.wpm)

    try:
        httpd = ControllerHTTPServer(
            (bind_host, args.port),
            engine,
            pin=effective_pin,
            tunnel_error=tunnel_error,
            quiet_requests=not args.verbose,
        )
    except OSError as exc:
        engine.shutdown()
        msg = (
            f"Port {args.port} is already in use or blocked ({exc}).\n\n"
            "Try running stop.bat first, or pass --port 8001."
        )
        logger.error(msg)
        _show_windows_error_box("Keyboard Bridge — Port Busy", msg)
        return 1

    actual_port = httpd.server_address[1]
    tunnel_mgr: Optional[CloudflareQuickTunnel] = None

    if want_tunnel and tunnel_error is None:
        tunnel_mgr = CloudflareQuickTunnel(
            actual_port, binary_path=args.cloudflared_bin
        )
        t_url = tunnel_mgr.start(wait_timeout=15.0)
        if t_url:
            httpd.tunnel_url = t_url
        else:
            httpd.tunnel_error = tunnel_mgr.last_error
            logger.warning(
                "Cloudflare Quick Tunnel failed to start (%s); falling back to local LAN/USB access.",
                tunnel_mgr.last_error,
            )
            # CRITICAL FIX: if we auto-bound 127.0.0.1 for tunnel mode, rebind 0.0.0.0 so LAN QR actually works!
            if args.host is None and bind_host == "127.0.0.1":
                try:
                    httpd.server_close()
                    bind_host = "0.0.0.0"
                    httpd = ControllerHTTPServer(
                        (bind_host, args.port),
                        engine,
                        pin=effective_pin,
                        tunnel_error=tunnel_mgr.last_error,
                        quiet_requests=not args.verbose,
                    )
                    actual_port = httpd.server_address[1]
                    logger.info("Rebound to 0.0.0.0:%d for Wi-Fi QR fallback.", actual_port)
                except OSError as exc:
                    logger.warning("Could not rebind 0.0.0.0 for LAN fallback: %s", exc)

    hotkey_listener = None
    if not args.no_hotkeys and not args.dry_run:
        hotkey_listener = start_global_hotkeys(
            engine,
            pause_hotkey=args.pause_hotkey,
            clear_hotkey=args.clear_hotkey,
        )

    qr_popup = QRPopupController(
        port=actual_port,
        pin=effective_pin,
        get_pair_epoch=lambda: httpd.pair_epoch,
        get_tunnel_url=lambda: httpd.tunnel_url,
        get_tunnel_error=lambda: httpd.tunnel_error,
        fallback_host=bind_host,
    )
    httpd.on_show_qr = qr_popup.show
    httpd.on_shutdown_requested = lambda: threading.Thread(
        target=httpd.shutdown, daemon=True
    ).start()

    tray_mgr: Optional[StealthTrayManager] = None
    if not args.no_tray and not args.dry_run:
        tray_mgr = StealthTrayManager(
            engine=engine,
            qr_popup=qr_popup,
            on_exit=httpd.on_shutdown_requested,
        )
        if tray_mgr.start():
            logger.info(
                "Stealth tray icon started (drag into Windows '^' tray overflow; right-click -> Show QR Code)."
            )

    if args.show_qr:
        qr_popup.show()

    _write_instance_file(actual_port, bind_host, bool(httpd.tunnel_url))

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
        _remove_instance_file()
        httpd.server_close()
        qr_popup.shutdown()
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
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception:
        tb = traceback.format_exc()
        try:
            DEFAULT_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
            with DEFAULT_LOG_FILE.open("a", encoding="utf-8") as fh:
                fh.write(f"\n--- FATAL CRASH ---\n{tb}\n")
        except Exception:
            pass
        _show_windows_error_box(
            "Keyboard Bridge — Unexpected Error",
            f"A startup error occurred.\n\nSee {DEFAULT_LOG_FILE}\n\n"
            "If this is your first run, double-click install_windows.bat.",
        )
        raise
