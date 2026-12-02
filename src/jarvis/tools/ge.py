"""GE appliances (SmartHQ / GE Appliances Wi-Fi Connect) through the community `gehomesdk` library.

Sign in once in a terminal (password and, if SmartHQ asks, the emailed/texted code; only the refresh token
is kept, in data/home/ge.json):

    .venv\\Scripts\\python -m jarvis.tools.ge auth

    [home.ge]
    enabled = true

Jarvis keeps a live connection to SmartHQ, so appliance state is current when asked.
"""

from __future__ import annotations

import asyncio
import getpass
import json
import logging
import re
import sys
import time

from ..config import PROJECT_ROOT
from ..persona import name as _name
from .home_brands import HomeBrand

log = logging.getLogger(__name__)
logging.getLogger("gehomesdk").setLevel(logging.ERROR)
CREDS_FILE = PROJECT_ROOT / "data" / "home" / "ge.json"
# the readings worth speaking, by ERD code name fragment (the rest are internal / diagnostic)
USEFUL = re.compile(r"(COOK_MODE|DISPLAY_TEMPERATURE|COOK_TIME_REMAINING|KITCHEN_TIMER|ELAPSED_COOK_TIME|"
                    r"PROBE_DISPLAY_TEMP|DOOR_STATUS|OVEN_STATE|CYCLE_STATE|OPERATING_MODE|MACHINE_STATE|"
                    r"TIME_REMAINING|CYCLE_NAME|RINSE_AGENT|TEMPERATURE_SETTING|FRIDGE_|FREEZER_|ICE_MAKER|"
                    r"WATER_FILTER|DOOR|SABBATH|SURFACE_UNIT|HOOD_|LIGHT_LEVEL|AC_|TARGET_TEMPERATURE|"
                    r"AMBIENT_TEMPERATURE|FILTER_STATUS|FAN_SETTING|REMINDERS|IS_CLEAN)", re.I)
SKIP = re.compile(r"(MODEL|SERIAL|SOFTWARE|VERSION|CONFIG|CLOCK|UNIT_TYPE|ACM|APPLIANCE_TYPE|CAPABILIT|"
                  r"AVAILABLE|SUPPORT|_RAW|PERSONALITY|ERROR_LOG|MINIMUM|MAXIMUM|OFFSET|SETTINGS_EXTENSION)", re.I)


