"""Weather radar for the car screen and the HUD.

Tools (registered with the TomTom tools, tools/explore.py):
  show_radar      "show me the radar", "is it raining around me": a radar map centred on the car (or a place)
                  that the car app keeps fresh (the reply's map has "kind": "radar", "refresh_s"), plus one
                  sentence on what's nearby. zoom "in" / "out" halves / doubles the last one's radius.
  rain_on_route   "will I hit rain?": what the radar shows now along the rest of the watched trip, with how
                  far ahead each stretch is (the route's ETAs); without a trip, around the user.
A watched trip also gets one heads-up per stretch of heavy rain 10-30 minutes ahead (TripMonitor.weather,
delivered with the traffic alerts, "kind": "weather").

Radar: the NEXRAD base reflectivity composite (n0q) from the Iowa Environmental Mesonet as Web Mercator tiles
(free, no key, US only, new every 5 minutes), cached TILE_TTL seconds here so the car's refreshes don't turn
into requests to IEM. The tiles use IEM's fixed n0q colour ramp: palette index i is i * 0.5 - 32.5 dBZ, so
intensity is read straight from the pixels. Under 20 dBZ is ignored; 20-35 light, 35-50 moderate, 50+ heavy.
Radar can't tell rain from snow: the word comes from the temperature there (Open-Meteo, coordinates rounded
to about 10 km).

GET /v1/radar/<id>.png (web/remote.py) redraws on every request, so the same URL always shows the latest
radar; a radar around the car follows the lat/lon the app sends with each refresh.
"""

from __future__ import annotations

import io
import logging
import math
import secrets
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import httpx

from . import ToolRegistry, params
from .route import _meters, clock

log = logging.getLogger(__name__)

IEM_TILE = "https://mesonet.agron.iastate.edu/cache/tile.py/1.0.0/nexrad-n0q-900913/{z}/{x}/{y}.png"
IEM_META = "https://mesonet.agron.iastate.edu/data/gis/images/4326/USCOMP/n0q_0.json"
TILE_TTL = 240              # IEM makes a new composite every 5 minutes
REFRESH_S = 300             # how often the car app fetches the picture again
KEEP_S = 3 * 3600           # a radar id stays valid this long after its last request (the app reads 404 as expired)
MI = 1609.344
RADIUS_DEFAULT, RADIUS_MIN, RADIUS_MAX = 50, 10, 250
LIGHT, MODERATE, HEAVY, HAIL = 20.0, 35.0, 50.0, 55.0
SHOW_FROM = 75              # palette index drawn on the map (5 dBZ, as weather radar displays do)
OPACITY = 178               # ~70 %
STEP_M = 2 * MI             # route sampling

# IEM's n0q colour ramp (index i = i * 0.5 - 32.5 dBZ), RGB triplets
_PALETTE = bytes.fromhex(
    "00000085718f85728f86738d87758b87768b887789897987897a878a7b858b7d848b7e848c7f828d81808d82808e837e"
    "8f847c8f857c90877b918879918979928b77938d759691539894579b975b9d9a60a09d64a3a068a5a36da8a671aaa976"
    "adac7ab0af7eb2b283b7b88cbabb90bdbe94bfc199c2c49dc4c7a2c7caa6cacdaaccd0afd2d4b4cfd2b4c9ccb4c6c9b4"
    "c3c7b4c0c4b4bdc1b4b9beb4b6bbb4b3b9b4b0b6b4adb3b4aab0b4a4abb4a0a8b49da5b49aa2b497a0b4949db4919ab4"
    "949bb59098b48c95b38892b2808cb07c89af7886ae7483ac7080ab6c7daa6779a96376a85f73a75b70a6576da44f67a2"
    "4b64a14761a0435e9f415b9e4361a24568a6486faa4a76ae4d7db24f84b6518bbb5699c3599fc75ba6cb5eadcf60b4d4"
    "62bbd865c2dc67c9e06ad0e46fd6e868d6d759d6b352d6a24bd69043d67e3cd66d35d65b11d51811d11710cd1710c816"
    "10c4160fbc150fb7140eb3140eaf130eab130da6120da2120d9e110c99110c95100c91100b880f0b840e0a800e0a7c0d"
    "0a770d09730c096f0c096b0b08660b08620a095e09327308467d085b88076f9207849d0698a806adb205c1bd05d6c704"
    "ead204ffe200ffd800ffd300ffce00ffc900ffc400ffc000ffbb00ffb600ffb100ffac00ffa700ffa200ff9900ff9400"
    "ff8f00ff8a00ff8500ff8000ff0000f80000f10000ea0000e30000d50000cd0000c60000bf0000b80000b10000aa0000"
    "a300009b00009400008d00007f0000780000710000fffffffff5ffffeaffffdfffffd4ffffc9ffffbeffffb3ffff9dff"
    "ff92ffff75fffc6bfdf960faf656f7f34bf4f040f1ed36efea2bece720e9e10be3b200ffac00fca400f79b00f49300ef"
    "8800ea8300e87900e27200dd6900db05ecf005ebf005eaf005dde005dce005dbe005cdd005ccd004bdc004bcc004bbc0"
    "04aeb004adb0049ea0049da0049ca0038e90038d90038c90037e80037d80036f70036e70036d70025f60025e60024f50"
    "024e50024d50023f40023e40023d40013030012f30012020011f20011e203a67b53a66b53a65b53a64b53a63b53a62b5"
)
RANK = {"": 0, "light": 1, "moderate": 2, "heavy": 3}
COMPASS = ["north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest"]


