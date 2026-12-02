"""MOCREO sensors, read locally: the MOCREO hub runs in "Hybrid Mode" and publishes every reading to the
Mosquitto broker on the docker VM; Jarvis subscribes (read-only user `jarvis`).

    topic    mocreo/<hub id>/node/<sensor id>/data
    payload  [{"measureId": 195, "temperature": -1743, "model": "ST5", "timestamp": 1795583930}, ...]
             (temperature / humidity in hundredths: -1743 = -17.43 °C)

config.toml:
    [home.mocreo]
    mqtt_host = "192.168.1.10"
    mqtt_port = 1883
    mqtt_user = "jarvis"
    mqtt_password = "..."
    units = "F"
    alerts = true                    # leaks, sensors going silent, and the limits below
    [home.mocreo.names]              # sensor id (from the topic) -> name; unnamed ones are "Sensor <last 4>"
    "0030AEA4040DD000" = "Garage freezer"
    [home.mocreo.limits]             # warn outside [low, high] (in `units`)
    "Garage freezer" = [-20, 10]

"What do the sensors say?", "how cold is the garage freezer?", "is there a leak?"
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time

log = logging.getLogger(__name__)
from ..config import PROJECT_ROOT  # noqa: E402
from .home_brands import HomeBrand
LATEST_FILE = PROJECT_ROOT / "data" / "home" / "mocreo_latest.json"
SILENT_MINUTES = 45            # no report for this long -> "sensor has gone quiet"
CHECK = 120


def scale(v):
    """The hub reports temperature / humidity in hundredths."""
    return None if v is None else v / 100.0


def is_leak(m: dict) -> bool | None:
    """True/False for a leak sensor reading; None if this reading isn't about leaks."""
    for k, v in m.items():
        if re.search(r"leak|water|flood|wet", k, re.I) and not re.search(r"temp|humid", k, re.I):
            if isinstance(v, bool):
                return v
            if isinstance(v, (int, float)):
                return v > 0
            if isinstance(v, str):
                return v.lower() in ("1", "true", "leak", "wet", "detected", "alarm")
    return None


