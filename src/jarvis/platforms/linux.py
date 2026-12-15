"""Linux (Wayland-first, with X11 fallbacks).

Same names as windows.py and mac.py. No special permissions needed: everything goes through
xdg-open, wl-clipboard (wl-copy/wl-paste), pactl/playerctl (PipeWire), keyring (Secret Service)
and niri/xdotool for windows — all standard on a desktop Linux install.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import time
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

NAME = "Linux"
COMPUTER = "PC"
FILE_MANAGER = "Files"
LAUNCHER = "Start-Jarvis.sh"
CLI = ".venv/bin/jarvis"
NO_WINDOW = 0
MINI_WINDOW = False
MEETING_APPS = ("zoom", "teams")


def _run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    kw.setdefault("capture_output", True)
    kw.setdefault("text", True)
    return subprocess.run(cmd, **kw)


# ---------------------------------------------------------------- files and apps
def _session_env() -> dict:
    """xdg-open's desktop-file branch needs a Wayland socket to activate apps through. Daemons
    started outside a login session (services, SSH) lack WAYLAND_DISPLAY; fill it from the
    runtime dir's socket when there's exactly one, so open/reveal work from anywhere."""
    env = dict(os.environ)
    if not env.get("WAYLAND_DISPLAY") and env.get("XDG_RUNTIME_DIR"):
        socks = [p for p in os.listdir(env["XDG_RUNTIME_DIR"])
                 if p.startswith("wayland-") and not p.endswith((".lock", ".sock"))]
        if len(socks) == 1:
            env["WAYLAND_DISPLAY"] = socks[0]
    return env


def open_path(path: str) -> None:
    """Open a document, folder or URL with its usual app. A runnable file (.sh, .py, ...) is revealed
    in the file manager instead of executed, so this can't start a program by accident."""
    if "://" in path:
        subprocess.run(["xdg-open", path], check=True, timeout=15, capture_output=True, env=_session_env())
        return
    if is_runnable(path):
        reveal(path)
        return
    subprocess.run(["xdg-open", "--", path], check=True, timeout=15, capture_output=True)


def reveal(path: str) -> None:
    """Show the file's folder in the file manager (no cross-desktop 'select this file' standard)."""
    subprocess.run(["xdg-open", "--", os.path.dirname(os.path.abspath(path))],
                   check=True, timeout=15, capture_output=True, env=_session_env())


# Windows program names in [apps] (config.example.toml is shared) and the Linux app that does the same job.
# Values that aren't installed simply report "no Linux program" when asked; the names stay so the
# config keeps working for anyone who installs the native app later.
_APP_NAMES = {
    "chrome.exe": "google-chrome", "msedge.exe": "firefox", "firefox.exe": "firefox",
    "notepad.exe": "gnome-text-editor", "calc.exe": "gnome-calculator", "explorer.exe": "nautilus",
    "taskmgr.exe": "gnome-system-monitor", "wt.exe": "kitty", "cmd.exe": "kitty",
    "code.exe": "code", "olk.exe": "thunderbird", "outlook.exe": "thunderbird",
    "winword.exe": "libreoffice-writer", "excel.exe": "libreoffice-calc",
    "powerpnt.exe": "libreoffice-impress", "spotify.exe": "spotify",
    "ms-teams.exe": "teams", "zoom.exe": "zoom", "slack.exe": "slack", "vlc.exe": "vlc",
    "mspaint.exe": "gimp", "snippingtool.exe": "gnome-screenshot",
}
# Windows settings URIs: not .exe names, so map_app's .exe branch never sees them.
_WIN_TOKENS = {"ms-settings:": "gnome-control-center"}


def map_app(target: str) -> str | None:
    """An [apps] value as Linux opens it: a program name or a path. None when there's no Linux
    equivalent (it isn't offered)."""
    t = target.strip()
    if t.lower() in _WIN_TOKENS:                # a Windows settings URI ("ms-settings:...")
        return _WIN_TOKENS[t.lower()]
    if t.lower().endswith(".exe"):              # a Windows path's last part ("C:\\...\\notepad.exe")
        return _APP_NAMES.get(t.replace("\\", "/").rsplit("/", 1)[-1].lower())
    return t or None