class RadarDown(Exception):
    """IEM didn't answer."""


def dbz_of_index(i: int) -> float | None:
    return None if not i else i * 0.5 - 32.5


def level(dbz: float | None) -> str:
    if dbz is None or dbz < LIGHT:
        return ""
    return "heavy" if dbz >= HEAVY else "moderate" if dbz >= MODERATE else "light"


_LOOKUP = None


def to_index(rgba):
    """A radar tile (RGBA in the n0q colours) -> a 'P' image of palette indexes (0 = no echo). Exact: every
    colour in IEM's tiles is one of the 256 (a colour that isn't counts as no echo)."""
    import numpy as np
    from PIL import Image

    global _LOOKUP
    if _LOOKUP is None:
        pal = np.frombuffer(_PALETTE, np.uint8).reshape(256, 3).astype(np.uint32)
        keys = (pal[:, 0] << 16) | (pal[:, 1] << 8) | pal[:, 2]
        order = np.argsort(keys)
        _LOOKUP = (keys[order], order.astype(np.uint8))
    keys, idxs = _LOOKUP
    a = np.asarray(rgba.convert("RGBA")).astype(np.uint32)
    k = (a[..., 0] << 16) | (a[..., 1] << 8) | a[..., 2]
    pos = np.clip(np.searchsorted(keys, k), 0, 255)
    out = np.where((keys[pos] == k) & (a[..., 3] > 0), idxs[pos], 0).astype(np.uint8)
    img = Image.frombytes("P", (out.shape[1], out.shape[0]), out.tobytes())
    img.putpalette(_PALETTE)
    return img


# ---------------------------------------------------------------- Web Mercator
def _px(lat: float, lon: float, z: int) -> tuple[float, float]:
    n = 256 * (2 ** z)
    s = math.sin(math.radians(max(-85.0, min(85.0, lat))))
    return (lon + 180) / 360 * n, (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n


def _ll(x: float, y: float, z: int) -> tuple[float, float]:
    n = 256 * (2 ** z)
    return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n)))), x / n * 360 - 180


def _mpp(lat: float, z: int) -> float:
    """Meters per pixel at zoom z."""
    return 156543.03392 * math.cos(math.radians(lat)) / (2 ** z)


def _dist(a: tuple[float, float], b: tuple[float, float]) -> float:
    return _meters({"latitude": a[0], "longitude": a[1]}, {"latitude": b[0], "longitude": b[1]})