class GeHome:
    def __init__(self, conf: dict, loop):
        self.conf, self.loop = conf, loop
        self.client = None
        self.devices = []
        self.events: list[tuple[float, str, str, str]] = []     # (time, appliance, erd, value) state changes
        self.on_change = None                                    # fn(appliance, erd_name, old, new)

    def signed_in(self) -> bool:
        return CREDS_FILE.exists()

    def start(self) -> None:
        """Connect to SmartHQ in the background (keeps running; reconnects itself)."""
        if self.client is not None or not self.signed_in():
            return
        import aiohttp
        from gehomesdk import EVENT_APPLIANCE_STATE_CHANGE, GeWebsocketClient

        c = json.loads(CREDS_FILE.read_text())

        async def run():
            self.client = GeWebsocketClient(c["username"], "", region=c.get("region", "US"),
                                            event_loop=self.loop.loop, refresh_token=c["refresh_token"])
            self.client.add_event_handler(EVENT_APPLIANCE_STATE_CHANGE, self._changed)
            async with aiohttp.ClientSession() as session:
                await self.client.async_get_credentials_and_run(session)

        def done(fut):
            exc = fut.exception()
            if exc:
                log.warning("GE SmartHQ connection ended: %s", exc)

        asyncio.run_coroutine_threadsafe(run(), self.loop.loop).add_done_callback(done)

    def _save_refresh(self) -> None:
        rt = getattr(self.client, "refresh_token", None)
        if rt:
            c = json.loads(CREDS_FILE.read_text())
            if c.get("refresh_token") != rt:
                c["refresh_token"] = rt
                CREDS_FILE.write_text(json.dumps(c))

    async def _changed(self, data) -> None:
        appliance, state = data
        for erd, value in (state or {}).items():
            name = getattr(erd, "name", str(erd))
            if USEFUL.search(name) and not SKIP.search(name) and "UNKNOWN" not in name:
                text = str(value) if name.endswith("REMINDERS") else self._fmt(appliance, value)
                self.events.append((time.time(), self._name(appliance), name, text))
                self.events = self.events[-200:]
                if self.on_change:
                    try:
                        self.on_change(appliance, name, text)
                    except Exception as e:
                        log.warning("GE change handler: %s", e)

    @staticmethod
    def _name(appliance) -> str:
        t = getattr(appliance, "appliance_type", None)
        kind = (getattr(t, "name", "") or "appliance").replace("_", " ").lower()
        return {"oven": "oven", "fridge": "fridge", "dishwasher": "dishwasher", "dish washer": "dishwasher",
                "washer": "GE washer",
                "dryer": "GE dryer", "microwave": "microwave", "air conditioner": "air conditioner",
                "dehumidifier": "dehumidifier", "hood": "range hood", "cooktop": "cooktop",
                "water heater": "water heater", "water filter": "water filter"}.get(kind, kind)

    @staticmethod
    def _fmt(appliance, value) -> str:
        try:
            s = appliance.stringify_erd_value(value)
            if s not in (None, ""):
                return str(s)
        except Exception:
            pass
        name = getattr(value, "name", None)
        return name.replace("_", " ").lower() if name else str(value)

    def load(self):
        from .home import Device

        self.start()
        deadline = time.time() + 25
        def ready():          # appliances listed, and each one has said what it is (that comes a moment later)
            apps = self.client.appliances if self.client else {}
            return apps and all(getattr(a, "appliance_type", None) for a in apps.values())

        while time.time() < deadline and not ready():
            time.sleep(1)
        out = []
        for mac, a in (self.client.appliances.items() if self.client else []):
            name = self._name(a)
            out.append(Device(name.capitalize(), "dishwasher" if name == "dishwasher" else "ge", "",
                              [name, f"ge {name}"], mac))
        self.devices = out
        self._save_refresh()
        return out

    def readings(self, mac) -> dict[str, str]:
        a = self.client.appliances[mac]
        out = {}
        for erd in a.known_properties:
            name = getattr(erd, "name", str(erd))
            if USEFUL.search(name) and not SKIP.search(name) and "UNKNOWN" not in name:
                try:
                    out[name] = self._fmt(a, a.get_erd_value(erd))
                except Exception:
                    pass
        return out

    def act(self, dev, action: str, value: str) -> str:
        if not self.client or dev.ref not in self.client.appliances:
            return "The GE appliance isn't connected right now."
        a = self.client.appliances[dev.ref]
        if dev.kind == "dishwasher" and action in DW_COMMANDS:
            return self.dishwasher_command(a, DW_COMMANDS[action])
        if action not in ("status", ""):
            return ("The dishwasher can be started, paused or cancelled; other GE appliances are read-only."
                    if dev.kind == "dishwasher" else f"{_name()} only reads this GE appliance (no remote control).")
        if dev.kind == "dishwasher":
            return dishwasher_summary(lambda code: self._value(a, code))
        r = self.readings(dev.ref)
        if not r:
            return "connected, no readings yet"
        return "; ".join(f"{k.replace('_', ' ').lower()}: {v}" for k, v in sorted(r.items()))

    def dishwasher_command(self, a, command: str) -> str:
        """Start (or resume), pause or cancel through SmartHQ's remote start. GE only accepts a start after
        someone has loaded it, closed the door and pressed Remote Enable on the dishwasher, so the machine
        itself guards against starting an open or empty one."""
        from gehomesdk import ErdCode
        from gehomesdk.erd.values.dishwasher.remote_command import ErdRemoteCommand

        if ErdCode.DISHWASHER_REMOTE_START_COMMAND not in a.known_properties:
            return "NOT DONE: this dishwasher doesn't offer remote start through SmartHQ."
        mode = str(self._value(a, "DISHWASHER_OPERATING_MODE") or "").lower()
        running = "active" in mode or "running" in mode
        paused = "pause" in mode
        if "delay" in mode:                  # a delayed start counts as running: it can be cancelled, not restarted
            running = True
        door = str(self._value(a, "DISHWASHER_DOOR_STATUS") or "").lower()
        if command == "start":
            if running:
                return "The dishwasher is already running: " + dishwasher_summary(lambda c: self._value(a, c))
            if "open" in door:
                return "NOT DONE: the dishwasher door is open. It has to be closed (and Remote Enable pressed) first."
            enabled = self._value(a, "DISHWASHER_REMOTE_START_ENABLE")
            if not paused and enabled is not None and not enabled:
                return ("NOT DONE: remote start isn't enabled on the dishwasher. Tell the user to load it, close "
                        "the door, pick the cycle and press Remote Enable on the dishwasher, then ask again.")
        elif not (running or paused):
            return "The dishwasher isn't running, so there's nothing to " + command + "."
        value = {"start": ErdRemoteCommand.START_RESUME, "pause": ErdRemoteCommand.PAUSE,
                 "cancel": ErdRemoteCommand.CANCEL}[command]
        fut = asyncio.run_coroutine_threadsafe(
            a.async_set_erd_value(ErdCode.DISHWASHER_REMOTE_START_COMMAND, value), self.loop.loop)
        try:
            fut.result(timeout=15)
        except Exception as e:
            log.warning("dishwasher %s failed: %s", command, type(e).__name__)
            return f"Error: SmartHQ didn't take the {command} command ({type(e).__name__})."
        log.info("dishwasher %s sent", command)
        cycle = self._value(a, "DISHWASHER_CYCLE_NAME")
        return {"start": ("Resuming the dishwasher." if paused else "Starting the dishwasher"
                          + (f" ({cycle})." if cycle else ".")),
                "pause": "Pausing the dishwasher.", "cancel": "Cancelling the dishwasher cycle."}[command]

    def _value(self, a, code: str):
        """A reading by ERD code name, formatted; None if the appliance doesn't have it."""
        from gehomesdk import ErdCode

        erd = getattr(ErdCode, code, None)
        if erd is None or erd not in a.known_properties:
            return None
        raw = a.get_erd_value(erd)
        return raw if code in ("DISHWASHER_REMINDERS", "DISHWASHER_IS_CLEAN", "DISHWASHER_REMOTE_START_ENABLE") \
            else self._fmt(a, raw)

    def watch(self, announce) -> None:
        """'The dishwasher has finished' (and 'needs rinse aid'), from the live state changes."""
        if not announce or not self.conf.get("announce", True):
            return
        last: dict[str, str] = {}
        said_rinse = {"v": False}

        def changed(appliance, erd_name, text):
            key = f"{getattr(appliance, 'mac_addr', '')}:{erd_name}"
            prev, last[key] = last.get(key), text
            who = self._name(appliance)
            if erd_name.endswith("OPERATING_MODE"):
                if prev and "complete" not in prev.lower() and "complete" in text.lower():
                    announce(f"Sir, the {who} has finished.")
            if erd_name == "DISHWASHER_REMINDERS" and "add_rinse_aid=True" in text and not said_rinse["v"]:
                said_rinse["v"] = True
                announce("Sir, the dishwasher needs rinse aid.")

        self.on_change = changed


