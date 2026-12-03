"""macOS.

Built from the same names as windows.py. What needs a macOS permission (System Settings > Privacy &
Security) is noted next to it; macOS asks the first time:

* Microphone: listening (asked by the app Jarvis runs in, e.g. Terminal).
* Accessibility: the play/pause and track keys (media_key).
* Automation: now playing and pausing in Music and Spotify (media_sessions).
* Files and Folders: the FILESYSTEM map and file search in Documents, Desktop and Downloads.
"""

from __future__ import annotations

import ctypes
import logging
import os
import subprocess
import sys
from pathlib import Path

from .common import Unsupported, is_runnable

log = logging.getLogger(__name__)

__all__ = [
    "NAME", "COMPUTER", "FILE_MANAGER", "LAUNCHER", "CLI", "NO_WINDOW",
    "open_path", "reveal", "open_app", "map_app",
    "CLIPBOARD", "read_clipboard", "write_clipboard",
    "MEDIA_ACTIONS", "media_key", "media_sessions",
    "protect", "unprotect", "token_persistence",
    "local_timezone", "mic_users", "MEETING_APPS",
    "browser_exe", "browser_data_dir",
    "volume_of", "volume_label", "home_shortcuts",
    "launcher_pid", "restart",
    "MINI_WINDOW", "focus_window",
    "gpu_status",
]

NAME = "macOS"
COMPUTER = "Mac"
FILE_MANAGER = "Finder"
LAUNCHER = "Start-Jarvis.command"
CLI = ".venv/bin/jarvis"
NO_WINDOW = 0
# Tk must run on the main thread on macOS, and the mini HUD runs it on a background thread: off for now.
MINI_WINDOW = False
MEETING_APPS = ("zoom", "teams")
_UTF8 = {**os.environ, "LANG": "en_US.UTF-8", "LC_ALL": "en_US.UTF-8"}


def _osascript(script: str, timeout: float = 5) -> str:
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or "osascript failed").strip()[:200])
    return r.stdout.strip()


# ---------------------------------------------------------------- files and apps
def open_path(path: str) -> None:
    """Open a document or folder with its usual app. A bundle (an .app is a folder on a Mac) is only
    shown in Finder, never opened, so this can't start a program."""
    if is_runnable(path):
        reveal(path)
        return
    subprocess.run(["open", "--", path], check=True, timeout=15)


def reveal(path: str) -> None:
    """Show a file selected in Finder."""
    subprocess.run(["open", "-R", "--", path], check=True, timeout=15)


# Windows program names in [apps] (config.example.toml is shared) and the Mac app that does the same job.
_APP_NAMES = {
    "chrome.exe": "Google Chrome", "msedge.exe": "Microsoft Edge", "firefox.exe": "Firefox",
    "notepad.exe": "TextEdit", "calc.exe": "Calculator", "explorer.exe": "Finder",
    "taskmgr.exe": "Activity Monitor", "wt.exe": "Terminal", "cmd.exe": "Terminal", "code.exe": "Visual Studio Code",
    "olk.exe": "Microsoft Outlook", "outlook.exe": "Microsoft Outlook", "winword.exe": "Microsoft Word",
    "excel.exe": "Microsoft Excel", "powerpnt.exe": "Microsoft PowerPoint", "spotify.exe": "Spotify",
    "ms-teams.exe": "Microsoft Teams", "zoom.exe": "zoom.us", "slack.exe": "Slack",
}


def map_app(target: str) -> str | None:
    """An [apps] value as the Mac opens it: an app name ("Safari"), a path to an .app, or a Windows
    program with a Mac equivalent. None when there's no Mac version (it isn't offered)."""
    t = target.strip()
    if t.lower().endswith(".exe"):              # a Windows path's last part ("C:\...\notepad.exe")
        return _APP_NAMES.get(t.replace("\\", "/").rsplit("/", 1)[-1].lower())
    return t or None


def open_app(target: str) -> None:
    app = map_app(target)
    if not app:
        raise Unsupported(f"{target} is a Windows program")
    subprocess.run(["open", "-a", app], check=True, timeout=15, capture_output=True)


# ---------------------------------------------------------------- clipboard
CLIPBOARD = True


def read_clipboard() -> str:
    return subprocess.run(["pbpaste"], capture_output=True, text=True, encoding="utf-8", env=_UTF8,
                          timeout=5).stdout


def write_clipboard(text: str) -> None:
    subprocess.run(["pbcopy"], input=text, text=True, encoding="utf-8", env=_UTF8, timeout=5, check=True)


# ---------------------------------------------------------------- media
MEDIA_ACTIONS = ["play_pause", "next", "previous", "stop", "volume_up", "volume_down", "mute"]
_NX_KEYS = {"play_pause": 16, "stop": 16, "next": 17, "previous": 18}    # NX_KEYTYPE_PLAY / NEXT / PREVIOUS


