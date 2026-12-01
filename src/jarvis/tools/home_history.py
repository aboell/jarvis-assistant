"""Home history: what the HOME screen sees, kept, so Jarvis can draw graphs and answer "how long was the TV on".

Every fresh HOME snapshot (every 2 minutes, more often while the screen is open) is recorded in
data/home/history.db (SQLite) as three kinds of record:

- samples: numbers - temperatures, humidity, set points, air quality, fan speed, filter wear, ink, camera battery and
  Wi-Fi, charging energy, internet speed, firewall load, Wi-Fi clients and how busy each radio is, switch PoE, the
  weather outside. Raw for RAW_DAYS, then kept forever as hourly low / average / high (table hourly).
- spans: how long each thing was in each state - a TV on, a speaker playing, the furnace heating, a purifier running,
  the sprinklers watering, someone home, the internet or a device down. A span that stops being seen (Jarvis was
  off) ends where it was last seen, so an outage of Jarvis never counts as "on for 9 hours".
- events: moments - camera motion, every home alert, what a speaker or TV played, and each watering from B-hyve's
  own log (with minutes and gallons).

Nothing here talks to a device: it only reads snapshots the HOME screen already made (plus the weather outside from
Open-Meteo and B-hyve's watering log, both read-only).
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
import sqlite3
import threading
import time
import urllib.parse
import urllib.request

from ..config import PROJECT_ROOT

log = logging.getLogger(__name__)
DB_PATH = PROJECT_ROOT / "data" / "home" / "history.db"
RAW_DAYS = 35                 # raw samples are kept this long; hourly low / average / high forever
SAMPLE_GAP = 50               # at most one sample per series this often (the HUD can refresh every 30 s)
SPAN_GAP = 600                # a span not seen for this long ended where it was last seen (Jarvis was off)
WEATHER_EVERY = 900
BHYVE_EVERY = 6 * 3600

# metric -> (label, unit). "ink:black" and "util:5 GHz" take their label from the part after the colon.
METRICS = {
    "temp": ("Temperature", "°"), "humidity": ("Humidity", "%"), "setpoint": ("Heat set to", "°"),
    "setpoint_cool": ("Cool set to", "°"), "pm25": ("PM2.5", "µg/m³"), "fan": ("Fan", "%"),
    "filter": ("Filter used", "%"), "battery": ("Battery", "%"), "wifi": ("Wi-Fi signal", "bars"),
    "kwh": ("Energy this session", "kWh"), "ink": ("ink", "%"), "down": ("Download", "Mbps"),
    "up": ("Upload", "Mbps"), "cpu": ("Firewall CPU", "%"), "mem": ("Firewall memory", "%"),
    "sessions": ("Firewall sessions", ""), "clients": ("Wi-Fi clients", ""), "util": ("busy", "%"),
    "band_clients": ("clients", ""), "poe": ("PoE power", "W"), "ports": ("Ports up", ""),
}
ACTIVE = {"on", "heating", "cooling", "fan", "watering", "home", "charging"}
WIFI_BARS = {"good": 3, "okay": 2, "ok": 2, "fair": 2, "poor": 1, "weak": 1}
MEDIA_KINDS = {"cast", "roku", "androidtv", "bose"}

_num = r"(-?\d+(?:\.\d+)?)"


def label_of(series: str) -> tuple[str, str]:
    metric = series.split("|", 1)[1]
    base, _, sub = metric.partition(":")
    label, unit = METRICS.get(base, (metric, ""))
    if sub:
        label = f"{sub.title() if base == 'ink' else sub} {label}"
    return label, unit


# ---------------------------------------------------------------- what to record from a snapshot
def item_metrics(it: dict) -> dict[str, float]:
    kind, text = it.get("kind"), it.get("text") or ""
    out: dict[str, float] = {}

    def grab(key, rx):
        m = re.search(rx, text, re.I)
        if m:
            out[key] = float(m.group(1))

    if it.get("state") == "offline":
        return out
    if kind in ("thermostat", "sensor", "purifier") and it.get("temp") is not None:
        out["temp"] = float(it["temp"])
    if kind in ("thermostat", "purifier"):
        grab("humidity", _num + r"% humidity")
    if kind == "thermostat":
        grab("setpoint", r"heat set to " + _num)
        grab("setpoint_cool", r"cool(?:ing)? set to " + _num)
        m = re.search(r"range set to " + _num + r"°?\w? to " + _num, text)
        if m:
            out["setpoint"], out["setpoint_cool"] = float(m.group(1)), float(m.group(2))
    if kind == "purifier":
        grab("pm25", r"PM2\.5 " + _num)
        grab("filter", r"filter " + _num + r"% used")
        if it.get("level") is not None:
            out["fan"] = float(it["level"]) if it.get("state") == "on" else 0.0
    if kind == "printer":
        for s in it.get("supplies") or []:
            out[f"ink:{s['name'].lower()}"] = float(s["pct"])
    if kind == "camera":
        grab("battery", r"battery " + _num + "%")
        m = re.search(r"wifi (\w+)", text)
        if m and m.group(1).lower() in WIFI_BARS:
            out["wifi"] = float(WIFI_BARS[m.group(1).lower()])
    if kind == "charger":
        grab("kwh", r"added " + _num + r" kWh")
    return out


def span_state(it: dict) -> str:
    kind, text, state = it.get("kind"), (it.get("text") or "").lower(), it.get("state") or "unknown"
    if state in ("offline", "alert"):
        return state
    if kind == "thermostat":
        return ("heating" if "heating now" in text else "cooling" if "cooling now" in text
                else "fan" if "fan running" in text else "idle")
    if kind == "sprinkler":
        return "watering" if state == "on" else "idle"
    if kind == "charger":
        return "charging" if re.match(r"charging", text) else "plugged in" if "plugged in" in text else "unplugged"
    return state


def media_of(it: dict) -> str:
    """What a speaker or TV is playing ("YouTube Music playing: Song - Artist"), or the zone being watered."""
    text = it.get("text") or ""
    if it.get("kind") == "sprinkler":
        m = re.match(r"watering ([^,;(]+)", text, re.I)
        return m.group(1).strip() if m else ""
    if it.get("kind") in MEDIA_KINDS and it.get("state") == "on":
        t = re.sub(r",?\s*(volume \d+|muted)\b.*$", "", text).strip(" ,")
        return "" if re.fullmatch(r"(on|playing|idle)?", t.lower()) else t[:160]
    return ""


def network_records(n: dict | None) -> tuple[dict[str, dict[str, float]], dict[str, str]]:
    """(metrics per subject, span state per subject) from the snapshot's network block."""
    metrics: dict[str, dict[str, float]] = {}
    spans: dict[str, str] = {}
    if not n:
        return metrics, spans
    if n.get("up") is not None:
        spans["Internet"] = "up" if n["up"] else "down"
    inet = {}
    if n.get("down") is not None:
        inet["down"], inet["up"] = float(n["down"]), float(n.get("upload") or 0)
    txt = n.get("internet") or ""
    for key, rx in (("cpu", r"CPU (\d+)%"), ("mem", r"memory (\d+)%"), ("sessions", r"([\d,]+) sessions")):
        m = re.search(rx, txt)
        if m:
            inet[key] = float(m.group(1).replace(",", ""))
    if inet:
        metrics["Internet"] = inet
    for p in n.get("people") or []:
        spans[p["name"]] = "home" if p.get("home") else "away"
    inf = n.get("infra") or {}
    for s in inf.get("switches") or []:
        subj = f"Switch {s['name']}"
        spans[subj] = "up" if s.get("up") else "down"
        if s.get("up"):
            metrics[subj] = {"poe": float(s.get("poe_w") or 0), "ports": float(s.get("ports_up") or 0)}
    for a in inf.get("aps") or []:
        subj = f"AP {a['name']}"
        spans[subj] = "up" if a.get("up") else "down"
        if a.get("up"):
            m = {"clients": float(a.get("clients") or 0)}
            for r in a.get("radios") or []:
                m[f"util:{r['band']}"] = float(r.get("util") or 0)
                m[f"band_clients:{r['band']}"] = float(r.get("clients") or 0)
            metrics[subj] = m
    return metrics, spans


