"""Model Context Protocol (MCP) stdio server for Android Write on PC.

Zero extra dependencies (pure Python standard library JSON-RPC 2.0 over stdio).
Connects to a running `server.py` instance over HTTP and exposes typing, pause,
clear, settings, special keys, status, and QR pairing controls as MCP tools.

Usage:
    python mcp_server.py --url http://127.0.0.1:8000 --pin 4321
    # or via environment variables:
    # AWOPC_URL=http://127.0.0.1:8000  AWOPC_PIN=4321  python mcp_server.py
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Optional
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "android-write-on-pc"
SERVER_VERSION = "1.0.0"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "get_status",
        "description": (
            "Get the live status of Android Write on PC: connection health, state "
            "(idle/countdown/typing/paused), WPM, remaining characters, live 1-line "
            "sentence preview, and total typed characters."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "type_text",
        "description": (
            "Queue text to be typed into the currently focused Windows window using "
            "human-like randomized cadence and OS-level keystrokes."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {
                    "type": "string",
                    "description": "Text to type on Windows (smart quotes/emojis are cleaned automatically when clean_text is true).",
                },
                "wpm": {
                    "type": "integer",
                    "minimum": 15,
                    "maximum": 220,
                    "description": "Optional typing speed in words per minute (e.g., 38 Very Slow, 65 Human, 105 Quick, 220 Burst).",
                },
                "countdown": {
                    "type": "number",
                    "minimum": 0,
                    "maximum": 15,
                    "description": "Optional focus delay in seconds before typing begins (default: 0).",
                },
                "punctuation_pauses": {
                    "type": "boolean",
                    "description": "Add realistic thinking pauses after commas, sentences, and newlines.",
                },
                "typo_rate": {
                    "type": "number",
                    "minimum": 0,
                    "maximum": 0.2,
                    "description": "Optional typo probability (0.0 disables typos; 0.02 = 2% with auto-backspace).",
                },
                "clean_text": {
                    "type": "boolean",
                    "description": "Convert smart quotes/dashes/symbols and strip unsupported emojis before typing.",
                },
                "shift_enter_newlines": {
                    "type": "boolean",
                    "description": "Send Shift+Enter instead of Enter for newlines (useful for ChatGPT, Slack, Teams, Discord).",
                },
                "append_newline": {
                    "type": "boolean",
                    "description": "Append a trailing newline (Enter) at the end of the text.",
                },
            },
            "required": ["text"],
            "additionalProperties": False,
        },
    },
    {
        "name": "pause_or_resume",
        "description": "Pause, resume, or toggle active typing on Windows.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "paused": {
                    "type": "boolean",
                    "description": "Set true to pause, false to resume, or omit to toggle.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "clear_queue",
        "description": "Immediately abort active typing, clear all queued text, and unpause.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "update_settings",
        "description": "Live-update typing cadence settings (applies immediately mid-stream).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "wpm": {"type": "integer", "minimum": 15, "maximum": 220},
                "punctuation_pauses": {"type": "boolean"},
                "typo_rate": {"type": "number", "minimum": 0, "maximum": 0.2},
                "clean_text": {"type": "boolean"},
                "shift_enter_newlines": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "press_key",
        "description": "Immediately press a special key on Windows (e.g. backspace, enter, tab, space).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "key": {
                    "type": "string",
                    "enum": [
                        "backspace",
                        "enter",
                        "tab",
                        "space",
                        "esc",
                        "up",
                        "down",
                        "left",
                        "right",
                        "delete",
                        "home",
                        "end",
                    ],
                    "description": "Special key name to press.",
                },
                "count": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 50,
                    "description": "Number of times to press the key (default: 1).",
                },
            },
            "required": ["key"],
            "additionalProperties": False,
        },
    },
    {
        "name": "show_qr_code",
        "description": "Pop open the auto-closing Android Edge pairing QR code window on the local PC (localhost only).",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
]


class AwopcHTTPClient:
    """Tiny HTTP client for communicating with a running `server.py` instance."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8000",
        pin: Optional[str] = None,
        timeout: float = 5.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.pin = pin or None
        self.timeout = float(timeout)

    def request(
        self,
        path: str,
        method: str = "GET",
        payload: Optional[dict[str, Any]] = None,
    ) -> tuple[bool, dict[str, Any]]:
        headers: dict[str, str] = {"Accept": "application/json"}
        if self.pin:
            headers["X-Auth-Pin"] = self.pin

        data: Optional[bytes] = None
        if method == "POST":
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload or {}).encode("utf-8")

        req = Request(
            f"{self.base_url}{path}",
            data=data,
            headers=headers,
            method=method,
        )
        try:
            with urlopen(req, timeout=self.timeout) as resp:
                body = json.loads(resp.read().decode("utf-8"))
                return True, body
        except HTTPError as err:
            raw = err.read().decode("utf-8", errors="replace")
            try:
                body = json.loads(raw)
            except ValueError:
                body = {"ok": False, "error": f"HTTP {err.code}: {raw}"}
            body.setdefault("http_status", err.code)
            return False, body
        except (URLError, OSError, TimeoutError) as err:
            return False, {
                "ok": False,
                "error": (
                    f"Could not reach Android Write on PC at {self.base_url} ({err}). "
                    "Make sure server.py (or start_tunnel_headless.bat / start_headless.bat) is running."
                ),
            }


