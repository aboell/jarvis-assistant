"""Govee lights, plugs and appliances through Govee's official cloud API (developer.govee.com).

Get a key in the Govee Home app: Profile > Settings (gear) > Apply for API Key; it arrives by email.

config.toml:
    [home.govee]
    api_key = "..."
    [home.govee.aliases]          # optional extra names
    "Front Yard Lights" = ["outside lights", "outdoor lights"]

    [home.govee.presets]          # optional: the buttons on the light's HOME card
    scenes = ["Go Team!", "Thanksgiving", "Christmas"]
    patterns = ["red and green", "red white and blue"]
    colors = ["warm white", "red", "blue"]
    music = ["Energic"]

Then "turn on the <light>", "set the <light> to 30%", "make the <light> blue", "<light> warm white",
"set the <light> to the Christmas scene" (Govee's scenes, your DIY scenes and snapshots from the app),
"<light> red and green" (a pattern across the light's sections), "<light> music mode",
"is the <plug> on?". Devices use the names given in the Govee Home app; with a single Govee light,
"the Govee lights" means it.
"""

from __future__ import annotations

import json
import logging
import re
import time
import urllib.error
import urllib.request
import uuid
from .home_brands import HomeBrand

log = logging.getLogger(__name__)
BASE = "https://openapi.api.govee.com/router/api/v1"
ON_OFF = "devices.capabilities.on_off"
RANGE = "devices.capabilities.range"
COLOR = "devices.capabilities.color_setting"
SCENE = "devices.capabilities.dynamic_scene"
SEGMENT = "devices.capabilities.segment_color_setting"
MUSIC = "devices.capabilities.music_setting"
# Govee device type -> Jarvis kind ("light" joins "all the lights" and the HOME screen's LIGHTS)
KINDS = {"light": "light", "socket": "plug"}
COLORS = {"red": 0xFF0000, "orange": 0xFF8000, "yellow": 0xFFD000, "green": 0x00FF00, "teal": 0x00FFC0,
          "cyan": 0x00FFFF, "blue": 0x0000FF, "purple": 0x8000FF, "violet": 0x8000FF, "magenta": 0xFF00FF,
          "pink": 0xFF60A0, "white": 0xFFFFFF, "gold": 0xFFB000, "amber": 0xFFA000, "lime": 0x80FF00,
          "warm white": 0xFFC070}
# named patterns: colours repeated along the light's sections
PATTERNS = {"christmas": ["red", "green"], "candy cane": ["red", "white"],
            "patriotic": ["red", "white", "blue"], "usa": ["red", "white", "blue"],
            "america": ["red", "white", "blue"], "halloween": ["orange", "purple"],
            "thanksgiving": ["orange", "red", "gold"], "fall": ["orange", "red", "gold"],
            "autumn": ["orange", "red", "gold"], "easter": ["pink", "yellow", "teal"],
            "st patrick": ["green", "white"], "saint patrick": ["green", "white"], "valentine": ["red", "pink"],
            "hanukkah": ["blue", "white"], "rainbow": ["red", "orange", "yellow", "green", "blue", "purple"]}
DEFAULT_PRESETS = {
    "scenes": ["Thanksgiving", "Christmas", "Christmas Eve", "Winter Wonderland", "Fireworks", "Candlelight",
               "Aurora"],
    "patterns": ["red and green", "red and white", "red white and blue", "orange and purple"],
    # colours and music mode stay voice-only by default, to keep the card short ([home.govee.presets] adds them)
    "colors": [],
    "music": [],
}


def norm(text: str) -> str:
    """'Beer?Festival' / 'Go Team!' -> 'beer festival' / 'go team'."""
    return " ".join(re.findall(r"[a-z0-9]+", (text or "").lower().replace("'s", "s")))
WHITES = {"warm": 2700, "warm white": 2700, "soft white": 3000, "neutral": 4000, "neutral white": 4000,
          "cool": 6000, "cool white": 6000, "daylight": 6500}


class GoveeError(Exception):
    pass