# ---------------------------------------------------------------- the store
class History:
    def __init__(self, path=None, location: str = "", units: str = "imperial", opener=None):
        self.path = path or DB_PATH
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.location, self.units = location, units
        self._open_url = opener or urllib.request.urlopen
        self._lock = threading.RLock()
        self.db = sqlite3.connect(str(self.path), check_same_thread=False, timeout=10)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS samples (s TEXT, t REAL, v REAL);
            CREATE INDEX IF NOT EXISTS samples_st ON samples (s, t);
            CREATE TABLE IF NOT EXISTS hourly (s TEXT, h INTEGER, n INTEGER, avg REAL, lo REAL, hi REAL,
                                               PRIMARY KEY (s, h));
            CREATE TABLE IF NOT EXISTS spans (id INTEGER PRIMARY KEY, subject TEXT, state TEXT, detail TEXT,
                                              start REAL, end REAL, seen REAL);
            CREATE INDEX IF NOT EXISTS spans_subject ON spans (subject, start);
            CREATE TABLE IF NOT EXISTS events (subject TEXT, kind TEXT, t REAL, dur REAL, value REAL, detail TEXT,
                                               UNIQUE (subject, kind, t));
            CREATE INDEX IF NOT EXISTS events_t ON events (t);
            CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
        """)
        self._last_sample: dict[str, float] = {}
        self._open: dict[str, list] = {}         # subject -> [id, state, detail, seen]
        for sid, subj, state, detail, seen in self.db.execute(
                "SELECT id, subject, state, detail, seen FROM spans WHERE end IS NULL"):
            self._open[subj] = [sid, state, detail, seen]
        self._media: dict[str, str] = {}

    def close(self) -> None:
        with self._lock:
            self.db.close()

    def meta(self, k: str, default=None):
        row = self.db.execute("SELECT v FROM meta WHERE k = ?", (k,)).fetchone()
        return json.loads(row[0]) if row else default

    def set_meta(self, k: str, v) -> None:
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (k, json.dumps(v)))

    # ------------------------------------------------------------ writing
    def sample(self, subject: str, metric: str, v: float, t: float) -> None:
        s = f"{subject}|{metric}"
        if t - self._last_sample.get(s, 0) < SAMPLE_GAP:
            return
        self._last_sample[s] = t
        self.db.execute("INSERT INTO samples VALUES (?, ?, ?)", (s, t, v))

    def span(self, subject: str, state: str, now: float, detail: str = "") -> None:
        cur = self._open.get(subject)
        if cur and now - cur[3] > SPAN_GAP:             # not seen for a while: it ended when last seen
            self.db.execute("UPDATE spans SET end = seen WHERE id = ?", (cur[0],))
            cur = None
        if cur and cur[1] == state:
            cur[3] = now
            if detail and not cur[2]:
                cur[2] = detail
                self.db.execute("UPDATE spans SET seen = ?, detail = ? WHERE id = ?", (now, detail, cur[0]))
            else:
                self.db.execute("UPDATE spans SET seen = ? WHERE id = ?", (now, cur[0]))
            return
        if cur:
            self.db.execute("UPDATE spans SET end = ?, seen = ? WHERE id = ?", (now, now, cur[0]))
        c = self.db.execute("INSERT INTO spans (subject, state, detail, start, seen) VALUES (?, ?, ?, ?, ?)",
                            (subject, state, detail or None, now, now))
        self._open[subject] = [c.lastrowid, state, detail or None, now]

    def event(self, subject: str, kind: str, t: float, detail: str = "", dur: float | None = None,
              value: float | None = None) -> None:
        with self._lock:
            self.db.execute("INSERT OR IGNORE INTO events VALUES (?, ?, ?, ?, ?, ?)",
                            (subject, kind, t, dur, value, detail or None))
            self.db.commit()

    def record(self, snap: dict, home=None, now: float | None = None) -> None:
        """One HOME snapshot into the history (called after every fresh snapshot)."""
        now = now or snap.get("at") or time.time()
        with self._lock:
            for g in snap.get("groups") or []:
                for it in g.get("items") or []:
                    name = it["name"]
                    t = it.get("reported") or it.get("at") or now   # a sensor's own reading time if it has one
                    for metric, v in item_metrics(it).items():
                        self.sample(name, metric, v, t)
                    st = span_state(it)
                    media = media_of(it)
                    self.span(name, st, now, media if st in ACTIVE else "")
                    if media and self._media.get(name) != media:
                        self.db.execute("INSERT OR IGNORE INTO events VALUES (?, ?, ?, NULL, NULL, ?)",
                                        (name, "watering" if it.get("kind") == "sprinkler" else "playing",
                                         now, media))
                    self._media[name] = media
                    for m in it.get("motion") or []:
                        self.db.execute("INSERT OR IGNORE INTO events VALUES (?, 'motion', ?, NULL, NULL, NULL)",
                                        (name, float(m)))
            metrics, spans = network_records(snap.get("network"))
            for subj, ms in metrics.items():
                for metric, v in ms.items():
                    self.sample(subj, metric, v, now)
            for subj, st in spans.items():
                self.span(subj, st, now)
            self.db.commit()
        self._housekeeping(home, now)

    def _housekeeping(self, home, now: float) -> None:
        for name, every, fn in (("weather", WEATHER_EVERY, lambda: self.record_weather(now)),
                                ("bhyve", BHYVE_EVERY, lambda: self.backfill_bhyve(home)),
                                ("rollup", 3600, lambda: self.rollup(now))):
            with self._lock:
                due = now - (self.meta(f"last_{name}", 0) or 0) >= every
            if not due:
                continue
            try:
                fn()
            except Exception as e:
                log.debug("history %s: %s", name, e)
            with self._lock:
                self.set_meta(f"last_{name}", now)
                self.db.commit()

    def record_weather(self, now: float) -> None:
        """Outside temperature and humidity (Open-Meteo), to set beside the indoor readings."""
        if not self.location:
            return
        geo = self.meta("geo")
        if not geo or geo.get("place") != self.location:
            from .web import geocode

            g = geocode(self.location)
            if not g:
                return
            geo = {"place": self.location, "lat": g["latitude"], "lon": g["longitude"]}
            with self._lock:
                self.set_meta("geo", geo)
        q = {"latitude": geo["lat"], "longitude": geo["lon"], "current": "temperature_2m,relative_humidity_2m"}
        if self.units.lower() != "metric":
            q["temperature_unit"] = "fahrenheit"
        with self._open_url("https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(q), timeout=10) as r:
            cur = json.load(r)["current"]
        with self._lock:
            self.sample("Outside", "temp", float(cur["temperature_2m"]), now)
            self.sample("Outside", "humidity", float(cur["relative_humidity_2m"]), now)

    def backfill_bhyve(self, home) -> None:
        """Each watering from B-hyve's own log: zone, minutes, gallons (it also covers time Jarvis was off)."""
        bh = getattr(home, "bhyve", None)
        if not bh or not bh.signed_in():
            return
        from .bhyve import parse_time

        bh.load()
        for d in bh.devices:
            zones = bh.zones(d.ref)
            for day in bh.history(d.ref):
                for i in day.get("irrigation") or []:
                    when = parse_time(i.get("start_time"))
                    if not when or i.get("status") not in ("complete", "completed", None):
                        continue
                    zone = zones.get(int(i.get("station") or 0), f"zone {i.get('station')}")
                    mins = i.get("run_time")
                    gal = i.get("water_volume_gal")
                    with self._lock:
                        self.db.execute("INSERT OR IGNORE INTO events VALUES (?, 'watered', ?, ?, ?, ?)",
                                        (d.name, when.timestamp(), float(mins) * 60 if mins else None,
                                         float(gal) if gal is not None else None, zone))
        with self._lock:
            self.db.commit()

    def rollup(self, now: float) -> None:
        """Hourly low / average / high for every finished hour; raw samples older than RAW_DAYS go."""
        this_hour = int(now // 3600) * 3600
        with self._lock:
            done = self.meta("rolled_to", 0) or 0
            self.db.execute("""INSERT OR REPLACE INTO hourly
                SELECT s, CAST(t / 3600 AS INTEGER) * 3600 AS h, COUNT(*), AVG(v), MIN(v), MAX(v)
                FROM samples WHERE t >= ? AND t < ? GROUP BY s, h""", (done, this_hour))
            self.set_meta("rolled_to", this_hour)
            self.db.execute("DELETE FROM samples WHERE t < ?", (min(this_hour, now - RAW_DAYS * 86400),))
            self.db.commit()

    # ------------------------------------------------------------ reading
    def subjects(self) -> list[str]:
        with self._lock:
            names = {r[0] for r in self.db.execute("SELECT DISTINCT subject FROM spans")}
            names |= {r[0] for r in self.db.execute("SELECT DISTINCT subject FROM events")}
            for (s,) in self.db.execute("SELECT DISTINCT s FROM hourly UNION SELECT DISTINCT s FROM samples"):
                names.add(s.split("|", 1)[0])
        return sorted(names)

    def series(self, subject: str) -> list[str]:
        like = subject.replace("%", r"\%").replace("_", r"\_") + "|%"
        with self._lock:
            rows = self.db.execute(r"SELECT DISTINCT s FROM samples WHERE s LIKE ? ESCAPE '\' UNION "
                                   r"SELECT DISTINCT s FROM hourly WHERE s LIKE ? ESCAPE '\'", (like, like))
            return sorted(r[0] for r in rows)

    def points(self, series: str, start: float, end: float) -> list[list[float]]:
        """[t, value, low, high] - raw readings for up to 2 days; hourly beyond that; daily beyond 90 days."""
        span = end - start
        with self._lock:
            if span <= 2 * 86400:
                rows = self.db.execute("SELECT t, v, v, v FROM samples WHERE s = ? AND t BETWEEN ? AND ? ORDER BY t",
                                       (series, start, end)).fetchall()
                if rows:
                    return [list(r) for r in rows]
            done = self.meta("rolled_to", 0) or 0
            rows = self.db.execute("SELECT h, avg, lo, hi, n FROM hourly WHERE s = ? AND h BETWEEN ? AND ? ORDER BY h",
                                   (series, start - 3600, end)).fetchall()
            rows += self.db.execute("""SELECT CAST(t / 3600 AS INTEGER) * 3600 AS h, AVG(v), MIN(v), MAX(v), COUNT(*)
                FROM samples WHERE s = ? AND t >= ? AND t BETWEEN ? AND ? GROUP BY h ORDER BY h""",
                                    (series, done, start, end)).fetchall()
        pts = {int(h): [h + 1800, a, lo, hi, n] for h, a, lo, hi, n in rows}
        out = [pts[k][:4] for k in sorted(pts)]
        if span > 90 * 86400:                              # one point a day
            days: dict[str, list] = {}
            for t, a, lo, hi in out:
                key = dt.datetime.fromtimestamp(t).strftime("%Y-%m-%d")
                days.setdefault(key, []).append((t, a, lo, hi))
            out = [[sum(p[0] for p in v) / len(v), sum(p[1] for p in v) / len(v),
                    min(p[2] for p in v), max(p[3] for p in v)] for v in days.values()]
        return out

    def spans(self, subject: str, start: float, end: float) -> list[dict]:
        now = time.time()
        with self._lock:
            rows = self.db.execute("""SELECT state, detail, start, end, seen FROM spans
                WHERE subject = ? AND start < ? AND COALESCE(end, seen) > ? ORDER BY start""",
                                   (subject, end, start)).fetchall()
        out = []
        for state, detail, s, e, seen in rows:
            if e is None:                                   # still open: up to now, unless it went unseen
                e = now if now - seen <= SPAN_GAP else seen
            s, e = max(s, start), min(e, end)
            if e > s:
                out.append({"state": state, "detail": detail, "start": s, "end": e})
        return out

    def events(self, subject: str | None, start: float, end: float, kind: str | None = None) -> list[dict]:
        q = "SELECT subject, kind, t, dur, value, detail FROM events WHERE t BETWEEN ? AND ?"
        args: list = [start, end]
        if subject:
            q += " AND subject = ?"
            args.append(subject)
        if kind:
            q += " AND kind = ?"
            args.append(kind)
        with self._lock:
            rows = self.db.execute(q + " ORDER BY t", args).fetchall()
        return [{"subject": s, "kind": k, "t": t, "dur": d, "value": v, "detail": de} for s, k, t, d, v, de in rows]


# ---------------------------------------------------------------- summaries (voice) and chart data (HUD)
def per_state(spans: list[dict]) -> dict[str, float]:
    out: dict[str, float] = {}
    for s in spans:
        out[s["state"]] = out.get(s["state"], 0) + s["end"] - s["start"]
    return out


def per_day(spans: list[dict], states=ACTIVE) -> dict[str, float]:
    """Seconds in an active state per local calendar day (a span over midnight is split)."""
    out: dict[str, float] = {}
    for s in spans:
        if s["state"] not in states:
            continue
        t = s["start"]
        while t < s["end"]:
            day = dt.datetime.fromtimestamp(t)
            nxt = (day.replace(hour=0, minute=0, second=0, microsecond=0) + dt.timedelta(days=1)).timestamp()
            stop = min(nxt, s["end"])
            key = day.strftime("%Y-%m-%d")
            out[key] = out.get(key, 0) + stop - t
            t = stop
    return out


def sessions(spans: list[dict], states=ACTIVE, merge: float = 180) -> list[dict]:
    """Active spans, with ones a few minutes apart joined (a TV briefly 'offline' between two readings)."""
    out: list[dict] = []
    for s in spans:
        if s["state"] not in states:
            continue
        if out and s["start"] - out[-1]["end"] <= merge and out[-1]["state"] == s["state"]:
            out[-1]["end"] = max(out[-1]["end"], s["end"])
            if s["detail"] and s["detail"] not in out[-1]["_all"]:
                out[-1]["_all"].append(s["detail"])
        else:
            out.append(dict(s, _all=[s["detail"]] if s["detail"] else []))
    for x in out:                       # "Front Yard Sidewalk, North Yard and 7 more"
        names = x.pop("_all")
        x["detail"] = (", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")) or None
    return out


