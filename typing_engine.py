"""Human-cadence typing engine powered by pynput.

Adapted from the keystroke cadence principles in pc-style/typesim:
- Randomized inter-character delays scaled to a target WPM
- Natural thinking pauses after commas/clauses, sentence endings, and newlines
- Smart text sanitizer (curly quotes, em-dashes, non-breaking spaces, emoji stripping)
- Live queue sentence preview and duplicate double-tap suppression
- Thread-safe queue, pause/resume, countdown delay, and instant clear/stop
- Silent global hotkeys on Windows (Ctrl+Alt+P to pause/resume, Ctrl+Alt+X to clear)
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import hashlib
import logging
import random
import threading
import time
import unicodedata
from typing import Callable, Deque, Optional, Protocol

logger = logging.getLogger("android_write_on_pc")

# Smart punctuation & typography replacements for clean physical-keyboard output
SMART_CHAR_MAP: dict[str, str] = {
    "\u2018": "'",  # ‘
    "\u2019": "'",  # ’
    "\u201a": "'",  # ‚
    "\u201b": "'",  # ‛
    "\u2032": "'",  # ′ (prime)
    "\u02bc": "'",  # ʼ
    "\u201c": '"',  # “
    "\u201d": '"',  # ”
    "\u201e": '"',  # „
    "\u201f": '"',  # ‟
    "\u2033": '"',  # ″ (double prime)
    "\u00ab": '"',  # «
    "\u00bb": '"',  # »
    "\u2013": "-",  # – (en-dash)
    "\u2014": "--",  # — (em-dash)
    "\u2015": "--",  # ― (horizontal bar)
    "\u2212": "-",  # − (minus sign)
    "\u2010": "-",  # ‐ (hyphen)
    "\u2011": "-",  # ‑ (non-breaking hyphen)
    "\u2026": "...",  # … (ellipsis)
    "\u2022": "*",  # • (bullet)
    "\u00b7": "*",  # · (middle dot)
    "\u00a0": " ",  # non-breaking space
    "\u202f": " ",  # narrow no-break space
    "\u2009": " ",  # thin space
    "\u2007": " ",  # figure space
    "\u200b": "",  # zero-width space
    "\u200c": "",  # zero-width non-joiner
    "\u200d": "",  # zero-width joiner
    "\ufeff": "",  # BOM / zero-width no-break space
    "\ufe0f": "",  # emoji variation selector-16
    "\ufe0e": "",  # text variation selector-15
}


def sanitize_text_for_keyboard(text: str, *, ascii_clean: bool = True) -> str:
    """Normalize line breaks, convert smart quotes/dashes, and strip emojis.

    Ensures text copied from websites, Docs, or Notes apps types cleanly via
    OS-level keyboard events without dropped or mangled characters.
    """
    if not text:
        return ""

    # 1. Normalize Windows/Mac/Unicode line breaks cleanly to \n (mapped to Enter key)
    normalized = (
        text.replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\u2028", "\n")  # Unicode line separator
        .replace("\u2029", "\n\n")  # Unicode paragraph separator
    )

    if not ascii_clean:
        return normalized

    out: list[str] = []
    for ch in normalized:
        if ch in ("\n", "\t"):
            out.append(ch)
            continue
        if ch in SMART_CHAR_MAP:
            out.append(SMART_CHAR_MAP[ch])
            continue
        code = ord(ch)
        # Standard printable ASCII passes straight through
        if 32 <= code <= 126:
            out.append(ch)
            continue
        # Control characters other than \n and \t are dropped
        cat = unicodedata.category(ch)
        if cat.startswith("C"):
            continue
        # Drop emojis and pictographic / astral symbols (U+10000+ or So category)
        if code > 0xFFFF or cat == "So":
            continue
        # Attempt NFKD decomposition for accented Latin letters (e.g., é -> e, ñ -> n)
        # so standard US/English Windows keyboard layouts never stall on dead keys
        decomposed = unicodedata.normalize("NFKD", ch)
        ascii_piece = "".join(
            SMART_CHAR_MAP.get(c, c)
            for c in decomposed
            if (32 <= ord(c) <= 126) or c in SMART_CHAR_MAP
        )
        if ascii_piece:
            out.append(ascii_piece)

    return "".join(out)


# QWERTY neighbor map for optional realistic typo simulation
KEYBOARD_NEIGHBORS: dict[str, list[str]] = {
    "q": ["w", "a"],
    "w": ["q", "e", "a", "s"],
    "e": ["w", "r", "s", "d"],
    "r": ["e", "t", "d", "f"],
    "t": ["r", "y", "f", "g"],
    "y": ["t", "u", "g", "h"],
    "u": ["y", "i", "h", "j"],
    "i": ["u", "o", "j", "k"],
    "o": ["i", "p", "k", "l"],
    "p": ["o", "l"],
    "a": ["q", "w", "s", "z"],
    "s": ["a", "w", "e", "d", "x", "z"],
    "d": ["s", "e", "r", "f", "c", "x"],
    "f": ["d", "r", "t", "g", "v", "c"],
    "g": ["f", "t", "y", "h", "b", "v"],
    "h": ["g", "y", "u", "j", "n", "b"],
    "j": ["h", "u", "i", "k", "m", "n"],
    "k": ["j", "i", "o", "l", "m"],
    "l": ["k", "o", "p"],
    "z": ["a", "s", "x"],
    "x": ["z", "s", "d", "c"],
    "c": ["x", "d", "f", "v"],
    "v": ["c", "f", "g", "b"],
    "b": ["v", "g", "h", "n"],
    "n": ["b", "h", "j", "m"],
    "m": ["n", "j", "k"],
}


def get_neighbor_key(char: str, rng: random.Random | None = None) -> Optional[str]:
    """Return a neighboring QWERTY key preserving case, or None if not mapped."""
    picker = rng or random
    neighbors = KEYBOARD_NEIGHBORS.get(char.lower())
    if not neighbors:
        return None
    chosen = picker.choice(neighbors)
    return chosen.upper() if char.isupper() else chosen


class KeyboardBackend(Protocol):
    """Protocol for OS-level keystroke emission (injectable for headless tests)."""

    def type_char(self, char: str) -> None: ...

    def press_key(self, key_name: str, count: int = 1) -> None: ...


class PynputKeyboardBackend:
    """OS-level keyboard backend using pynput.keyboard.Controller."""

    def __init__(self) -> None:
        from pynput.keyboard import Controller, Key

        self._controller = Controller()
        self._Key = Key
        self._special_keys = {
            "backspace": Key.backspace,
            "enter": Key.enter,
            "tab": Key.tab,
            "space": Key.space,
            "esc": Key.esc,
            "up": Key.up,
            "down": Key.down,
            "left": Key.left,
            "right": Key.right,
            "delete": Key.delete,
            "home": Key.home,
            "end": Key.end,
        }

    def type_char(self, char: str) -> None:
        if char == "\n":
            self._controller.press(self._Key.enter)
            self._controller.release(self._Key.enter)
        elif char == "\t":
            self._controller.press(self._Key.tab)
            self._controller.release(self._Key.tab)
        else:
            self._controller.type(char)

    def press_key(self, key_name: str, count: int = 1) -> None:
        key = self._special_keys.get(key_name.lower())
        if key is None:
            raise ValueError(f"Unsupported special key: {key_name}")
        for idx in range(max(1, count)):
            self._controller.press(key)
            self._controller.release(key)
            if idx + 1 < count:
                time.sleep(0.012)


class DryRunKeyboardBackend:
    """In-memory keyboard backend for tests and non-GUI environments."""

    def __init__(self) -> None:
        self.events: list[str] = []
        self.buffer: list[str] = []
        self._lock = threading.Lock()

    def type_char(self, char: str) -> None:
        with self._lock:
            self.events.append(char)
            self.buffer.append(char)

    def press_key(self, key_name: str, count: int = 1) -> None:
        key = key_name.lower()
        with self._lock:
            for _ in range(max(1, count)):
                self.events.append(f"<{key}>")
                if key == "backspace":
                    if self.buffer:
                        self.buffer.pop()
                elif key == "enter":
                    self.buffer.append("\n")
                elif key == "tab":
                    self.buffer.append("\t")
                elif key == "space":
                    self.buffer.append(" ")

    def rendered_text(self) -> str:
        with self._lock:
            return "".join(self.buffer)


@dataclass
class CadenceConfig:
    """Configurable human typing cadence settings."""

    wpm: int = 65
    punctuation_pauses: bool = True
    typo_rate: float = 0.0  # 0.0 disables typos by default; e.g. 0.02 = 2%
    clean_text: bool = True
    # Reference baseline at 65 WPM (~92 ms average base keystroke interval)
    sentence_pause_ms: tuple[int, int] = (420, 1150)
    clause_pause_ms: tuple[int, int] = (160, 420)
    newline_pause_ms: tuple[int, int] = (600, 1500)
    word_pause_ms: tuple[int, int] = (25, 95)

    def clamp(self) -> "CadenceConfig":
        self.wpm = max(15, min(220, int(self.wpm)))
        self.typo_rate = max(0.0, min(0.20, float(self.typo_rate)))
        return self


@dataclass
class TypingJob:
    """A queued block of text to type."""

    job_id: int
    text: str
    countdown_sec: float = 0.0


def extract_live_preview(text: str, index: int, max_len: int = 64) -> str:
    """Build a compact 1-line preview of the active sentence/window around `index`."""
    if not text:
        return ""
    idx = max(0, min(index, len(text) - 1))

    # Find start of current sentence or line
    sent_start = 0
    for pos in range(idx - 1, -1, -1):
        if text[pos] == "\n":
            sent_start = pos + 1
            break
        if text[pos] in ".!?" and pos + 1 < len(text) and text[pos + 1] in " \n\t":
            sent_start = pos + 2
            break

    # Find end of current sentence or line
    sent_end = len(text)
    for pos in range(idx, len(text)):
        if text[pos] == "\n":
            sent_end = pos
            break
        if text[pos] in ".!?" and (pos + 1 == len(text) or text[pos + 1] in " \n\t"):
            sent_end = pos + 1
            break

    snippet = text[sent_start:sent_end].replace("\n", " ").replace("\t", " ").strip()
    if not snippet:
        # Fallback window around cursor if cursor is currently on blank lines
        win_start = max(0, idx - 15)
        snippet = text[win_start : win_start + max_len].replace("\n", " ↵ ").strip()

    if len(snippet) <= max_len:
        return snippet

    # Center window around relative cursor position inside long sentences
    rel = max(0, idx - sent_start)
    half = max_len // 2
    start = max(0, min(rel - half + 8, len(snippet) - max_len))
    window = snippet[start : start + max_len].strip()
    prefix = "…" if start > 0 else ""
    suffix = "…" if start + max_len < len(snippet) else ""
    return f"{prefix}{window}{suffix}"


def compute_char_delay_seconds(
    char: str,
    next_char: Optional[str],
    cfg: CadenceConfig,
    rng: random.Random | None = None,
) -> float:
    """Compute realistic delay after typing `char` for the target WPM."""
    picker = rng or random
    wpm = max(15, min(220, cfg.wpm))

    if wpm >= 220:
        return picker.uniform(0.006, 0.018)

    mean_char_sec = 12.0 / wpm
    base_sec = mean_char_sec * picker.uniform(0.45, 1.15)

    # Shifted characters / uppercase take slightly longer than lowercase letters
    if char.isupper() or char in '!@#$%^&*()_+{}|:"<>?~':
        base_sec *= picker.uniform(1.08, 1.28)

    if not cfg.punctuation_pauses:
        return base_sec

    pause_scale = max(0.35, min(1.75, (65.0 / wpm) ** 0.7))

    extra_ms = 0.0
    if char == "\n":
        extra_ms = picker.uniform(*cfg.newline_pause_ms) * pause_scale
    elif char in ".!?" and (next_char is None or next_char in " \n\t\"')"):
        extra_ms = picker.uniform(*cfg.sentence_pause_ms) * pause_scale
    elif char in ",;:" and (next_char is None or next_char in " \n\t"):
        extra_ms = picker.uniform(*cfg.clause_pause_ms) * pause_scale
    elif char == " ":
        extra_ms = picker.uniform(*cfg.word_pause_ms) * pause_scale
        if picker.random() < 0.06:
            extra_ms += picker.uniform(140, 360) * pause_scale

    return base_sec + (extra_ms / 1000.0)


class TypingEngine:
    """Background worker that drains queued text jobs using human cadence."""

    def __init__(
        self,
        backend: Optional[KeyboardBackend] = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        rng: Optional[random.Random] = None,
        dedupe_window_sec: float = 1.25,
    ) -> None:
        self._backend: KeyboardBackend = backend or PynputKeyboardBackend()
        self._sleep = sleep_fn
        self._rng = rng or random.Random()
        self._dedupe_window_sec = max(0.0, dedupe_window_sec)

        self._lock = threading.RLock()
        self._wake_event = threading.Event()
        self._queue: Deque[TypingJob] = deque()
        self._config = CadenceConfig()

        self._paused = False
        self._abort_current = False
        self._shutdown = False
        self._next_job_id = 1

        # Double-tap duplicate guard
        self._last_enqueue_hash: Optional[str] = None
        self._last_enqueue_time: float = 0.0

        # Live telemetry for mobile UI
        self._state = "idle"  # idle | countdown | typing | paused
        self._countdown_remaining = 0.0
        self._active_job_text = ""
        self._active_job_total = 0
        self._active_job_typed = 0
        self._total_typed_chars = 0

        self._worker = threading.Thread(
            target=self._run_loop,
            name="typing-engine-worker",
            daemon=True,
        )
        self._worker.start()

    @property
    def backend(self) -> KeyboardBackend:
        return self._backend

    def enqueue(
        self,
        text: str,
        *,
        wpm: Optional[int] = None,
        countdown_sec: float = 0.0,
        punctuation_pauses: Optional[bool] = None,
        typo_rate: Optional[float] = None,
        clean_text: Optional[bool] = None,
    ) -> dict:
        """Clean smart punctuation/emojis, guard double-taps, and enqueue text."""
        with self._lock:
            self._apply_settings_locked(
                wpm=wpm,
                punctuation_pauses=punctuation_pauses,
                typo_rate=typo_rate,
                clean_text=clean_text,
            )
            use_cleaner = self._config.clean_text

        cleaned = sanitize_text_for_keyboard(text, ascii_clean=use_cleaner)
        if not cleaned:
            status = self.status()
            status["cleaned_chars"] = 0
            status["deduplicated"] = False
            return status

        payload_hash = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()
        now = time.monotonic()

        with self._lock:
            if (
                self._dedupe_window_sec > 0
                and self._last_enqueue_hash == payload_hash
                and (now - self._last_enqueue_time) < self._dedupe_window_sec
            ):
                status = self.status()
                status["cleaned_chars"] = len(cleaned)
                status["deduplicated"] = True
                return status

            self._last_enqueue_hash = payload_hash
            self._last_enqueue_time = now

            job = TypingJob(
                job_id=self._next_job_id,
                text=cleaned,
                countdown_sec=max(0.0, min(15.0, float(countdown_sec))),
            )
            self._next_job_id += 1
            self._queue.append(job)
            if not self._paused and self._state == "idle":
                self._state = "countdown" if job.countdown_sec > 0 else "typing"
            self._wake_event.set()
            status = self.status()
            status["cleaned_chars"] = len(cleaned)
            status["deduplicated"] = False
            return status

    def update_settings(
        self,
        *,
        wpm: Optional[int] = None,
        punctuation_pauses: Optional[bool] = None,
        typo_rate: Optional[float] = None,
        clean_text: Optional[bool] = None,
    ) -> dict:
        with self._lock:
            self._apply_settings_locked(
                wpm=wpm,
                punctuation_pauses=punctuation_pauses,
                typo_rate=typo_rate,
                clean_text=clean_text,
            )
            return self.status()

    def _apply_settings_locked(
        self,
        *,
        wpm: Optional[int] = None,
        punctuation_pauses: Optional[bool] = None,
        typo_rate: Optional[float] = None,
        clean_text: Optional[bool] = None,
    ) -> None:
        if wpm is not None:
            self._config.wpm = int(wpm)
        if punctuation_pauses is not None:
            self._config.punctuation_pauses = bool(punctuation_pauses)
        if typo_rate is not None:
            self._config.typo_rate = float(typo_rate)
        if clean_text is not None:
            self._config.clean_text = bool(clean_text)
        self._config.clamp()

    def set_paused(self, paused: Optional[bool] = None) -> dict:
        """Pause, resume, or toggle (when `paused` is None)."""
        with self._lock:
            if paused is None:
                self._paused = not self._paused
            else:
                self._paused = bool(paused)
            if self._paused and self._state in ("typing", "countdown"):
                self._state = "paused"
            elif not self._paused and self._state == "paused":
                has_work = self._active_job_total > 0 or len(self._queue) > 0
                self._state = "typing" if has_work else "idle"
            self._wake_event.set()
            return self.status()

    def clear(self) -> dict:
        """Abort active typing immediately, clear all queued jobs, and unpause."""
        with self._lock:
            self._queue.clear()
            self._abort_current = True
            self._paused = False
            self._countdown_remaining = 0.0
            self._active_job_text = ""
            self._active_job_total = 0
            self._active_job_typed = 0
            self._last_enqueue_hash = None
            self._state = "idle"
            self._wake_event.set()
            return self.status()

    def press_special_key(self, key_name: str, count: int = 1) -> dict:
        """Immediately send a special key (e.g., backspace, enter, tab)."""
        count = max(1, min(50, int(count)))
        self._backend.press_key(key_name, count=count)
        return self.status()

    def status(self) -> dict:
        with self._lock:
            queued_chars = sum(len(job.text) for job in self._queue)
            remaining_active = max(0, self._active_job_total - self._active_job_typed)
            if self._active_job_text:
                preview = extract_live_preview(
                    self._active_job_text, self._active_job_typed
                )
            elif self._queue:
                preview = extract_live_preview(self._queue[0].text, 0)
            else:
                preview = ""

            return {
                "state": self._state,
                "paused": self._paused,
                "wpm": self._config.wpm,
                "punctuation_pauses": self._config.punctuation_pauses,
                "typo_rate": round(self._config.typo_rate, 3),
                "clean_text": self._config.clean_text,
                "queued_jobs": len(self._queue),
                "remaining_chars": remaining_active + queued_chars,
                "active_job_total": self._active_job_total,
                "active_job_typed": self._active_job_typed,
                "current_preview": preview,
                "countdown_remaining": round(self._countdown_remaining, 1),
                "total_typed_chars": self._total_typed_chars,
            }

    def shutdown(self, timeout: float = 2.0) -> None:
        with self._lock:
            self._shutdown = True
            self._queue.clear()
            self._abort_current = True
            self._paused = False
            self._wake_event.set()
        self._worker.join(timeout=timeout)

    def _sleep_interruptible(self, duration: float) -> bool:
        """Sleep in short slices so pause/clear take effect within ~25 ms."""
        remaining = max(0.0, duration)
        while True:
            with self._lock:
                if self._shutdown or self._abort_current:
                    return False
                paused = self._paused
            if paused:
                if not self._wait_while_paused():
                    return False
                return True
            if remaining <= 0:
                return True
            chunk = min(0.025, remaining)
            self._sleep(chunk)
            remaining -= chunk

    def _wait_while_paused(self) -> bool:
        """Block while paused. Returns False if aborted or shut down."""
        while True:
            with self._lock:
                if self._shutdown or self._abort_current:
                    return False
                if not self._paused:
                    return True
                self._state = "paused"
            self._sleep(0.03)

    def _run_countdown(self, seconds: float) -> bool:
        if seconds <= 0:
            return True
        remaining = float(seconds)
        while True:
            with self._lock:
                if self._shutdown or self._abort_current:
                    self._countdown_remaining = 0.0
                    return False
                paused = self._paused
                if paused:
                    self._state = "paused"
            if paused:
                if not self._wait_while_paused():
                    return False
                continue

            if remaining <= 0:
                with self._lock:
                    self._countdown_remaining = 0.0
                return True
            with self._lock:
                if not self._paused:
                    self._state = "countdown"
                self._countdown_remaining = remaining
            step = min(0.05, remaining)
            self._sleep(step)
            remaining -= step

    def _run_loop(self) -> None:
        while True:
            with self._lock:
                if self._shutdown:
                    return
                if not self._queue:
                    self._state = "paused" if self._paused else "idle"
                    self._active_job_text = ""
                    self._active_job_total = 0
                    self._active_job_typed = 0
                    self._wake_event.clear()
                    job = None
                else:
                    job = self._queue.popleft()
                    self._abort_current = False
                    self._active_job_text = job.text
                    self._active_job_total = len(job.text)
                    self._active_job_typed = 0
                    self._state = "paused" if self._paused else "typing"

            if job is None:
                self._wake_event.wait(timeout=0.25)
                continue

            try:
                self._execute_job(job)
            except Exception:  # pragma: no cover - keep daemon alive on OS hiccups
                logger.exception("Error while typing job %s", job.job_id)
            finally:
                with self._lock:
                    self._active_job_text = ""
                    self._active_job_total = 0
                    self._active_job_typed = 0
                    self._countdown_remaining = 0.0
                    if not self._queue:
                        self._state = "paused" if self._paused else "idle"

    def _execute_job(self, job: TypingJob) -> None:
        if job.countdown_sec > 0:
            if not self._run_countdown(job.countdown_sec):
                return

        text = job.text
        length = len(text)
        for idx, char in enumerate(text):
            if not self._wait_while_paused():
                return
            with self._lock:
                if self._shutdown or self._abort_current:
                    return
                self._state = "typing"
                cfg = CadenceConfig(
                    wpm=self._config.wpm,
                    punctuation_pauses=self._config.punctuation_pauses,
                    typo_rate=self._config.typo_rate,
                    clean_text=self._config.clean_text,
                )

            next_char = text[idx + 1] if idx + 1 < length else None

            if (
                cfg.typo_rate > 0.0
                and char.isalpha()
                and self._rng.random() < cfg.typo_rate
            ):
                wrong = get_neighbor_key(char, rng=self._rng)
                if wrong:
                    self._backend.type_char(wrong)
                    if not self._sleep_interruptible(
                        compute_char_delay_seconds(wrong, char, cfg, rng=self._rng)
                    ):
                        return
                    if not self._sleep_interruptible(self._rng.uniform(0.12, 0.32)):
                        return
                    self._backend.press_key("backspace", count=1)
                    if not self._sleep_interruptible(self._rng.uniform(0.05, 0.14)):
                        return

            self._backend.type_char(char)
            with self._lock:
                self._active_job_typed = idx + 1
                self._total_typed_chars += 1

            if idx + 1 < length:
                delay = compute_char_delay_seconds(char, next_char, cfg, rng=self._rng)
                if not self._sleep_interruptible(delay):
                    return


def start_global_hotkeys(
    engine: TypingEngine,
    *,
    pause_hotkey: str = "<ctrl>+<alt>+p",
    clear_hotkey: str = "<ctrl>+<alt>+x",
):
    """Register silent OS-level global hotkeys via pynput."""
    try:
        from pynput import keyboard

        def on_pause() -> None:
            status = engine.set_paused(None)
            logger.info("Global hotkey toggled pause -> paused=%s", status["paused"])

        def on_clear() -> None:
            engine.clear()
            logger.info("Global hotkey cleared typing queue")

        bindings = {}
        if pause_hotkey:
            bindings[pause_hotkey] = on_pause
        if clear_hotkey:
            bindings[clear_hotkey] = on_clear
        if not bindings:
            return None

        listener = keyboard.GlobalHotKeys(bindings)
        listener.daemon = True
        listener.start()
        return listener
    except Exception as exc:
        logger.warning("Global hotkeys unavailable (%s); continuing without them.", exc)
        return None
