"""Windows: the platform Jarvis was first written for."""

from __future__ import annotations

import ctypes
import logging
import os
import shutil
import subprocess
import time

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

NAME = "Windows"
COMPUTER = "PC"
FILE_MANAGER = "File Explorer"
LAUNCHER = "Start-Jarvis.cmd"
CLI = "jarvis.exe"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
MINI_WINDOW = True        # the mini HUD (Tk on a background thread) works here
MEETING_APPS = ("zoom", "teams")


# ---------------------------------------------------------------- files and apps
def open_path(path: str) -> None:
    """Open a document or folder with its usual app (never called for programs: see is_runnable)."""
    os.startfile(path)  # noqa: S606 - callers only pass documents/folders in allowed locations


def reveal(path: str) -> None:
    """Show a file selected in File Explorer."""
    subprocess.Popen(["explorer.exe", "/select,", path])


def map_app(target: str) -> str | None:
    """An [apps] value as this platform runs it (Windows takes them as written)."""
    return target


def open_app(target: str) -> None:
    os.startfile(target)  # value comes from config, never from the model


# ---------------------------------------------------------------- clipboard
CLIPBOARD = True


def read_clipboard() -> str:
    import win32clipboard as cb

    cb.OpenClipboard()
    try:
        if cb.IsClipboardFormatAvailable(cb.CF_UNICODETEXT):
            return cb.GetClipboardData(cb.CF_UNICODETEXT) or ""
        return ""
    finally:
        cb.CloseClipboard()


def write_clipboard(text: str) -> None:
    import win32clipboard as cb

    cb.OpenClipboard()
    try:
        cb.EmptyClipboard()
        cb.SetClipboardData(cb.CF_UNICODETEXT, text)
    finally:
        cb.CloseClipboard()


# ---------------------------------------------------------------- media
_MEDIA_KEYS = {          # Windows virtual-key codes
    "play_pause": 0xB3, "next": 0xB0, "previous": 0xB1, "stop": 0xB2,
    "volume_up": 0xAF, "volume_down": 0xAE, "mute": 0xAD,
}
MEDIA_ACTIONS = list(_MEDIA_KEYS)


def media_key(action: str, times: int = 1) -> None:
    vk = _MEDIA_KEYS[action]
    user32 = ctypes.windll.user32
    for _ in range(times):
        user32.keybd_event(vk, 0, 0, 0)
        user32.keybd_event(vk, 0, 2, 0)  # KEYEVENTF_KEYUP
        time.sleep(0.03)


def media_sessions(action: str | None = None) -> list[dict]:
    """What's playing ({"app", "playing", "status", "title", "artist"} each); action="pause" pauses them."""
    import asyncio

    from winrt.windows.media.control import (
        GlobalSystemMediaTransportControlsSessionManager as Manager,
        GlobalSystemMediaTransportControlsSessionPlaybackStatus as Status,
    )

    async def run():
        mgr = await Manager.request_async()
        out = []
        for s in mgr.get_sessions():
            status = s.get_playback_info().playback_status
            app = s.source_app_user_model_id.split("!")[0].split("_")[0].replace("MSEdge", "Edge")
            info = {"app": app, "playing": status == Status.PLAYING, "status": Status(status).name.lower()}
            try:
                p = await s.try_get_media_properties_async()
                info.update(title=p.title, artist=p.artist)
            except Exception:
                pass
            if action == "pause" and info["playing"]:
                await s.try_pause_async()
            out.append(info)
        return out

    return asyncio.run(run())


# ---------------------------------------------------------------- secrets
def protect(text: str, label: str) -> bytes:
    """Encrypt a secret for this Windows user (DPAPI); the bytes are stored in data/."""
    import win32crypt

    return win32crypt.CryptProtectData(text.encode(), label, None, None, None, 0)


def unprotect(blob: bytes, label: str = "") -> str:
    import win32crypt

    return win32crypt.CryptUnprotectData(blob, None, None, None, 0)[1].decode()


def token_persistence(path: str):
    """Where the Microsoft sign-in cache lives (msal-extensions): a DPAPI-encrypted file."""
    from msal_extensions import FilePersistenceWithDataProtection

    return FilePersistenceWithDataProtection(path)


# ---------------------------------------------------------------- time zone
def local_timezone() -> str:
    """This PC's time zone, as Windows names it ("Central Standard Time")."""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SYSTEM\CurrentControlSet\Control\TimeZoneInformation") as k:
            return winreg.QueryValueEx(k, "TimeZoneKeyName")[0]
    except Exception:
        return "UTC"


# ---------------------------------------------------------------- microphone in use
_MIC_KEY = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"


