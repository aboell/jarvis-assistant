"""Music: artist radio, artist shuffle and songs on YouTube Music, plus "what's playing".

Playback happens in the browser (music.youtube.com), which starts playing on its
own. Artist/song lookups use ytmusicapi (unofficial, read-only, no sign-in).
Pause / skip / volume stay with the media_control tool (media keys).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import webbrowser

from . import ToolRegistry, params
from ..browser import hand_over

log = logging.getLogger(__name__)

YTM = "https://music.youtube.com"
_ID = re.compile(r"^(?:RD|PL|OLAK5uy_|VL)[\w-]{10,}$")       # playlist / radio ids
_lock = threading.Lock()
_yt = None
_cache: dict[tuple[str, str], tuple[str, str]] = {}


def _client():
    global _yt
    if _yt is None:
        from ytmusicapi import YTMusic

        _yt = YTMusic()
    return _yt


def _norm(s: str) -> str:
    s = re.sub(r"[^\w\s'&-]", " ", s.lower())
    s = re.sub(r"\b(radio|station|music|songs?|the band)\b", " ", s)
    return " ".join(s.split())


def resolve(query: str, style: str) -> tuple[str, str]:
    """Return (url, description) for an artist radio/shuffle or a song."""
    key = (_norm(query), style)
    if key in _cache:
        return _cache[key]
    with _lock:
        yt = _client()
        if style == "song":
            hits = yt.search(query, filter="songs", limit=1)
            if not hits:
                raise LookupError(f"No song found for '{query}'.")
            h = hits[0]
            artists = ", ".join(a["name"] for a in h.get("artists") or [])
            # YouTube Music keeps playing similar music after the song ends
            out = (f"{YTM}/watch?v={h['videoId']}", f"{h['title']} by {artists}".strip())
        else:
            hits = yt.search(_norm(query) or query, filter="artists", limit=1)
            if not hits:
                raise LookupError(f"No artist found for '{query}'.")
            art = yt.get_artist(hits[0]["browseId"])
            name = hits[0].get("artist") or art.get("name") or query
            pid = art.get("radioId") if style == "radio" else art.get("shuffleId")
            if not pid:
                raise LookupError(f"YouTube Music has no {style} for {name}.")
            out = (f"{YTM}/watch?list={pid}", f"{name} {'radio' if style == 'radio' else 'shuffle'}")
    _cache[key] = out
    return out


# ---------------------------------------------------------------- Windows media sessions
def _sessions_sync(action: str | None = None) -> list[dict]:
    """List media sessions (and optionally pause every playing one)."""
    from winrt.windows.media.control import (
        GlobalSystemMediaTransportControlsSessionManager as Manager,
        GlobalSystemMediaTransportControlsSessionPlaybackStatus as Status,
    )

    async def run():
        mgr = await Manager.request_async()
        out = []
        for s in mgr.get_sessions():
            status = s.get_playback_info().playback_status
            info = {"app": s.source_app_user_model_id, "playing": status == Status.PLAYING,
                    "status": Status(status).name.lower()}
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


def _sessions(action: str | None = None) -> list[dict]:
    try:
        # asyncio.run needs a thread without a running loop
        box: dict = {}
        t = threading.Thread(target=lambda: box.setdefault("r", _sessions_sync(action)), daemon=True)
        t.start()
        t.join(5)
        return box.get("r", [])
    except Exception:
        log.exception("media sessions unavailable")
        return []


def now_playing() -> str:
    sessions = _sessions()
    if not sessions:
        return "Nothing is playing."
    lines = []
    for s in sorted(sessions, key=lambda s: not s["playing"]):
        what = " - ".join(x for x in (s.get("artist"), s.get("title")) if x) or "unknown"
        app = s["app"].split("!")[0].split("_")[0].replace("MSEdge", "Edge")
        lines.append(f"{s['status']}: {what} ({app})")
    return "\n".join(lines)


# ---------------------------------------------------------------- browser
EDGE_DATA = os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Edge\User Data")


def _edge_exe() -> str | None:
    for p in (r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
              r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
              r"%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe"):
        p = os.path.expandvars(p)
        if os.path.isfile(p):
            return p
    return shutil.which("msedge")


def edge_profile_dir(profile: str, data_dir: str = EDGE_DATA) -> str | None:
    """Edge profile folder ("Default", "Profile 3", ...) for a signed-in account email, a profile's
    display name, or a folder name. Looked up each time, since Edge may renumber its profiles."""
    want = profile.strip().lower()
    if not want:
        return None
    try:
        with open(os.path.join(data_dir, "Local State"), encoding="utf-8") as f:
            cache = json.load(f).get("profile", {}).get("info_cache", {})
    except (OSError, ValueError):
        return None
    for folder, info in cache.items():
        if want in (str(info.get("user_name", "")).lower(), str(info.get("name", "")).lower(), folder.lower()):
            return folder
    return None


def open_music(url: str, profile: str = "") -> None:
    """Open in Edge with the configured profile (signed in to YouTube Music there); else the default browser.
    During a Remote Jarvis question the page goes back to the device that asked instead (browser.py)."""
    if hand_over(url):
        return
    if profile:
        exe, folder = _edge_exe(), edge_profile_dir(profile)
        if exe and folder:
            subprocess.Popen([exe, f"--profile-directory={folder}", url],
                             creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
            return
        log.warning("Edge profile %r not found (edge=%s); using the default browser", profile, exe)
    webbrowser.open(url)


def make_play_music(presets: dict[str, str], profile: str = ""):
    presets = {_norm(k): v for k, v in presets.items()}

    def play_music(query: str, style: str = "radio") -> str:
        style = style if style in ("radio", "shuffle", "song") else "radio"
        target = presets.get(_norm(query))
        if target and (target.startswith(YTM) or _ID.match(target)):
            url = target if target.startswith(YTM) else f"{YTM}/watch?list={target.removeprefix('VL')}"
            desc = query
        else:
            try:
                url, desc = resolve(target or query, style)
            except LookupError as e:
                return str(e)
        _sessions("pause")              # don't play over whatever is already playing
        open_music(url, profile)
        return f"Playing {desc} on YouTube Music."

    return play_music


def register(reg: ToolRegistry, cfg) -> None:
    music = cfg.raw.get("music", {})
    if not music.get("enabled", True):
        return
    reg.add(
        "play_music",
        "Play music on YouTube Music. style 'radio' = an artist's radio station (the artist plus "
        "similar music; use for 'play X radio' or just 'play X' when X is an artist), 'shuffle' = only "
        "that artist's songs, 'song' = a specific song (query like 'Short Skirt Long Jacket by Cake'). "
        "Use media_control to pause, skip or change volume.",
        params({
            "query": {"type": "string", "description": "Artist name, or song title and artist"},
            "style": {"type": "string", "enum": ["radio", "shuffle", "song"]},
        }, ["query"]),
        make_play_music(music.get("presets", {}), str(music.get("edge_profile", ""))),
    )
    reg.add(
        "now_playing",
        "What music or media is playing on this PC right now.",
        params({}),
        now_playing,
    )
