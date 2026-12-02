"""SyncBack: run sync profiles ("sync the movies", "run all the syncs") and report how they went.

Runs on this PC: `SyncBackFree.exe -m "<profile>" ...` (or SyncBackPro / SyncBackSE, whichever is
installed), minimized, in the background. Profiles are read from SyncBack's settings folder
(%LOCALAPPDATA%\\2BrightSparks\\<edition>\\<profile>_Settings.ini); each profile's _RHistory.ini has
its last run time and whether it succeeded.

Config (optional):
    [syncback]
    exe = "C:\\Program Files (x86)\\2BrightSparks\\SyncBackFree\\SyncBackFree.exe"
    profiles_dir = "C:\\Users\\me\\AppData\\Local\\2BrightSparks\\SyncBackFree"
"""

from __future__ import annotations

import configparser
import logging
import os
import re
import subprocess
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from . import ToolRegistry, params
from ..persona import name as _name

log = logging.getLogger(__name__)

EDITIONS = ("SyncBackPro", "SyncBackSE", "SyncBackFree")
NOISE = re.compile(r"\b(copy|scanned|torrents?|to|media|server|the|profile|sync|syncs|backup|folder|files?)\b")


def find_install() -> tuple[Path, Path] | None:
    """(exe, profiles folder) of the installed SyncBack edition, or None."""
    for ed in EDITIONS:
        for base in (os.environ.get("ProgramFiles", r"C:\Program Files"),
                     os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")):
            exe = Path(base) / "2BrightSparks" / ed / f"{ed}.exe"
            if exe.exists():
                return exe, Path(os.environ.get("LOCALAPPDATA", "")) / "2BrightSparks" / ed
    return None


def short_name(profile: str) -> str:
    """'Copy Scanned Movie Torrents to Media Server' -> 'Movie'"""
    s = NOISE.sub(" ", profile.lower())
    s = re.sub(r"\s+", " ", s).strip()
    return " ".join(w.upper() if len(w) <= 2 else w.capitalize() for w in s.split()) if s else profile


def _words(text: str) -> set[str]:
    return {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in re.findall(r"[a-z0-9]+", text.lower())}


def _when(stamp: str) -> datetime | None:
    """SyncBack's '2026112219500400150' (local time, yyyymmddhhmmss + extra digits) -> datetime."""
    try:
        return datetime.strptime(stamp[:14], "%Y%m%d%H%M%S")
    except (ValueError, TypeError):
        return None


def _ago(t: datetime) -> str:
    d = datetime.now() - t
    if d < timedelta(minutes=2):
        return "just now"
    if d < timedelta(hours=1):
        return f"{int(d.total_seconds() // 60)} minutes ago"
    if t.date() == datetime.now().date():
        return "today at " + t.strftime("%I:%M %p").lstrip("0")
    if t.date() == (datetime.now() - timedelta(days=1)).date():
        return "yesterday at " + t.strftime("%I:%M %p").lstrip("0")
    return t.strftime("%b %d at %I:%M %p").replace(" 0", " ")


class SyncBack:
    def __init__(self, exe: Path, folder: Path, runner=subprocess.Popen, procs=None):
        self.exe, self.folder = Path(exe), Path(folder)
        self.runner = runner
        self.procs = procs or self._procs          # -> list of command lines of running SyncBack processes
        self.listeners = LISTENERS                 # called with a finished-run notice (the HUD)
        self._watching: set[str] = set()

    # ---- profiles
    def profiles(self) -> list[str]:
        return sorted(p.name[: -len("_Settings.ini")] for p in self.folder.glob("*_Settings.ini"))

    def match(self, asked: str) -> list[str]:
        """'movies' / 'pixar and disney' / 'all' -> profile names (best matches)."""
        names = self.profiles()
        low = (asked or "").lower().strip()
        if not low or re.fullmatch(r"(all|every(thing| one)?|all (of )?(the|my) ?\w*|the whole lot)", low):
            return names
        if low in (n.lower() for n in names):
            return [n for n in names if n.lower() == low]
        out = []
        for part in re.split(r",|\band\b|\bplus\b|&", low):
            want = _words(NOISE.sub(" ", part))
            if not want:
                continue
            scored = [(len(want & _words(short_name(n))), n) for n in names]
            best = max((s for s, _ in scored), default=0)
            out += [n for s, n in scored if s and s == best and n not in out]
        return out

    # ---- state
    def history(self, profile: str) -> dict:
        """{last: datetime | None, ok: bool | None}"""
        cp = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            raw = (self.folder / f"{profile}_RHistory.ini").read_bytes()
        except OSError:
            return {"last": None, "ok": None}
        # SyncBack writes these as UTF-16 (with a byte-order mark)
        enc = "utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
        try:
            cp.read_string(raw.decode(enc, errors="replace"))
        except configparser.Error as e:
            log.info("SyncBack history for %s unreadable: %s", profile, e)
            return {"last": None, "ok": None}
        last = _when(cp.get("Config", "LastRunDT", fallback=""))
        ok_at = _when(cp.get("Config", "LastSucRunDt", fallback=""))
        return {"last": last, "ok": (ok_at is not None and last is not None and ok_at >= last) if last else None}

    @staticmethod
    def _procs() -> list[str]:
        import psutil

        out = []
        for p in psutil.process_iter(["name", "cmdline"]):
            try:
                if (p.info["name"] or "").lower().startswith("syncback"):
                    out.append(" ".join(p.info["cmdline"] or []))
            except (psutil.Error, OSError):
                continue
        return out

    def running(self) -> list[str]:
        """Profiles a SyncBack process is running right now (by the names on its command line)."""
        lines = self.procs()
        return [n for n in self.profiles() if any(f'"{n}"' in c or c.endswith(n) for c in lines)]

    # ---- tools
    def run_sync(self, profile: str = "") -> str:
        names = self.match(profile)
        if not names:
            options = ", ".join(short_name(n) for n in self.profiles())
            return f"No SyncBack profile matches {profile!r}. The profiles are: {options}. Ask which one."
        busy = [n for n in names if n in self.running()]
        todo = [n for n in names if n not in busy]
        out = ""
        if todo:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
            try:
                self.runner([str(self.exe), "-m", *todo], creationflags=flags, close_fds=True,
                            cwd=str(self.exe.parent))
            except OSError as e:
                log.warning("SyncBack launch failed: %s", e)
                return f"Error: couldn't start SyncBack ({e})."
            log.warning("SyncBack started: %s", ", ".join(todo))
            self._watch(todo)
            out = f"Started SyncBack for {self._list(todo)}; it runs in the background."
        if busy:
            out += f" {self._list(busy)} {'is' if len(busy) == 1 else 'are'} already running."
        return out.strip() + f" Confirm in a few words; {_name()} will say when it's finished."

    def sync_status(self, profile: str = "") -> str:
        names = self.match(profile) if profile else self.profiles()
        if not names:
            return f"No SyncBack profile matches {profile!r}."
        running = set(self.running())
        lines = []
        for n in names:
            if n in running:
                lines.append(f"{short_name(n)}: running now")
                continue
            h = self.history(n)
            if not h["last"]:
                lines.append(f"{short_name(n)}: never run")
            else:
                lines.append(f"{short_name(n)}: last ran {_ago(h['last'])}, "
                             f"{'succeeded' if h['ok'] else 'FAILED or had errors'}")
        return "SyncBack profiles: " + "; ".join(lines) + ". Summarize briefly: failures and running ones first; repeat times exactly as given, never estimate them."

    @staticmethod
    def _list(names: list[str]) -> str:
        s = [short_name(n) for n in names]
        return s[0] if len(s) == 1 else ", ".join(s[:-1]) + " and " + s[-1]

    # ---- finished-run notices
    def _watch(self, names: list[str], poll: float = 10, give_up: float = 12 * 3600) -> None:
        names = [n for n in names if n not in self._watching]
        if not names:
            return
        self._watching.update(names)
        started = datetime.now() - timedelta(seconds=5)

        def run():
            t0 = time.time()
            left = list(names)
            try:
                time.sleep(poll)
                while left and time.time() - t0 < give_up:
                    busy = set(self.running())
                    for n in list(left):
                        h = self.history(n)
                        if n not in busy and h["last"] and h["last"] >= started:
                            left.remove(n)
                            ok = bool(h["ok"])
                            text = f"SyncBack: {short_name(n)} sync {'finished' if ok else 'finished with errors'}."
                            log.warning(text)
                            for fn in list(self.listeners):
                                try:
                                    fn(text, ok)
                                except Exception:
                                    log.exception("SyncBack listener failed")
                    time.sleep(poll)
            finally:
                self._watching.difference_update(names)

        threading.Thread(target=run, daemon=True, name="syncback-watch").start()


SB: SyncBack | None = None
LISTENERS: list = []      # the HUD subscribes here: fn(text, ok) when a run Jarvis started finishes


def register(reg: ToolRegistry, cfg) -> SyncBack | None:
    global SB
    c = cfg.raw.get("syncback", {})
    if c.get("enabled", True) is False:
        return None
    found = find_install()
    exe = Path(c["exe"]) if c.get("exe") else (found[0] if found else None)
    folder = Path(c["profiles_dir"]) if c.get("profiles_dir") else (found[1] if found else None)
    if not exe or not exe.exists() or not folder or not folder.exists():
        return None
    sb = SyncBack(exe, folder)
    names = sb.profiles()
    if not names:
        return None
    SB = sb
    listing = "; ".join(short_name(n) for n in names)
    reg.add("run_sync",
            f"Start SyncBack sync profiles now (runs in the background on this PC). profile: which one(s) by "
            f"name, several joined with 'and', or 'all'. Profiles: {listing}.",
            params({"profile": {"type": "string"}}, ["profile"]), sb.run_sync)
    reg.add("sync_status",
            "SyncBack: which syncs are running, and when each last ran and whether it succeeded. profile: "
            "empty for all.", params({"profile": {"type": "string"}}), sb.sync_status)
    return sb
