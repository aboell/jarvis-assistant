"""LG ThinQ appliances (washer, dryer, ...) through LG's official ThinQ Connect API.

Needs a Personal Access Token from https://connect-pat.lgthinq.com (signed in with the LG account the
appliances are registered to), in config.toml:

    [home.lg]
    token = "thinqpat_..."
    country = "US"

Jarvis reads the appliances' state on request ("is the laundry done?", "how long is left on the dryer?")
and polls every 2 minutes while one is running, to announce "the dryer has finished".
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
import uuid

from ..config import PROJECT_ROOT
from ..persona import name as _name
import re
from .home_brands import HomeBrand

log = logging.getLogger(__name__)
CLIENT_ID_FILE = PROJECT_ROOT / "data" / "home" / "lg_client_id"
POLL_RUNNING = 120          # seconds between checks while something runs
POLL_IDLE = 600             # ... and while everything is idle

KINDS = {"DEVICE_WASHER": "washer", "DEVICE_DRYER": "dryer", "DEVICE_WASHTOWER_WASHER": "washer",
         "DEVICE_WASHTOWER_DRYER": "dryer", "DEVICE_WASHCOMBO_MAIN": "washer", "DEVICE_WASHCOMBO_MINI": "washer",
         "DEVICE_STYLER": "styler", "DEVICE_DISH_WASHER": "dishwasher", "DEVICE_REFRIGERATOR": "fridge",
         "DEVICE_OVEN": "oven", "DEVICE_AIR_PURIFIER": "air purifier", "DEVICE_DEHUMIDIFIER": "dehumidifier"}
IDLE = {"POWER_OFF", "INITIAL", "SLEEP", "STANDBY", ""}
DONE = {"END", "COMPLETE", "CYCLE_END"}
STATE_WORDS = {"POWER_OFF": "off", "INITIAL": "on, not running", "PAUSE": "paused", "DETECTING": "sensing the load",
               "RUNNING": "running", "RINSING": "rinsing", "SPINNING": "spinning", "DRYING": "drying",
               "COOLING": "cooling down", "COOL_DOWN": "cooling down", "END": "finished", "RESERVED": "on a delay start",
               "ERROR": "showing an error", "SOAKING": "soaking", "STEAM_SOFTENING": "steaming",
               "REFRESHING": "refreshing", "WRINKLE_CARE": "on wrinkle care", "PREWASH": "pre-washing",
               "RINSE_HOLD": "holding after rinse", "FIRMWARE": "updating", "SLEEP": "asleep"}


def client_id() -> str:
    """A stable id for this Jarvis install (LG asks for one per client)."""
    try:
        return CLIENT_ID_FILE.read_text().strip()
    except OSError:
        cid = f"jarvis-{uuid.uuid4()}"
        CLIENT_ID_FILE.parent.mkdir(parents=True, exist_ok=True)
        CLIENT_ID_FILE.write_text(cid)
        return cid


def parse_state(raw) -> dict:
    """The parts of a washer/dryer state we use: {"state", "remaining" (minutes or None), "error"}."""
    if isinstance(raw, list):                 # washtowers report one entry per unit
        raw = raw[0] if raw else {}
    raw = raw or {}
    state = ((raw.get("runState") or {}).get("currentState") or "").upper()
    t = raw.get("timer") or {}
    rem = None
    if "remainHour" in t or "remainMinute" in t:
        rem = int(t.get("remainHour") or 0) * 60 + int(t.get("remainMinute") or 0)
    err = (raw.get("error") or {}).get("errorCode") if isinstance(raw.get("error"), dict) else None
    return {"state": state, "remaining": rem, "error": err}


def describe(name: str, st: dict) -> str:
    words = STATE_WORDS.get(st["state"], st["state"].replace("_", " ").lower() or "unknown")
    out = f"{words}"
    if st["remaining"] and st["state"] not in IDLE | DONE:
        h, m = divmod(st["remaining"], 60)
        out += ", " + (f"{h} hr {m} min" if h else f"{m} min") + " left"
    if st["error"]:
        out += f" (error {st['error']})"
    return out


class LG:
    def __init__(self, conf: dict, loop):
        self.token, self.country = conf.get("token", ""), (conf.get("country") or "US").upper()
        self.loop = loop                      # home.Loop
        self.devices = []                     # home.Device(kind washer/dryer/..., ref=deviceId)
        self.last: dict[str, dict] = {}

    async def _call(self, fn):
        import aiohttp
        from thinqconnect import ThinQApi

        async with aiohttp.ClientSession() as s:
            api = ThinQApi(session=s, access_token=self.token, country_code=self.country, client_id=client_id())
            return await fn(api)

    def load(self):
        from .home import Device

        rows = self.loop.run(self._call(lambda api: api.async_get_device_list()), 30) or []
        out = []
        for r in rows:
            info = r.get("deviceInfo") or {}
            kind = KINDS.get(info.get("deviceType", ""), None)
            if kind:
                name = info.get("alias") or kind.title()
                if kind not in name.lower():
                    name = f"{name} {kind}"
                out.append(Device(name, kind, "", [kind, f"lg {kind}"], r.get("deviceId")))
        self.devices = out
        return out

    def state(self, dev) -> dict:
        raw = self.loop.run(self._call(lambda api: api.async_get_device_status(dev.ref)), 30)
        st = parse_state(raw)
        self.last[dev.ref] = st
        return st

    def act(self, dev, action: str, value: str) -> str:
        if action not in ("status", "", "time", "remaining"):
            return (f"{_name()} only reads the LG appliances (state and time left); starting or stopping them "
                    "has to be done at the machine.")
        return describe(dev.name, self.state(dev))

    def watch(self, announce) -> None:
        """Announce when a cycle finishes. Polls every 2 minutes while anything runs, else every 10."""

        def run():
            prev: dict[str, str] = {}
            time.sleep(30)
            while True:
                busy = False
                try:
                    if not self.devices:
                        self.load()
                    for d in self.devices:
                        if d.kind not in ("washer", "dryer", "dishwasher", "styler"):
                            continue
                        st = self.state(d)
                        s, p = st["state"], prev.get(d.ref)
                        if s not in IDLE | DONE:
                            busy = True
                        if p and p not in IDLE | DONE and s in DONE:
                            announce(f"Sir, the {d.name.lower()} has finished.")
                        elif p and p != "ERROR" and s == "ERROR":
                            announce(f"Sir, the {d.name.lower()} is showing an error.")
                        prev[d.ref] = s
                except Exception as e:
                    log.warning("LG appliance check failed: %s", e)
                time.sleep(POLL_RUNNING if busy else POLL_IDLE)

        threading.Thread(target=run, name="lg-watch", daemon=True).start()


# ---------------------------------------------------------------- the brand (tools/home_brands.py)
LAUNDRY_RX = re.compile(r"\b(laundry|washer|dryer|washing machine|wash cycle|dry cycle)\b", re.I)


def laundry_question(text: str) -> str | None:
    """'Is the laundry done?': read the washer and dryer before the model answers."""
    if not LAUNDRY_RX.search(text):
        return None
    m = re.search(r"\b(washer|washing machine|dryer)\b", text, re.I)
    return ("dryer" if "dry" in m.group(1).lower() else "washer") if m else "laundry"


BRAND = HomeBrand(
    key="lg",
    title="LG ThinQ appliances",
    summary='washer, dryer and more: status, time left, "has finished"',
    setup="a Personal Access Token from connect-pat.lgthinq.com in SETTINGS > home > lg",
    needs="token",
    connect=lambda conf, ctx: LG(conf, ctx.loop),
    kinds={"washer": {"washer", "washing", "laundry", "wash"}, "dryer": {"dryer", "laundry", "drying"}},
    groups={"washer": "appliances", "dryer": "appliances", "styler": "appliances", "fridge": "appliances",
            "oven": "appliances"},
    prompt="LG APPLIANCES (status and time left only; 'is the laundry done?' = status of the washer and dryer): "
           "{names}.",
    commands=[("Is the laundry done?", "LG washer and dryer: stage and time left; {name} also says when a cycle ends")],
    read_first=laundry_question,
    alert="laundry",
)
