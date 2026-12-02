"""DogWatch SmartFence transmitter: is it online and checking in with DogWatch? (read-only)

The transmitter is a Raspberry Pi on the IoT network. Its own web page needs a per-unit login we don't have,
so Jarvis watches it from outside, two ways:

1. On the network: a TCP connect to its web port (FortiGate policy "Jarvis to DogWatch fence", HTTP only).
2. Checking in with DogWatch: the box looks up its cloud server (dogwatch.thoughtsynth.net) about every
   30 seconds; Pi-hole's query log says when it last did. Optional: needs a Pi-hole app password
   (Pi-hole > Settings > Web interface / API > Configure app password).

config.toml:
    [home.dogwatch]
    name = "Dog fence"
    host = "192.168.1.3"
    pihole_url = "http://192.168.1.10:8088"
    pihole_password = "..."      # the Pi-hole *app* password (optional)
    alert_minutes = 5            # say so when it has been offline / silent this long

"Is the dog fence OK?", "is the fence online?". Jarvis also speaks up when it goes offline and when it's back.
"""

from __future__ import annotations

import json
import logging
import socket
import threading
import time
import urllib.error
import urllib.request
import re
from .home_brands import HomeBrand

log = logging.getLogger(__name__)
CLOUD_DOMAIN = "dogwatch.thoughtsynth.net"
CHECKIN_LATE = 180          # seconds without a check-in before the box counts as not reaching DogWatch


def ago(seconds: float) -> str:
    s = max(0, int(seconds))
    if s < 90:
        return f"{s} seconds ago"
    if s < 5400:
        return f"{round(s / 60)} minutes ago"
    return f"{s // 3600} hours {round((s % 3600) / 60)} minutes ago"


class PiHole:
    """Pi-hole v6 API: when a client last looked up a domain."""

    def __init__(self, url: str, password: str, opener=None):
        self.url, self.password = url.rstrip("/"), password
        self._open = opener or urllib.request.urlopen
        self.sid = None

    def _req(self, method: str, path: str, body: dict | None = None) -> dict:
        headers = {"Content-Type": "application/json"}
        if self.sid:
            headers["X-FTL-SID"] = self.sid
        req = urllib.request.Request(self.url + path, method=method, headers=headers,
                                     data=json.dumps(body).encode() if body is not None else None)
        with self._open(req, timeout=10) as r:
            return json.loads(r.read() or b"{}")

    def _login(self) -> None:
        data = self._req("POST", "/api/auth", {"password": self.password})
        sess = data.get("session") or {}
        if not sess.get("valid"):
            raise RuntimeError("Pi-hole refused the app password")
        self.sid = sess.get("sid")

    def last_lookup(self, client: str, domain: str) -> float | None:
        """Epoch time of the client's latest query for the domain, or None if none is in the log."""
        path = f"/api/queries?client_ip={client}&domain={domain}&length=1"
        for attempt in (1, 2):
            if not self.sid:
                self._login()
            try:
                data = self._req("GET", path)
                break
            except urllib.error.HTTPError as e:
                if e.code == 401 and attempt == 1:     # session expired: sign in again
                    self.sid = None
                    continue
                raise
        rows = data.get("queries") or []
        return float(rows[0]["time"]) if rows else None