def open_app(target: str) -> None:
    app = map_app(target)
    if not app:
        raise Unsupported(f"{target} is a Windows program")
    if shutil.which(app):
        subprocess.Popen([app], start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return
    # desktop-entry names (gtk-launch) as a second chance
    r = _run(["gtk-launch", app])
    if r.returncode != 0:
        raise Unsupported(f"no Linux program or desktop entry for {target}")


# ---------------------------------------------------------------- clipboard
CLIPBOARD = True

if shutil.which("wl-copy") and shutil.which("wl-paste"):
    _CLIP_WRITE, _CLIP_READ = ("wl-copy",), ("wl-paste", "--no-newline")
elif shutil.which("xclip"):
    _CLIP_WRITE, _CLIP_READ = ("xclip", "-selection", "clipboard"), ("xclip", "-o", "-selection", "clipboard")
elif shutil.which("xsel"):
    _CLIP_WRITE, _CLIP_READ = ("xsel", "-b"), ("xsel", "-b")
else:
    _CLIP_WRITE = _CLIP_READ = None


def read_clipboard() -> str:
    if not _CLIP_READ:
        raise Unsupported("no clipboard tool (install wl-clipboard or xclip)")
    return _run(list(_CLIP_READ)).stdout


def write_clipboard(text: str) -> None:
    if not _CLIP_WRITE:
        raise Unsupported("no clipboard tool (install wl-clipboard or xclip)")
    _run(list(_CLIP_WRITE), input=text, timeout=5, check=True,
         capture_output=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    # wl-copy forks a child that owns the selection and keeps our pipes open: never capture its
    # stdout/stderr, and give the child a moment to take ownership before reading back.
    time.sleep(0.2)


# ---------------------------------------------------------------- media
MEDIA_ACTIONS = ["play_pause", "next", "previous", "stop", "volume_up", "volume_down", "mute"]


def media_key(action: str, times: int = 1) -> None:
    """Volume through PipeWire; transport keys through playerctl (the MPRIS standard — every
    Linux media player answers it)."""
    if action in ("volume_up", "volume_down"):
        sign = "+" if action == "volume_up" else "-"
        _run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{sign}{2 * times}%"], check=True)
        return
    if action == "mute":
        _run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "toggle"], check=True)
        return
    verb = {"play_pause": "play-pause", "next": "next", "previous": "previous", "stop": "stop"}[action]
    for _ in range(times):
        _run(["playerctl", verb], check=True)


def media_sessions(action: str | None = None) -> list[dict]:
    """What MPRIS players are playing; action="pause" pauses them all."""
    if not shutil.which("playerctl"):
        return []
    if action == "pause":
        _run(["playerctl", "pause"], check=False)
        return []
    out = []
    for name in _run(["playerctl", "-l"]).stdout.split():
        st = _run(["playerctl", "-p", name, "status"]).stdout.strip()
        if st != "Playing":
            continue
        artist = _run(["playerctl", "-p", name, "metadata", "artist"]).stdout.strip()
        title = _run(["playerctl", "-p", name, "metadata", "title"]).stdout.strip()
        out.append({"app": name, "playing": True, "status": "playing", "artist": artist, "title": title})
    return out


# ---------------------------------------------------------------- secrets
_SERVICE = "Jarvis"


def protect(text: str, label: str) -> bytes:
    """Keep a secret in the system keyring (Secret Service: GNOME Keyring / KWallet); the bytes
    stored in data/ only say where it is."""
    import keyring

    keyring.set_password(_SERVICE, label, text)
    return b"keyring:" + label.encode()


