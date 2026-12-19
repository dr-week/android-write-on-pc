"""Headless Cloudflare Quick Tunnel manager (`cloudflared tunnel --url ...`).

Launches `cloudflared` silently in the background (with CREATE_NO_WINDOW and a
Win32 KILL_ON_JOB_CLOSE Job Object on Windows so zero console window ever
appears and no orphaned `cloudflared.exe` ever survives if Python exits/crashes),
captures the generated `https://<random>.trycloudflare.com` URL, and surfaces
it directly to the Stealth Tray QR code popup.
"""

from __future__ import annotations

import atexit
import ctypes
import logging
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import subprocess
import sys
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
    """Locate `cloudflared` across local folder, `bin/`, PATH, WinGet, Scoop, and Choco."""
    if explicit_path:
        candidate = Path(explicit_path)
        if candidate.is_file():
            return str(candidate)
        resolved = shutil.which(explicit_path)
        if resolved:
            return resolved

    search_roots: list[Path] = []
    if getattr(sys, "frozen", False):
        search_roots.append(Path(sys.executable).resolve().parent)
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            search_roots.append(Path(meipass))
    search_roots.append(Path(__file__).resolve().parent)

    local_candidates: list[Path] = []
    for root in search_roots:
        local_candidates.extend(
            [
                root / "bin" / "cloudflared.exe",
                root / "bin" / "cloudflared",
                root / "tools" / "cloudflared.exe",
                root / "cloudflared.exe",
                root / "cloudflared",
            ]
        )
    for cand in local_candidates:
        if cand.is_file():
            return str(cand)

    on_path = shutil.which("cloudflared")
    if on_path:
        return on_path

    if platform.system().lower() == "windows":
        local_app_data = os.environ.get("LOCALAPPDATA", "")
        user_profile = os.environ.get("USERPROFILE", "")
        program_data = os.environ.get("ProgramData", r"C:\ProgramData")
        program_files = [
            os.environ.get("ProgramFiles", r"C:\Program Files"),
            os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
        ]
        win_candidates: list[Path] = [
            Path(pf) / "cloudflared" / "cloudflared.exe" for pf in program_files if pf
        ]
        if local_app_data:
            win_candidates.append(
                Path(local_app_data) / "Microsoft" / "WinGet" / "Links" / "cloudflared.exe"
            )
            winget_pkgs = Path(local_app_data) / "Microsoft" / "WinGet" / "Packages"
            if winget_pkgs.is_dir():
                for match in winget_pkgs.glob("Cloudflare.cloudflared_*/cloudflared.exe"):
                    win_candidates.append(match)
        if user_profile:
            win_candidates.append(Path(user_profile) / "scoop" / "shims" / "cloudflared.exe")
        if program_data:
            win_candidates.append(Path(program_data) / "chocolatey" / "bin" / "cloudflared.exe")

        for cand in win_candidates:
            if cand.is_file():
                return str(cand)

    return None


def _attach_windows_kill_on_close_job(proc: subprocess.Popen[str]) -> Optional[int]:
    """Bind a child process to a Win32 Job Object with KILL_ON_JOB_CLOSE.

    Guarantees `cloudflared.exe` terminates automatically when `pythonw.exe`
    exits, crashes, or is force-killed in Task Manager.
    """
    if sys.platform != "win32":
        return None
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        kernel32.CreateJobObjectW.restype = ctypes.c_void_p
        kernel32.SetInformationJobObject.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_uint32,
        ]
        kernel32.SetInformationJobObject.restype = ctypes.c_int
        kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        kernel32.AssignProcessToJobObject.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int

        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None

        # JOBOBJECT_BASIC_LIMIT_INFORMATION + IO_COUNTERS + EXTENDED_LIMIT_INFORMATION
        class _BasicLimit(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", ctypes.c_uint32),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", ctypes.c_uint32),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", ctypes.c_uint32),
                ("SchedulingClass", ctypes.c_uint32),
            ]

        class _IoCounters(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_uint64),
                ("WriteOperationCount", ctypes.c_uint64),
                ("OtherOperationCount", ctypes.c_uint64),
                ("ReadTransferCount", ctypes.c_uint64),
                ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64),
            ]

        class _ExtendedLimit(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _BasicLimit),
                ("IoInfo", _IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        job_obj_ext_limit_info = 9
        job_object_limit_kill_on_job_close = 0x2000
        info = _ExtendedLimit()
        info.BasicLimitInformation.LimitFlags = job_object_limit_kill_on_job_close

        ok = kernel32.SetInformationJobObject(
            job,
            job_obj_ext_limit_info,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not ok:
            kernel32.CloseHandle(job)
            return None

        handle = int(proc._handle)  # type: ignore[attr-defined]
        if not kernel32.AssignProcessToJobObject(job, handle):
            kernel32.CloseHandle(job)
            return None
        return int(job)
    except Exception:
        logger.debug("Could not attach Win32 Job Object to cloudflared", exc_info=True)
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
        self._job_handle: Optional[int] = None
        self._reader: Optional[threading.Thread] = None
        self._public_url: Optional[str] = None
        self._ready_event = threading.Event()
        self._lock = threading.Lock()
        self._last_error: Optional[str] = None
        atexit.register(self.stop)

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
                "cloudflared.exe not found. Double-click install_windows.bat to "
                "download it automatically (or run `winget install Cloudflare.cloudflared`)."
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

        job_handle = _attach_windows_kill_on_close_job(proc)

        with self._lock:
            self._proc = proc
            self._job_handle = job_handle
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
            job_handle = self._job_handle
            self._proc = None
            self._job_handle = None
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
        if job_handle is not None and sys.platform == "win32":
            try:
                ctypes.windll.kernel32.CloseHandle(job_handle)
            except Exception:
                pass
        reader = self._reader
        if reader is not None and reader.is_alive():
            reader.join(timeout=0.5)
