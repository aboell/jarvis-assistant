"""Mute Jarvis during Zoom and Teams meetings.

Windows records which apps have the microphone open right now (the "in use" list behind the microphone
icon in the taskbar, under CapabilityAccessManager\\ConsentStore\\microphone). A meeting app holds the
microphone for the whole call, even when you're muted in the meeting. While Zoom or Teams has it (and is
still running), Jarvis's microphone and voice are switched off. When the call ends, whatever was on before
is switched back on. Anything you turn back on yourself during the call is left alone.

The state to restore is kept in data/meeting_mute.json, so a restart during a call doesn't lose it.

    [meetings]
    enabled = true              # default
    apps = ["zoom", "teams"]    # matched against the app's name; add e.g. "webex"
"""

from __future__ import annotations

import json
import logging
import threading

from .config import PROJECT_ROOT

log = logging.getLogger(__name__)

STATE = PROJECT_ROOT / "data" / "meeting_mute.json"
KEY = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"
DEFAULT_APPS = ("zoom", "teams")
NAMES = {"zoom": "Zoom", "teams": "Teams", "webex": "Webex"}


def mic_users() -> list[str]:
    """Names of the apps holding the microphone right now (e.g. "MSTeams_8wekyb3d8bbwe", "Zoom.exe")."""
    import winreg

    found = []

    def scan(path: str, packaged: bool) -> None:
        try:
            root = winreg.OpenKey(winreg.HKEY_CURRENT_USER, path)
        except OSError:
            return
        with root:
            i = 0
            while True:
                try:
                    name = winreg.EnumKey(root, i)
                except OSError:
                    break
                i += 1
                if packaged and name == "NonPackaged":
                    continue
                try:
                    with winreg.OpenKey(root, name) as k:
                        start = winreg.QueryValueEx(k, "LastUsedTimeStart")[0]
                        stop = winreg.QueryValueEx(k, "LastUsedTimeStop")[0]
                except OSError:
                    continue
                if start and stop == 0:
                    found.append(name.split("#")[-1])     # NonPackaged keys are paths with # for \

    scan(KEY, True)
    scan(KEY + r"\NonPackaged", False)
    return found


def _running(word: str) -> bool:
    import psutil

    for p in psutil.process_iter(["name"]):
        if word in (p.info.get("name") or "").lower():
            return True
    return False


def in_meeting(apps=DEFAULT_APPS, users=None, running=_running) -> str | None:
    """The meeting app holding the microphone ("Zoom", "Teams"), or None. An app that crashed can leave
    its entry looking "in use", so the app must also still be running."""
    users = mic_users() if users is None else users
    for word in (a.lower() for a in apps):
        if any(word in u.lower() for u in users) and running(word):
            return NAMES.get(word, word.title())
    return None


class MeetingMute:
    def __init__(self, ctl, hub, apps=DEFAULT_APPS, interval: float = 3.0, detect=None, state=STATE):
        self.ctl, self.hub, self.interval, self.state = ctl, hub, interval, state
        self.detect = detect or (lambda: in_meeting(apps))
        self.app: str | None = None
        self.restore = self._load()                # {"mic": bool, "speak": bool} while muted for a call
        self._stop = threading.Event()

    def _load(self) -> dict | None:
        try:
            return json.loads(self.state.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def _notice(self, text: str) -> None:
        self.hub.publish({"type": "notice", "text": text})

    def check(self) -> None:
        try:
            app = self.detect()
        except Exception as e:  # noqa: BLE001
            log.warning("meeting check failed: %s", e)
            return
        if app and self.restore is None:
            self.restore = {"mic": self.ctl.mic_enabled.is_set(), "speak": bool(self.ctl.speak_replies)}
            try:
                self.state.parent.mkdir(parents=True, exist_ok=True)
                self.state.write_text(json.dumps(self.restore), encoding="utf-8")
            except OSError as e:
                log.warning("couldn't save the meeting state: %s", e)
            self.app = app
            self.ctl.update({"mic": False, "speak": False})
            log.warning("%s meeting: microphone and voice off", app)
            self._notice(f"{app} meeting: microphone and voice off until it ends.")
        elif not app and self.restore is not None:
            back = {k: True for k, v in self.restore.items() if v}   # only switch on what was on before
            self.restore = None
            try:
                self.state.unlink()
            except OSError:
                pass
            if back:
                self.ctl.update(back)
            name, self.app = self.app or "The", None
            log.warning("meeting over: restored %s", back or "nothing")
            self._notice(f"{name} meeting is over: microphone and voice back on." if back
                         else f"{name} meeting is over.")

    def run(self) -> None:
        while not self._stop.is_set():
            self.check()
            self._stop.wait(self.interval)

    def start(self) -> "MeetingMute":
        threading.Thread(target=self.run, daemon=True, name="meeting-mute").start()
        return self

    def stop(self) -> None:
        self._stop.set()


def start(cfg, ctl, hub) -> MeetingMute | None:
    conf = cfg.raw.get("meetings", {})
    if not conf.get("enabled", True) or not ctl.voice_enabled:
        return None
    return MeetingMute(ctl, hub, tuple(conf.get("apps", DEFAULT_APPS))).start()
