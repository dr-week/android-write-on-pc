"""Headless Cloudflare Quick Tunnel manager (`cloudflared tunnel --url ...`).

Launches `cloudflared` silently in the background (with CREATE_NO_WINDOW on
Windows so zero console window ever appears), captures the generated
`https://<random>.trycloudflare.com` URL, and surfaces it directly to the
Stealth Tray QR code popup so Android Edge can pair across 4G/5G or strict
routers with zero firewall rules or Cloudflare account setup.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import subprocess
import threading
from typing import Optional

logger = logging.getLogger("android_write_on_pc")

TRYCLOUDFLARE_URL_RE = re.compile(
    r"https://[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*\.trycloudflare\.com\b"
)


def extract_trycloudflare_url(line: str) -> Optional[str]:
    """Extract a Quick Tunnel `https://*.trycloudflare.com` URL from a log line."""
    match = TRYCLOUDFLARE_URL_RE.search(line)
    if not match:
        return None
    url = match.group(0)
    # Ignore api.trycloudflare.com control plane endpoint mentioned in logs
    if url.lower() == "https://api.trycloudflare.com":
        return None
    return url


def generate_random_pin(digits: int = 4) -> str:
    """Generate a cryptographically random N-digit PIN (e.g. '4829')."""
    digits = max(4, min(8, int(digits)))
    low = 10 ** (digits - 1)
    span = (10**digits) - low
    return str(low + secrets.randbelow(span))


def find_cloudflared_binary(explicit_path: Optional[str] = None) -> Optional[str]:
    """Locate `cloudflared` on PATH, in the project directory, or common Windows paths."""
    if explicit_path:
        candidate = Path(explicit_path)
        if candidate.is_file():
            return str(candidate)
        resolved = shutil.which(explicit_path)
        if resolved:
            return resolved

    base_dir = Path(__file__).resolve().parent
    for local_name in ("cloudflared.exe", "cloudflared"):
        local_bin = base_dir / local_name
        if local_bin.is_file():
            return str(local_bin)

    on_path = shutil.which("cloudflared")
    if on_path:
        return on_path

    if platform.system().lower() == "windows":
        program_files = [
            os.environ.get("ProgramFiles", r"C:\Program Files"),
            os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
            os.environ.get("LOCALAPPDATA", ""),
        ]
        win_candidates = [
            Path(pf) / "cloudflared" / "cloudflared.exe"
            for pf in program_files
            if pf
        ] + [
            Path(os.environ.get("LOCALAPPDATA", ""))
            / "Microsoft"
            / "WinGet"
            / "Links"
            / "cloudflared.exe"
        ]
        for cand in win_candidates:
            if cand.is_file():
                return str(cand)

    return None


class CloudflareQuickTunnel:
    """Manages a background `cloudflared tunnel --url http://127.0.0.1:<port>` process."""

    def __init__(
        self,
        local_port: int,
        *,
        binary_path: Optional[str] = None,
    ) -> None:
        self._local_port = int(local_port)
        self._binary_path = binary_path
        self._proc: Optional[subprocess.Popen[str]] = None
        self._public_url: Optional[str] = None
        self._ready_event = threading.Event()
        self._lock = threading.Lock()
        self._last_error: Optional[str] = None

    @property
    def public_url(self) -> Optional[str]:
        with self._lock:
            return self._public_url

    @property
    def last_error(self) -> Optional[str]:
        with self._lock:
            return self._last_error

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def start(self, wait_timeout: float = 15.0) -> Optional[str]:
        """Launch `cloudflared` silently and wait up to `wait_timeout`s for the URL."""
        binary = find_cloudflared_binary(self._binary_path)
        if not binary:
            msg = (
                "cloudflared binary not found. Install via `winget install Cloudflare.cloudflared` "
                "or drop `cloudflared.exe` into this folder."
            )
            with self._lock:
                self._last_error = msg
            logger.warning(msg)
            return None

        cmd = [
            binary,
            "tunnel",
            "--no-autoupdate",
            "--url",
            f"http://127.0.0.1:{self._local_port}",
        ]

        popen_kwargs: dict = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "stdin": subprocess.DEVNULL,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "bufsize": 1,
        }

        # Ensure 100% headless execution on Windows (zero console window flash)
        if platform.system().lower() == "windows":
            create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            popen_kwargs["creationflags"] = create_no_window

        try:
            proc = subprocess.Popen(cmd, **popen_kwargs)
        except OSError as exc:
            msg = f"Failed to launch cloudflared ({exc})"
            with self._lock:
                self._last_error = msg
            logger.warning(msg)
            return None

        with self._lock:
            self._proc = proc
            self._public_url = None
            self._last_error = None
            self._ready_event.clear()

        self._reader = threading.Thread(
            target=self._consume_output,
            args=(proc,),
            name="cloudflared-log-reader",
            daemon=True,
        )
        self._reader.start()

        self._ready_event.wait(timeout=max(0.5, wait_timeout))
        return self.public_url

    def _consume_output(self, proc: subprocess.Popen[str]) -> None:
        assert proc.stdout is not None
        try:
            for line in proc.stdout:
                url = extract_trycloudflare_url(line)
                if url and self.public_url is None:
                    with self._lock:
                        self._public_url = url
                    logger.info("Cloudflare Quick Tunnel active: %s", url)
                    self._ready_event.set()
        except Exception as exc:  # pragma: no cover
            logger.debug("cloudflared output stream closed: %s", exc)
        finally:
            try:
                proc.stdout.close()
            except Exception:
                pass
            if not self._ready_event.is_set():
                with self._lock:
                    if self._last_error is None:
                        self._last_error = "cloudflared exited before issuing a tunnel URL"
                self._ready_event.set()

    def stop(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
            self._public_url = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        reader = getattr(self, "_reader", None)
        if reader is not None and reader.is_alive():
            reader.join(timeout=0.5)
