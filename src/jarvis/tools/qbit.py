"""qBittorrent: what's downloading ("how are the torrents doing?").

Config:
    [qbittorrent]
    url = "http://torrent.example.lan"
    # username / password only if the Web UI asks for a login from this PC
    # (it doesn't when "bypass authentication for clients in whitelisted subnets" covers it)
    username = ""
    password = ""
Read-only: Jarvis lists torrents and speeds; it doesn't add, pause or delete anything.
"""

from __future__ import annotations

import logging

import httpx

from . import ToolRegistry, params

log = logging.getLogger(__name__)

STALLED = {"stalledDL", "metaDL", "forcedMetaDL"}
ACTIVE = {"downloading", "forcedDL"}
QUEUED = {"queuedDL", "checkingDL", "allocating", "checkingResumeData", "moving"}
PAUSED = {"pausedDL", "stoppedDL"}
DONE = {"uploading", "stalledUP", "pausedUP", "stoppedUP", "queuedUP", "forcedUP", "checkingUP"}


def _eta(s: int) -> str:
    if s <= 0 or s >= 8640000:              # qBittorrent's "infinity"
        return ""
    m = round(s / 60)
    if m < 60:
        return f"{max(1, m)} minute{'s' if m != 1 else ''}"
    h, m = divmod(m, 60)
    if h < 48:
        return f"{h} hour{'s' if h != 1 else ''}" + (f" {m} minutes" if m and h < 5 else "")
    return f"{round(h / 24)} days"


def _speed(bps: float) -> str:
    return f"{bps / 1e6:.1f} MB/s" if bps >= 1e5 else f"{round(bps / 1e3)} KB/s"


def _name(t: dict) -> str:
    """A readable title: 'Palm.Springs.2020.BDREMUX.1080p...' -> 'Palm Springs 2020'"""
    import re

    n = re.sub(r"\[.*?\]|\(.*?\)", " ", t.get("name", "?"))
    n = re.sub(r"[._]+", " ", n)
    m = re.match(r"(.+?\b(?:19|20)\d\d\b|.+?\bS\d\dE\d\d\b)", n, re.I)
    n = m.group(1) if m else n
    n = re.sub(r"^\s*(?:(?:REMUX|1080p|720p|2160p|4K|BD3D|UHD|HDR)\s+)+", "", n, flags=re.I)
    return re.sub(r"\s+", " ", n).strip()[:60]


class QBit:
    def __init__(self, url: str, username: str = "", password: str = "", http: httpx.Client | None = None):
        self.url = url.rstrip("/")
        self.user, self.password = username, password
        self.http = http or httpx.Client(timeout=15, headers={"Referer": self.url})

    def _get(self, path: str, **p):
        r = self.http.get(f"{self.url}/api/v2/{path}", params=p)
        if r.status_code == 403 and self.user:
            self.http.post(f"{self.url}/api/v2/auth/login", data={"username": self.user, "password": self.password})
            r = self.http.get(f"{self.url}/api/v2/{path}", params=p)
        if r.status_code == 403:
            raise PermissionError("qBittorrent wants a login: set [qbittorrent] username / password")
        r.raise_for_status()
        return r.json()

    def torrent_status(self, which: str = "") -> str:
        try:
            ts = self._get("torrents/info")
            tr = self._get("transfer/info")
        except Exception as e:
            log.warning("qBittorrent failed: %s", e)
            return f"Error: qBittorrent didn't answer ({e if isinstance(e, PermissionError) else type(e).__name__})."
        if which.strip():
            w = which.lower()
            ts = [t for t in ts if w in t.get("name", "").lower() or w in _name(t).lower()] or ts
        groups = {"Downloading": [], "Stalled (no data coming in)": [], "Queued or checking": [], "Paused": [],
                  "Finished": []}
        for t in sorted(ts, key=lambda t: -t.get("progress", 0)):
            st, p = t.get("state", ""), t.get("progress", 0)
            pct = round(100 * p) if p >= 1 or p < 0.99 else round(100 * p, 1)     # 99.8%, never "100%" unfinished
            seeds = f"{t.get('num_seeds', 0)} of {t.get('num_complete', 0)} seeds connected"
            if st in ACTIVE:
                eta = _eta(t.get("eta", 0))
                groups["Downloading"].append(f"{_name(t)}: {pct}% at {_speed(t.get('dlspeed', 0))}"
                                             + (f", about {eta} left" if eta else "") + f" ({seeds})")
            elif st in STALLED:
                groups["Stalled (no data coming in)"].append(f"{_name(t)}: {pct}% ({seeds})")
            elif st in QUEUED:
                groups["Queued or checking"].append(f"{_name(t)}: {pct}%")
            elif st in PAUSED:
                groups["Paused"].append(f"{_name(t)}: {pct}%")
            elif st in DONE or pct >= 100:
                groups["Finished"].append(_name(t))
            else:
                groups.setdefault("Other", []).append(f"{_name(t)}: {st}, {pct}%")
        if not ts:
            return "qBittorrent has no torrents."
        out = [f"qBittorrent: {len(ts)} torrents, {tr.get('connection_status', '?')}, downloading at "
               f"{_speed(tr.get('dl_info_speed', 0))} in total."]
        for head, items in groups.items():
            if items:
                out.append(f"{head} ({len(items)}): " + "; ".join(items) + ".")
        return " ".join(out) + " Answer in two or three short sentences: name each downloading one with its percent and time left, then name the stalled ones; times as given."


def register(reg: ToolRegistry, cfg) -> QBit | None:
    c = cfg.raw.get("qbittorrent", {})
    url = str(c.get("url", "")).strip()
    if not url:
        return None
    q = QBit(url, str(c.get("username", "")), str(c.get("password", "")))
    reg.add("torrent_status",
            "qBittorrent: what's downloading right now, progress, speed, time left, and which torrents are "
            "stalled (no seeds). which: part of a name to check one; empty for all. For what Radarr/Sonarr "
            "are waiting on use media_queue.",
            params({"which": {"type": "string"}}), q.torrent_status)
    return q
