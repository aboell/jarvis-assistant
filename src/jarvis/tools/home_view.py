"""The HUD's HOME screen: one snapshot of every home device, grouped, with a simple state per device.

snapshot(home, fortigate) -> {"groups": [{"id", "title", "items": [item...]}], "network": {...}, "at": epoch}
item = {"name", "kind", "text" (the same words Jarvis would say), "state" (on|off|idle|alert|offline|unknown),
        "level" (0-100 for lights / volume, when known), "temp" (thermostat / sensor, display units)}

`show()` asks the HUD to switch to the HOME screen ("show home status").
"""

from __future__ import annotations

import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait

log = logging.getLogger(__name__)
VIEW_LISTENERS: list = []          # fn() - the web server switches the HUD to HOME
CACHE_SECONDS = 20                 # a snapshot younger than this is reused as is
WARM_SECONDS = 120                 # the web server re-reads every device this often, so HOME opens instantly
SERVE_SECONDS = WARM_SECONDS + 60  # /api/home answers from the warm copy while it is younger than this
# each brand puts its own kinds in a group (HomeBrand.groups); these are the local devices'
GROUPS = [
    ("lights", "LIGHTS", {"light", "switch"}),
    ("climate", "CLIMATE", set()),
    ("tv", "TELEVISIONS", {"roku", "androidtv"}),
    ("audio", "SPEAKERS", {"cast", "bose"}),
    ("appliances", "APPLIANCES", set()),
    ("car", "CAR", set()),
    ("yard", "YARD", set()),
    ("security", "SECURITY", set()),
    ("plugs", "SMART PLUGS", {"plug"}),
    ("office", "OFFICE", {"printer"}),
]
APPLIANCE_SENSOR_RX = re.compile(r"\b(freezer|fridge|refrigerator|cooler)\b", re.I)


def group_of(d) -> str | None:
    """The HOME group a device goes in: by kind, except temperature sensors in a freezer or fridge, which sit
    with the appliances."""
    if d.kind == "sensor" and APPLIANCE_SENSOR_RX.search(d.name):
        return "appliances"
    from .home_brands import kind_groups

    return next((gid for gid, _, kinds in GROUPS if d.kind in kinds), None) or kind_groups().get(d.kind)


SHOW_RX = re.compile(r"\b(show|display|open|pull up|bring up)\b.*\bhome\b.*\b(status|screen|dashboard|view|"
                     r"panel|devices)\b|\bhome (status|screen|dashboard)\b", re.I)

_cache: dict = {}
_lock = threading.Lock()

# What a button (HUD HOME screen, or the car app's /v1/home/control) may do. The siren and pairing stay
# voice-only: they ask for a yes/no, or need someone at the device.
CONTROL_ACTIONS = {"on", "off", "level", "volume", "mute", "unmute", "play", "pause", "stop", "next", "previous",
                   "mode", "eco", "fan", "start", "key", "status", "scene", "pattern", "music", "color",
                   "rain_delay"}

# ---------------------------------------------------------------- home alerts for the phone
# Every home alert ("the dryer has finished", motion, a leak...) is spoken at the desk and also queued here;
# the car app collects them with its heartbeat (web/remote.py). Old ones are dropped so a phone that
# reconnects after hours isn't flooded.
ALERT_MAX_AGE = 1800
_alerts: list[dict] = []
_alert_n = 0


def alert_category(category: str, text: str) -> str:
    """Refine 'sensor' alerts by what they say: a leak, a freezer limit, or a sensor gone quiet."""
    if category == "sensor":
        t = text.lower()
        if "leak" in t or "water" in t:
            return "leak"
        if "limit" in t:
            return "freezer"
    return category


def push_alert(category: str, text: str) -> dict:
    global _alert_n
    with _lock:
        _alert_n += 1
        a = {"id": f"h-{int(time.time())}-{_alert_n}", "kind": "home", "category": alert_category(category, text),
             "text": text, "at": time.time()}
        _alerts.append(a)
        del _alerts[:-50]
    from . import home_history

    rec = home_history.recorder()
    if rec is not None:                      # "how many times did the freezer alert this month"
        try:
            rec.event("Alerts", a["category"], a["at"], text)
        except Exception:
            log.debug("home history: alert not recorded", exc_info=True)
    return a


def take_alerts(now: float | None = None) -> list[dict]:
    """The queued home alerts not older than ALERT_MAX_AGE (each delivered once)."""
    now = time.time() if now is None else now
    with _lock:
        out = [a for a in _alerts if now - a["at"] <= ALERT_MAX_AGE]
        _alerts.clear()
    return out


def show() -> None:
    for fn in list(VIEW_LISTENERS):
        try:
            fn()
        except Exception:
            log.debug("home view listener failed", exc_info=True)