def _post_media_key(code: int) -> None:
    """Press a keyboard media key (the same as F7-F9), which the app playing media answers.
    macOS needs Accessibility permission for the app Jarvis runs in."""
    import Quartz
    from AppKit import NSEvent

    for down in (True, False):
        flags = 0xA00 if down else 0xB00
        ev = NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
            14, (0, 0), flags, 0, 0, None, 8, (code << 16) | ((0xA if down else 0xB) << 8), -1)
        Quartz.CGEventPost(0, ev.CGEvent())


def media_key(action: str, times: int = 1) -> None:
    if action in ("volume_up", "volume_down"):
        step = 2 * times * (1 if action == "volume_up" else -1)       # ~2% a step, as on Windows
        _osascript(f"set volume output volume ((output volume of (get volume settings)) + ({step}))")
        return
    if action == "mute":
        _osascript("set volume output muted (not (output muted of (get volume settings)))")
        return
    code = _NX_KEYS[action]
    if action == "stop":                    # no stop key on a Mac: pause what's playing
        media_sessions("pause")
        return
    try:
        for _ in range(times):
            _post_media_key(code)
    except ImportError:                     # without pyobjc: Music and Spotify by AppleScript
        verb = {16: "playpause", 17: "next track", 18: "previous track"}[code]
        for app in _running_players():
            for _ in range(times):
                _osascript(f'tell application "{app}" to {verb}')


_PLAYERS = ("Music", "Spotify")


def _running_players() -> list[str]:
    """Music and Spotify, if they're open (asking a closed one would open it)."""
    import psutil

    names = set()
    for p in psutil.process_iter(["name"]):
        names.add(p.info.get("name") or "")
    return [a for a in _PLAYERS if a in names]


def media_sessions(action: str | None = None) -> list[dict]:
    """What Music and Spotify are playing; action="pause" pauses them. (macOS has no public list of
    every app's media, so a browser playing music isn't seen.)"""
    out = []
    for app in _running_players():
        try:
            if action == "pause":
                _osascript(f'tell application "{app}" to pause')
            raw = _osascript(f'tell application "{app}"\n'
                             '  set st to player state as text\n'
                             '  if st is "stopped" then return "stopped||"\n'
                             '  return st & "|" & (artist of current track) & "|" & (name of current track)\n'
                             'end tell')
        except Exception as e:  # noqa: BLE001
            log.info("%s: %s", app, e)
            continue
        state, artist, title = (raw.split("|") + ["", ""])[:3]
        if state == "stopped":
            continue
        out.append({"app": app, "playing": state == "playing", "status": state, "artist": artist, "title": title})
    return out


# ---------------------------------------------------------------- secrets
_SERVICE = "Jarvis"


def protect(text: str, label: str) -> bytes:
    """Keep a secret in the macOS Keychain; the bytes stored in data/ only say where it is."""
    import keyring

    keyring.set_password(_SERVICE, label, text)
    return b"keychain:" + label.encode()


def unprotect(blob: bytes, label: str = "") -> str:
    import keyring

    if not blob.startswith(b"keychain:"):
        raise ValueError("this secret was saved on Windows; set it again on this Mac")
    secret = keyring.get_password(_SERVICE, blob[len(b"keychain:"):].decode())
    if secret is None:
        raise KeyError("not in the Keychain any more; set it again")
    return secret


def token_persistence(path: str):
    """The Microsoft sign-in cache, kept in the Keychain (msal-extensions)."""
    from msal_extensions import KeychainPersistence

    return KeychainPersistence(path, _SERVICE, "Microsoft sign-in")


# ---------------------------------------------------------------- time zone
def local_timezone() -> str:
    """This Mac's time zone as an IANA name ("America/Chicago"), which Microsoft Graph accepts too."""
    try:
        real = os.path.realpath("/etc/localtime")
        if "zoneinfo/" in real:
            return real.split("zoneinfo/", 1)[1]
    except OSError:
        pass
    return "UTC"


# ---------------------------------------------------------------- microphone in use
def _fourcc(s: str) -> int:
    return int.from_bytes(s.encode("ascii"), "big")


class _Address(ctypes.Structure):
    _fields_ = [("selector", ctypes.c_uint32), ("scope", ctypes.c_uint32), ("element", ctypes.c_uint32)]


_coreaudio = None


