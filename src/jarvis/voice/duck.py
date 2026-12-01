"""Lower other apps' volume while Jarvis talks ("ducking"), then fade it back.

Works on the Windows per-app volume (the Volume Mixer), so it covers any app
playing sound -- browser, Spotify, Plex -- not just ones with media controls.
Jarvis's own audio is never touched.

All Windows audio (COM) calls run on one worker thread. Speech calls duck() as
it starts and release() when it ends; the volume comes back only after `hold`
seconds without speech, so music doesn't bounce up between sentences or
between an announcement and the next one.

If the user changes an app's volume while it's lowered, that app is left as
the user set it. The original levels are saved to disk so a crash while
ducked is undone at the next start.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import threading
import time

from ..config import PROJECT_ROOT

log = logging.getLogger(__name__)
STATE_PATH = PROJECT_ROOT / "data" / "ducked.json"


def _sessions():
    """(key, pid, app name, ISimpleAudioVolume, active) for every other app's audio session."""
    from pycaw.pycaw import AudioUtilities

    me = os.getpid()
    out = []
    for s in AudioUtilities.GetAllSessions():
        pid = s.ProcessId
        if not pid or pid == me:          # pid 0 = Windows system sounds
            continue
        try:
            name = s.Process.name() if s.Process else str(pid)
        except Exception:
            name = str(pid)
        try:
            key = s.InstanceIdentifier or str(pid)
        except Exception:
            key = str(pid)
        out.append((key, pid, name, s.SimpleAudioVolume, s.State == 1))   # 1 = AudioSessionStateActive
    return out


class Ducker:
    # Each volume change takes Windows ~0.4 s for a browser (it notifies the app), so going down is
    # one step (it has to land before Jarvis's first word) and coming back is a short 3-step fade.
    STEPS_DOWN = 1
    STEPS_UP = 3

    def __init__(self, level: float = 0.2, enabled: bool = True, hold: float = 1.5,
                 state_path=STATE_PATH, sessions=_sessions):
        self.level = level          # fraction of each app's own volume while Jarvis talks
        self.enabled = enabled
        self.hold = hold
        self.state_path = state_path
        self._sessions = sessions
        self._q: queue.Queue = queue.Queue()
        self._users = 0             # speech currently playing (duck/release pairs)
        self._lock = threading.Lock()
        self._ducked: list[dict] = []   # {"key", "pid", "app", "vol", "orig", "set"}
        self._t = threading.Thread(target=self._run, daemon=True, name="duck")
        self._t.start()

    # ------------------------------------------------------------ called by speech
    def duck(self) -> None:
        with self._lock:
            self._users += 1
        self._q.put("duck")

    def release(self) -> None:
        with self._lock:
            self._users = max(0, self._users - 1)
        self._q.put("release")

    def restore_now(self) -> None:
        """Put every lowered app back right away (Jarvis shutting down, or ducking turned off)."""
        self._q.put("restore")

    def wait_idle(self, timeout: float = 5.0) -> None:
        """Tests: wait until the worker has handled everything queued so far."""
        done = threading.Event()
        self._q.put(done)
        done.wait(timeout)

    # ------------------------------------------------------------ worker thread
    def _run(self) -> None:
        try:
            import comtypes

            comtypes.CoInitialize()
        except Exception:
            pass
        self._recover()
        restore_at = None
        while True:
            timeout = None if restore_at is None else max(0.0, restore_at - time.monotonic())
            try:
                cmd = self._q.get(timeout=timeout)
            except queue.Empty:
                cmd = "timer"
            try:
                if isinstance(cmd, threading.Event):
                    cmd.set()
                elif cmd == "duck":
                    restore_at = None
                    if self.enabled:
                        self._lower()
                elif cmd == "release":
                    with self._lock:
                        idle = self._users == 0
                    if idle and self._ducked:
                        restore_at = time.monotonic() + self.hold
                elif cmd == "restore" or (cmd == "timer" and restore_at is not None):
                    with self._lock:
                        idle = self._users == 0
                    restore_at = None            # still talking: the next release sets it again
                    if idle or cmd == "restore":
                        self._raise()
            except Exception:
                log.exception("ducking failed")

    def _lower(self) -> None:
        """Fade down every app that's playing now (and isn't lowered already)."""
        have = {d["key"] for d in self._ducked}
        new = []
        for key, pid, app, vol, active in self._sessions():
            if not active or key in have:
                continue
            try:
                orig = vol.GetMasterVolume()
                if orig <= 0.01 or vol.GetMute():
                    continue
            except Exception:
                continue
            new.append({"key": key, "pid": pid, "app": app, "vol": vol, "orig": orig, "set": orig * self.level})
        if not new:
            return
        self._ducked += new
        self._save()
        log.info("ducking %s to %d%%", ", ".join(sorted({d["app"] for d in new})), round(self.level * 100))
        self._fade(new, "orig", "set", self.STEPS_DOWN)

    def _raise(self) -> None:
        if not self._ducked:
            return
        back = []
        for d in self._ducked:
            try:
                now = d["vol"].GetMasterVolume()
            except Exception:
                continue                     # the app closed
            if abs(now - d["set"]) <= 0.02:  # still where we put it: the user didn't change it
                back.append(d)
        self._fade(back, "set", "orig", self.STEPS_UP)
        self._ducked = []
        self._save()

    def _fade(self, items: list[dict], start: str, end: str, steps: int) -> None:
        """Move each app from d[start] to d[end] in `steps` volume changes (each takes its own time)."""
        for i in range(1, steps + 1):
            for d in items:
                v = d[start] + (d[end] - d[start]) * i / steps
                try:
                    d["vol"].SetMasterVolume(max(0.0, min(1.0, v)), None)
                except Exception:
                    pass

    # ------------------------------------------------------------ crash safety
    def _save(self) -> None:
        try:
            if self._ducked:
                data = [{"pid": d["pid"], "app": d["app"], "orig": d["orig"], "set": d["set"]} for d in self._ducked]
                self.state_path.parent.mkdir(parents=True, exist_ok=True)
                self.state_path.write_text(json.dumps(data), encoding="utf-8")
            elif self.state_path.exists():
                self.state_path.unlink()
        except OSError as e:
            log.warning("could not save the ducking state: %s", e)

    def _recover(self) -> None:
        """Jarvis stopped while apps were lowered: put them back (if they're still where we left them)."""
        try:
            saved = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        fixed = 0
        try:
            for _key, pid, _app, vol, _active in self._sessions():
                for d in saved:
                    if d.get("pid") == pid and abs(vol.GetMasterVolume() - d["set"]) <= 0.02:
                        vol.SetMasterVolume(d["orig"], None)
                        fixed += 1
                        break
        except Exception as e:
            log.warning("could not restore ducked volumes: %s", e)
        if fixed:
            log.info("restored %d app volume(s) left lowered by the last run", fixed)
        try:
            self.state_path.unlink()
        except OSError:
            pass


def make_ducker(cfg) -> Ducker | None:
    """The ducker for the voice loop, or None when pycaw isn't installed."""
    v = cfg.voice
    try:
        import pycaw.pycaw  # noqa: F401
    except ImportError:
        log.warning("music ducking disabled: pycaw isn't installed")
        return None
    d = Ducker(level=v.duck_percent / 100, enabled=v.duck_music and v.duck_percent < 100)
    import atexit

    atexit.register(lambda: (d.restore_now(), d.wait_idle(3)))   # signing off: music back up
    return d
