"""Unit and HTTP integration tests for Android-Write-on-PC."""

from __future__ import annotations

import json
import random
import threading
import time
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from server import ControllerHTTPServer
from typing_engine import (
    CadenceConfig,
    DryRunKeyboardBackend,
    TypingEngine,
    compute_char_delay_seconds,
    get_neighbor_key,
)


def wait_until(predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.015)
    return predicate()


class CadenceMathTests(unittest.TestCase):
    def test_punctuation_and_sentence_pauses_exceed_plain_letter_delays(self) -> None:
        cfg = CadenceConfig(wpm=65, punctuation_pauses=True)
        rng = random.Random(42)

        plain = [compute_char_delay_seconds("a", "b", cfg, rng=rng) for _ in range(50)]
        comma = [compute_char_delay_seconds(",", " ", cfg, rng=rng) for _ in range(50)]
        sentence = [
            compute_char_delay_seconds(".", " ", cfg, rng=rng) for _ in range(50)
        ]
        newline = [
            compute_char_delay_seconds("\n", "A", cfg, rng=rng) for _ in range(50)
        ]

        avg_plain = sum(plain) / len(plain)
        avg_comma = sum(comma) / len(comma)
        avg_sentence = sum(sentence) / len(sentence)
        avg_newline = sum(newline) / len(newline)

        self.assertLess(avg_plain, avg_comma)
        self.assertLess(avg_comma, avg_sentence)
        self.assertLess(avg_sentence, avg_newline)

    def test_decimal_numbers_do_not_trigger_sentence_pause(self) -> None:
        cfg = CadenceConfig(wpm=65, punctuation_pauses=True)
        rng = random.Random(7)
        # Period followed immediately by a digit ("3.14") shouldn't pause like sentence end
        decimal_delays = [
            compute_char_delay_seconds(".", "1", cfg, rng=rng) for _ in range(40)
        ]
        sentence_delays = [
            compute_char_delay_seconds(".", " ", cfg, rng=rng) for _ in range(40)
        ]
        self.assertLess(sum(decimal_delays) / 40, 0.30)
        self.assertGreater(sum(sentence_delays) / 40, 0.55)

    def test_neighbor_key_preserves_case(self) -> None:
        rng = random.Random(10)
        lower = get_neighbor_key("g", rng=rng)
        upper = get_neighbor_key("G", rng=rng)
        self.assertIsNotNone(lower)
        self.assertIsNotNone(upper)
        self.assertTrue(lower.islower())
        self.assertTrue(upper.isupper())
        self.assertIsNone(get_neighbor_key("9", rng=rng))


class TypingEngineBehaviorTests(unittest.TestCase):
    def test_types_full_text_and_handles_typos_accurately(self) -> None:
        backend = DryRunKeyboardBackend()
        # No-op sleep for instant deterministic unit test execution
        engine = TypingEngine(
            backend=backend,
            sleep_fn=lambda _: None,
            rng=random.Random(123),
        )
        try:
            text = "Hello, world! Writing from Edge on Android.\nSecond line."
            engine.enqueue(text, wpm=80, typo_rate=0.15)
            finished = wait_until(lambda: engine.status()["state"] == "idle")
            self.assertTrue(finished)
            # Even with 15% typos + backspaces, final rendered buffer must match 100%
            self.assertEqual(backend.rendered_text(), text)
            self.assertIn("<backspace>", backend.events)
        finally:
            engine.shutdown()

    def test_pause_resume_and_clear_queue(self) -> None:
        backend = DryRunKeyboardBackend()
        engine = TypingEngine(backend=backend, rng=random.Random(99))
        try:
            engine.set_paused(True)
            engine.enqueue("First paragraph that should be paused.", wpm=45)
            time.sleep(0.08)
            self.assertEqual(backend.rendered_text(), "")
            self.assertTrue(engine.status()["paused"])

            # Clear while paused should wipe queue and reset state
            status = engine.clear()
            self.assertFalse(status["paused"])
            self.assertEqual(status["remaining_chars"], 0)
            self.assertEqual(backend.rendered_text(), "")
        finally:
            engine.shutdown()


class HTTPServerIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.backend = DryRunKeyboardBackend()
        self.engine = TypingEngine(
            backend=self.backend,
            sleep_fn=lambda _: None,
            rng=random.Random(1),
        )
        self.httpd = ControllerHTTPServer(
            ("127.0.0.1", 0),
            self.engine,
            pin="2468",
            quiet_requests=True,
        )
        self.port = self.httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.engine.shutdown()

    def _request(
        self,
        path: str,
        method: str = "GET",
        payload: dict | None = None,
        pin: str | None = "2468",
    ) -> tuple[int, dict | str]:
        headers = {}
        if pin is not None:
            headers["X-Auth-Pin"] = pin
        data = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload).encode("utf-8")
        req = Request(f"{self.base_url}{path}", data=data, headers=headers, method=method)
        try:
            with urlopen(req, timeout=3) as resp:
                raw = resp.read().decode("utf-8")
                if "application/json" in resp.headers.get("Content-Type", ""):
                    return resp.status, json.loads(raw)
                return resp.status, raw
        except HTTPError as err:
            raw = err.read().decode("utf-8")
            return err.code, json.loads(raw)

    def test_serves_mobile_ui_without_pin_and_protects_api_with_pin(self) -> None:
        status_code, html = self._request("/", pin=None)
        self.assertEqual(status_code, 200)
        self.assertIn("PC Keyboard Remote", html)

        unauth_code, unauth_body = self._request("/api/status", pin=None)
        self.assertEqual(unauth_code, 401)
        self.assertTrue(unauth_body["pin_required"])

        ok_code, ok_body = self._request("/api/status", pin="2468")
        self.assertEqual(ok_code, 200)
        self.assertTrue(ok_body["ok"])

    def test_post_type_key_pause_and_clear_endpoints(self) -> None:
        code, res = self._request(
            "/type",
            method="POST",
            payload={"text": "Seamless typing!", "wpm": 90, "append_newline": True},
        )
        self.assertEqual(code, 200)
        self.assertTrue(res["ok"])

        self.assertTrue(wait_until(lambda: self.engine.status()["state"] == "idle"))
        self.assertEqual(self.backend.rendered_text(), "Seamless typing!\n")

        # Test quick special key endpoint
        key_code, _ = self._request(
            "/key",
            method="POST",
            payload={"key": "backspace", "count": 2},
        )
        self.assertEqual(key_code, 200)
        self.assertEqual(self.backend.rendered_text(), "Seamless typing")

        # Test pause & clear endpoints
        p_code, p_body = self._request("/pause", method="POST", payload={"paused": True})
        self.assertEqual(p_code, 200)
        self.assertTrue(p_body["paused"])

        c_code, c_body = self._request("/clear", method="POST", payload={})
        self.assertEqual(c_code, 200)
        self.assertFalse(c_body["paused"])


if __name__ == "__main__":
    unittest.main()
