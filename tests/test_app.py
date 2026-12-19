"""Fast unit, concurrency, security, and HTTP API tests for Android-Write-on-PC."""

from __future__ import annotations

import json
from pathlib import Path
import random
import socket
import tempfile
import threading
import time
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from server import ControllerHTTPServer
from tray_qr import build_pairing_url, build_qr_svg, get_mdns_hostname
from tunnel import (
    CloudflareQuickTunnel,
    extract_trycloudflare_url,
    generate_random_pin,
)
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
        time.sleep(0.01)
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

    def test_fractions_math_currency_latin_and_lone_surrogates(self) -> None:
        self.assertEqual(sanitize_text_for_keyboard("½ cup and ¾ inch"), "1/2 cup and 3/4 inch")
        self.assertEqual(sanitize_text_for_keyboard("4 ≠ 5, 2 × 3 ≤ 7 ≥ 1"), "4 != 5, 2 x 3 <= 7 >= 1")
        self.assertEqual(sanitize_text_for_keyboard("Straße, Søren, Łódź"), "Strasse, Soren, Lodz")
        self.assertEqual(sanitize_text_for_keyboard("a → b ⇒ c"), "a -> b => c")
        self.assertEqual(sanitize_text_for_keyboard("€100 £50 25°C"), "EUR 100 GBP 50 25 degC")
        # Lone UTF-16 surrogates stripped even when ascii_clean=False
        self.assertEqual(sanitize_text_for_keyboard("hi\ud83dthere", ascii_clean=False), "hithere")

    def test_extract_live_preview_returns_current_sentence(self) -> None:
        text = "First short sentence. Second active sentence is typing right now! Third one."
        preview = extract_live_preview(text, index=30)
        self.assertEqual(preview, "Second active sentence is typing right now!")


class CloudflareTunnelUnitTests(unittest.TestCase):
    def test_extract_trycloudflare_url_ignores_api_control_host(self) -> None:
        self.assertIsNone(
            extract_trycloudflare_url("INF Requesting tunnel from https://api.trycloudflare.com")
        )
        self.assertEqual(
            extract_trycloudflare_url(
                "2026-12-19T10:00:00Z INF |  https://quiet-river-4821.trycloudflare.com  |"
            ),
            "https://quiet-river-4821.trycloudflare.com",
        )

    def test_generate_random_pin_4_digits(self) -> None:
        for _ in range(25):
            pin = generate_random_pin(4)
            self.assertEqual(len(pin), 4)
            self.assertTrue(pin.isdigit())

    def test_mock_cloudflared_subprocess_lifecycle(self) -> None:
        import sys

        with tempfile.TemporaryDirectory() as tmp:
            if sys.platform == "win32":
                fake_bin = Path(tmp) / "fake_cloudflared.cmd"
                fake_bin.write_text(
                    "@echo off\r\n"
                    "echo INF Requesting new Quick Tunnel on https://api.trycloudflare.com\r\n"
                    "echo INF ^| https://amber-breeze-9012.trycloudflare.com ^|\r\n"
                    "ping -n 11 127.0.0.1 >nul\r\n",
                    encoding="utf-8",
                )
            else:
                fake_bin = Path(tmp) / "fake_cloudflared.sh"
                fake_bin.write_text(
                    "#!/usr/bin/env bash\n"
                    "echo 'INF Requesting new Quick Tunnel on https://api.trycloudflare.com'\n"
                    "echo 'INF | https://amber-breeze-9012.trycloudflare.com |'\n"
                    "exec sleep 10\n",
                    encoding="utf-8",
                )
                fake_bin.chmod(0o755)

            mgr = CloudflareQuickTunnel(8000, binary_path=str(fake_bin))
            try:
                url = mgr.start(wait_timeout=5.0)
                self.assertEqual(url, "https://amber-breeze-9012.trycloudflare.com")
                self.assertTrue(mgr.is_running)
            finally:
                mgr.stop()
            self.assertFalse(mgr.is_running)

    def test_frozen_meipass_cloudflared_lookup(self) -> None:
        from unittest.mock import patch
        from tunnel import find_cloudflared_binary

        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = Path(tmp) / "bin"
            bin_dir.mkdir()
            fake_cf = bin_dir / "cloudflared.exe"
            fake_cf.write_bytes(b"fake")

            with patch("tunnel.sys.frozen", True, create=True), patch(
                "tunnel.sys._MEIPASS", tmp, create=True
            ), patch("tunnel.sys.executable", str(Path(tmp) / "other" / "KeyboardBridge.exe")):
                found = find_cloudflared_binary()
                self.assertEqual(found, str(fake_cf))

    def test_no_tunnel_flag_parses(self) -> None:
        from server import build_arg_parser

        args = build_arg_parser().parse_args(["--no-tunnel"])
        self.assertTrue(args.no_tunnel)
        self.assertFalse(args.tunnel)


