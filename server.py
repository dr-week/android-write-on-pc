"""Headless local HTTP server for Android Edge -> Windows keyboard typing.

Uses Python's built-in `http.server.ThreadingHTTPServer` (zero WebSockets,
zero third-party web framework dependencies) so switching apps on Android
never drops a persistent session.

Endpoints:
- GET  /            -> Mobile Edge controller UI (static/index.html)
- GET  /api/status  -> Current typing engine status & WPM settings
- POST /type        -> Queue text with human cadence (wpm, countdown, pauses, typos)
- POST /pause       -> Toggle or set pause/resume state
- POST /clear       -> Immediately abort active typing and clear queue
- POST /settings    -> Live-adjust WPM, punctuation pauses, or typo rate mid-stream
- POST /key         -> Send a quick special key (enter, backspace, tab, space)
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
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

from typing_engine import (
    DryRunKeyboardBackend,
    PynputKeyboardBackend,
    TypingEngine,
    start_global_hotkeys,
)

logger = logging.getLogger("android_write_on_pc")

BASE_DIR = Path(__file__).resolve().parent
STATIC_INDEX = BASE_DIR / "static" / "index.html"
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
    """ThreadingHTTPServer carrying typing engine state and optional PIN/token."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        engine: TypingEngine,
        *,
        pin: Optional[str] = None,
        quiet_requests: bool = True,
    ) -> None:
        self.engine = engine
        self.pin = pin or None
        self.quiet_requests = quiet_requests
        super().__init__(server_address, ControllerRequestHandler)


class ControllerRequestHandler(BaseHTTPRequestHandler):
    """Stateless HTTP handler designed for mobile browser reliability."""

    server: ControllerHTTPServer  # type: ignore[assignment]

    def log_message(self, fmt: str, *args: Any) -> None:
        if not self.server.quiet_requests:
            logger.info("%s - %s", self.address_string(), fmt % args)

    def _send_json(self, payload: dict[str, Any], status: int = HTTPStatus.OK) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _send_html(self, html_bytes: bytes, status: int = HTTPStatus.OK) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(html_bytes)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(html_bytes)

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
            {"ok": False, "error": "Invalid or missing PIN", "pin_required": True},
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

    def do_GET(self) -> None:
        path = urlparse(self.path).path

        if path in ("/", "/index.html"):
            if not STATIC_INDEX.is_file():
                self._send_json(
                    {"ok": False, "error": "static/index.html not found"},
                    status=HTTPStatus.INTERNAL_SERVER_ERROR,
                )
                return
            self._send_html(STATIC_INDEX.read_bytes())
            return

        if path in ("/api/status", "/status"):
            if not self._check_pin():
                return
            status = self.server.engine.status()
            status["ok"] = True
            status["pin_required"] = bool(self.server.pin)
            self._send_json(status)
            return

        if path == "/healthz":
            self._send_json({"ok": True})
            return

        self._send_json({"ok": False, "error": "Not found"}, status=HTTPStatus.NOT_FOUND)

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

                wpm = _opt_int(body.get("wpm"))
                countdown = _opt_float(body.get("countdown"), default=0.0)
                punctuation_pauses = _opt_bool(body.get("punctuation_pauses"))
                typo_rate = _opt_float_or_none(body.get("typo_rate"))

                status = self.server.engine.enqueue(
                    text,
                    wpm=wpm,
                    countdown_sec=countdown,
                    punctuation_pauses=punctuation_pauses,
                    typo_rate=typo_rate,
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
        description="Headless Windows HTTP server for typing from Android Edge."
    )
    parser.add_argument(
        "--host",
        default="0.0.0.0",
        help="Bind address (default: 0.0.0.0 for LAN + localhost; use 127.0.0.1 for USB adb reverse only).",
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
        "--pin",
        default=None,
        help="Optional PIN required by the web UI / API on shared Wi-Fi networks.",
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
    # Under pythonw.exe on Windows, sys.stderr/sys.stdout can be None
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

    if args.dry_run:
        backend = DryRunKeyboardBackend()
        logger.info("Running in --dry-run mode (no OS keystrokes will be injected).")
    else:
        try:
            backend = PynputKeyboardBackend()
        except Exception as exc:
            logger.error(
                "Failed to initialize pynput keyboard controller (%s). "
                "Ensure pynput is installed (`pip install pynput`) and an active desktop session is available.",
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
        (args.host, args.port),
        engine,
        pin=args.pin,
        quiet_requests=not args.verbose,
    )

    lan_ips = detect_lan_ips()
    logger.info("Android-Write-on-PC server listening on %s:%d", args.host, args.port)
    if lan_ips and args.host in ("0.0.0.0", ""):
        for ip in lan_ips:
            logger.info("  Wi-Fi URL (Android Edge): http://%s:%d", ip, args.port)
    logger.info(
        "  USB ADB URL (after `adb reverse tcp:%d tcp:%d`): http://localhost:%d",
        args.port,
        args.port,
        args.port,
    )
    if hotkey_listener is not None:
        logger.info(
            "  Silent global hotkeys active: Pause/Resume=%s | Clear/Stop=%s",
            args.pause_hotkey,
            args.clear_hotkey,
        )

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        logger.info("Shutting down...")
    finally:
        httpd.server_close()
        if hotkey_listener is not None:
            try:
                hotkey_listener.stop()
            except Exception:
                pass
        engine.shutdown()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