def dur(sec: float) -> str:
    m = int(round(sec / 60))
    if m < 60:
        return f"{m} min"
    h, m = divmod(m, 60)
    if h < 48:
        return f"{h} h {m} min" if m else f"{h} h"
    d, h = divmod(h, 24)
    return f"{d} days {h} h"


def when(t: float, now: float | None = None) -> str:
    d = dt.datetime.fromtimestamp(t)
    today = dt.datetime.fromtimestamp(now or time.time()).date()
    clock = d.strftime("%I:%M %p").lstrip("0")
    if d.date() == today:
        return f"today {clock}"
    if d.date() == today - dt.timedelta(days=1):
        return f"yesterday {clock}"
    return d.strftime("%a %b %d ").replace(" 0", " ") + clock


def parse_period(text: str, now: float | None = None) -> tuple[float, float, str]:
    """'today', 'yesterday', 'last night', 'this week', 'last 3 days', 'past 12 hours', 'this month', 'this year'..."""
    now = now or time.time()
    t = (text or "").lower().strip()
    n = dt.datetime.fromtimestamp(now)
    midnight = n.replace(hour=0, minute=0, second=0, microsecond=0)
    if not t or t in ("recent", "recently", "lately"):
        return now - 86400, now, "the last 24 hours"
    if t == "today":
        return midnight.timestamp(), now, "today"
    if t == "yesterday":
        return (midnight - dt.timedelta(days=1)).timestamp(), midnight.timestamp(), "yesterday"
    if t in ("last night", "overnight", "tonight"):
        s = (midnight - dt.timedelta(days=1)).replace(hour=18) if n.hour < 18 else midnight.replace(hour=18)
        return s.timestamp(), min(now, (s + dt.timedelta(hours=14)).timestamp()), "last night"
    if t in ("this week", "week"):
        return (midnight - dt.timedelta(days=n.weekday())).timestamp(), now, "this week"
    if t in ("last week",):
        s = midnight - dt.timedelta(days=n.weekday() + 7)
        return s.timestamp(), (s + dt.timedelta(days=7)).timestamp(), "last week"
    if t in ("this month", "month"):
        return midnight.replace(day=1).timestamp(), now, "this month"
    if t in ("this year", "year"):
        return midnight.replace(month=1, day=1).timestamp(), now, "this year"
    if t in ("all", "ever", "all time", "everything"):
        return 0, now, "since history began"
    words = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
             "ten": 10, "twelve": 12, "fourteen": 14, "thirty": 30, "few": 3, "couple": 2, "couple of": 2}
    m = re.search(r"(\d+|a|an|one|two|three|four|five|six|seven|ten|twelve|fourteen|thirty|few|couple(?: of)?)?\s*"
                  r"(hour|day|week|month|year)s?", t)
    if m:
        k = m.group(1)
        k = int(k) if k and k.isdigit() else words.get(k or "a", 1)
        sec = {"hour": 3600, "day": 86400, "week": 7 * 86400, "month": 30 * 86400, "year": 365 * 86400}[m.group(2)]
        return now - k * sec, now, f"the last {k} {m.group(2)}{'s' * (k != 1)}"
    return now - 86400, now, "the last 24 hours"