class DogWatch:
    def __init__(self, conf: dict, connect=None, clock=time.time):
        from .home import Device

        self.conf = conf
        self.host = conf.get("host", "")
        self.port = int(conf.get("port", 80))
        name = conf.get("name", "Dog fence")
        self.devices = [Device(name, "fence", self.host, ["dog fence", "fence", "dogwatch", "smartfence",
                                                          "underground fence", "invisible fence"], "dogwatch")]
        self.pihole = PiHole(conf["pihole_url"], conf["pihole_password"]) \
            if conf.get("pihole_url") and conf.get("pihole_password") else None
        self._connect = connect or (lambda: socket.create_connection((self.host, self.port), timeout=4).close())
        self.clock = clock
        self.last_seen: float | None = None          # last time the box answered on the network
        self.last_checkin: float | None = None       # last DogWatch cloud lookup (Pi-hole)
        self.checkin_error = ""

    def signed_in(self) -> bool:
        return True

    def check(self) -> dict:
        """Read both signals now. {"online": bool, "checkin": epoch|None, "cloud_ok": bool|None}"""
        now = self.clock()
        try:
            self._connect()
            online = True
            self.last_seen = now
        except OSError:
            online = False
        cloud_ok = None
        if self.pihole:
            try:
                self.last_checkin = self.pihole.last_lookup(self.host, CLOUD_DOMAIN)
                self.checkin_error = ""
                cloud_ok = self.last_checkin is not None and now - self.last_checkin <= CHECKIN_LATE
            except Exception as e:                       # Pi-hole down / password changed: say so, don't guess
                self.checkin_error = str(e)[:80]
                log.debug("pi-hole: %s", e)
        return {"online": online, "checkin": self.last_checkin, "cloud_ok": cloud_ok}

    def describe(self, st: dict) -> str:
        now = self.clock()
        if not st["online"]:
            seen = f" Last seen {ago(now - self.last_seen)}." if self.last_seen else ""
            return f"offline: the transmitter doesn't answer on the network (power or Wi-Fi).{seen}"
        if st["cloud_ok"] is False:
            when = f"last {ago(now - st['checkin'])}" if st["checkin"] else "not in the DNS log"
            return f"error: on the network but not checking in with DogWatch ({when})"
        if st["cloud_ok"]:
            return f"online, checked in with DogWatch {ago(now - st['checkin'])}"
        extra = f" (couldn't read Pi-hole: {self.checkin_error})" if self.checkin_error else ""
        return "online (answers on the network)" + extra

    def act(self, dev, action: str, value: str) -> str:
        if action not in ("status", "state", ""):
            return "The fence can only be checked (online / checking in), not controlled."
        return self.describe(self.check())

    # ------------------------------------------------------------ alerts
    def watch(self, announce, interval: float = 60, stop: threading.Event | None = None) -> threading.Thread:
        """Say when the fence has been offline (or silent to DogWatch) for alert_minutes, and when it's back."""
        stop = stop or threading.Event()
        limit = float(self.conf.get("alert_minutes", 5)) * 60
        name = self.devices[0].name

        def run():
            bad_since, told = None, False
            while not stop.is_set():
                try:
                    st = self.check()
                    bad = (not st["online"]) or st["cloud_ok"] is False
                    now = self.clock()
                    if bad:
                        bad_since = bad_since or now
                        if not told and now - bad_since >= limit:
                            why = "is offline" if not st["online"] else "has stopped checking in with DogWatch"
                            announce(f"Sir, the {name} transmitter {why} - for about "
                                     f"{round((now - bad_since) / 60)} minutes. The dogs may not be contained.")
                            told = True
                    else:
                        if told:
                            announce(f"The {name} transmitter is back online.")
                        bad_since, told = None, False
                except Exception:
                    log.warning("dog fence check failed", exc_info=True)
                stop.wait(interval)

        t = threading.Thread(target=run, name="dogwatch", daemon=True)
        t.start()
        return t


# ---------------------------------------------------------------- the brand (tools/home_brands.py)
BRAND = HomeBrand(
    key="dogwatch",
    title="DogWatch SmartFence",
    summary="is the fence transmitter online; an alert when it drops",
    setup="the transmitter's address (host) in SETTINGS > home > dogwatch",
    needs="host",
    connect=lambda conf, ctx: DogWatch(conf),
    kinds={"fence": {"fence", "dogwatch", "smartfence", "collar"}},
    groups={"fence": "security"},
    prompt="DOG FENCE: {names} (status only: is the DogWatch transmitter online and checking in; its fence / "
           "controller / collar lights can't be read).",
    commands=[("Is the dog fence OK?", "The DogWatch transmitter: online and checking in; you'll hear if it goes offline")],
    read_first=lambda text: "dog fence" if re.search(r"\b(dog ?fence|fence|dogwatch|smartfence|collar)\b", text, re.I)
    else None,
    alert="fence",
    reload_every=0,
)