# home tool actions (after its aliasing: "start" arrives as "launch", "resume" as "play") -> dishwasher command
DW_COMMANDS = {"launch": "start", "start": "start", "play": "start", "on": "start", "run": "start",
               "pause": "pause", "stop": "cancel", "cancel": "cancel", "off": "cancel"}

DW_STAGE = {"pre wash": "pre-washing", "sensing": "sensing the load", "main wash": "washing", "drying": "drying",
            "sanitizing": "sanitizing", "rinsing": "rinsing", "pause": "paused"}


def dishwasher_summary(get) -> str:
    """'running: washing, 1 hr 12 min left, door closed' from the dishwasher's readings."""
    mode = str(get("DISHWASHER_OPERATING_MODE") or "").strip()
    stage = str(get("DISHWASHER_CYCLE_STATE") or "").strip().lower().replace("_", " ")
    left = str(get("DISHWASHER_TIME_REMAINING") or "")
    door = str(get("DISHWASHER_DOOR_STATUS") or "").lower()
    cycle = get("DISHWASHER_CYCLE_NAME")
    m = mode.lower()
    if "active" in m or "running" in m:
        bits = ["running" + (f" ({cycle})" if cycle else "")]
        if stage and stage not in ("n/a", "na"):
            bits.append(DW_STAGE.get(stage, stage))
        h, mi = (left.split(":") + ["0", "0"])[:2] if left else ("0", "0")
        if left and left != "0:00:00":
            h, mi = int(h), int(mi)
            bits.append((f"{h} hr {mi} min" if h else f"{mi} min") + " left")
    elif "complete" in m:
        clean = get("DISHWASHER_IS_CLEAN")
        bits = ["finished" + (", the dishes are clean" if clean else "")]
    elif "delay" in m:
        bits = ["waiting on a delayed start"]
    elif "pause" in m:
        bits = ["paused"]
    else:
        bits = ["idle" if m in ("", "---", "off", "dash") else m]
        if get("DISHWASHER_REMOTE_START_ENABLE") is True:
            bits.append("Remote Enable is on, so it can be started from here")
    if door:
        bits.append(f"door {door}")
    rem = get("DISHWASHER_REMINDERS")
    if rem is not None:
        if getattr(rem, "add_rinse_aid", False):
            bits.append("needs rinse aid")
        if getattr(rem, "clean_filter", False):
            bits.append("the filter needs cleaning")
    return ", ".join(bits)