def _ca():
    global _coreaudio
    if _coreaudio is None:
        lib = ctypes.CDLL("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
        lib.AudioObjectGetPropertyDataSize.argtypes = [ctypes.c_uint32, ctypes.POINTER(_Address), ctypes.c_uint32,
                                                       ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        lib.AudioObjectGetPropertyData.argtypes = [ctypes.c_uint32, ctypes.POINTER(_Address), ctypes.c_uint32,
                                                   ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
        lib.AudioObjectGetPropertyDataSize.restype = lib.AudioObjectGetPropertyData.restype = ctypes.c_int32
        _coreaudio = lib
    return _coreaudio


def _get(obj: int, selector: str, out) -> bool:
    addr = _Address(_fourcc(selector), _fourcc("glob"), 0)
    size = ctypes.c_uint32(ctypes.sizeof(out))
    return _ca().AudioObjectGetPropertyData(obj, ctypes.byref(addr), 0, None, ctypes.byref(size),
                                            ctypes.byref(out)) == 0


def mic_users() -> list[str]:
    """Names of the apps recording from a microphone right now ("zoom.us", "MSTeams"), from CoreAudio's
    list of audio processes (macOS 14.2 and later; earlier versions return an empty list)."""
    import psutil

    ca = _ca()
    addr = _Address(_fourcc("prs#"), _fourcc("glob"), 0)      # kAudioHardwarePropertyProcessObjectList
    size = ctypes.c_uint32(0)
    if ca.AudioObjectGetPropertyDataSize(1, ctypes.byref(addr), 0, None, ctypes.byref(size)) != 0 or not size.value:
        return []
    ids = (ctypes.c_uint32 * (size.value // 4))()
    if ca.AudioObjectGetPropertyData(1, ctypes.byref(addr), 0, None, ctypes.byref(size), ids) != 0:
        return []
    me, out = os.getpid(), []
    for obj in ids:
        running, pid = ctypes.c_uint32(0), ctypes.c_int32(0)
        if not _get(obj, "piri", running) or not running.value:   # kAudioProcessPropertyIsRunningInput
            continue
        if not _get(obj, "ppid", pid) or pid.value in (0, me):    # kAudioProcessPropertyPID
            continue
        try:
            out.append(psutil.Process(pid.value).name())
        except psutil.Error:
            continue
    return out


# ---------------------------------------------------------------- browser (the HUD's app window, music)
_BROWSERS = (   # (program, its profile folder): Edge first (as on Windows), then Chrome
    ("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge", "Microsoft Edge"),
    ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "Google/Chrome"),
)


def browser_exe() -> str | None:
    """Edge or Chrome, for app windows and signed-in profiles."""
    for exe, _ in _BROWSERS:
        for p in (exe, os.path.expanduser("~" + exe)):        # /Applications or ~/Applications
            if os.path.isfile(p):
                return p
    return None


def browser_data_dir() -> str:
    exe = browser_exe() or _BROWSERS[0][0]
    folder = next((d for e, d in _BROWSERS if exe.endswith(e)), _BROWSERS[0][1])
    return os.path.expanduser(f"~/Library/Application Support/{folder}")


# ---------------------------------------------------------------- disks (the FILESYSTEM map)
def volume_of(path: str) -> str:
    """The disk a path is on: "/" for the Mac's own disk, "/Volumes/Photos" for another."""
    import psutil

    real = os.path.realpath(path)
    best = "/"
    for part in psutil.disk_partitions(all=False):
        m = part.mountpoint
        if m != "/" and not m.startswith("/System/Volumes/") and (real == m or real.startswith(m.rstrip("/") + "/")):
            if len(m) > len(best):
                best = m
    return best


def volume_label(volume: str) -> str:
    return "Macintosh HD" if volume == "/" else os.path.basename(volume.rstrip("/")) or volume


def home_shortcuts(home: Path) -> list[tuple[str, object]]:
    out = [("Documents", home / "Documents"), ("Downloads", home / "Downloads"), ("Desktop", home / "Desktop"),
           ("iCloud Drive", home / "Library" / "Mobile Documents" / "com~apple~CloudDocs")]
    cloud = home / "Library" / "CloudStorage"
    if cloud.is_dir():
        out += [(p.name.split("-")[0], p) for p in sorted(cloud.iterdir()) if p.is_dir()]
    return out


# ---------------------------------------------------------------- restart from the HUD
_HELPER = r'''
import os, subprocess, sys, time
import psutil
pid, launcher, opts = int(sys.argv[1]), sys.argv[2], sys.argv[3:]
time.sleep(1)
try:
    me = psutil.Process(pid)
    procs = me.children(recursive=True) + [me]
    for p in procs:
        try:
            p.terminate()
        except psutil.Error:
            pass
    gone, alive = psutil.wait_procs(procs, timeout=5)
    for p in alive:
        try:
            p.kill()
        except psutil.Error:
            pass
except psutil.Error:
    pass
time.sleep(1)
subprocess.Popen([launcher, *opts], cwd=os.path.dirname(launcher), start_new_session=True,
                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
'''


def launcher_pid() -> int:
    return os.getpid()


def restart(launcher, work_dir, options: list[str]) -> None:
    """Stop this Jarvis (with everything it started) and run the launcher again, from a helper in its own
    session, so stopping Jarvis doesn't stop the helper."""
    script = work_dir / "restart-jarvis.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(_HELPER, encoding="utf-8")
    subprocess.Popen([sys.executable, str(script), str(launcher_pid()), str(launcher), *options],
                     start_new_session=True, close_fds=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ---------------------------------------------------------------- windows
def focus_window(title_part: str) -> bool:
    """Not available yet on macOS (it needs Accessibility permission); the caller opens the HUD instead."""
    return False


# ---------------------------------------------------------------- telemetry
def gpu_status() -> dict | None:
    """Apple Silicon shares memory between the processor and the GPU; there's no separate GPU reading."""
    return None