class CadenceMathTests(unittest.TestCase):
    def test_punctuation_and_sentence_pauses_exceed_plain_letter_delays(self) -> None:
        cfg = CadenceConfig(wpm=65, punctuation_pauses=True)
        rng = random.Random(42)

        plain = [compute_char_delay_seconds("a", "b", cfg, rng=rng) for _ in range(50)]
        comma = [compute_char_delay_seconds(",", " ", cfg, rng=rng) for _ in range(50)]
        sentence = [compute_char_delay_seconds(".", " ", cfg, rng=rng) for _ in range(50)]
        newline = [compute_char_delay_seconds("\n", "A", cfg, rng=rng) for _ in range(50)]

        self.assertLess(sum(plain) / 50, sum(comma) / 50)
        self.assertLess(sum(comma) / 50, sum(sentence) / 50)
        self.assertLess(sum(sentence) / 50, sum(newline) / 50)

    def test_decimal_numbers_do_not_trigger_sentence_pause(self) -> None:
        cfg = CadenceConfig(wpm=65, punctuation_pauses=True)
        rng = random.Random(7)
        decimal_delays = [compute_char_delay_seconds(".", "1", cfg, rng=rng) for _ in range(40)]
        sentence_delays = [compute_char_delay_seconds(".", " ", cfg, rng=rng) for _ in range(40)]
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
    def test_types_full_text_handles_typos_and_shift_enter(self) -> None:
        backend = DryRunKeyboardBackend()
        engine = TypingEngine(
            backend=backend,
            sleep_fn=lambda _: None,
            rng=random.Random(123),
            dedupe_window_sec=0.0,
        )
        try:
            text = "Hello, world! Writing from Edge.\nSecond line."
            engine.enqueue(text, wpm=80, typo_rate=0.15, shift_enter_newlines=True)
            self.assertTrue(wait_until(lambda: engine.status()["state"] == "idle"))
            self.assertEqual(backend.rendered_text(), text)
            self.assertIn("<backspace>", backend.events)
            self.assertIn("<shift+enter>", backend.events)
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

    def test_pause_listener_and_resume_during_countdown(self) -> None:
        backend = DryRunKeyboardBackend()
        events: list[bool] = []
        engine = TypingEngine(backend=backend, rng=random.Random(99))
        engine.add_pause_listener(events.append)
        try:
            engine.enqueue("Countdown test", wpm=120, countdown_sec=0.6)
            self.assertTrue(wait_until(lambda: engine.status()["state"] == "countdown"))
            engine.set_paused(True)
            self.assertEqual(engine.status()["state"], "paused")
            engine.set_paused(False)
            # Immediately after resuming mid-countdown, state stays 'countdown' (no 'typing' glitch)
            self.assertEqual(engine.status()["state"], "countdown")
            self.assertEqual(events, [True, False])
            engine.clear()
            self.assertEqual(engine.status()["state"], "idle")
        finally:
            engine.shutdown()


class QRAndHTTPServerSecurityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.backend = DryRunKeyboardBackend()
        self.engine = TypingEngine(
            backend=self.backend,
            sleep_fn=lambda _: None,
            rng=random.Random(1),
        )
        self.qr_calls = 0

        def on_show_qr() -> None:
            self.qr_calls += 1

        self.httpd = ControllerHTTPServer(
            ("127.0.0.1", 0),
            self.engine,
            pin="2468",
            tunnel_url="https://demo-bridge-777.trycloudflare.com",
            quiet_requests=True,
            on_show_qr=on_show_qr,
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
        payload: dict | str | None = None,
        pin: str | None = "2468",
        user_agent: str = "PythonTest",
        content_type: str = "application/json",
        extra_headers: dict | None = None,
    ) -> tuple[int, dict | str]:
        headers = {"User-Agent": user_agent}
        if pin is not None:
            headers["X-Auth-Pin"] = pin
        if extra_headers:
            headers.update(extra_headers)
        data = None
        if payload is not None:
            headers["Content-Type"] = content_type
            raw_str = payload if isinstance(payload, str) else json.dumps(payload)
            data = raw_str.encode("utf-8")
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

    def test_qr_tunnel_url_proxy_pin_protection_and_auto_close_epoch(self) -> None:
        self.assertTrue(get_mdns_hostname().endswith(".local"))
        t_url = build_pairing_url(
            8000,
            pin="24&68",
            base_url="https://demo-bridge-777.trycloudflare.com",
        )
        self.assertEqual(t_url, "https://demo-bridge-777.trycloudflare.com/?pin=24%2668")
        svg = build_qr_svg(t_url)
        self.assertIn("<svg", svg)

        initial_epoch = self.httpd.pair_epoch
        code, qr_html = self._request("/qr", pin=None)
        self.assertEqual(code, 200)
        self.assertIn("https://demo-bridge-777.trycloudflare.com", qr_html)
        self.assertEqual(self.httpd.pair_epoch, initial_epoch)

        cf_code, cf_err = self._request(
            "/qr", pin=None, extra_headers={"CF-Connecting-IP": "203.0.113.42"}
        )
        self.assertEqual(cf_code, 401)
        self.assertTrue(cf_err["pin_required"])

        self._request(
            "/",
            pin=None,
            user_agent="RandomBot/1.0",
            extra_headers={"CF-Connecting-IP": "198.51.100.9"},
        )
        self.assertEqual(self.httpd.pair_epoch, initial_epoch)

        code, html = self._request(
            "/?pin=2468",
            pin=None,
            user_agent="Mozilla/5.0 (Linux; Android 14) Mobile EdgA/131.0",
            extra_headers={"CF-Connecting-IP": "203.0.113.42"},
        )
        self.assertEqual(code, 200)
        self.assertIn("Send to Queue", html)
        self.assertGreater(self.httpd.pair_epoch, initial_epoch)

        m_code, manifest = self._request("/manifest.json", pin=None)
        self.assertEqual(m_code, 200)
        self.assertEqual(manifest["display"], "standalone")

    def test_csrf_non_ascii_pin_nan_inf_and_rate_limit(self) -> None:
        # Cross-site POST rejected
        c1, _ = self._request(
            "/type",
            method="POST",
            payload={"text": "evil"},
            extra_headers={"Origin": "https://evil.example"},
        )
        self.assertEqual(c1, 403)

        # Active Cloudflare Quick Tunnel HTTPS Origin allowed even if Host is rewritten to 127.0.0.1
        c_tunnel, _ = self._request(
            "/settings",
            method="POST",
            payload={"wpm": 65},
            extra_headers={
                "Origin": "https://demo-bridge-777.trycloudflare.com",
                "CF-Connecting-IP": "203.0.113.42",
            },
        )
        self.assertEqual(c_tunnel, 200)

        c2, _ = self._request(
            "/type",
            method="POST",
            payload={"text": "evil"},
            extra_headers={"Sec-Fetch-Site": "cross-site"},
        )
        self.assertEqual(c2, 403)

        # text/plain simple-request CSRF rejected with 415
        c3, _ = self._request(
            "/type",
            method="POST",
            payload='{"text": "evil"}',
            content_type="text/plain",
        )
        self.assertEqual(c3, 415)

        # Non-ASCII PIN returns clean 401 instead of TypeError crash (use distinct IP)
        c4, _ = self._request(
            "/api/status",
            pin="café",
            extra_headers={"X-Forwarded-For": "10.0.0.99"},
        )
        self.assertEqual(c4, 401)

        # NaN / Infinity / Overflow numeric params return clean 400
        for bad_payload in (
            {"text": "hi", "wpm": "1e999"},
            {"text": "hi", "countdown": "nan"},
            {"text": "hi", "typo_rate": "inf"},
            {"text": "hi", "wpm": [65]},
            {"text": "hi", "wpm": True},
        ):
            code, _ = self._request("/type", method="POST", payload=bad_payload)
            self.assertEqual(code, 400, f"Expected 400 for {bad_payload}")

        # Local-only show-qr blocked over Cloudflare Tunnel proxy
        blocked, _ = self._request(
            "/api/local/show-qr",
            method="POST",
            payload={},
            extra_headers={"CF-Connecting-IP": "203.0.113.5"},
        )
        self.assertEqual(blocked, 403)

        # Local-only show-qr succeeds from direct localhost
        allowed, body = self._request("/api/local/show-qr", method="POST", payload={})
        self.assertEqual(allowed, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(self.qr_calls, 1)

        # PIN brute-force rate limiter triggers 429 after 5 bad attempts
        for _ in range(5):
            r_code, _ = self._request(
                "/api/status",
                pin="0000",
                extra_headers={"X-Forwarded-For": "10.0.0.77"},
            )
            self.assertEqual(r_code, 401)
        lock_code, _ = self._request(
            "/api/status",
            pin="2468",
            extra_headers={"X-Forwarded-For": "10.0.0.77"},
        )
        self.assertEqual(lock_code, 429)

    def test_post_dirty_text_key_pause_and_clear_endpoints(self) -> None:
        code, res = self._request(
            "/type",
            method="POST",
            payload={
                "text": "“Smart quotes” — clean ½ ≠ 1! 🎉",
                "wpm": 90,
                "append_newline": True,
            },
        )
        self.assertEqual(code, 200)
        self.assertTrue(res["ok"])
        self.assertTrue(wait_until(lambda: self.engine.status()["state"] == "idle"))
        self.assertEqual(self.backend.rendered_text(), '"Smart quotes" -- clean 1/2 != 1! \n')

        key_code, _ = self._request(
            "/key", method="POST", payload={"key": "backspace", "count": 2}
        )
        self.assertEqual(key_code, 200)
        self.assertEqual(self.backend.rendered_text(), '"Smart quotes" -- clean 1/2 != 1!')

        # Simulate abrupt mid-request socket drop (must not break server)
        with socket.create_connection(("127.0.0.1", self.port), timeout=2) as sock:
            sock.sendall(b"GET /api/status HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        # Server still healthy right after
        h_code, h_body = self._request("/healthz", pin=None)
        self.assertEqual(h_code, 200)
        self.assertEqual(h_body["app"], "android-write-on-pc")


if __name__ == "__main__":
    unittest.main()
