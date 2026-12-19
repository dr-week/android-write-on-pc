"""End-to-end stdio JSON-RPC 2.0 tests for mcp_server.py."""

from __future__ import annotations

import json
import random
import subprocess
import sys
import threading
import time
import unittest

from server import ControllerHTTPServer
from typing_engine import DryRunKeyboardBackend, TypingEngine


def wait_until(predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class MCPStdioServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.backend = DryRunKeyboardBackend()
        self.engine = TypingEngine(
            backend=self.backend,
            sleep_fn=lambda _: None,
            rng=random.Random(1),
        )
        self.qr_shown = 0

        def on_show_qr() -> None:
            self.qr_shown += 1

        self.httpd = ControllerHTTPServer(
            ("127.0.0.1", 0),
            self.engine,
            pin="5678",
            quiet_requests=True,
            on_show_qr=on_show_qr,
        )
        self.port = self.httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

        self.proc = subprocess.Popen(
            [sys.executable, "mcp_server.py", "--url", self.base_url, "--pin", "5678"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )

    def tearDown(self) -> None:
        if self.proc.stdin:
            self.proc.stdin.close()
        self.proc.wait(timeout=3)
        if self.proc.stdout:
            self.proc.stdout.close()
        if self.proc.stderr:
            self.proc.stderr.close()
        self.httpd.shutdown()
        self.httpd.server_close()
        self.engine.shutdown()

    def _rpc(self, msg: dict) -> dict:
        assert self.proc.stdin is not None
        assert self.proc.stdout is not None
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        self.assertTrue(line, "Expected JSON-RPC reply line from mcp_server.py")
        return json.loads(line)

    def _notify(self, msg: dict) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()

    def _call_tool(self, req_id: int, name: str, arguments: dict | None = None) -> tuple[bool, dict]:
        resp = self._rpc(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments or {}},
            }
        )
        result = resp["result"]
        payload = json.loads(result["content"][0]["text"])
        return bool(result["isError"]), payload

    def test_mcp_lifecycle_and_all_tools(self) -> None:
        # 1. initialize + initialized notification + ping
        init = self._rpc(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2024-11-05"},
            }
        )
        self.assertEqual(init["result"]["serverInfo"]["name"], "android-write-on-pc")
        self.assertIn("tools", init["result"]["capabilities"])
        self._notify({"jsonrpc": "2.0", "method": "notifications/initialized"})

        ping = self._rpc({"jsonrpc": "2.0", "id": 2, "method": "ping"})
        self.assertEqual(ping["result"], {})

        # 2. tools/list
        listed = self._rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        names = {t["name"] for t in listed["result"]["tools"]}
        self.assertEqual(
            names,
            {
                "get_status",
                "type_text",
                "pause_or_resume",
                "clear_queue",
                "update_settings",
                "press_key",
                "show_qr_code",
            },
        )

        # 3. type_text -> verify dry-run backend typed it
        err, data = self._call_tool(
            4,
            "type_text",
            {"text": "Hello via MCP! ½ ≠ 1", "wpm": 110, "append_newline": True},
        )
        self.assertFalse(err)
        self.assertTrue(data["ok"])
        self.assertTrue(wait_until(lambda: self.engine.status()["state"] == "idle"))
        self.assertEqual(self.backend.rendered_text(), "Hello via MCP! 1/2 != 1\n")

        # 4. get_status
        err, st = self._call_tool(5, "get_status")
        self.assertFalse(err)
        self.assertEqual(st["wpm"], 110)

        # 5. update_settings
        err, updated = self._call_tool(6, "update_settings", {"wpm": 65, "shift_enter_newlines": True})
        self.assertFalse(err)
        self.assertEqual(updated["wpm"], 65)
        self.assertTrue(updated["shift_enter_newlines"])

        # 6. press_key
        err, _ = self._call_tool(7, "press_key", {"key": "backspace", "count": 2})
        self.assertFalse(err)
        self.assertEqual(self.backend.rendered_text(), "Hello via MCP! 1/2 != ")

        # 7. pause_or_resume + clear_queue
        err, paused = self._call_tool(8, "pause_or_resume", {"paused": True})
        self.assertFalse(err)
        self.assertTrue(paused["paused"])

        err, cleared = self._call_tool(9, "clear_queue")
        self.assertFalse(err)
        self.assertFalse(cleared["paused"])

        # 8. show_qr_code
        err, qr = self._call_tool(10, "show_qr_code")
        self.assertFalse(err)
        self.assertTrue(qr["ok"])
        self.assertEqual(self.qr_shown, 1)

        # 9. unknown tool returns isError=True cleanly
        err, bad = self._call_tool(11, "nonexistent_tool")
        self.assertTrue(err)
        self.assertIn("Unknown tool", bad["error"])

        # 10. invalid JSON-RPC method returns -32601
        missing = self._rpc({"jsonrpc": "2.0", "id": 12, "method": "resources/list"})
        self.assertEqual(missing["error"]["code"], -32601)


if __name__ == "__main__":
    unittest.main()