def mic_users() -> list[str]:
    """Names of the apps holding the microphone right now (e.g. "MSTeams_8wekyb3d8bbwe", "Zoom.exe").

    Windows records them for the microphone icon in the taskbar (CapabilityAccessManager)."""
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

    scan(_MIC_KEY, True)
    scan(_MIC_KEY + r"\NonPackaged", False)
    return found


# ---------------------------------------------------------------- browser (the HUD's app window, music)
def browser_exe() -> str | None:
    """Edge, for app windows and signed-in profiles."""
    for p in (r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
              r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
              r"%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe"):
        p = os.path.expandvars(p)
        if os.path.isfile(p):
            return p
    return shutil.which("msedge")


def browser_data_dir() -> str:
    return os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Edge\User Data")


# ---------------------------------------------------------------- drives (the FILESYSTEM map)
def volume_of(path: str) -> str:
    """The drive a path is on: "C:\\"."""
    return os.path.splitdrive(os.path.abspath(path))[0].upper() + "\\"


def volume_label(volume: str) -> str:
    return volume.rstrip("\\")


def home_shortcuts(home) -> list[tuple[str, object]]:
    """Handy folders in the user's home for the FILESYSTEM view."""
    out = [("Documents", home / "Documents"), ("Downloads", home / "Downloads"), ("Desktop", home / "Desktop")]
    return out + [(p.name, p) for p in sorted(home.glob("OneDrive*")) if p.is_dir()]


# ---------------------------------------------------------------- restart from the HUD
_HELPER = r"""
param([int]$JarvisPid, [string]$Launcher, [string]$Options)
Start-Sleep -Seconds 1
taskkill /PID $JarvisPid /T /F | Out-Null
Start-Sleep -Seconds 2
$dir = Split-Path -Parent $Launcher
if ($Options) { Start-Process -FilePath $Launcher -ArgumentList $Options -WorkingDirectory $dir -WindowStyle Minimized }
else { Start-Process -FilePath $Launcher -WorkingDirectory $dir -WindowStyle Minimized }
"""


def launcher_pid() -> int:
    """jarvis.exe (the launcher that started this Python) when there is one, so the whole run stops."""
    import psutil

    me = psutil.Process(os.getpid())
    try:
        parent = me.parent()
        if parent and parent.name().lower() == "jarvis.exe":
            return parent.pid
    except psutil.Error:
        pass
    return me.pid


def restart(launcher, work_dir, options: list[str]) -> None:
    """Stop this Jarvis (with everything it started) and run the launcher again, from a helper outside
    Jarvis's own process tree."""
    script = work_dir / "restart-jarvis.ps1"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(_HELPER, encoding="utf-8")
    opts = subprocess.list2cmdline(options)
    inner = (f"Start-Process powershell -WindowStyle Hidden -ArgumentList "
             f"'-NoProfile','-ExecutionPolicy','Bypass','-File','\"{script}\"',"
             f"'-JarvisPid','{launcher_pid()}','-Launcher','\"{launcher}\"','-Options','\"{opts}\"'")
    # this PowerShell only starts the helper and exits, so the helper isn't in the tree that gets stopped
    subprocess.Popen(["powershell", "-NoProfile", "-Command", inner], creationflags=NO_WINDOW, close_fds=True)


# ---------------------------------------------------------------- windows
def focus_window(title_part: str) -> bool:
    """Bring the visible window whose title contains `title_part` to the front. True if found."""
    import win32api
    import win32con
    import win32gui

    want = title_part.lower()
    found = []
    win32gui.EnumWindows(lambda h, _: found.append(h) if want in win32gui.GetWindowText(h).lower()
                         and win32gui.IsWindowVisible(h) else None, None)
    if not found:
        return False
    h = found[0]
    if win32gui.IsIconic(h):
        win32gui.ShowWindow(h, win32con.SW_RESTORE)
    win32api.keybd_event(0x12, 0, 0, 0)          # Alt: lets Windows hand over the focus
    win32api.keybd_event(0x12, 0, 2, 0)
    win32gui.SetForegroundWindow(h)
    return True


# ---------------------------------------------------------------- telemetry
def gpu_status() -> dict | None:
    """An NVIDIA GPU's load, memory and temperature (nvidia-smi), or None."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        out = subprocess.run(
            [exe, "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5, check=True, creationflags=NO_WINDOW,
        ).stdout.strip().splitlines()[0]
        name, util, used, total, temp = [s.strip() for s in out.split(",")]
        return {"name": name, "utilization_percent": int(util), "vram_used_mb": int(used),
                "vram_total_mb": int(total), "temperature_c": int(temp)}
    except Exception:
        return None