RANGES = {"24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400, "1y": 365 * 86400}


def resolve(hist: History, home, name: str) -> list[str]:
    """History subjects for a spoken name: a device (or group, via the home driver's matching), a person, the
    internet, an access point or switch, or the weather outside."""
    have = hist.subjects()
    low = {s.lower(): s for s in have}
    n = (name or "").strip().lower()
    if not n:
        return []
    if n in low:
        return [low[n]]
    if re.search(r"\b(outside|outdoors?|weather)\b", n):
        return ["Outside"] if "Outside" in have else []
    if re.search(r"\b(internet|wan|bandwidth|firewall|network speed)\b", n):
        return ["Internet"]
    if home is not None:
        try:
            found = [d.name for d in home.find(name)]
        except Exception:
            found = []
        if found:
            return [f for f in found if f in have] or found
    words = set(re.findall(r"\w+", n)) - {"the", "a", "my", "our", "s"}
    scored = sorted(((len(words & set(re.findall(r"\w+", s.lower()))), s) for s in have), reverse=True)
    best = scored[0][0] if scored else 0
    return [s for k, s in scored if k == best and k > 0][:8]


HISTORY_RX = re.compile(
    r"\b(how long|how many (?:times|hours|minutes)|how often|how much (?:water|time)|when did|when was the last|"
    r"last time|history|graph|chart|trend|highest|lowest|coldest|warmest|hottest|average|peak|runtime|run time|"
    r"(?:in|over|during) the (?:last|past)|last night|overnight|yesterday|this (?:week|month|year)|"
    r"last (?:week|month))\b", re.I)
PERIOD_RX = re.compile(
    r"\b(today|yesterday|last night|overnight|this week|last week|this month|this year|(?:last|past) "
    r"(?:\d+ |a |an |one |two |three |four |five |six |seven |ten |twelve |fourteen |thirty |few |couple (?:of )?)?"
    r"(?:hours?|days?|weeks?|months?|years?))\b", re.I)
CONTROL_RX = re.compile(r"^\s*(?:please\s+)?(?:jarvis,?\s+)?(?:turn|switch|set|start|stop|run|play|pause|water)\b", re.I)


def history_question(text: str, hist: History | None, home) -> dict | None:
    """A question about the past ("how long was the TV on today", "how cold did the garage freezer get last night",
    "when did Alex get home"): the home_history arguments to look up before the model answers. Read-only."""
    if hist is None or not text or not HISTORY_RX.search(text) or CONTROL_RX.search(text):
        return None
    if re.search(r"\b(left|remaining|until|till|will|going to|to finish|to get)\b", text, re.I):
        return None                    # "how long does the dryer have left": the status now, not history
    low = text.lower().replace("'s", "")
    m = PERIOD_RX.search(low)
    period = m.group(1) if m else ""
    norm = lambda s: " ".join(re.findall(r"[a-z0-9]+", s.lower().replace("'s", "")))  # noqa: E731
    hay = f" {norm(low)} "
    named = sorted((s for s in hist.subjects() if f" {norm(s)} " in hay), key=len, reverse=True)
    if named:
        return {"device": named[0], "period": period}
    if re.search(r"\b(outside|outdoors?)\b", low) and "Outside" in hist.subjects():
        return {"device": "Outside", "period": period}
    if re.search(r"\b(internet|bandwidth)\b", low):
        return {"device": "Internet", "period": period}
    if home is None:
        return None
    from .home import FILLER, KIND_WORDS

    vocab = set().union(*KIND_WORDS.values())
    for d in home.all():
        vocab |= d.words()
    words = [w for w in re.findall(r"[a-z0-9]+", low) if w in vocab and w not in FILLER and w != "home"]
    if not words:
        return None
    return {"device": " ".join(dict.fromkeys(words)), "period": period}


def summarize(hist: History, subject: str, start: float, end: float, label: str, metric: str = "") -> str:
    now = time.time()
    lines = [f"{subject}, {label}:"]
    for s in hist.series(subject):
        if metric and metric.lower() not in s.lower() and metric.lower() not in label_of(s)[0].lower():
            continue
        pts = hist.points(s, start, end)
        if not pts:
            continue
        name, unit = label_of(s)
        lo = min(pts, key=lambda p: p[2])
        hi = max(pts, key=lambda p: p[3])
        avg = sum(p[1] for p in pts) / len(pts)
        f = (lambda v: f"{v:.1f}{unit}") if unit in ("°", "kWh") else (lambda v: f"{v:.0f}{' ' if unit[:1].isalpha() else ''}{unit}")
        lines.append(f"- {name}: low {f(lo[2])} ({when(lo[0], now)}), high {f(hi[3])} ({when(hi[0], now)}), "
                     f"average {f(avg)}, latest {f(pts[-1][1])}")
    sp = hist.spans(subject, start, end)
    if sp:
        tot = per_state(sp)
        covered = sum(tot.values())
        lines.append("- time by state: " + ", ".join(f"{k} {dur(v)}" for k, v in sorted(tot.items(), key=lambda x: -x[1]))
                     + (f" (history covers {dur(covered)} of the period)" if covered < (end - start) * 0.9 else ""))
        ses = sessions(sp)
        if ses:
            longest = max(ses, key=lambda x: x["end"] - x["start"])
            lines.append(f"- {len(ses)} session{'s' * (len(ses) != 1)} {', '.join(sorted({x['state'] for x in ses}))}; "
                         f"longest {dur(longest['end'] - longest['start'])} from {when(longest['start'], now)}")
            for x in ses[-8:]:
                lines.append(f"  - {x['state']} {when(x['start'], now)} for {dur(x['end'] - x['start'])}"
                             + (f" ({x['detail']})" if x["detail"] else ""))
            days = per_day(sp)
            if len(days) > 1:
                lines.append("- per day: " + ", ".join(
                    f"{dt.datetime.strptime(k, '%Y-%m-%d').strftime('%a %b %d')} {dur(v)}" for k, v in sorted(days.items())))
        else:
            last = hist.spans(subject, 0, end)
            on = [x for x in last if x["state"] in ACTIVE]
            if on:
                lines.append(f"- not active in this period; last {on[-1]['state']} {when(on[-1]['start'], now)} "
                             f"for {dur(on[-1]['end'] - on[-1]['start'])}")
    ev = hist.events(subject, start, end)
    for kind in sorted({e["kind"] for e in ev}):
        es = [e for e in ev if e["kind"] == kind]
        if kind == "watered":
            mins = sum(e["dur"] or 0 for e in es) / 60
            gal = sum(e["value"] or 0 for e in es)
            days = sorted({dt.datetime.fromtimestamp(e["t"]).strftime("%a %b %d") for e in es},
                          key=lambda k: dt.datetime.strptime(k, "%a %b %d"))
            lines.append(f"- watered on {len(days)} day{'s' * (len(days) != 1)} (last {when(es[-1]['t'], now)}), "
                         f"{len(es)} zone runs, {mins:.0f} min total" + (f", {gal:.0f} gallons" if gal else "")
                         + "; " + "; ".join(f"{e['detail']} {when(e['t'], now)} ({(e['dur'] or 0) / 60:.0f} min)" for e in es[-8:]))
        elif kind == "playing":
            lines.append(f"- played: " + "; ".join(f"{e['detail']} ({when(e['t'], now)})" for e in es[-10:]))
        else:
            hours: dict[int, int] = {}
            for e in es:
                h = dt.datetime.fromtimestamp(e["t"]).hour
                hours[h] = hours.get(h, 0) + 1
            busiest = max(hours, key=hours.get)
            lines.append(f"- {kind}: {len(es)} time{'s' * (len(es) != 1)}, last {when(es[-1]['t'], now)}"
                         + (f"; busiest hour {dt.time(busiest).strftime('%I %p').lstrip('0')}" if len(es) > 2 else "")
                         + ("; " + ", ".join(f"{e['detail']}" for e in es[-5:] if e["detail"]) if any(e["detail"] for e in es) else ""))
    if len(lines) == 1:
        lines.append("- nothing recorded in this period")
    return "\n".join(lines)


def chart_data(hist: History, subjects: list[str], rng: str = "24h", title: str = "") -> dict:
    """What the HUD's history panel draws: line charts grouped by unit, a state timeline per subject, active time
    per day, recent sessions and events."""
    end = time.time()
    start = end - RANGES.get(rng, 86400)
    charts: dict[str, dict] = {}
    temps_present = False
    for subj in subjects:
        for s in hist.series(subj):
            label, unit = label_of(s)
            pts = hist.points(s, start, end)
            if not pts:
                continue
            key = ("ink" if "|ink:" in s else "temp" if unit == "°" else
                   "firewall" if s.endswith(("|cpu", "|mem")) else
                   s.split("|", 1)[1].split(":")[0] if unit in ("%", "") else unit)
            title_ = {"ink": "Ink", "temp": "Temperature", "humidity": "Humidity", "Mbps": "Internet speed",
                      "firewall": "Firewall load", "sessions": "Firewall sessions",
                      "pm25": "Air quality (PM2.5)", "µg/m³": "Air quality (PM2.5)", "util": "Radio busy",
                      "band_clients": "Clients per radio", "clients": "Wi-Fi clients"}.get(key, label)
            name = label if len(subjects) == 1 else subj if label == "Temperature" else f"{subj} · {label}"
            c = charts.setdefault(key, {"title": title_, "unit": unit, "series": []})
            c["series"].append({"label": name, "key": s, "points": [[round(p[0]), round(p[1], 2), round(p[2], 2),
                                                                    round(p[3], 2)] for p in pts]})
            temps_present |= key == "temp"
    if temps_present and "Outside" not in subjects:          # the weather outside beside indoor temperatures
        pts = hist.points("Outside|temp", start, end)
        if pts:
            charts["temp"]["series"].append({"label": "Outside", "key": "Outside|temp", "outside": True,
                                             "points": [[round(p[0]), round(p[1], 2), round(p[2], 2), round(p[3], 2)]
                                                        for p in pts]})
    timelines, daily, recent = [], {}, []
    for subj in subjects:
        sp = hist.spans(subj, start, end)
        runs = [{"state": "watering", "detail": e["detail"], "start": e["t"], "end": e["t"] + (e["dur"] or 60)}
                for e in hist.events(subj, start, end, "watered")]
        if runs:            # B-hyve's own log is the record of each run (it also covers time Jarvis was off)
            sp = sorted([x for x in sp if x["state"] != "watering"] + runs, key=lambda x: x["start"])
        if sp:
            timelines.append({"subject": subj, "spans": [{"state": x["state"], "detail": x["detail"],
                                                          "start": round(x["start"]), "end": round(x["end"])} for x in sp]})
            for d, v in per_day(sp).items():
                daily.setdefault(d, {})[subj] = round(v)
            recent += [{"subject": subj, **{k: (round(v) if isinstance(v, float) else v) for k, v in x.items()}}
                       for x in sessions(sp)]
    ev = []
    for subj in subjects:
        ev += hist.events(subj, start, end)
    recent.sort(key=lambda x: -x["start"])
    ev.sort(key=lambda e: -e["t"])
    order = ["temp", "humidity", "Mbps", "clients", "util", "firewall", "sessions", "µg/m³", "fan", "filter",
             "battery", "bars", "kWh", "ink", "W", "ports", "band_clients"]
    ranked = sorted(charts.items(), key=lambda kv: order.index(kv[0]) if kv[0] in order else len(order))
    return {"title": title or (subjects[0] if len(subjects) == 1 else "History"), "range": rng, "start": start,
            "end": end, "charts": [c for _, c in ranked], "timelines": timelines,
            "daily": [{"day": d, "on": v} for d, v in sorted(daily.items())], "sessions": recent[:40],
            "events": ev[:60], "active": sorted(ACTIVE)}


NETWORK = "@network"


def network_subjects(hist: History) -> list[str]:
    have = hist.subjects()
    people = []
    try:
        with hist._lock:
            people = [r[0] for r in hist.db.execute("SELECT DISTINCT subject FROM spans WHERE state IN ('home', 'away')")]
    except sqlite3.Error:
        pass
    return [s for s in have if s == "Internet" or s.startswith(("AP ", "Switch "))] + sorted(people)


def history_payload(name: str, rng: str = "24h") -> dict:
    """/api/home/history (HUD) and /v1/home/history (car app): one device's history, or @network."""
    rng = rng if rng in RANGES else "24h"
    hist = reader()
    if hist is None:
        return {"title": name, "range": rng, "charts": [], "timelines": [], "daily": [], "sessions": [],
                "events": [], "empty": True}
    if name == NETWORK:
        return chart_data(hist, network_subjects(hist), rng, "Network")
    return chart_data(hist, [name], rng)


# ---------------------------------------------------------------- the one recorder (set by the web server)
_recorder: History | None = None


def start(location: str = "", units: str = "imperial", path=None) -> History:
    global _recorder
    if _recorder is None:
        _recorder = History(path or DB_PATH, location=location, units=units)
    else:
        _recorder.location, _recorder.units = location or _recorder.location, units
    return _recorder


def recorder() -> History | None:
    return _recorder


def reader() -> History | None:
    """The recorder, or the database opened for reading if it exists (a voice question before the HUD started)."""
    global _recorder
    if _recorder is None and DB_PATH.exists():
        _recorder = History(DB_PATH)
    return _recorder
