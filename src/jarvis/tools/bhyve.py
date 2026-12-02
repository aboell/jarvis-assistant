"""Orbit B-hyve sprinkler timers through B-hyve's cloud (the API the B-hyve web dashboard uses).

Sign in once in a terminal; only the session token is kept (data/home/bhyve_session.json), never the password:

    .venv\\Scripts\\python -m jarvis.tools.bhyve auth

config.toml:
    [home.bhyve]
    enabled = true
    announce = true            # "the sprinklers have finished"

"Are the sprinklers on?", "when do the sprinklers run next?", "when did we last water?", "water the patio for
10 minutes" (asks first), "stop the sprinklers", "rain delay the sprinklers for 2 days", "cancel the rain delay".
Zones use the names from the B-hyve app.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import getpass
import json
import logging
import re
import sys
import threading
import time
import urllib.error
import urllib.request

from ..config import PROJECT_ROOT
from .home_brands import HomeBrand

log = logging.getLogger(__name__)
API = "https://api.orbitbhyve.com"
WS = "wss://api.orbitbhyve.com/v1/events"
WEB = "https://techsupport.orbitbhyve.com"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/147.0.0.0 Safari/537.36")
SESSION_FILE = PROJECT_ROOT / "data" / "home" / "bhyve_session.json"


class NeedsSignIn(Exception):
    pass


def headers(token: str | None) -> dict:
    h = {"Accept": "application/json", "Content-Type": "application/json; charset=UTF-8", "Origin": WEB,
         "Referer": WEB + "/", "User-Agent": UA, "orbit-app-id": "Bhyve Dashboard",
         "orbit-api-key": token or "null"}
    if token:
        h["Orbit-Session-Token"] = token
    return h


def call(method: str, path: str, token: str | None = None, body: dict | None = None, opener=None, **params):
    params["t"] = int(time.time() * 1000)
    q = "&".join(f"{k}={v}" for k, v in params.items())
    req = urllib.request.Request(f"{API}{path}?{q}", method=method, headers=headers(token),
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with (opener or urllib.request.urlopen)(req, timeout=20) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        if e.code in (401, 403) and token:
            raise NeedsSignIn(f"B-hyve refused the saved session ({e.code})") from None
        raise


def login(email: str, password: str) -> str:
    data = call("POST", "/v1/session", body={"session": {"email": email, "password": password}})
    token = (data or {}).get("orbit_session_token") or (data or {}).get("orbit_api_key")
    if not token:
        raise RuntimeError("B-hyve sign-in returned no session token")
    return token


def parse_time(text: str | None) -> dt.datetime | None:
    if not text:
        return None
    try:
        return dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def say_when(when: dt.datetime, now: dt.datetime | None = None) -> str:
    """'today at 3:30 AM' / 'tomorrow at 10 AM' / 'Fri Nov 28 at 3:30 AM' (local time)."""
    local = when.astimezone()
    now = (now or dt.datetime.now().astimezone()).astimezone()
    clock = local.strftime("%I:%M %p").lstrip("0").replace(":00 ", " ")
    days = (local.date() - now.date()).days
    if days == 0:
        return f"today at {clock}"
    if days == 1:
        return f"tomorrow at {clock}"
    if days == -1:
        return f"yesterday at {clock}"
    return local.strftime("%a %b ") + str(local.day) + f" at {clock}"


class BhyveHome:
    def __init__(self, conf: dict, loop, opener=None, sender=None):
        self.conf, self.loop = conf, loop
        self.devices = []                         # home.Device(kind "sprinkler", ref = device id)
        self.raw: dict[str, dict] = {}
        self._fresh = 0.0
        self._history: dict[str, tuple[float, list]] = {}
        self._open = opener
        self._send = sender or self._ws_send
        self.reg = None                           # set by home.register: voice confirmation for watering

    def signed_in(self) -> bool:
        return SESSION_FILE.exists()

    def token(self) -> str:
        return json.loads(SESSION_FILE.read_text())["token"]

    def _devices(self, fresh: bool = False) -> list[dict]:
        if fresh or time.time() - self._fresh > 30:
            devs = [d for d in call("GET", "/v1/devices", self.token(), opener=self._open) or []
                    if d.get("type") == "sprinkler_timer"]
            self.raw = {d["id"]: d for d in devs}
            self._fresh = time.time()
        return list(self.raw.values())

    def load(self):
        from .home import Device

        out = []
        devs = self._devices(fresh=True)
        for d in devs:
            app = d.get("name") or "Sprinklers"
            name = "Sprinklers" if len(devs) == 1 else f"{app} sprinklers"
            zones = [z.get("name") for z in d.get("zones") or [] if z.get("name")]
            out.append(Device(name, "sprinkler", "", [app, f"{app} sprinklers", "sprinkler", "sprinklers",
                                                       "irrigation", "b-hyve", "bhyve", "lawn", *zones], d["id"]))
        self.devices = out
        return out

    def zones(self, did: str) -> dict[int, str]:
        d = self.raw.get(did) or {}
        return {int(z["station"]): z.get("name") or f"zone {z['station']}" for z in d.get("zones") or []}

    def history(self, did: str) -> list:
        hit = self._history.get(did)
        if hit and time.time() - hit[0] < 600:
            return hit[1]
        rows = call("GET", f"/v1/watering_events/{did}", self.token(), opener=self._open, page=1,
                    **{"per-page": 10}) or []
        self._history[did] = (time.time(), rows)
        return rows

    def last_watering(self, did: str) -> str:
        zones = self.zones(did)
        for day in self.history(did):
            done = [i for i in day.get("irrigation") or [] if i.get("status") == "complete"]
            if done:
                when = parse_time(done[0].get("start_time"))
                names = []
                for i in done:
                    n = zones.get(int(i.get("station", 0)), f"zone {i.get('station')}")
                    if n not in names:
                        names.append(n)
                which = ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
                return f"last watered {say_when(when)} ({which})" if when else ""
        return ""

    # ------------------------------------------------------------ status
    def describe(self, d: dict, now: dt.datetime | None = None) -> str:
        now = now or dt.datetime.now(dt.timezone.utc)
        st = d.get("status") or {}
        zones = self.zones(d["id"])
        if d.get("is_connected") is False:
            return "offline: the sprinkler timer isn't connected to B-hyve"
        ws = st.get("watering_status")
        if ws and ws.get("current_station"):
            zone = zones.get(int(ws["current_station"]), f"zone {ws['current_station']}")
            left = ""
            start = parse_time(ws.get("started_watering_station_at"))
            run = next((x.get("run_time") for x in ws.get("stations") or []
                        if int(x.get("station", -1)) == int(ws["current_station"])), None)
            if start and isinstance(run, (int, float)):
                mins = run - (now - start).total_seconds() / 60
                left = f", {max(1, round(mins))} min left" if mins > 0 else ""
            more = len(ws.get("stations") or []) - 1
            return f"watering {zone}{left}" + (f", then {more} more zone{'s' * (more != 1)}" if more > 0 else "")
        parts = [{"auto": "idle, schedule on (auto)", "off": "off (schedule off)",
                  "manual": "idle, manual mode"}.get(st.get("run_mode"), f"idle, {st.get('run_mode')}")]
        delay = st.get("rain_delay") or 0
        started = parse_time(st.get("rain_delay_started_at"))
        if delay and started and started + dt.timedelta(hours=delay) > now:
            why = st.get("rain_delay_weather_type") or ""
            parts.append(f"rain delay{' (' + why + ')' if why else ''} until "
                         f"{say_when(started + dt.timedelta(hours=delay))}")
        nxt = parse_time(st.get("next_start_time"))
        if nxt and nxt.year < 2100 and nxt > now:
            parts.append(f"next watering {say_when(nxt)}")
        else:
            parts.append("no watering scheduled")
        try:
            last = self.last_watering(d["id"])
        except Exception as e:
            last = ""
            log.debug("bhyve history: %s", e)
        if last:
            parts.append(last)
        return ", ".join(parts)

    # ------------------------------------------------------------ controls (the websocket the app uses)
    async def _ws_send(self, message: dict) -> None:
        import aiohttp

        async with aiohttp.ClientSession() as session:
            async with session.ws_connect(WS, origin=WEB, headers={"User-Agent": UA}, heartbeat=30) as ws:
                await ws.send_str(json.dumps({"event": "app_connection", "orbit_session_token": self.token()}))
                await asyncio.sleep(0.5)
                await ws.send_str(json.dumps(message))
                try:                                       # give the cloud a moment to pass it on
                    await asyncio.wait_for(ws.receive(), 3)
                except asyncio.TimeoutError:
                    pass

    def send(self, message: dict) -> None:
        self.loop.run(self._send(message), 20)
        self._fresh = 0.0

    def find_zone(self, did: str, text: str) -> int | None:
        zones = self.zones(did)
        m = re.search(r"\b(?:zone|station)\s*(\d+)\b", text or "", re.I)
        if m and int(m.group(1)) in zones:
            return int(m.group(1))
        words = set(re.findall(r"[a-z0-9]+", (text or "").lower())) - {"the", "zone", "water", "for", "minutes",
                                                                       "minute", "min", "mins", "yard"}
        best, score = None, 0
        for n, name in zones.items():
            zw = set(re.findall(r"[a-z0-9]+", name.lower()))
            sc = len(words & zw) + (3 if name.lower() in (text or "").lower() else 0)
            if sc > score:
                best, score = n, sc
        return best

    def act(self, dev, action: str, value: str) -> str:
        from . import confirm_action

        did = dev.ref
        v = (value or "").strip()
        try:
            d = next((x for x in self._devices() if x["id"] == did), None)
            if d is None:
                return "the sprinkler timer isn't on the B-hyve account any more"
            if action in ("status", "state", "next", "history", ""):
                return self.describe(d)
            stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
            if action in ("stop", "off"):
                self.send({"event": "change_mode", "mode": "manual", "device_id": did, "timestamp": stamp,
                           "stations": []})
                return "stopped watering"
            if action in ("rain_delay", "delay", "rain delay", "skip"):
                low = v.lower()
                if re.search(r"\b(cancel|off|clear|end|stop|none|0)\b", low):
                    hours = 0
                else:
                    m = re.search(r"(\d+)\s*(day|d\b)", low)
                    h = re.search(r"(\d+)", low)
                    hours = int(m.group(1)) * 24 if m else int(h.group(1)) if h else 24
                hours = max(0, min(hours, 168))
                self.send({"event": "rain_delay", "device_id": did, "delay": hours})
                return "rain delay cancelled" if hours == 0 else f"rain delay set for {hours} hours"
            if action in ("water", "on", "start", "run"):
                zone = self.find_zone(did, v)
                if zone is None:
                    return "which zone? " + ", ".join(self.zones(did).values())
                m = re.search(r"(\d+)\s*(?:min|minute)", v, re.I) or re.search(r"\b(\d+)\b(?!.*\b(?:zone|station)\b)", v)
                minutes = max(1, min(int(m.group(1)) if m else 10, 60))
                name = self.zones(did)[zone]

                def run() -> str:
                    self.send({"event": "change_mode", "mode": "manual", "device_id": did, "timestamp": stamp,
                               "stations": [{"station": zone, "run_time": minutes}]})
                    return f"watering {name} for {minutes} minutes"

                if self.reg is None:
                    return "NOT DONE: watering needs a spoken yes; ask by voice."
                return confirm_action(self.reg, f"Turn on the {name} sprinklers for {minutes} minutes?", run,
                                      "Okay, sir, no watering.")
        except NeedsSignIn:
            return "B-hyve isn't signed in; run: python -m jarvis.tools.bhyve auth"
        except Exception as e:
            log.warning("bhyve %s: %s", action, e)
            return f"B-hyve didn't answer ({type(e).__name__})"
        return ("Sprinklers support: status, water (value = zone and minutes; asks first), stop, rain_delay "
                "(value = hours / days, or cancel).")

    # ------------------------------------------------------------ "the sprinklers have finished"
    def watch(self, announce, interval: float = 120, stop: threading.Event | None = None) -> threading.Thread:
        stop = stop or threading.Event()

        def run():
            watering: dict[str, bool] = {}
            while not stop.is_set():
                try:
                    for d in self._devices(fresh=True):
                        now = bool((d.get("status") or {}).get("watering_status"))
                        if watering.get(d["id"]) and not now and self.conf.get("announce", True):
                            announce("The sprinklers have finished watering.")
                        watering[d["id"]] = now
                except Exception:
                    log.debug("bhyve watch", exc_info=True)
                stop.wait(interval)

        t = threading.Thread(target=run, name="bhyve", daemon=True)
        t.start()
        return t


def _auth() -> None:
    email = input("B-hyve account email: ").strip()
    password = getpass.getpass("B-hyve password (not stored): ")
    try:
        token = login(email, password)
    except urllib.error.HTTPError as e:
        print(f"\nB-hyve didn't accept that sign-in ({e.code}). Check the email and password you use in the "
              "B-hyve app. If you sign in with Google/Apple, set a password with 'Forgot password' first.")
        raise SystemExit(1) from None
    devices = call("GET", "/v1/devices", token) or []
    SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
    SESSION_FILE.write_text(json.dumps({"token": token, "email": email}))
    print("Signed in to B-hyve. Session saved in", SESSION_FILE)
    for d in devices:
        print(f"  {d.get('name')}  ({d.get('type')}, {len(d.get('zones') or [])} zones)")


# ---------------------------------------------------------------- the brand (tools/home_brands.py)
def _start(bhyve: BhyveHome, ctx) -> None:
    bhyve.reg = ctx.reg                # watering asks for a spoken yes
    if bhyve.signed_in():              # "the sprinklers have finished watering"
        bhyve.watch(ctx.say)


def _prompt(bhyve: BhyveHome) -> str:
    return ("SPRINKLERS (B-hyve): " + ", ".join(d.name for d in bhyve.devices) + " with zones "
            + ", ".join(z for d in bhyve.devices for z in bhyve.zones(d.ref).values())
            + " (status = schedule, watering now, rain delay, next and last watering | water with value = zone "
            "and minutes, e.g. 'Patio 10' - it asks for a yes | stop | rain_delay with value = hours, '2 days' "
            "or 'cancel').")


def sprinkler_question(text: str) -> str | None:
    if re.search(r"\b(sprinklers?|irrigation|watering|watered|lawn|b-?hyve)\b", text, re.I) and not re.search(
            r"\b(start|stop|turn|delay|cancel)\b", text, re.I):
        return "sprinklers"
    return None


BRAND = HomeBrand(
    key="bhyve",
    title="Orbit B-hyve sprinklers",
    summary="schedule, rain delay, water a zone",
    setup="python -m jarvis.tools.bhyve auth",
    connect=lambda conf, ctx: BhyveHome(conf, ctx.loop),
    kinds={"sprinkler": {"sprinkler", "sprinklers", "irrigation", "bhyve", "lawn", "watering"}},
    groups={"sprinkler": "yard"},
    prompt=_prompt,
    commands=[("When do the sprinklers run next?",
               "B-hyve: schedule, rain delay, last watering; “water the patio for 10 minutes” (asks first), "
               "“stop the sprinklers”, “rain delay the sprinklers 2 days”")],
    read_first=sprinkler_question,
    alert="sprinkler",
    start=_start,
)


if __name__ == "__main__":
    if sys.argv[1:] == ["auth"]:
        _auth()
    else:
        print(__doc__)