def state_of(kind: str, text: str) -> str:
    t = (text or "").lower()
    if re.search(r"leak detected|error|not done|isn't paired|needs rinse|filter needs|battery low", t):
        return "alert"
    if re.search(r"offline|didn't answer|isn't connected|not reaching|no reading yet", t):
        return "offline"
    if kind == "sprinkler":
        return "on" if t.startswith("watering") else "idle"
    if kind in ("sensor", "printer", "fence"):
        return "idle"
    if kind == "cast" and t and not t.startswith("idle"):
        return "on"                    # "YouTube Music, volume 5": an app is playing on it
    if kind == "thermostat":
        return "on" if re.search(r"heating now|cooling now|fan running", t) else "idle"
    if re.search(r"^(on|running|charging|heating|cooling|playing|washing|rinsing|spinning|drying)\b|"
                 r"heating now|cooling now|\bplaying\b", t):
        return "on"
    if re.search(r"^(off|idle|finished|standby|plugged in, not|the car isn't plugged|stopped|"
                 r"dry|online)", t) or "off (standby)" in t:
        return "off"
    return "unknown"


def level_of(kind: str, text: str) -> int | None:
    rx = {"light": r"on at (\d+)%", "purifier": r"fan (\d+)%"}.get(kind, r"volume (\d+)")
    m = re.search(rx, text)
    return int(m.group(1)) if m else None


def temp_of(text: str) -> float | None:
    m = re.search(r"(-?\d+(?:\.\d+)?)°[FC]", text or "")
    return float(m.group(1)) if m else None


def _item(home, d) -> dict:
    try:
        text = home.control(d, "status", "")
    except Exception as e:                       # one broken device must not blank the screen
        text = f"error: {e}"
    text = re.sub(r"^NOT DONE: ", "", text)
    item = {"name": d.name, "kind": d.kind, "text": text, "state": state_of(d.kind, text),
            "level": level_of(d.kind, text),
            "temp": temp_of(text) if d.kind in ("thermostat", "sensor", "purifier") else None,
            "at": time.time()}              # when Jarvis read it
    if d.kind == "printer":                 # one row per ink: "BLACK  40%"
        sup = [{"name": m.group(1).strip(), "pct": int(m.group(2))}
               for m in re.finditer(r"([A-Za-z][A-Za-z -]*?)\s+(?:cartridge|toner|ink)\s+(\d+)%", text)]
        if sup:
            item["supplies"] = sup
            item["summary"] = re.split(r";?\s*supplies:", text, maxsplit=1)[0].strip() or "ready"
    if d.kind == "purifier":                # shown beside the temperature: "64° / 40%"
        m = re.search(r"(\d+(?:\.\d+)?)% humidity", text)
        item["humidity"] = float(m.group(1)) if m else None
    owner = getattr(home, "owner", None)
    brand, drv = owner(d) if callable(owner) else (None, None)
    health = getattr(home, "health", None)
    down = health.down(brand.key) if brand is not None and health is not None else None
    if down and (down.get("why") in ("signin", "signedout", "refused")
                 or re.match(r"(error|didn't answer)", item["text"])):
        return no_access(brand, down, d.name, d.kind)
    if drv is not None and callable(getattr(drv, "card", None)):   # a brand's extras (Govee's scene buttons)
        try:
            item.update(drv.card(d) or {})
        except Exception:
            log.debug("%s card extras failed", d.name, exc_info=True)
    return item


def network(fortigate) -> dict | None:
    if fortigate is None:
        return None
    out = {}
    try:
        txt = fortigate.internet(sample=1.0)
        out["internet"] = txt
        out["up"] = txt.startswith("Internet is UP")
        m = re.search(r"using ([\d.]+) Mbps down / ([\d.]+) Mbps up", txt)
        if m:
            out["down"], out["upload"] = float(m.group(1)), float(m.group(2))
    except Exception as e:
        out["internet"], out["up"] = f"unavailable ({e})", None
    try:
        out["infra"] = fortigate.infrastructure()
    except Exception as e:                       # e.g. the API admin lacks 'WiFi & Switch' read access
        out["infra"] = None
        log.debug("switches / APs: %s", e)
    try:
        out["people"] = [{"name": k, "home": h} for k, (h, _) in fortigate.presence().items()]
    except Exception as e:
        out["people"] = []
        log.debug("presence: %s", e)
    return out


def no_access(brand, down: dict, name: str, kind: str) -> dict:
    """A tile for a device whose service can't be reached: what's wrong, and whether the service answered at
    all (NETWORK OK + ACCESS DENIED = the network is fine, the service won't let Jarvis in)."""
    from .home_brands import problem_text

    answered = {"signin": True, "signedout": True, "refused": True, "no_answer": False}.get(down.get("why"))
    return {"name": name, "kind": kind, "text": f"{brand.title}: {problem_text(brand, down)}", "state": "noaccess",
            "level": None, "temp": None, "at": time.time(), "access": {"network": answered, "allowed": False}}