def call_tool(
    client: AwopcHTTPClient,
    name: str,
    arguments: Optional[dict[str, Any]],
) -> dict[str, Any]:
    """Dispatch an MCP `tools/call` invocation to `server.py`."""
    args = arguments if isinstance(arguments, dict) else {}

    if name == "get_status":
        ok, data = client.request("/api/status", method="GET")
    elif name == "type_text":
        text = args.get("text")
        if not isinstance(text, str):
            return _tool_result({"ok": False, "error": "`text` string is required"}, is_error=True)
        payload = {k: v for k, v in args.items() if v is not None}
        ok, data = client.request("/type", method="POST", payload=payload)
    elif name == "pause_or_resume":
        payload = {}
        if "paused" in args and args["paused"] is not None:
            payload["paused"] = bool(args["paused"])
        ok, data = client.request("/pause", method="POST", payload=payload)
    elif name == "clear_queue":
        ok, data = client.request("/clear", method="POST", payload={})
    elif name == "update_settings":
        payload = {k: v for k, v in args.items() if v is not None}
        ok, data = client.request("/settings", method="POST", payload=payload)
    elif name == "press_key":
        key = args.get("key")
        if not isinstance(key, str) or not key.strip():
            return _tool_result({"ok": False, "error": "`key` string is required"}, is_error=True)
        payload: dict[str, Any] = {"key": key.strip().lower()}
        if "count" in args and args["count"] is not None:
            payload["count"] = int(args["count"])
        ok, data = client.request("/key", method="POST", payload=payload)
    elif name == "show_qr_code":
        ok, data = client.request("/api/local/show-qr", method="POST", payload={})
    else:
        return _tool_result({"ok": False, "error": f"Unknown tool: {name}"}, is_error=True)

    return _tool_result(data, is_error=not ok or not data.get("ok", True))


def _tool_result(data: dict[str, Any], *, is_error: bool = False) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(data, indent=2)}],
        "isError": is_error,
    }


def _jsonrpc_response(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def handle_message(client: AwopcHTTPClient, msg: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Process one parsed JSON-RPC 2.0 request/notification."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return _jsonrpc_error(msg.get("id") if isinstance(msg, dict) else None, -32600, "Invalid Request")

    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") or {}

    # Notifications have no `id` and expect no reply
    if "id" not in msg:
        return None

    if method == "initialize":
        client_proto = params.get("protocolVersion") if isinstance(params, dict) else None
        proto = client_proto if isinstance(client_proto, str) else MCP_PROTOCOL_VERSION
        return _jsonrpc_response(
            req_id,
            {
                "protocolVersion": proto,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        )

    if method == "ping":
        return _jsonrpc_response(req_id, {})

    if method == "tools/list":
        return _jsonrpc_response(req_id, {"tools": TOOLS})

    if method == "tools/call":
        if not isinstance(params, dict):
            return _jsonrpc_error(req_id, -32602, "Invalid params")
        name = params.get("name")
        if not isinstance(name, str) or not name:
            return _jsonrpc_error(req_id, -32602, "Missing tool name")
        result = call_tool(client, name, params.get("arguments"))
        return _jsonrpc_response(req_id, result)

    return _jsonrpc_error(req_id, -32601, f"Method not found: {method}")


def run_stdio_server(client: AwopcHTTPClient) -> int:
    """Serve MCP over newline-delimited JSON-RPC 2.0 on stdin/stdout."""
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            resp = _jsonrpc_error(None, -32700, f"Parse error: {exc}")
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
            continue

        resp = handle_message(client, msg)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Pure-Python MCP stdio server to control Android Write on PC."
    )
    parser.add_argument(
        "--url",
        default=os.environ.get("AWOPC_URL", "http://127.0.0.1:8000"),
        help="Base URL of running server.py (default: http://127.0.0.1:8000 or AWOPC_URL).",
    )
    parser.add_argument(
        "--pin",
        default=os.environ.get("AWOPC_PIN") or None,
        help="Optional 4-digit PIN for server.py (or set AWOPC_PIN).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=5.0,
        help="HTTP request timeout in seconds (default: 5.0).",
    )
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_arg_parser().parse_args(argv)
    client = AwopcHTTPClient(base_url=args.url, pin=args.pin, timeout=args.timeout)
    return run_stdio_server(client)


if __name__ == "__main__":
    raise SystemExit(main())