class Govee:
    def __init__(self, conf: dict, opener=None):
        self.key = (conf.get("api_key") or "").strip()
        self.aliases = {k.lower(): list(v) for k, v in (conf.get("aliases") or {}).items()}
        self.devices = []            # home.Device(ref = (sku, device id, {instance: parameters}))
        self._open = opener or urllib.request.urlopen
        self._state: dict[str, tuple[float, dict]] = {}
        self._scenes: dict[str, tuple[float, list]] = {}   # device id -> (when, [(name, type, instance, value)])
        self.current: dict[str, str] = {}                  # device id -> "scene Christmas" (what Jarvis set last)
        self.preset_conf = conf.get("presets") or {}

    def signed_in(self) -> bool:
        return bool(self.key)

    def _call(self, method: str, path: str, payload: dict | None = None) -> dict:
        body = None
        if payload is not None:
            body = json.dumps({"requestId": str(uuid.uuid4()), "payload": payload}).encode()
        req = urllib.request.Request(BASE + path, data=body, method=method,
                                     headers={"Govee-API-Key": self.key, "Content-Type": "application/json"})
        try:
            with self._open(req, timeout=15) as r:
                data = json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise GoveeError("Govee refused the API key (check [home.govee] api_key)") from None
            if e.code == 429:
                raise GoveeError("Govee says too many requests; try again in a minute") from None
            raise GoveeError(f"Govee error {e.code}: {e.read()[:120].decode(errors='replace')}") from None
        if data.get("code") not in (200, None):
            raise GoveeError(f"Govee error {data.get('code')}: {data.get('msg') or data.get('message')}")
        return data

    def load(self):
        from .home import Device

        out = []
        listed = self._call("GET", "/user/devices").get("data") or []
        lights = [d for d in listed if (d.get("type") or "").endswith(".light")]
        for d in listed:
            caps = {c.get("instance"): c for c in d.get("capabilities") or []}
            gtype = (d.get("type") or "").rsplit(".", 1)[-1]
            name = d.get("deviceName") or d.get("sku") or "Govee device"
            kind = KINDS.get(gtype, "govee")
            aliases = [f"{name} govee", *self.aliases.get(name.lower(), [])]
            if len(lights) == 1 and d is lights[0]:       # the only Govee light: "the Govee lights"
                aliases += ["govee lights", "govee light", "govee"]
            out.append(Device(name, kind, "", aliases, (d.get("sku"), d.get("device"), caps, gtype)))
        self.devices = out
        return out

    def state(self, dev, fresh: bool = False) -> dict:
        """{instance: value} for the device (cached 10 s: Govee allows 30 state reads a minute per device)."""
        sku, did = dev.ref[0], dev.ref[1]
        hit = self._state.get(did)
        if hit and not fresh and time.time() - hit[0] < 10:
            return hit[1]
        data = self._call("POST", "/device/state", {"sku": sku, "device": did})
        st = {c.get("instance"): (c.get("state") or {}).get("value")
              for c in (data.get("payload") or {}).get("capabilities") or []}
        self._state[did] = (time.time(), st)
        return st

    def _control(self, dev, ctype: str, instance: str, value) -> None:
        self._call("POST", "/device/control", {"sku": dev.ref[0], "device": dev.ref[1],
                                                "capability": {"type": ctype, "instance": instance, "value": value}})
        self._state.pop(dev.ref[1], None)
        if instance in ("colorRgb", "colorTemperatureK"):
            self.current.pop(dev.ref[1], None)

    # ------------------------------------------------------------ scenes, patterns, music
    def scenes(self, dev, fresh: bool = False) -> list[tuple[str, str, str, object]]:
        """Your DIY scenes and snapshots first, then Govee's built-in scenes (read hourly)."""
        sku, did, caps = dev.ref[0], dev.ref[1], dev.ref[2]
        hit = self._scenes.get(did)
        if hit and not fresh and time.time() - hit[0] < 3600:
            return hit[1]
        out = []
        for path, inst in (("/device/diy-scenes", "diyScene"), (None, "snapshot"), ("/device/scenes", "lightScene")):
            if inst not in caps:
                continue
            if path is None:
                opts = ((caps[inst].get("parameters") or {}).get("options")) or []
                out += [(o.get("name") or "", SCENE, inst, o.get("value")) for o in opts]
                continue
            try:
                data = self._call("POST", path, {"sku": sku, "device": did})
            except GoveeError as e:
                log.warning("Govee %s: %s", path, e)
                continue
            for c in (data.get("payload") or {}).get("capabilities") or []:
                for o in (c.get("parameters") or {}).get("options") or []:
                    out.append((o.get("name") or "", c.get("type") or SCENE, c.get("instance") or inst, o.get("value")))
        seen, uniq = set(), []
        for row in out:
            if norm(row[0]) and norm(row[0]) not in seen:
                seen.add(norm(row[0]))
                uniq.append(row)
        self._scenes[did] = (time.time(), uniq)
        return uniq

    def find_scene(self, dev, text: str):
        q = norm(re.sub(r"\b(scene|the|mode)\b", " ", text or "", flags=re.I))
        if not q:
            return None
        rows = self.scenes(dev)
        for r in rows:
            if norm(r[0]) == q:
                return r
        words = set(q.split())
        best, score = None, 0
        for r in rows:                                   # "team" -> "Go Team!"; diy scenes win ties
            n = norm(r[0])
            s = len(words & set(n.split())) + (2 if q in n else 0)
            if s > score and (words <= set(n.split()) or q in n):
                best, score = r, s
        return best

    def set_scene(self, dev, text: str) -> str:
        row = self.find_scene(dev, text)
        if not row:
            names = [r[0] for r in self.scenes(dev)]
            return (f"no scene called {text!r}. Some it has: " + ", ".join(names[:12]) +
                    (f" (and {len(names) - 12} more)" if len(names) > 12 else ""))
        name, ctype, inst, value = row
        self._control(dev, ctype, inst, value)
        self.current[dev.ref[1]] = f"scene {name}"
        return f"set to the {name} scene"

    def set_pattern(self, dev, text: str) -> str:
        caps = dev.ref[2]
        if "segmentedColorRgb" not in caps:
            return "this Govee device can't do patterns; try a scene"
        t = norm(text)
        names = [m for m in re.findall(r"warm white|cool white|[a-z]+", t) if m in COLORS]
        if len(names) < 2:                              # a theme: "christmas", "halloween"
            names = next((cols for key, cols in PATTERNS.items() if re.search(rf"\b{key}\b", t)), names)
        if len(names) < 2:
            return "say two or more colors for a pattern, like red and green, or a theme: " + ", ".join(
                sorted({k for k in PATTERNS if " " not in k}))
        fields = (caps["segmentedColorRgb"].get("parameters") or {}).get("fields") or []
        rng = next((f.get("elementRange") for f in fields if f.get("fieldName") == "segment"), None) or {}
        segments = list(range(int(rng.get("min", 0)), int(rng.get("max", 14)) + 1))
        if self.state(dev).get("powerSwitch") not in (1, True, "1"):
            self._control(dev, ON_OFF, "powerSwitch", 1)
        for i, name in enumerate(names):
            mine = segments[i::len(names)]
            if mine:
                self._control(dev, SEGMENT, "segmentedColorRgb", {"segment": mine, "rgb": COLORS[name]})
        label = ", ".join(names[:-1]) + " and " + names[-1]
        self.current[dev.ref[1]] = f"pattern {label}"
        return f"set to a {label} pattern"

    def set_music(self, dev, text: str) -> str:
        caps = dev.ref[2]
        fields = {f.get("fieldName"): f for f in
                  ((caps.get("musicMode") or {}).get("parameters") or {}).get("fields") or []}
        modes = (fields.get("musicMode") or {}).get("options") or []
        if not modes:
            return "this Govee device has no music mode"
        q = norm(re.sub(r"\b(music|mode|on)\b", " ", text or "", flags=re.I))
        pick = next((m for m in modes if q and (norm(m["name"]) == q or q in norm(m["name"]))), None)
        if q and not pick:
            return "music styles: " + ", ".join(m["name"] for m in modes)
        pick = pick or modes[-1]
        value = {"musicMode": pick["value"], "sensitivity": 80}
        auto = next((o["value"] for o in (fields.get("autoColor") or {}).get("options") or []
                     if str(o.get("name")).lower() == "on"), None)
        if auto is not None:
            value["autoColor"] = auto
        if self.state(dev).get("powerSwitch") not in (1, True, "1"):
            self._control(dev, ON_OFF, "powerSwitch", 1)
        self._control(dev, MUSIC, "musicMode", value)
        self.current[dev.ref[1]] = f"music mode {pick['name']}"
        return f"music mode {pick['name']} (it listens with the lights' own microphone)"

    def card(self, dev) -> dict:
        """The HOME card: a double-width card with scene / pattern buttons."""
        try:
            p = self.presets(dev)
        except Exception:
            log.debug("govee presets failed", exc_info=True)
            return {}
        return {"presets": p, "wide": any(p.values())}

    def presets(self, dev) -> dict:
        """The buttons for the light's HOME card: scenes that exist on it, patterns, colors, music styles."""
        caps = dev.ref[2]
        conf = {**DEFAULT_PRESETS, **self.preset_conf}
        out = {"scenes": [], "patterns": [], "colors": [], "music": []}
        if "lightScene" in caps or "diyScene" in caps:
            try:
                rows = self.scenes(dev)
            except GoveeError:
                rows = []
            have = {norm(r[0]): r[0] for r in rows}
            diy = [r[0] for r in rows if r[2] == "diyScene"] if "scenes" not in self.preset_conf else []
            for name in [*diy, *conf["scenes"]]:
                if norm(name) in have and have[norm(name)] not in out["scenes"]:
                    out["scenes"].append(have[norm(name)])
        if "segmentedColorRgb" in caps:
            out["patterns"] = list(conf["patterns"])
        if "colorRgb" in caps or "colorTemperatureK" in caps:
            out["colors"] = list(conf["colors"])
        if "musicMode" in caps:
            out["music"] = list(conf["music"])
        return out

    def describe_state(self, dev, st: dict) -> str:
        if st.get("online") is False:
            return "offline (unplugged, or not on the Wi-Fi)"
        parts = []
        if "powerSwitch" in st and st["powerSwitch"] != "":
            on = st["powerSwitch"] in (1, True, "1")
            if not on:
                return "off"
            b = st.get("brightness")
            parts.append(f"on at {b}%" if isinstance(b, (int, float)) and b else "on")
        k = st.get("colorTemperatureK")
        rgb = st.get("colorRgb")
        cur = self.current.get(dev.ref[1])
        if cur and parts:
            parts.append(cur)
        elif isinstance(k, (int, float)) and k:
            parts.append(f"white {int(k)} K")
        elif isinstance(rgb, (int, float)) and parts:
            parts.append(color_name(int(rgb)))
        for inst, label in (("sensorTemperature", "temperature"), ("sensorHumidity", "humidity")):
            v = st.get(inst)
            if isinstance(v, (int, float)):
                parts.append(f"{label} {v}" + ("%" if inst == "sensorHumidity" else ""))
        return ", ".join(parts) or "online"

    def act(self, dev, action: str, value: str) -> str:
        caps = dev.ref[2]
        v = (value or "").strip().lower()
        try:
            if action in ("status", "state"):
                return self.describe_state(dev, self.state(dev, fresh=True))
            if action in ("on", "off", "toggle"):
                if "powerSwitch" not in caps:
                    return "this Govee device has no on/off"
                if action == "toggle":
                    action = "off" if self.state(dev).get("powerSwitch") in (1, True, "1") else "on"
                self._control(dev, ON_OFF, "powerSwitch", 1 if action == "on" else 0)
                return f"turned {action}"
            if action in ("level", "brightness", "dim", "brighten"):
                if "brightness" not in caps:
                    return "this Govee device has no brightness"
                rng = (caps["brightness"].get("parameters") or {}).get("range") or {}
                lo, hi = int(rng.get("min", 1)), int(rng.get("max", 100))
                cur = self.state(dev).get("brightness")
                cur = cur if isinstance(cur, (int, float)) else 50
                m = re.search(r"\d+", v)
                step = int(m.group()) if m else 20
                if action == "dim" or "down" in v or "dim" in v:
                    level = cur - step
                elif action == "brighten" or "up" in v or "bright" in v:
                    level = cur + step
                elif m:
                    level = int(m.group())
                else:
                    return "say a brightness from 1 to 100"
                if level <= 0:
                    self._control(dev, ON_OFF, "powerSwitch", 0)
                    return "turned off"
                level = max(lo, min(hi, level))
                self._control(dev, RANGE, "brightness", level)
                return f"set to {level}%"
            if action in ("scene", "effect", "diy"):
                return self.set_scene(dev, v)
            if action in ("pattern", "patterns", "segments"):
                return self.set_pattern(dev, v)
            if action in ("music", "music mode", "musicmode"):
                return self.set_music(dev, v)
            if action in ("color", "colour", "white", "temperature"):
                text = v if action != "white" else (v + " white").strip()
                kelvin = WHITES.get(text) or WHITES.get(text.replace(" white", ""))
                m = re.search(r"(\d{4})\s*k?\b", text)
                if m and "colorTemperatureK" in caps:
                    kelvin = int(m.group(1))
                if kelvin and "colorTemperatureK" in caps:
                    rng = (caps["colorTemperatureK"].get("parameters") or {}).get("range") or {}
                    kelvin = max(int(rng.get("min", 2000)), min(int(rng.get("max", 9000)), kelvin))
                    self._control(dev, COLOR, "colorTemperatureK", kelvin)
                    return f"set to white {kelvin} K"
                rgb = parse_color(text)
                if rgb is None:
                    return ("colors: " + ", ".join(COLORS) + ", a hex code like #ff8800, or warm / neutral / cool "
                            "white")
                if "colorRgb" not in caps:
                    return "this Govee device can't change color"
                self._control(dev, COLOR, "colorRgb", rgb)
                return f"set to {color_name(rgb)}"
        except GoveeError as e:
            return str(e)
        return "Govee devices support: status, on, off, toggle, level (1-100 / up / down), color (a name, " \
               "#hex, or warm/neutral/cool white), scene (a name), pattern (colors, e.g. red and green), music."