def unavailable_tiles(home, devs) -> list[tuple]:
    """(Device, item) for each device of a set-up brand that can't be reached and has no live devices: the
    ones it had when it last worked (or one tile named after the brand), so they don't just disappear."""
    from .home import Device

    out = []
    health = getattr(home, "health", None)
    for brand in getattr(home, "configured", []) or []:
        down = health.down(brand.key) if health is not None else None
        drv = (getattr(home, "drivers", {}) or {}).get(brand.key)
        if not down or (drv is not None and getattr(drv, "devices", None)):
            continue
        kinds = list(brand.kinds) or ["unknown"]
        for name, kind in health.remembered(brand.key) or [(brand.title, kinds[0])]:
            if not any(d.name == name for d in devs):
                out.append((Device(name, kind), no_access(brand, down, name, kind)))
    return out


def snapshot(home, fortigate=None, fresh: bool = False, max_age: float = CACHE_SECONDS) -> dict:
    with _lock:
        if not fresh and _cache and time.time() - _cache["at"] < max_age:
            return dict(_cache)
    devs = home.all()
    items: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=12) as ex:
        futs = {ex.submit(_item, home, d): d for d in devs}
        net = ex.submit(network, fortigate)
        done, _ = wait(list(futs) + [net], timeout=25)
        for f, d in futs.items():
            items[d.name] = f.result() if f in done else {"name": d.name, "kind": d.kind, "text": "didn't answer in time",
                                                          "state": "offline", "level": None, "temp": None,
                                                          "at": time.time()}
        netw = net.result() if net in done else None
    for d, item in unavailable_tiles(home, devs):     # a service that can't be reached keeps its tiles
        devs = devs + [d]
        items[d.name] = item
    groups = []
    for gid, title, kinds in GROUPS:
        its = [items[d.name] for d in devs if group_of(d) == gid and d.name in items]
        if its:
            groups.append({"id": gid, "title": title, "items": its})
    snap = {"groups": groups, "network": netw, "at": time.time(),
            "alerts": [f"{i['name']}: {i['text']}" for g in groups for i in g["items"] if i["state"] == "alert"]}
    with _lock:
        _cache.clear()
        _cache.update(snap)
    record(snap, home)
    return snap


def record(snap: dict, home=None) -> None:
    """Every fresh snapshot goes into the home history (graphs, "how long was the TV on"), once the web server
    has started the recorder."""
    from . import home_history

    rec = home_history.recorder()
    if rec is None:
        return
    try:
        rec.record(snap, home)
    except Exception:
        log.warning("home history: couldn't record the snapshot", exc_info=True)


def forget() -> None:
    """After a control action the cached snapshot is stale."""
    with _lock:
        _cache.clear()


def update_item(item: dict) -> None:
    """A button press re-read one device: put it into the warm snapshot instead of dropping everything."""
    with _lock:
        for g in _cache.get("groups") or []:
            g["items"] = [item if i["name"] == item["name"] else i for i in g["items"]]


def keep_warm(get_home, interval: float = WARM_SECONDS, stop: threading.Event | None = None) -> threading.Thread:
    """Read every device in the background (first as soon as Jarvis is up, then every `interval` seconds), so
    the HOME screen and the car app get a ready snapshot instead of waiting for a dozen devices."""
    stop = stop or threading.Event()

    def run():
        while not stop.is_set():
            home, fortigate = get_home()
            if home is None:                       # Jarvis still starting
                stop.wait(5)
                continue
            try:
                snapshot(home, fortigate, fresh=True)
            except Exception:
                log.warning("home snapshot (warm-up) failed", exc_info=True)
            stop.wait(interval)

    t = threading.Thread(target=run, name="home-warm", daemon=True)
    t.start()
    return t


def spoken_summary(snap: dict) -> str:
    """What Jarvis says when he puts the HOME screen up."""
    on = [i["name"] for g in snap["groups"] for i in g["items"] if i["state"] == "on"]
    bits = [f"{len(on)} device{'s' * (len(on) != 1)} on" + (f" ({', '.join(on[:5])})" if on else "")]
    if snap["alerts"]:
        bits.append("needs attention: " + "; ".join(snap["alerts"][:4]))
    n = snap.get("network") or {}
    if n.get("up") is False:
        bits.append("the internet looks down")
    return ("The HOME screen is on the HUD. " + ". ".join(bits) +
            ". Give a one or two sentence overview; don't read every device.")