def _auth() -> None:
    import aiohttp
    from gehomesdk.clients.smart_hq_login import GeSmartHqLogin

    username = input("SmartHQ / GE Appliances account email: ").strip()
    password = getpass.getpass("Password (not stored): ")
    region = (input("Region [US]: ").strip() or "US").upper()

    async def go():
        async with aiohttp.ClientSession() as session:
            login = GeSmartHqLogin(session)
            result = await login.async_login(username, password, region)
            if result.mfa_required:
                method = result.mfa_methods[0]
                await login.async_send_code(method)
                code = input(f"SmartHQ sent a verification code by {method}. Enter it: ").strip()
                token = await login.async_submit_code(code)
            else:
                token = result.token
            return token["refresh_token"]

    rt = asyncio.run(go())
    CREDS_FILE.parent.mkdir(parents=True, exist_ok=True)
    CREDS_FILE.write_text(json.dumps({"username": username, "region": region, "refresh_token": rt}))
    print("Signed in to SmartHQ. Token saved in", CREDS_FILE)


# ---------------------------------------------------------------- the brand (tools/home_brands.py)
def dishwasher_question(text: str) -> str | None:
    if re.search(r"\b(dishwasher|dishes)\b", text, re.I) and not re.search(r"\b(start|run|stop)\b", text, re.I):
        return "dishwasher"
    return None


BRAND = HomeBrand(
    key="ge",
    title="GE appliances (SmartHQ)",
    summary="dishwasher and more, read-only",
    setup="python -m jarvis.tools.ge auth",
    connect=lambda conf, ctx: GeHome(conf, ctx.loop),
    kinds={"dishwasher": {"dishwasher", "dishes"},
           "ge": {"oven", "fridge", "refrigerator", "freezer", "microwave", "range", "stove", "cooktop", "ge",
                  "appliance", "dishwasher"}},
    groups={"dishwasher": "appliances", "ge": "appliances"},
    prompt=lambda ge: ("GE APPLIANCES (status = running / stage / time left / finished / door / rinse aid; the "
                       "dishwasher also takes start | pause | cancel. Starting needs someone to have closed the door "
                       "and pressed Remote Enable on the dishwasher; if not, say so. Other GE appliances are status "
                       "only): " + ", ".join(d.name for d in ge.devices) + "."),
    commands=[("Are the dishes clean?", "The GE dishwasher; announced when it finishes")],
    read_first=dishwasher_question,
    alert="dishwasher",
)


if __name__ == "__main__":
    if sys.argv[1:] == ["auth"]:
        _auth()
    else:
        print(__doc__)