def parse_color(text: str) -> int | None:
    m = re.search(r"#?\b([0-9a-f]{6})\b", text)
    if m:
        return int(m.group(1), 16)
    for name, rgb in COLORS.items():
        if re.search(rf"\b{name}\b", text):
            return rgb
    return None


def color_name(rgb: int) -> str:
    for name, val in COLORS.items():
        if val == rgb:
            return name
    return f"color #{rgb:06x}"


# ---------------------------------------------------------------- the brand (tools/home_brands.py)
BRAND = HomeBrand(
    key="govee",
    title="Govee lights and plugs",
    summary="on/off, brightness, color",
    setup="an API key from the Govee Home app (Profile > Settings > Apply for API Key)",
    needs="api_key",
    connect=lambda conf, ctx: Govee(conf),
    kinds={"govee": {"govee"}},
    groups={"govee": "appliances"},
    prompt="GOVEE (also called 'the Govee lights'): {devices} (status | on | off | level 1-100 or up/down | color "
           "with value = a color name, #hex, or warm/neutral/cool white | scene with value = a scene name, e.g. "
           "Christmas, Thanksgiving, Go Team | pattern with value = colors along the light, e.g. 'red and green', "
           "'red white and blue', or a theme like christmas/halloween | music with value = a style or empty).",
    commands=[("Set the Govee lights to Christmas",
               "Govee scenes, DIY scenes and patterns: “Govee lights Go Team”, “outdoor lights red white and blue”, "
               "“Govee lights music mode”, “make the Govee lights warm white”")],
    scenes=True,
)


if __name__ == "__main__":                       # list what the key can see (no device is changed)
    import sys

    sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[2]))
    from jarvis.config import load_config

    g = Govee(load_config().raw.get("home", {}).get("govee", {}))
    if not g.signed_in():
        print("No [home.govee] api_key in config.toml yet.")
        raise SystemExit(1)
    for d in g.load():
        print(f"{d.name:30} {d.kind:6} {d.ref[0]:8} {d.ref[3]:12} caps: {', '.join(k for k in d.ref[2] if k)}")
        print("   ", g.act(d, "status", ""))
