"""What Jarvis is doing while it starts: each step on the HUD (with its seconds so far) and in jarvis.log."""

from __future__ import annotations

import logging
import threading
import time

log = logging.getLogger(__name__)


class StartupProgress:
    """step("Warming up the AI server (1 of 3)") shows that step; while it lasts, the seconds are added every
    second ("... · 14 s"). Each step's time goes to the log when the next one starts, so a slow start shows
    which step was slow. done() ends it."""

    def __init__(self, show, every: float = 1.0):
        self.show = show                    # show(text): the HUD's status line (and the console)
        self.every = every
        self.text = ""
        self.t0 = self.started = time.monotonic()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        threading.Thread(target=self._tick, daemon=True, name="startup-progress").start()

    def _finish_step(self, now: float) -> None:
        if self.text:
            log.warning("startup: %s took %.1f s", self.text, now - self.t0)

    def step(self, text: str) -> None:
        now = time.monotonic()
        with self._lock:
            self._finish_step(now)
            self.text, self.t0 = text, now
        self._show(text)

    def _show(self, text: str) -> None:
        try:
            self.show(text)
        except Exception:  # noqa: BLE001
            log.debug("startup progress not shown", exc_info=True)

    def _tick(self) -> None:
        while not self._stop.wait(self.every):
            with self._lock:
                text, secs = self.text, time.monotonic() - self.t0
            if text and secs >= 2:
                self._show(f"{text} · {int(secs)} s")

    def done(self) -> float:
        """Stop; returns the whole start-up's seconds."""
        now = time.monotonic()
        with self._lock:
            self._finish_step(now)
            self.text = ""
        self._stop.set()
        total = now - self.started
        log.warning("startup: ready after %.1f s", total)
        return total