def unprotect(blob: bytes, label: str = "") -> str:
    import keyring

    if not blob.startswith(b"keyring:"):
        raise ValueError("this secret was saved on another platform; set it again here")
    secret = keyring.get_password(_SERVICE, blob[len(b"keyring:"):].decode())
    if secret is None:
        raise KeyError("not in the keyring any more; set it again")
    return secret


def token_persistence(path: str):
    """The Microsoft sign-in cache, kept in a 0600 file (Linux has no keychain for msal)."""
    from msal_extensions import FilePersistence

    return FilePersistence(path)


# ---------------------------------------------------------------- time zone
def local_timezone() -> str:
    """This Linux box's time zone as an IANA name ("America/Chicago"), which Microsoft Graph accepts too."""
    try:
        real = os.path.realpath("/etc/localtime")
        if "zoneinfo/" in real:
            return real.split("zoneinfo/", 1)[1]
    except OSError:
        pass
    return "UTC"


# ---------------------------------------------------------------- microphone in use
def mic_users() -> list[str]:
    """Names of the apps recording from a microphone right now, from PipeWire's list of capture
    streams (application.name of every source-output)."""
    import psutil

    raw = _run(["pactl", "list", "source-outputs"]).stdout
    me, out = os.getpid(), []
    for block in raw.split("Source Output #"):
        name = None
        for line in block.splitlines():
            line = line.strip()
            if line.startswith("application.name = "):
                name = line.split("= ", 1)[1].strip('"')
            elif line.startswith("application.process.id = "):
                try:
                    pid = int(line.split("= ", 1)[1].strip('"'))
                except ValueError:
                    continue
                if pid in (0, me):
                    name = None
        if name:
            out.append(name)
    return sorted(set(out))


# ---------------------------------------------------------------- browser (the HUD's app window, music)
_BROWSERS = (   # (program, profile folder under ~/.config)
    ("google-chrome", "google-chrome"),
    ("chromium", "chromium"),
    ("microsoft-edge", "microsoft-edge"),
)


def browser_exe() -> str | None:
    """Chrome, Chromium or Edge, for app windows and signed-in profiles."""
    for exe, _ in _BROWSERS:
        p = shutil.which(exe)
        if p:
            return p
    return None


def browser_data_dir() -> str:
    exe = browser_exe()
    folder = next((d for e, d in _BROWSERS if exe and exe.endswith(e)), "google-chrome")
    return os.path.expanduser(f"~/.config/{folder}")


# ---------------------------------------------------------------- disks (the FILESYSTEM map)
def volume_of(path: str) -> str:
    """The disk a path is on: "/" for the root filesystem, the mount point for another."""
    import psutil

    real = os.path.realpath(path)
    best = "/"
    for part in psutil.disk_partitions(all=False):
        m = part.mountpoint
        if (real == m or real.startswith(m.rstrip("/") + "/")) and len(m) > len(best):
            best = m
    return best


def volume_label(volume: str) -> str:
    return "Root" if volume == "/" else os.path.basename(volume.rstrip("/")) or volume


def home_shortcuts(home: Path) -> list[tuple[str, object]]:
    out = [("Documents", home / "Documents"), ("Downloads", home / "Downloads"), ("Desktop", home / "Desktop")]
    return [pair for pair in out if pair[1].is_dir()]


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
    """Not available on Wayland without a compositor-specific hook (niri can't focus by title from
    outside); the caller opens the HUD instead."""
    return False


# ---------------------------------------------------------------- telemetry
def gpu_status() -> dict | None:
    """Utilization, memory and temperature of the first NVIDIA GPU, if nvidia-smi is installed."""
    if not shutil.which("nvidia-smi"):
        return None
    r = _run(["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
              "--format=csv,noheader,nounits"])
    if r.returncode != 0 or not r.stdout.strip():
        return None
    name, util, used, total, temp = (x.strip() for x in r.stdout.splitlines()[0].split(","))
    return {"name": name, "utilization_percent": int(float(util)), "vram_used_mb": int(float(used)),
            "vram_total_mb": int(float(total)), "temperature_c": int(round(float(temp)))}