class Mocreo:
    def __init__(self, conf: dict):
        self.conf = conf
        self.fahrenheit = (conf.get("units") or "F").upper().startswith("F")
        self.names = {k.upper(): v for k, v in (conf.get("names") or {}).items()}
        self.latest: dict[str, dict] = {}          # sensor id -> merged latest reading (+ "_at" receive time)
        try:                                         # survive restarts
            self.latest = json.loads(LATEST_FILE.read_text())
        except (OSError, ValueError):
            pass
        self.client = None
        self.on_reading = None                       # fn(sensor_id, reading) for alerts
        self._lock = threading.Lock()

    def signed_in(self) -> bool:
        return bool(self.conf.get("mqtt_host") and self.conf.get("mqtt_password"))

    # ------------------------------------------------------------ MQTT
    def start(self) -> None:
        if self.client is not None or not self.signed_in():
            return
        import paho.mqtt.client as mqtt

        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="jarvis-mocreo")
        c.username_pw_set(self.conf["mqtt_user"], self.conf["mqtt_password"])
        c.on_connect = lambda cl, ud, flags, rc, props=None: cl.subscribe("mocreo/+/node/+/data")
        c.on_message = self._message
        c.reconnect_delay_set(5, 300)
        c.connect_async(self.conf["mqtt_host"], int(self.conf.get("mqtt_port", 1883)), 60)
        c.loop_start()
        self.client = c

    def _message(self, cl, ud, msg) -> None:
        m = re.match(r"mocreo/[^/]+/node/([^/]+)/data", msg.topic)
        if not m:
            return
        try:
            rows = json.loads(msg.payload)
        except ValueError:
            return
        sid = m.group(1).upper()
        with self._lock:
            cur = self.latest.setdefault(sid, {})
            for r in rows if isinstance(rows, list) else [rows]:
                cur.update({k: v for k, v in r.items() if v is not None})
            cur["_at"] = time.time()
            reading = dict(cur)
            try:
                LATEST_FILE.parent.mkdir(parents=True, exist_ok=True)
                LATEST_FILE.write_text(json.dumps(self.latest))
            except OSError:
                pass
        if self.on_reading:
            try:
                self.on_reading(sid, reading)
            except Exception as e:
                log.warning("MOCREO alert check: %s", e)

    # ------------------------------------------------------------ devices and words
    def name(self, sid: str) -> str:
        return self.names.get(sid, f"Sensor {sid[-6:]}")

    @property
    def devices(self):
        """Every sensor heard from (or named in config); new ones appear as soon as they report."""
        from .home import Device

        ids = sorted(set(self.latest) | set(self.names))
        return [Device(self.name(s), "sensor", "", [f"{self.name(s)} sensor", s.lower()], s) for s in ids]

    def load(self):
        self.start()
        return self.devices

    def temp(self, c: float | None) -> str:
        if c is None:
            return "?"
        return f"{c * 9 / 5 + 32:.0f}°F" if self.fahrenheit else f"{c:.1f}°C"

    def describe(self, r: dict | None) -> str:
        if not r:
            return "no reading yet (sensors report every few minutes)"
        bits = []
        leak = is_leak(r)
        if leak is not None:
            bits.append("LEAK DETECTED" if leak else "dry")
        if r.get("temperature") is not None:
            bits.append(self.temp(scale(r["temperature"])))
        if r.get("humidity") is not None:
            bits.append(f"{scale(r['humidity']):.0f}% humidity")
        for k in ("battery", "battery_percentage", "batteryLevel"):
            if r.get(k) is not None and r[k] <= 15:
                bits.append(f"battery low ({r[k]}%)")
        age = (time.time() - r.get("_at", time.time())) / 60
        if age >= 10:
            bits.append(f"last report {int(age)} min ago")
        return ", ".join(bits) or "reporting"

    def card(self, dev) -> dict:
        """The HOME card: when the sensor's last reading arrived (sensors push readings)."""
        reported = self.reported_at(dev)
        return {"reported": reported} if reported else {}

    def reported_at(self, dev) -> float | None:
        """When the sensor's last reading arrived (epoch seconds)."""
        with self._lock:
            return (self.latest.get(dev.ref) or {}).get("_at")

    def act(self, dev, action: str, value: str) -> str:
        if action not in ("status", ""):
            return "MOCREO sensors only report readings."
        with self._lock:
            r = dict(self.latest.get(dev.ref) or {})
        return self.describe(r)

    # ------------------------------------------------------------ alerts
    def limits(self) -> dict[str, tuple[float, float]]:
        return {k.lower(): (float(v[0]), float(v[1])) for k, v in (self.conf.get("limits") or {}).items()}

    def conditions(self, sid: str, r: dict) -> dict[str, str]:
        name, out = self.name(sid), {}
        if is_leak(r):
            out["leak"] = f"Sir, the {name} sensor detects water: possible leak."
        t = scale(r.get("temperature"))
        rng = self.limits().get(name.lower())
        if t is not None and rng:
            v = t * 9 / 5 + 32 if self.fahrenheit else t
            if v < rng[0]:
                out["cold"] = f"Sir, the {name} is at {v:.0f} degrees, below your limit of {rng[0]:.0f}."
            elif v > rng[1]:
                out["warm"] = f"Sir, the {name} is at {v:.0f} degrees, above your limit of {rng[1]:.0f}."
        return out

    def watch(self, announce) -> None:
        if not self.conf.get("alerts", True) or not announce:
            return
        said: dict[str, float] = {}

        def update(sid: str, conds: dict[str, str]) -> None:
            for k, msg in conds.items():
                if f"{sid}:{k}" not in said:
                    said[f"{sid}:{k}"] = time.time()
                    announce(msg)
            for key in [x for x in said if x.startswith(sid + ":") and x.split(":", 1)[1] not in conds]:
                del said[key]                       # cleared: say it again if it comes back

        def on_reading(sid, r):
            conds = self.conditions(sid, r)
            if f"{sid}:silent" in said:
                del said[f"{sid}:silent"]
            update(sid, conds)

        self.on_reading = on_reading

        def silent_check():
            time.sleep(SILENT_MINUTES * 60)
            while True:
                now = time.time()
                with self._lock:
                    items = list(self.latest.items())
                for sid, r in items:
                    key = f"{sid}:silent"
                    if now - r.get("_at", now) > SILENT_MINUTES * 60 and key not in said:
                        said[key] = now
                        announce(f"Sir, the {self.name(sid)} sensor hasn't reported for "
                                 f"{int((now - r['_at']) // 60)} minutes.")
                time.sleep(CHECK)

        threading.Thread(target=silent_check, name="mocreo-silent", daemon=True).start()


# ---------------------------------------------------------------- the brand (tools/home_brands.py)
BRAND = HomeBrand(
    key="mocreo",
    title="MOCREO sensors",
    summary="temperature and leak sensors over local MQTT",
    setup="the hub in Hybrid Mode and an MQTT broker, in SETTINGS > home > mocreo",
    needs="mqtt_host",
    connect=lambda conf, ctx: Mocreo(conf),
    kinds={"sensor": {"sensor", "sensors", "leak", "leaks", "mocreo"}},
    groups={"sensor": "climate"},
    prompt="SENSORS (MOCREO, read-only; status = temperature / leak; device 'sensors' = all): {names}.",
    commands=[("What do the sensors say?", "MOCREO sensors; you'll hear about leaks and out-of-range temperatures")],
    read_first=lambda text: "sensors" if re.search(r"\b(sensors?|leaks?|leaking|water on the floor|mocreo)\b", text,
                                                   re.I) else None,
    alert="sensor",
)
