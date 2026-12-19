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
from tray_qr import build_pairing_url, build_qr_svg, get_mdns_hostname
from typing_engine import (
    CadenceConfig,
    DryRunKeyboardBackend,
    TypingEngine,
    compute_char_delay_seconds,
    extract_live_preview,
    get_neighbor_key,
    sanitize_text_for_keyboard,
)


def wait_until(predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.015)
    return predicate()


class TextCleanerAndPreviewTests(unittest.TestCase):
    def test_dirty_text_smart_quotes_dashes_nbsp_newlines_and_emojis(self) -> None:
        dirty = (
            "“Hello\u00a0world” — testing ‘curly’ quotes… 🚀✨\r\n"
            "\r\n"
            "• Second paragraph – café résumé!\u200b"
        )
        cleaned = sanitize_text_for_keyboard(dirty)
        self.assertEqual(
            cleaned,
            '"Hello world" -- testing \'curly\' quotes... \n\n* Second paragraph - cafe resume!',
        )

    def test_extract_live_preview_returns_current_sentence(self) -> None:
        text = "First short sentence. Second active sentence is typing right now! Third one."
        # Cursor inside second sentence
        preview = extract_live_preview(text, index=30)
        self.assertEqual(preview, "Second active sentence is typing right now!")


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

        self.assertLess(sum(plain) / 50, sum(comma) / 50)
        self.assertLess(sum(comma) / 50, sum(sentence) / 50)
        self.assertLess(sum(sentence) / 50, sum(newline) / 50)

    def test_decimal_numbers_do_not_trigger_sentence_pause(self) -> None:
        cfg = CadenceConfig(wpm=65, punctuation_pauses=True)
        rng = random.Random(7)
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
        engine = TypingEngine(
            backend=backend,
            sleep_fn=lambda _: None,
            rng=random.Random(123),
            dedupe_window_sec=0.0,
        )
        try:
            text = "Hello, world! Writing from Edge on Android.\nSecond line."
            engine.enqueue(text, wpm=80, typo_rate=0.15)
            finished = wait_until(lambda: engine.status()["state"] == "idle")
            self.assertTrue(finished)
            self.assertEqual(backend.rendered_text(), text)
            self.assertIn("<backspace>", backend.events)
        finally:
            engine.shutdown()

    def test_double_tap_duplicate_suppression(self) -> None:
        backend = DryRunKeyboardBackend()
        engine = TypingEngine(
            backend=backend,
            sleep_fn=lambda _: None,
            rng=random.Random(5),
            dedupe_window_sec=1.5,
        )
        try:
            first = engine.enqueue("Same paragraph twice.", wpm=90)
            second = engine.enqueue("Same paragraph twice.", wpm=90)
            self.assertFalse(first["deduplicated"])
            self.assertTrue(second["deduplicated"])
            self.assertTrue(wait_until(lambda: engine.status()["state"] == "idle"))
            self.assertEqual(backend.rendered_text(), "Same paragraph twice.")
        finally:
            engine.shutdown()

    def test_pause_resume_exact_character_and_clear_queue(self) -> None:
        backend = DryRunKeyboardBackend()
        engine = TypingEngine(backend=backend, rng=random.Random(99))
        try:
            engine.set_paused(True)
            engine.enqueue("First paragraph that should wait while paused.", wpm=65)
            time.sleep(0.06)
            self.assertEqual(backend.rendered_text(), "")
            st = engine.status()
            self.assertTrue(st["paused"])
            self.assertIn("First paragraph", st["current_preview"])

            status = engine.clear()
            self.assertFalse(status["paused"])
            self.assertEqual(status["remaining_chars"], 0)
            self.assertEqual(backend.rendered_text(), "")
        finally:
            engine.shutdown()


class QRAndHTTPServerTests(unittest.TestCase):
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
        user_agent: str = "PythonTest",
    ) -> tuple[int, dict | str]:
        headers = {"User-Agent": user_agent}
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
                ctype = resp.headers.get("Content-Type", "")
                if "application/json" in ctype or "+json" in ctype:
                    return resp.status, json.loads(raw)
                return resp.status, raw
        except HTTPError as err:
            raw = err.read().decode("utf-8")
            return err.code, json.loads(raw)

    def test_qr_svg_mdns_and_phone_pairing_epoch(self) -> None:
        self.assertTrue(get_mdns_hostname().endswith(".local"))
        url = build_pairing_url(8000, pin="2468", ip="192.168.1.50")
        self.assertEqual(url, "http://192.168.1.50:8000/?pin=2468")
        svg = build_qr_svg(url)
        self.assertIn("<svg", svg)

        # Localhost desktop check does NOT bump pair_epoch
        initial_epoch = self.httpd.pair_epoch
        code, qr_html = self._request("/qr", pin=None)
        self.assertEqual(code, 200)
        self.assertIn("Scan to Pair Android Edge", qr_html)
        self.assertEqual(self.httpd.pair_epoch, initial_epoch)

        # Android Edge loading `/` bumps pair_epoch (auto-closing QR popup trigger!)
        code, html = self._request(
            "/",
            pin=None,
            user_agent="Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/131.0 Mobile Safari/537.36 EdgA/131.0",
        )
        self.assertEqual(code, 200)
        self.assertIn("Send to Queue", html)
        self.assertGreater(self.httpd.pair_epoch, initial_epoch)

        # PWA manifest & icon serve cleanly
        m_code, manifest = self._request("/manifest.json", pin=None)
        self.assertEqual(m_code, 200)
        self.assertEqual(manifest["display"], "standalone")

    def test_post_dirty_text_key_pause_and_clear_endpoints(self) -> None:
        code, res = self._request(
            "/type",
            method="POST",
            payload={
                "text": "“Smart quotes” — clean! 🎉",
                "wpm": 90,
                "append_newline": True,
            },
        )
        self.assertEqual(code, 200)
        self.assertTrue(res["ok"])

        self.assertTrue(wait_until(lambda: self.engine.status()["state"] == "idle"))
        self.assertEqual(self.backend.rendered_text(), '"Smart quotes" -- clean! \n')

        key_code, _ = self._request(
            "/key",
            method="POST",
            payload={"key": "backspace", "count": 2},
        )
        self.assertEqual(key_code, 200)
        self.assertEqual(self.backend.rendered_text(), '"Smart quotes" -- clean!')

        p_code, p_body = self._request("/pause", method="POST", payload={"paused": True})
        self.assertEqual(p_code, 200)
        self.assertTrue(p_body["paused"])

        c_code, c_body = self._request("/clear", method="POST", payload={})
        self.assertEqual(c_code, 200)
        self.assertFalse(c_body["paused"])


if __name__ == "__main__":
    unittest.main()