def _bearing(a: tuple[float, float], b: tuple[float, float]) -> float:
    la1, la2 = math.radians(a[0]), math.radians(b[0])
    dl = math.radians(b[1] - a[1])
    y = math.sin(dl) * math.cos(la2)
    x = math.cos(la1) * math.sin(la2) - math.sin(la1) * math.cos(la2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def compass(deg: float) -> str:
    return COMPASS[round(deg / 45) % 8]


def _miles(m: float) -> int:
    return max(1, round(m / MI))


# ---------------------------------------------------------------- the radar feed
class Radar:
    """IEM's radar tiles (cached), the composite's valid time, and reading intensity from them."""

    def __init__(self, http: httpx.Client | None = None, clock=time.time):
        self.http = http or httpx.Client(timeout=10, headers={"User-Agent": "jarvis-radar/1.0"})
        self.clock = clock
        self._tiles: OrderedDict[tuple, tuple[float, object]] = OrderedDict()
        self._lock = threading.Lock()
        self._meta: tuple[float, datetime | None] = (0.0, None)
        self._temps: dict[tuple, tuple[float, float | None]] = {}
        self._down_logged = 0.0

    def tile(self, z: int, x: int, y: int):
        """A radar tile as a 'P' image of n0q palette indexes; None when IEM didn't answer (a failure is
        remembered 60 s, a tile TILE_TTL s)."""
        n = 2 ** z
        x %= n
        if not 0 <= y < n:
            from PIL import Image

            return Image.new("P", (256, 256), 0)
        k, now = (z, x, y), self.clock()
        with self._lock:
            hit = self._tiles.get(k)
            if hit and now - hit[0] < (TILE_TTL if hit[1] is not None else 60):
                self._tiles.move_to_end(k)
                return hit[1]
        img = None
        try:
            from PIL import Image

            r = self.http.get(IEM_TILE.format(z=z, x=x, y=y))
            r.raise_for_status()
            img = to_index(Image.open(io.BytesIO(r.content)).convert("RGBA"))
        except Exception as e:
            if now - self._down_logged > 300:
                log.warning("radar tiles from IEM failed (%s)", type(e).__name__)
                self._down_logged = now
        with self._lock:
            self._tiles[k] = (now, img)
            while len(self._tiles) > 400:          # ~64 KB each
                self._tiles.popitem(last=False)
        return img

    def valid(self) -> datetime | None:
        """When the radar picture was taken (local time), from IEM; None if unknown."""
        now = self.clock()
        with self._lock:
            at, v = self._meta
            if now - at < (TILE_TTL if v is not None else 60):
                return v
        v = None
        try:
            r = self.http.get(IEM_META)
            r.raise_for_status()
            s = r.json()["meta"]["valid"]
            v = datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone().replace(tzinfo=None)
        except Exception as e:
            log.info("radar time from IEM failed (%s)", type(e).__name__)
        with self._lock:
            self._meta = (now, v)
        return v

    def index_at(self, z: int, wx: float, wy: float) -> int:
        t = self.tile(z, int(wx // 256), int(wy // 256))
        if t is None:
            raise RadarDown()
        return t.getpixel((int(wx) % 256, int(wy) % 256))

    def dbz(self, lat: float, lon: float, z: int = 9, r: int = 2) -> float | None:
        """The strongest echo within r pixels (zoom 9: ~0.25 km a pixel) of a point; None if none."""
        wx, wy = _px(lat, lon, z)
        best = max(self.index_at(z, wx + dx, wy + dy) for dx in range(-r, r + 1) for dy in range(-r, r + 1))
        return dbz_of_index(best)

    def scan(self, lat: float, lon: float, radius_m: float) -> list[tuple[float, float, float]]:
        """Echoes of LIGHT or more within radius_m: [(dBZ, distance m, bearing deg)], on a grid of ~1/50 the
        radius."""
        z = max(3, min(10, int(math.log2(156543.03392 * math.cos(math.radians(lat)) / (radius_m / 100)))))
        cx, cy = _px(lat, lon, z)
        rp = radius_m / _mpp(lat, z)
        step = max(1, int(rp / 50))
        out = []
        for ix in range(int(cx - rp), int(cx + rp) + 1, step):
            for iy in range(int(cy - rp), int(cy + rp) + 1, step):
                if (ix - cx) ** 2 + (iy - cy) ** 2 > rp * rp:
                    continue
                d = dbz_of_index(self.index_at(z, ix, iy))
                if d is not None and d >= LIGHT:
                    p = _ll(ix, iy, z)
                    out.append((d, _dist((lat, lon), p), _bearing((lat, lon), p)))
        return out

    def word_at(self, lat: float, lon: float) -> str:
        """'snow' when it's at or below 33 °F there (Open-Meteo), else 'rain'."""
        k, now = (round(lat, 1), round(lon, 1)), self.clock()
        hit = self._temps.get(k)
        if hit is None or now - hit[0] > 900:
            t = None
            try:
                r = self.http.get("https://api.open-meteo.com/v1/forecast",
                                  params={"latitude": k[0], "longitude": k[1], "current": "temperature_2m",
                                          "temperature_unit": "fahrenheit"})
                r.raise_for_status()
                t = float(r.json()["current"]["temperature_2m"])
            except Exception as e:
                log.info("temperature for the radar failed (%s)", type(e).__name__)
            hit = self._temps[k] = (now, t)
        return "snow" if hit[1] is not None and hit[1] <= 33 else "rain"

    # ---- what to say
    def area_text(self, lat: float, lon: float, radius_mi: float) -> str:
        """One sentence: 'Light rain to the northwest, about 12 miles away.' / 'All clear within 50 miles.'
        Raises RadarDown."""
        echoes = self.scan(lat, lon, radius_mi * MI)
        if not echoes:
            return f"All clear within {round(radius_mi)} miles."
        word = self.word_at(lat, lon)
        top = max(e[0] for e in echoes)
        strongest = level(top)
        here = [e for e in echoes if e[1] <= 3 * MI]
        if here:
            local = level(max(e[0] for e in here))
            s = f"{local.capitalize()} {word} where you are"
            if RANK[strongest] > RANK[local]:
                n = min((e for e in echoes if level(e[0]) == strongest), key=lambda e: e[1])
                s += f", {strongest} to the {compass(n[2])} about {_miles(n[1])} miles away"
        else:
            n = min(echoes, key=lambda e: e[1])
            s = f"{level(n[0]).capitalize()} {word} to the {compass(n[2])}, about {_miles(n[1])} miles away"
            if RANK[strongest] > RANK[level(n[0])]:
                h = min((e for e in echoes if level(e[0]) == strongest), key=lambda e: e[1])
                s += (f", {strongest} beyond it" if compass(h[2]) == compass(n[2])
                      else f"; {strongest} to the {compass(h[2])}")
        return s + "."

    def samples(self, points: list[tuple[float, float]], total_s: float) -> list[dict]:
        """Every STEP_M along a route: {lat, lon, m, s (seconds ahead), dbz}. Raises RadarDown."""
        if not points:
            return []
        cum = [0.0]
        for a, b in zip(points, points[1:]):
            cum.append(cum[-1] + _dist(a, b))
        total_m = cum[-1] or 1.0
        out, want, i = [], 0.0, 0
        while want <= total_m:
            while i < len(points) - 2 and cum[i + 1] < want:
                i += 1
            seg = (cum[i + 1] - cum[i]) if i + 1 < len(points) else 0
            f = (want - cum[i]) / seg if seg else 0.0
            a, b = points[i], points[min(i + 1, len(points) - 1)]
            lat, lon = a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f
            out.append({"lat": lat, "lon": lon, "m": want, "s": want / total_m * total_s,
                        "dbz": self.dbz(lat, lon)})
            want += STEP_M
        return out


def stretches(samples: list[dict]) -> list[dict]:
    """Runs of samples with rain (one dry sample inside a run doesn't split it):
    [{"first", "last" (sample dicts), "max" dBZ, "at_start", "to_end"}]."""
    out, cur, gap = [], None, 0
    for k, s in enumerate(samples):
        wet = bool(level(s["dbz"]))
        if wet:
            if cur is None:
                cur = {"first": s, "last": s, "max": s["dbz"], "at_start": k == 0, "end_k": k}
            else:
                cur["last"], cur["max"], cur["end_k"] = s, max(cur["max"], s["dbz"]), k
            gap = 0
        elif cur is not None:
            gap += 1
            if gap > 1:
                out.append(cur)
                cur, gap = None, 0
    if cur is not None:
        out.append(cur)
    for c in out:
        c["to_end"] = c.pop("end_k") >= len(samples) - 1
    return out


def town_of(address: str) -> str:
    """'12 Oak St, Springfield, IL' -> 'Springfield' (Router.reverse's format)."""
    parts = [p.strip() for p in (address or "").split(",") if p.strip()]
    if len(parts) >= 2 and len(parts[-1]) <= 3:
        return parts[-2]
    return parts[-1] if len(parts) == 1 and not any(c.isdigit() for c in parts[0]) else ""


def route_text(found: list[dict], name, word: str) -> str:
    """The stretches as speech: 'Light rain near Shelbyville, about 20 minutes ahead. Clear after that.'"""
    if not found:
        return f"No {word} on your route right now."
    out = []
    for c in found[:3]:
        a, b = name(c["first"]), name(c["last"])
        lv = level(c["max"])
        mins = round(c["first"]["s"] / 60)
        # far ahead: it's where the rain is now, and it may have moved by then
        head = f"{lv.capitalize()} {word}" + (" right now" if not c["at_start"] and mins > 30 else "")
        if c["at_start"]:
            s = f"{head} where you are now"
            if c["to_end"]:
                s += ", all the way there"
            elif b:
                s += f", until about {b}"
        elif a and b and a != b:
            s = f"{head} from {a} to {b}, starting about {mins} minutes ahead"
        else:
            s = f"{head} {('near ' + (a or b)) if (a or b) else 'on the route'}, about {mins} minutes ahead"
            if c["to_end"]:
                s += ", to the end of the drive"
        out.append(s + ".")
    if not found[-1]["to_end"] and len(found) <= 3:
        out.append("Clear after that.")
    return " ".join(out)


# ---------------------------------------------------------------- the pictures
class RadarStore:
    """Radar views the tools made: drawn fresh on every request (the radar changes; the car moves)."""

    def __init__(self, radar: Radar | None = None):
        self.radar = radar or Radar()
        self.specs: OrderedDict[str, dict] = OrderedDict()
        self._lock = threading.Lock()
        self.tt = None                  # explore.TomTom: base map tiles and the trip's route line
        self.trips = None               # route.TripMonitor
        self.eta = None                 # route.Eta: the phone's position
        self._route: tuple | None = None

    def add(self, lat: float, lon: float, radius_mi: float, live: bool, caption: str) -> dict:
        mid = "radar-" + secrets.token_urlsafe(9)
        spec = {"id": mid, "lat": lat, "lon": lon, "radius_mi": radius_mi, "live": live, "caption": caption,
                "used": time.time()}
        with self._lock:
            self.specs[mid] = spec
            self._expire()
        return spec

    def _expire(self) -> None:
        now = time.time()
        for k in [k for k, s in self.specs.items() if now - s["used"] > KEEP_S]:
            del self.specs[k]
        while len(self.specs) > 200:
            self.specs.popitem(last=False)

    def get(self, mid: str) -> dict | None:
        with self._lock:
            self._expire()
            spec = self.specs.get(mid)
            if spec is not None:
                spec["used"] = time.time()
            return spec

    def route_points(self, pos: tuple[float, float]) -> tuple[list[tuple[float, float]], float] | None:
        """The watched trip's route from the car (TomTom, kept 5 minutes; later calls start from the point
        nearest the car): (points, seconds to go)."""
        trips, tt = self.trips, self.tt
        t = trips.trip if trips is not None else None
        if not t or tt is None:
            return None
        key = (t["name"], t["lat"], t["lon"], t.get("started"))
        now = time.time()
        if self._route is None or self._route[0] != key or now - self._route[1] > 300:
            data = tt._get(f"/routing/1/calculateRoute/{pos[0]},{pos[1]}:{t['lat']},{t['lon']}/json",
                           traffic="true", travelMode="car")
            r = data["routes"][0]
            pts = [(p["latitude"], p["longitude"]) for leg in r["legs"] for p in leg.get("points", [])]
            self._route = (key, now, pts, float(r["summary"]["travelTimeInSeconds"]))
        _, _, pts, secs = self._route
        if len(pts) < 2:
            return None
        k = min(range(len(pts)), key=lambda i: _dist(pos, pts[i]))
        full = sum(_dist(a, b) for a, b in zip(pts, pts[1:])) or 1.0
        rest = pts[k:]
        left = sum(_dist(a, b) for a, b in zip(rest, rest[1:]))
        return [pos] + rest, secs * left / full

    def car(self) -> dict | None:
        eta = self.eta
        pos = eta.current() if eta is not None else None
        if pos is None and self.trips is not None:
            pos = self.trips.position if self.trips.position and \
                time.time() - self.trips.position.get("at", 0) <= 600 else None
        return pos

    def image(self, mid: str, width: int = 640, height: int = 400, dark: bool = True, lat: float | None = None,
              lon: float | None = None, heading: float | None = None, fmt: str = "JPEG") -> bytes | None:
        spec = self.get(mid)
        if spec is None:
            return None
        width, height = max(200, min(1600, width)), max(150, min(1600, height))
        car = None
        if lat is not None and lon is not None:
            car = (lat, lon, heading)
            if spec["live"]:
                spec["lat"], spec["lon"] = lat, lon        # a radar around the car follows it
        else:
            p = self.car()
            if p:
                car = (p["lat"], p["lon"], p.get("heading_deg"))
            elif spec["live"]:
                car = (spec["lat"], spec["lon"], None)
        route = None
        if car is not None:
            try:
                got = self.route_points((car[0], car[1]))
                route = got[0] if got else None
            except Exception as e:
                log.info("radar: no route line (%s)", type(e).__name__)
        return render(spec, self.radar, self.tt, width, height, dark, car, route, fmt)


def _font(size: int, bold: bool = True):
    from PIL import ImageFont

    for name in (("segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf", "Arial Bold.ttf") if bold else
                 ("segoeui.ttf", "arial.ttf", "DejaVuSans.ttf", "Arial.ttf")):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size)
    except TypeError:
        return ImageFont.load_default()


def render(spec: dict, radar: Radar, tt, width: int, height: int, dark: bool, car: tuple | None,
           route: list | None, fmt: str = "JPEG") -> bytes:
    """Base map, radar at ~70 %, the trip's route, the car, and the radar's time. Never fails for want of
    radar: the base map with 'Radar unavailable' instead."""
    import numpy as np
    from PIL import Image, ImageDraw

    lat, lon = spec["lat"], spec["lon"]
    need = spec["radius_mi"] * MI / (min(width, height) / 2)          # meters a pixel for the asked radius
    z = max(3, min(12, math.ceil(math.log2(156543.03392 * math.cos(math.radians(lat)) / need))))
    s = max(1.0, need / _mpp(lat, z))                                   # draw bigger, then scale down
    W, H = round(width * s), round(height * s)
    cx, cy = _px(lat, lon, z)
    x0, y0 = cx - W / 2, cy - H / 2
    img = Image.new("RGBA", (W, H), (20, 24, 30, 255) if dark else (235, 235, 230, 255))
    tiles = [(tx, ty) for tx in range(int(x0 // 256), int((x0 + W) // 256) + 1)
             for ty in range(int(y0 // 256), int((y0 + H) // 256) + 1)]
    n = 2 ** z
    with ThreadPoolExecutor(8) as ex:
        base = list(ex.map(lambda a: tt.tile("base", z, a[0] % n, a[1], dark) if tt is not None and 0 <= a[1] < n
                           else None, tiles)) if tt is not None else [None] * len(tiles)
        wx = list(ex.map(lambda a: radar.tile(z, a[0], a[1]), tiles))
    for (tx, ty), data in zip(tiles, base):
        if not data:
            continue
        try:
            img.alpha_composite(Image.open(io.BytesIO(data)).convert("RGBA"), (int(tx * 256 - x0), int(ty * 256 - y0)))
        except Exception:
            continue
    got = [w for w in wx if w is not None]
    available = bool(got)
    if len(got) < len(wx) and got:
        log.info("radar: %d of %d tiles missing", len(wx) - len(got), len(wx))
    lut = np.zeros(256, np.uint8)
    lut[SHOW_FROM:] = OPACITY
    for (tx, ty), t in zip(tiles, wx):
        if t is None:
            continue
        idx = np.asarray(t, dtype=np.uint8)
        if not idx.any():
            continue
        layer = t.convert("RGBA")
        layer.putalpha(Image.fromarray(lut[idx], "L"))
        img.alpha_composite(layer, (int(tx * 256 - x0), int(ty * 256 - y0)))
    if s > 1.01:
        img = img.resize((width, height), Image.Resampling.LANCZOS)

    def at(la, lo):
        x, y = _px(la, lo, z)
        return (x - x0) / s, (y - y0) / s

    d = ImageDraw.Draw(img)
    short = min(width, height)
    if route and len(route) > 1:
        line, lw = [at(*p) for p in route], max(4, short // 90)
        d.line(line, fill=(10, 20, 40, 255), width=lw + 4, joint="curve")        # a dark edge: readable over radar
        d.line(line, fill=(70, 160, 255, 255), width=lw, joint="curve")
    if car is not None:
        x, y = at(car[0], car[1])
        r = max(10, short // 28)
        if car[2] is not None:
            a = math.radians(car[2])

            def rot(px, py):           # heading 0 = up (north), clockwise
                return x + px * math.cos(a) - py * math.sin(a), y + px * math.sin(a) + py * math.cos(a)

            d.polygon([rot(0, -r * 1.3), rot(r * 0.85, r), rot(0, r * 0.45), rot(-r * 0.85, r)],
                      fill=(40, 140, 255), outline=(255, 255, 255), width=max(2, r // 5))
        else:
            d.ellipse((x - r, y - r, x + r, y + r), fill=(40, 140, 255), outline=(255, 255, 255), width=max(2, r // 5))
    when = radar.valid() if available else None
    label = ("Radar " + clock(when)) if when else ("Radar" if available else "Radar unavailable")
    big = _font(max(18, short // 16))
    pad = max(8, short // 50)
    d.text((pad, pad), label, font=big, fill=(255, 255, 255) if available else (255, 200, 80),
           stroke_width=max(2, short // 200), stroke_fill=(0, 0, 0))
    d.text((width - 6, height - 4), "© TomTom", font=_font(max(11, short // 50), bold=False),
           fill=(200, 200, 200) if dark else (60, 60, 60), anchor="rd", stroke_width=2,
           stroke_fill=(0, 0, 0) if dark else (255, 255, 255))
    buf = io.BytesIO()
    if fmt.upper() == "PNG":
        img.convert("RGB").save(buf, "PNG", optimize=True)
    else:
        img.convert("RGB").save(buf, "JPEG", quality=80, optimize=True)
    return buf.getvalue()


RADARS = RadarStore()


# ---------------------------------------------------------------- the tools
class RadarTools:
    def __init__(self, reg: ToolRegistry, eta, trips, maps=None, store: RadarStore = RADARS):
        self.reg, self.eta, self.trips, self.maps, self.store = reg, eta, trips, maps, store
        self.last: dict | None = None          # the last radar shown, for "zoom in" / "zoom out"

    @property
    def radar(self) -> Radar:
        return self.store.radar

    def _here(self) -> tuple[float, float] | None:
        pos = self.eta.current()
        return (pos["lat"], pos["lon"]) if pos else None

    def show_radar(self, radius_mi: float = 0, center: str = "", zoom: str = "") -> str:
        zoom, center = (zoom or "").strip().lower(), (center or "").strip()
        here = self._here()
        last = self.last
        if zoom in ("in", "out") and last and not center:
            radius = last["radius_mi"] / 2 if zoom == "in" else last["radius_mi"] * 2
            live, label = last["live"], last["label"]
            lat, lon = (here if live and here else (last["lat"], last["lon"]))
        else:
            try:
                radius = float(radius_mi or 0) or RADIUS_DEFAULT
            except (TypeError, ValueError):
                radius = RADIUS_DEFAULT
            if center and center.lower() not in ("me", "here", "my location", "current location", "where i am"):
                try:
                    g = self.eta.router.geocode(self.eta._place(center), near=here)
                except Exception as e:
                    return f"Error: the map service didn't answer ({type(e).__name__})."
                if not g:
                    return (f"NOT FOUND: the map has nothing matching {center!r}. Say so and ask for the town's "
                            "name; don't guess another place.")
                lat, lon, live = g["lat"], g["lon"], False
                label = center if self.eta._place(center) != center else g["name"].split(",")[0]
            elif here:
                (lat, lon), live, label = here, True, "you"
            else:
                home = self.eta.places.get("home")
                g = self.eta.router.geocode(home) if home else None
                if not g:
                    return ("NO POSITION: no GPS fix from the phone and no home address set. Ask which town to "
                            "show the radar for.")
                lat, lon, live, label = g["lat"], g["lon"], False, "home"
        radius = max(RADIUS_MIN, min(RADIUS_MAX, radius))
        note = ""
        if zoom == "in" and last and radius == last["radius_mi"]:
            note = " (it's already zoomed in as far as it goes)"
        if zoom == "out" and last and radius == last["radius_mi"]:
            note = " (it's already zoomed out as far as it goes)"
        when = None
        try:
            summary = self.radar.area_text(lat, lon, radius)
            when = self.radar.valid()
        except RadarDown:
            summary = ""
        caption = "Radar" + (f" · {clock(when)}" if when else "")
        spec = self.store.add(lat, lon, radius, live, caption)
        self.last = {"radius_mi": radius, "lat": lat, "lon": lon, "live": live, "label": label}
        self.reg.turn_map = {"id": spec["id"], "caption": caption, "url": f"/v1/radar/{spec['id']}.png",
                             "kind": "radar", "refresh_s": REFRESH_S}
        for fn in list(getattr(self.maps, "listeners", []) or []):
            try:
                fn({"id": spec["id"], "caption": caption})
            except Exception:
                log.exception("map listener failed")
        where = "on the car screen (it refreshes itself) and the HUD" if getattr(self.reg, "remote", False) \
            else "on the HUD"
        around = "around the user" if label == "you" else f"around {label}"
        if not summary:
            return (f"The radar map {around} is showing {where}, but the radar feed isn't answering right now, so "
                    "it shows no rain. Say that in one short sentence.")
        return (f"Radar {around}, {round(radius)} miles each way, is showing {where}{note}. Now: {summary} "
                "Reply in one short sentence: that the radar is up, plus what's nearby (as given). Don't describe "
                "the map.")

    def rain_on_route(self) -> str:
        here = self._here()
        t = self.trips.trip if self.trips is not None else None
        if not t or not here:
            if not here:
                return ("NO POSITION: no GPS fix from the phone. Ask the user to try in the car app, or which town "
                        "to check (show_radar with center).")
            try:
                return ("No trip is being watched, so around the user: " + self.radar.area_text(*here, RADIUS_DEFAULT)
                        + " Say it in one short sentence.")
            except RadarDown:
                return "The radar feed isn't answering right now. Say so briefly."
        try:
            got = self.store.route_points(here)
            if not got:
                return "Error: couldn't get the route to check. Tell the user to try again in a minute."
            pts, secs = got
            samples = self.radar.samples(pts, secs)
        except RadarDown:
            return "The radar feed isn't answering right now. Say so briefly."
        except Exception as e:
            return f"Error: the routing service didn't answer ({type(e).__name__})."
        found = stretches(samples)
        word = self.radar.word_at(*here)
        hail = any(c["max"] >= HAIL for c in found)
        text = route_text(found, self._namer(), word)
        return (f"Radar along the rest of the drive to {t['name']} (what it shows now, not a forecast): {text}"
                + (" The heaviest cells are strong enough for hail." if hail else "")
                + " Say it briefly, as given.")

    def _namer(self):
        names: dict = {}

        def name(sample: dict) -> str:
            k = (round(sample["lat"], 2), round(sample["lon"], 2))
            if k not in names:
                try:
                    names[k] = town_of(self.eta.router.reverse(sample["lat"], sample["lon"]))
                except Exception:
                    names[k] = ""
            return names[k]
        return name

    # ---- heads-up on a watched trip (TripMonitor.weather)
    def trip_weather(self, trip: dict, pos: dict) -> list[str]:
        """Heavy rain on the route 10-30 minutes ahead: one alert per stretch (by town), at most one every
        20 minutes; checked every 5 minutes."""
        now = time.time()
        if now - trip.get("radar_at", 0) < 300:
            return []
        trip["radar_at"] = now
        try:
            got = self.store.route_points((pos["lat"], pos["lon"]))
            if not got:
                return []
            samples = self.radar.samples(*got)
        except Exception as e:
            log.info("radar check on the trip skipped (%s)", type(e).__name__)
            return []
        told = trip.setdefault("radar_told", set())
        if now - trip.get("radar_last", 0) < 20 * 60:
            return []
        name = self._namer()
        for c in stretches(samples):
            mins = c["first"]["s"] / 60
            if c["max"] < HEAVY or c["at_start"] or not 10 <= mins <= 30:
                continue
            town = name(c["first"]) or name(c["last"])
            key = town or f"{c['first']['lat']:.1f},{c['first']['lon']:.1f}"
            if key in told:
                continue
            told.add(key)
            trip["radar_last"] = now
            word = self.radar.word_at(pos["lat"], pos["lon"])
            return [f"Heavy {word} ahead{' near ' + town if town else ''}, in about {round(mins)} minutes."]
        return []


def register(reg: ToolRegistry, eta, trips, tt, maps=None) -> RadarTools:
    RADARS.tt, RADARS.trips, RADARS.eta = tt, trips, eta
    rt = RadarTools(reg, eta, trips, maps)
    reg.radar = rt
    if trips is not None:
        trips.weather = rt.trip_weather
    reg.add("show_radar",
            "Show the live weather radar (rain and snow, US only) on the car screen and the HUD, centred on the "
            "user or a place: 'show me the radar', 'radar', 'show the weather map', 'is it raining around me'. "
            "The car screen keeps it fresh. Follow-ups on the last radar: zoom 'in' / 'out' (keeps its centre); "
            "'radar for <town>' re-centres.",
            params({"radius_mi": {"type": "integer", "description": "half-width in miles (10-250, default 50)"},
                    "center": {"type": "string", "description": "a town or place; empty = the user"},
                    "zoom": {"type": "string", "enum": ["in", "out"],
                             "description": "zoom the last radar in or out"}}),
            rt.show_radar)
    reg.add("rain_on_route",
            "Is there rain or snow on the route / ahead ('will I hit rain?', 'weather ahead', 'is there rain on my "
            "route?'): what the radar shows now along the rest of the watched trip, with how many minutes ahead "
            "each stretch is. Without a trip, around the user.",
            params({}), rt.rain_on_route)
    return rt
