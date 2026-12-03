"""The platform layer (src/jarvis/platforms). The Mac functions are tested with fakes for the system calls,
so they run on any computer; nothing here opens apps, touches the Keychain or plays media."""

import sys
import types
from pathlib import Path

import pytest

from jarvis import platforms
from jarvis.platforms import mac, windows
from jarvis.platforms.common import is_runnable


def test_both_platforms_offer_the_same_names():
    assert set(mac.__all__) == set(windows.__all__)
    for name in mac.__all__:
        assert hasattr(mac, name) and hasattr(windows, name), name
    assert set(mac.MEDIA_ACTIONS) == set(windows.MEDIA_ACTIONS)
    assert platforms.MAC == (sys.platform == "darwin") and platforms.WINDOWS == (sys.platform == "win32")


def test_runnable_files_on_either_platform():
    for p in ("setup.exe", "/Applications/Tool.app", "/Applications/Tool.app/", "run.command", "x.pkg", "go.sh"):
        assert is_runnable(p), p
    for p in ("letter.docx", "photo.heic", "/Users/sam/Documents"):
        assert not is_runnable(p), p


def test_mac_apps_from_the_shared_example_config():
    assert mac.map_app("chrome.exe") == "Google Chrome"
    assert mac.map_app(r"C:\Windows\notepad.exe") == "TextEdit"
    assert mac.map_app("explorer.exe") == "Finder"
    assert mac.map_app("Safari") == "Safari"
    assert mac.map_app("some-windows-tool.exe") is None          # not offered on a Mac
    assert windows.map_app("calc.exe") == "calc.exe"


def test_mac_open_never_runs_a_program(monkeypatch):
    ran = []
    monkeypatch.setattr(mac.subprocess, "run", lambda cmd, **kw: ran.append(cmd))
    mac.open_path("/Users/sam/Documents/Letter.docx")
    mac.open_path("/Applications/Tool.app")
    mac.open_path("/Users/sam/Downloads/install.command")
    assert ran == [["open", "--", "/Users/sam/Documents/Letter.docx"],
                   ["open", "-R", "--", "/Applications/Tool.app"],
                   ["open", "-R", "--", "/Users/sam/Downloads/install.command"]]


def test_mac_clipboard_uses_pbcopy_and_pbpaste(monkeypatch):
    calls = []

    def run(cmd, **kw):
        calls.append((cmd, kw.get("input")))
        return types.SimpleNamespace(stdout="copied text")

    monkeypatch.setattr(mac.subprocess, "run", run)
    assert mac.read_clipboard() == "copied text"
    mac.write_clipboard("héllo")
    assert calls == [(["pbpaste"], None), (["pbcopy"], "héllo")]


def test_mac_time_zone(monkeypatch):
    monkeypatch.setattr(mac.os.path, "realpath", lambda p: "/var/db/timezone/zoneinfo/America/Chicago")
    assert mac.local_timezone() == "America/Chicago"
    monkeypatch.setattr(mac.os.path, "realpath", lambda p: "/etc/localtime")
    assert mac.local_timezone() == "UTC"


def test_mac_keychain_secrets(monkeypatch):
    store = {}
    fake = types.SimpleNamespace(set_password=lambda s, a, p: store.__setitem__((s, a), p),
                                 get_password=lambda s, a: store.get((s, a)))
    monkeypatch.setitem(sys.modules, "keyring", fake)
    blob = mac.protect("app-password", "Jarvis mail sam@example.com")
    assert blob == b"keychain:Jarvis mail sam@example.com"
    assert b"app-password" not in blob                              # only the Keychain holds the secret
    assert mac.unprotect(blob) == "app-password"
    with pytest.raises(ValueError):
        mac.unprotect(b"\x01\x00\x00\x00dpapi bytes")                # copied over from a Windows PC
    with pytest.raises(KeyError):
        mac.unprotect(b"keychain:gone")


def test_mac_disks(monkeypatch):
    parts = [types.SimpleNamespace(mountpoint=m) for m in ("/", "/System/Volumes/Data", "/Volumes/Photos")]
    monkeypatch.setitem(sys.modules, "psutil", types.SimpleNamespace(disk_partitions=lambda all=False: parts))
    monkeypatch.setattr(mac.os.path, "realpath", lambda p: p)
    assert mac.volume_of("/Users/sam/Documents") == "/"
    assert mac.volume_of("/Volumes/Photos/2026") == "/Volumes/Photos"
    assert mac.volume_of("/Volumes/PhotosOld") == "/"
    assert mac.volume_label("/") == "Macintosh HD" and mac.volume_label("/Volumes/Photos") == "Photos"
    assert windows.volume_label("C:\\") == "C:"


def test_mac_now_playing_and_pause(monkeypatch):
    scripts = []

    def osa(script, timeout=5):
        scripts.append(script)
        if "Spotify" in script and "pause" not in script:
            return "paused|Cake|Short Skirt Long Jacket"
        return "playing|Sam|Song" if "player state" in script else ""

    monkeypatch.setattr(mac, "_osascript", osa)
    monkeypatch.setattr(mac, "_running_players", lambda: ["Music", "Spotify"])
    got = mac.media_sessions()
    assert got == [{"app": "Music", "playing": True, "status": "playing", "artist": "Sam", "title": "Song"},
                   {"app": "Spotify", "playing": False, "status": "paused", "artist": "Cake",
                    "title": "Short Skirt Long Jacket"}]
    scripts.clear()
    mac.media_sessions("pause")
    assert 'tell application "Music" to pause' in scripts and 'tell application "Spotify" to pause' in scripts


def test_mac_volume_keys(monkeypatch):
    scripts = []
    monkeypatch.setattr(mac, "_osascript", lambda s, timeout=5: scripts.append(s) or "")
    mac.media_key("volume_up", 3)
    mac.media_key("volume_down", 1)
    mac.media_key("mute")
    assert "+ (6)" in scripts[0] and "+ (-2)" in scripts[1] and "output muted" in scripts[2]


def test_mac_restart_helper_runs_outside_jarvis(monkeypatch, tmp_path):
    started = []
    monkeypatch.setattr(mac.subprocess, "Popen", lambda cmd, **kw: started.append((cmd, kw)))
    mac.restart(Path("/Users/sam/jarvis/Start-Jarvis.command"), tmp_path, ["--web", "--port", "8799"])
    cmd, kw = started[0]
    assert cmd[1] == str(tmp_path / "restart-jarvis.py") and cmd[-4:] == [
        "/Users/sam/jarvis/Start-Jarvis.command".replace("/", "\\") if sys.platform == "win32"
        else "/Users/sam/jarvis/Start-Jarvis.command", "--web", "--port", "8799"]
    assert kw["start_new_session"] is True                      # stopping Jarvis doesn't stop the helper
    assert "wait_procs" in (tmp_path / "restart-jarvis.py").read_text()


def test_mac_browser_profile_folder(monkeypatch):
    monkeypatch.setattr(mac.os.path, "isfile",
                        lambda p: p == "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    assert mac.browser_exe().endswith("Google Chrome")
    assert mac.browser_data_dir().replace("\\", "/").endswith("Library/Application Support/Google/Chrome")
