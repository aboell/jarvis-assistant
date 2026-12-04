"""Out and about (TomTom): places nearby, traffic reports, drive-time comparisons, maps, and
handing a destination to the phone's navigation.

Tools (registered only with a TomTom key, [remote.route] tomtom_key):
  find_nearby           "nearest gas station", "coffee near the mall", "a charger on the way"
                        (TomTom Search / Search Along Route; ranked by live drive time with the Matrix
                        API; opening hours; free plugs at EV chargers from Charging Availability)
  traffic_report        "how's traffic on I-55?", "any accidents downtown?" (Traffic Flow +
                        Traffic Incidents)
  compare_travel_times  "which is quicker, Costco or Walmart?" (Matrix routing)
  show_map              a map picture with live traffic, for the HUD and the phone (map + traffic
                        tiles drawn into one PNG here, so the key never leaves the PC)
  navigate_to           the phone starts turn-by-turn navigation (the /v1/ask reply carries
                        "navigate": {name, address, lat, lon})

Not available on the free key: fuel prices and parking availability.

The position used is the phone's GPS fix for the current car request (reg.position), else the
saved home. Coordinates go only to TomTom; they're never logged or read out.
"""

from __future__ import annotations

import io
import logging
import math
import re
import secrets
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from urllib.parse import quote

from . import ToolRegistry, params
from .route import Eta, Router, TripMonitor, _meters, clock, distance_text, duration_text, far_note

log = logging.getLogger(__name__)

API = "https://api.tomtom.com"
MAX_BBOX_KM = 90            # TomTom incident boxes must stay under 10,000 km²


# ---------------------------------------------------------------- TomTom calls
class TomTom:
    """The TomTom APIs beyond routing (Router has geocode / reverse / route)."""

    def __init__(self, router: Router):
        self.router = router
        self._tiles: OrderedDict[tuple, bytes] = OrderedDict()
        self._tile_lock = threading.Lock()

    @property
    def key(self) -> str:
        return self.router.tomtom_key

    @property
    def http(self):
        return self.router.http

    def _get(self, path: str, **p):
        r = self.http.get(API + path, params={"key": self.key, **p})
        r.raise_for_status()
        return r.json()

    def search(self, what: str, lat: float, lon: float, radius_m: int = 25000, limit: int = 8) -> list[dict]:
        data = self._get(f"/search/2/search/{quote(what, safe='')}.json", lat=lat, lon=lon, radius=radius_m,
                         limit=limit, idxSet="POI", openingHours="nextSevenDays", countrySet="US")
        return [poi_of(x) for x in data.get("results", [])]

    def along_route(self, what: str, points: list[dict], max_detour_s: int = 600, limit: int = 5) -> list[dict]:
        step = max(1, len(points) // 400)
        pts = points[::step] + ([points[-1]] if (len(points) - 1) % step else [])
        r = self.http.post(f"{API}/search/2/searchAlongRoute/{quote(what, safe='')}.json",
                           params={"key": self.key, "maxDetourTime": max_detour_s, "limit": limit,
                                   "openingHours": "nextSevenDays"},
                           json={"route": {"points": [{"lat": p["latitude"], "lon": p["longitude"]} for p in pts]}})
        r.raise_for_status()
        return [poi_of(x) for x in r.json().get("results", [])]

    def charging(self, cid: str) -> dict | None:
        """{free, total, max_kw} for an EV charging park (live), or None."""
        try:
            data = self._get("/search/2/chargingAvailability.json", chargingAvailability=cid)
        except Exception as e:
            log.info("charging availability failed: %s", e)
            return None
        free = total = 0
        kw = 0.0
        for c in data.get("connectors", []):
            total += int(c.get("total") or 0)
            free += int(((c.get("availability") or {}).get("current") or {}).get("available") or 0)
            for lvl in (c.get("availability") or {}).get("perPowerLevel", []):
                kw = max(kw, float(lvl.get("powerKW") or 0))
        return {"free": free, "total": total, "max_kw": kw} if total else None

    def matrix(self, origin: tuple[float, float], dests: list[tuple[float, float]]) -> list[dict | None]:
        """Live-traffic drive from origin to each destination: [{seconds, meters, delay_s} | None]."""
        if not dests:
            return []
        r = self.http.post(f"{API}/routing/matrix/2", params={"key": self.key}, json={
            "origins": [{"point": {"latitude": origin[0], "longitude": origin[1]}}],
            "destinations": [{"point": {"latitude": a, "longitude": b}} for a, b in dests],
            "options": {"departAt": "now", "traffic": "live", "routeType": "fastest", "travelMode": "car"}})
        r.raise_for_status()
        out: list[dict | None] = [None] * len(dests)
        for cell in r.json().get("data", []):
            s = cell.get("routeSummary")
            if s and 0 <= cell.get("destinationIndex", -1) < len(dests):
                out[cell["destinationIndex"]] = {"seconds": s["travelTimeInSeconds"], "meters": s["lengthInMeters"],
                                                 "delay_s": s.get("trafficDelayInSeconds", 0)}
        return out

    def road_point(self, road: str, lat: float, lon: float) -> dict | None:
        """The nearest stretch of a named road ('I-55', 'Dodge Street'): {lat, lon, name, town}."""
        data = self._get(f"/search/2/search/{quote(road, safe='')}.json", lat=lat, lon=lon, limit=1, idxSet="Str",
                         radius=80000, countrySet="US")
        res = data.get("results") or []
        if not res:
            return None
        a = res[0].get("address", {})
        return {"lat": res[0]["position"]["lat"], "lon": res[0]["position"]["lon"],
                "name": re.sub(r"\s+(East|West|North|South)$", "", a.get("streetName") or road),
                "town": a.get("municipality", "")}

    def flow(self, lat: float, lon: float, imperial: bool) -> dict | None:
        """Traffic speed on the road at a point: {current, free, closed, unit}."""
        data = self._get("/traffic/services/4/flowSegmentData/absolute/10/json", point=f"{lat},{lon}",
                         unit="MPH" if imperial else "KMPH")
        f = data.get("flowSegmentData")
        if not f:
            return None
        return {"current": f.get("currentSpeed"), "free": f.get("freeFlowSpeed"), "closed": bool(f.get("roadClosure")),
                "unit": "mph" if imperial else "km/h"}

    def incidents(self, lat: float, lon: float, radius_km: float = 25) -> list[dict]:
        """Incidents in a box around a point, worst first:
        [{kind, road, where, delay_s, magnitude, lat, lon, dist_m}]."""
        r_km = min(radius_km, MAX_BBOX_KM / 2)
        dlat = r_km / 111.0
        dlon = r_km / (111.0 * max(0.2, math.cos(math.radians(lat))))
        fields = ("{incidents{type,geometry{type,coordinates},properties{iconCategory,magnitudeOfDelay,"
                  "events{description},from,to,roadNumbers,delay,length}}}")
        data = self._get("/traffic/services/5/incidentDetails", bbox=f"{lon-dlon},{lat-dlat},{lon+dlon},{lat+dlat}",
                         fields=fields, language="en-US", timeValidityFilter="present")
        out = []
        for inc in data.get("incidents", []):
            p = inc.get("properties", {})
            coords = (inc.get("geometry") or {}).get("coordinates") or []
            first = coords[0] if coords and isinstance(coords[0], list) else coords
            if not (isinstance(first, list) and len(first) >= 2):
                continue
            ilon, ilat = float(first[0]), float(first[1])
            events = [e.get("description", "") for e in p.get("events", []) if e.get("description")]
            road = (p.get("roadNumbers") or [""])[0]
            out.append({"kind": INCIDENT_KINDS.get(p.get("iconCategory"), "incident"),
                        "what": ", ".join(dict.fromkeys(events)) or INCIDENT_KINDS.get(p.get("iconCategory"), "incident"),
                        "road": road, "from": p.get("from") or "", "to": p.get("to") or "",
                        "delay_s": int(p.get("delay") or 0), "magnitude": int(p.get("magnitudeOfDelay") or 0),
                        "lat": ilat, "lon": ilon,
                        "dist_m": _meters({"latitude": lat, "longitude": lon}, {"latitude": ilat, "longitude": ilon})})
        out.sort(key=lambda i: (-(i["magnitude"] or 0) - (2 if i["kind"] == "road closure" else 0), i["dist_m"]))
        return out

    def route_points(self, a: tuple[float, float], b: tuple[float, float]) -> list[dict]:
        data = self._get(f"/routing/1/calculateRoute/{a[0]},{a[1]}:{b[0]},{b[1]}/json", traffic="true",
                         travelMode="car")
        return [p for leg in data["routes"][0]["legs"] for p in leg.get("points", [])]

    def tile(self, kind: str, z: int, x: int, y: int, dark: bool) -> bytes | None:
        """A 256-px map tile ('base' or 'traffic'), cached in memory."""
        k = (kind, z, x, y, dark)
        with self._tile_lock:
            if k in self._tiles:
                self._tiles.move_to_end(k)
                return self._tiles[k]
        if kind == "base":
            path = f"/map/1/tile/basic/{'night' if dark else 'main'}/{z}/{x}/{y}.png"
        else:
            path = f"/traffic/map/4/tile/flow/{'relative0-dark' if dark else 'relative0'}/{z}/{x}/{y}.png"
        try:
            r = self.http.get(API + path, params={"key": self.key})
            r.raise_for_status()
            data = r.content
        except Exception as e:
            log.info("map tile %s failed: %s", kind, e)
            return None
        with self._tile_lock:
            self._tiles[k] = data
            while len(self._tiles) > 1500:          # ~25 MB; the phone's route map pulls z 11-18 tiles
                self._tiles.popitem(last=False)
        return data


INCIDENT_KINDS = {1: "accident", 2: "fog", 3: "dangerous conditions", 4: "rain", 5: "ice", 6: "traffic jam",
                  7: "lane closed", 8: "road closure", 9: "road works", 10: "wind", 11: "flooding",
                  14: "broken-down vehicle"}


def poi_of(x: dict) -> dict:
    """A TomTom search result -> {name, address, town, lat, lon, dist_m, phone, hours, charging_id}."""
    poi, a = x.get("poi", {}), x.get("address", {})
    street = a.get("streetNameAndNumber") or a.get("streetName") or ""
    return {"name": poi.get("name") or a.get("freeformAddress", "?"),
            "address": ", ".join(v for v in (street, a.get("municipality")) if v) or a.get("freeformAddress", ""),
            "town": a.get("municipality", ""),
            "lat": x["position"]["lat"], "lon": x["position"]["lon"],
            "dist_m": x.get("dist"), "detour_s": x.get("detourTime"),
            "phone": poi.get("phone", ""),
            "hours": open_text(poi.get("openingHours")),
            "charging_id": ((x.get("dataSources") or {}).get("chargingAvailability") or {}).get("id")}


def _dt(p: dict) -> datetime:
    return datetime(*map(int, p["date"].split("-")), p.get("hour", 0), p.get("minute", 0))


def open_text(hours: dict | None, now: datetime | None = None) -> str:
    """TomTom openingHours (nextSevenDays) -> 'open 24 hours' / 'open until 9 PM' /
    'closed, opens at 6 AM' / ''."""
    if not hours or not hours.get("timeRanges"):
        return ""
    now = now or datetime.now()
    nxt = None
    for tr in hours["timeRanges"]:
        try:
            a, b = _dt(tr["startTime"]), _dt(tr["endTime"])
        except (KeyError, ValueError, TypeError):
            continue
        if a <= now < b:
            if b - now >= timedelta(days=5):
                return "open 24 hours"
            day = "" if b.date() == now.date() else (" tomorrow" if b.date() == now.date() + timedelta(days=1)
                                                    else f" {b:%A}")
            return f"open until {_hm(b)}{day}"
        if a > now and (nxt is None or a < nxt):
            nxt = a
    if nxt is None:
        return "closed"
    day = "" if nxt.date() == now.date() else (" tomorrow" if nxt.date() == now.date() + timedelta(days=1)
                                               else f" {nxt:%A}")
    return f"closed, opens{day} at {_hm(nxt)}"


def _hm(t: datetime) -> str:
    """'9 PM' / '9:30 PM' (no ':00', easier to say)"""
    s = clock(t)
    return s.replace(":00", "")


def _caption(what: str, label: str) -> str:
    """'gas station', 'near the user' -> 'Gas station near you' (the map's title)"""
    what = what.strip()
    return f"{what[:1].upper()}{what[1:]} {label.replace('the user', 'you')}".strip()


# ---------------------------------------------------------------- map pictures
def _px(lat: float, lon: float, z: int) -> tuple[float, float]:
    """Web Mercator world pixel at zoom z (256-px tiles)."""
    n = 256 * (2 ** z)
    s = math.sin(math.radians(max(-85.0, min(85.0, lat))))
    return (lon + 180) / 360 * n, (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n


class MapStore:
    """Maps the tools asked for: a spec now, drawn into a PNG when the HUD / phone fetches it."""

    def __init__(self):
        self.specs: OrderedDict[str, dict] = OrderedDict()
        self.pngs: OrderedDict[tuple, bytes] = OrderedDict()
        self.tt: TomTom | None = None
        self._lock = threading.Lock()
        self.listeners: list = []       # called with each new map {id, caption} (the HUD)

    def add(self, markers: list[dict], caption: str, traffic: bool = True, zoom: int | None = None) -> dict:
        mid = secrets.token_urlsafe(9)
        spec = {"id": mid, "markers": markers, "caption": caption, "traffic": traffic, "zoom": zoom,
                "created": time.time()}
        with self._lock:
            self.specs[mid] = spec
            while len(self.specs) > 30:
                self.specs.popitem(last=False)
        for fn in list(self.listeners):
            try:
                fn({"id": mid, "caption": caption})
            except Exception:
                log.exception("map listener failed")
        return spec

    def png(self, mid: str, width: int = 640, height: int = 400, dark: bool = True) -> bytes | None:
        if mid.startswith("radar-"):          # tools/radar.py: drawn fresh each time
            from .radar import RADARS

            return RADARS.image(mid, width, height, dark, fmt="PNG")
        width, height = max(200, min(1280, width)), max(150, min(1280, height))
        key = (mid, width, height, dark)
        with self._lock:
            spec = self.specs.get(mid)
            if spec is None:
                return None
            if key in self.pngs:
                return self.pngs[key]
        data = render(spec, self.tt, width, height, dark)
        with self._lock:
            self.pngs[key] = data
            while len(self.pngs) > 40:
                self.pngs.popitem(last=False)
        return data


MAPS = MapStore()

MARK_COLORS = {"you": (40, 140, 255), "dest": (235, 60, 60), "place": (255, 160, 30), "incident": (230, 40, 40)}


def fit_zoom(markers: list[dict], width: int, height: int, pad: int = 50, zmax: int = 16) -> int:
    if len(markers) < 2:
        return 14
    for z in range(zmax, 3, -1):
        xs, ys = zip(*(_px(m["lat"], m["lon"], z) for m in markers))
        if max(xs) - min(xs) <= width - 2 * pad and max(ys) - min(ys) <= height - 2 * pad:
            return z
    return 4


def render(spec: dict, tt: TomTom | None, width: int, height: int, dark: bool) -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    marks = spec["markers"]
    z = spec.get("zoom") or fit_zoom(marks, width, height)
    pts = [_px(m["lat"], m["lon"], z) for m in marks]
    cx = (min(p[0] for p in pts) + max(p[0] for p in pts)) / 2
    cy = (min(p[1] for p in pts) + max(p[1] for p in pts)) / 2
    x0, y0 = cx - width / 2, cy - height / 2
    img = Image.new("RGBA", (width, height), (20, 24, 30, 255) if dark else (235, 235, 230, 255))
    tiles = [(tx, ty) for tx in range(int(x0 // 256), int((x0 + width) // 256) + 1)
             for ty in range(int(y0 // 256), int((y0 + height) // 256) + 1)]
    n = 2 ** z
    kinds = ["base"] + (["traffic"] if spec.get("traffic") else [])
    if tt is not None:
        with ThreadPoolExecutor(8) as ex:
            got = list(ex.map(lambda a: (a, tt.tile(a[0], z, a[1] % n, a[2], dark) if 0 <= a[2] < n else None),
                              [(k, tx, ty) for k in kinds for tx, ty in tiles]))
        for (k, tx, ty), data in got:          # base tiles first, traffic on top
            if not data:
                continue
            try:
                t = Image.open(io.BytesIO(data)).convert("RGBA")
            except Exception:
                continue
            img.alpha_composite(t, (int(tx * 256 - x0), int(ty * 256 - y0)))
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("segoeuib.ttf", 13)
        small = ImageFont.truetype("segoeui.ttf", 11)
    except OSError:
        font = small = ImageFont.load_default()
    for m, (px, py) in sorted(zip(marks, pts), key=lambda a: a[0]["kind"] == "you"):   # "you" on top
        x, y = px - x0, py - y0
        col = MARK_COLORS.get(m["kind"], (255, 160, 30))
        if m["kind"] == "you":
            d.ellipse((x - 11, y - 11, x + 11, y + 11), fill=(40, 140, 255, 70))
            d.ellipse((x - 7, y - 7, x + 7, y + 7), fill=col, outline=(255, 255, 255), width=2)
            continue
        r = 10 if m.get("label") else 7
        if m["kind"] == "incident":
            d.polygon([(x, y - 10), (x - 9, y + 7), (x + 9, y + 7)], fill=col, outline=(255, 255, 255))
            d.text((x, y + 1), "!", fill=(255, 255, 255), font=font, anchor="mm")
            continue
        d.ellipse((x - r, y - r, x + r, y + r), fill=col, outline=(255, 255, 255), width=2)
        if m.get("label"):
            d.text((x, y), str(m["label"])[:2], fill=(255, 255, 255), font=font, anchor="mm")
        if m.get("name"):
            d.text((x + r + 4, y), m["name"][:28], fill=(255, 255, 255) if dark else (20, 20, 20), font=small,
                   anchor="lm", stroke_width=2, stroke_fill=(0, 0, 0) if dark else (255, 255, 255))
    d.text((width - 6, height - 4), "© TomTom", fill=(200, 200, 200) if dark else (60, 60, 60), font=small,
           anchor="rd", stroke_width=2, stroke_fill=(0, 0, 0) if dark else (255, 255, 255))
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "PNG", optimize=True)
    return buf.getvalue()


# ---------------------------------------------------------------- the tools
ORDINALS = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4,
            "fifth": 5, "5th": 5, "last": -1}
NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5}      # "number two", "two"
ON_THE_WAY = re.compile(r"\b(on the way|along the (?:way|route)|on my (?:way|route)|en route|ahead)\b", re.I)
EV = re.compile(r"\b(ev|electric|charg\w*|supercharger|tesla)\b", re.I)


class Explorer:
    def __init__(self, reg: ToolRegistry, eta: Eta, trips: TripMonitor | None, tt: TomTom, maps: MapStore = MAPS):
        self.reg, self.eta, self.trips, self.tt, self.maps = reg, eta, trips, tt, maps
        self.imperial = eta.imperial
        self.last_results: list[dict] = []     # for "take me to the second one"

    # ---- where from
    def _origin(self, near: str = "") -> tuple[tuple[float, float] | None, str, bool]:
        """(lat, lon), a label, and whether it's the user's live position."""
        pos = self.eta.current()
        here = (pos["lat"], pos["lon"]) if pos else None
        near = (near or "").strip()
        if near and near.lower() not in ("me", "here", "my location", "current location", "where i am"):
            g = self.eta.router.geocode(self.eta._place(near), near=here)
            if g:
                label = near if self.eta._place(near) != near else g["name"]
                return (g["lat"], g["lon"]), f"near {label}", False
            return None, f"couldn't find {near!r}", False
        if here:
            place = self.eta.place_at(pos)
            return here, (f"near {place}" if place else "near the user"), True
        home = self.eta.places.get("home")
        if home:
            g = self.eta.router.geocode(home)
            if g:
                return (g["lat"], g["lon"]), "near home", False
        return None, "NO POSITION", False

    def _set_turn(self, **kw) -> None:
        for k, v in kw.items():
            setattr(self.reg, f"turn_{k}", v)

    def _map(self, markers: list[dict], caption: str, traffic: bool = True, zoom: int | None = None) -> dict:
        spec = self.maps.add(markers, caption, traffic, zoom)
        self._set_turn(map={"id": spec["id"], "caption": caption})
        return spec

    # ---- find_nearby
    def find_nearby(self, what: str, near: str = "", on_route: bool = False, count: int = 3) -> str:
        what = (what or "").strip()
        if not what:
            return "Error: say what to look for (e.g. 'gas station', 'coffee', 'Walmart', 'EV charger')."
        if re.search(r"\b(gas|fuel|diesel)\s+price|cheapest\s+gas|price of gas", what, re.I):
            return ("NOT AVAILABLE: fuel prices aren't included with this TomTom key. Offer the nearest gas "
                    "stations instead (find_nearby 'gas station').")
        if re.search(r"\bparking\b.*\b(free|available|spots?|spaces?)\b", what, re.I):
            return ("NOT AVAILABLE: live parking availability isn't included with this TomTom key. You can still "
                    "find parking lots and garages (find_nearby 'parking').")
        count = max(1, min(5, int(count or 3)))
        query = "electric vehicle station" if EV.search(what) and not re.search(r"\btesla\b", what, re.I) else what
        trip = self.trips.trip if self.trips else None
        along = bool(on_route or ON_THE_WAY.search(what))
        query = ON_THE_WAY.sub("", query).strip() or query
        origin, label, live = self._origin(near)
        if origin is None:
            return (f"Couldn't search: {label}. " if label != "NO POSITION" else
                    "NO POSITION: no GPS fix from the phone and no home address set. Ask where to search near.")
        try:
            if along and trip and live:
                pts = self.tt.route_points(origin, (trip["lat"], trip["lon"]))
                res = self.tt.along_route(query, pts, limit=count + 2)
                label = f"along the way to {trip['name']}"
            else:
                if along and not trip:
                    label += " (no trip is being watched, so nearest instead of along a route)"
                res = self.tt.search(query, *origin, limit=8)
            res = [r for r in res if r["name"]][: max(count + 3, 5)]
            if not res:
                return f"Nothing found for {what!r} {label}. Try a different name or a wider area."
            drives = self.tt.matrix(origin, [(r["lat"], r["lon"]) for r in res])
        except Exception as e:
            log.warning("find_nearby failed: %s", e)
            return f"Error: the map service didn't answer ({type(e).__name__}). Tell the user to try again."
        for r, dr in zip(res, drives):
            r["drive_s"] = dr["seconds"] if dr else None
            r["meters"] = dr["meters"] if dr else r.get("dist_m")
        if not (along and trip):
            res.sort(key=lambda r: r["drive_s"] if r["drive_s"] is not None else 1e9)
        res = res[:count]
        if query == "electric vehicle station":
            for r in res:
                if r.get("charging_id"):
                    r["charging"] = self.tt.charging(r["charging_id"])
        self.last_results = res
        lines = []
        for n, r in enumerate(res, 1):
            bits = [f"{n}. {r['name']}, {r['address']}"]
            if r.get("drive_s") is not None:
                bits.append(f"{duration_text(r['drive_s'])} drive ({distance_text(r['meters'] or 0, self.imperial)})")
            if r.get("detour_s") is not None and along and trip:
                bits.append(f"a {duration_text(r['detour_s'])} detour")
            if r.get("hours"):
                bits.append(r["hours"])
            else:
                bits.append("hours not listed (don't say whether it's open)")
            c = r.get("charging")
            if c:
                bits.append(f"{c['free']} of {c['total']} plugs free" + (f", up to {round(c['max_kw'])} kW"
                                                                          if c["max_kw"] else ""))
            lines.append("; ".join(bits))
        markers = ([{"lat": origin[0], "lon": origin[1], "kind": "you"}] if live else []) + [
            {"lat": r["lat"], "lon": r["lon"], "kind": "place", "label": str(n), "name": r["name"]}
            for n, r in enumerate(res, 1)]
        self._map(markers, _caption(what, label))
        self._set_turn(places=[{"n": n, "name": r["name"], "address": r["address"], "lat": r["lat"], "lon": r["lon"],
                                "drive_minutes": round(r["drive_s"] / 60) if r.get("drive_s") is not None else None,
                                "hours": r.get("hours", ""), "phone": r.get("phone", "")}
                               for n, r in enumerate(res, 1)])
        return (f"{what} {label}, quickest first:\n" + "\n".join(lines) +
                "\nA map is on screen. Say the best one or two briefly (name, minutes away, open or not); "
                "don't read addresses unless asked. The user can say 'take me to the first one'.")

    # ---- traffic_report
    def traffic_report(self, road: str = "", area: str = "") -> str:
        origin, label, live = self._origin(area)
        if origin is None:
            return (f"Couldn't check: {label}." if label != "NO POSITION" else
                    "NO POSITION: no GPS fix and no home address. Ask which road or town.")
        road = (road or "").strip()
        out, markers = [], ([{"lat": origin[0], "lon": origin[1], "kind": "you"}] if live else [])
        try:
            focus = origin
            if road:
                rp = self.tt.road_point(road, *origin)
                if rp is None:
                    return f"Couldn't find a road called {road!r} near there."
                focus = (rp["lat"], rp["lon"])
                f = self.tt.flow(*focus, self.imperial)
                where = rp["name"] + (f" near {rp['town']}" if rp["town"] else "")
                if f and f["closed"]:
                    out.append(f"{where}: CLOSED at the nearest point.")
                elif f and f["free"]:
                    ratio = (f["current"] or 0) / f["free"]
                    state = ("flowing normally" if ratio >= 0.85 else "a little slow" if ratio >= 0.6
                             else "slow" if ratio >= 0.35 else "stop-and-go")
                    out.append(f"{where}: {state}, about {f['current']} {f['unit']} (normally {f['free']}).")
            elif live:
                f = self.tt.flow(*origin, self.imperial)
                if f and f["free"]:
                    out.append(f"The road the user is on: about {f['current']} {f['unit']} "
                               f"(normally {f['free']}){' — CLOSED' if f['closed'] else ''}.")
            incs = self.tt.incidents(*focus, radius_km=15 if road else 25)
        except Exception as e:
            log.warning("traffic_report failed: %s", e)
            return f"Error: the traffic service didn't answer ({type(e).__name__}). Tell the user to try again."
        if road:
            key = re.sub(r"[^a-z0-9]", "", road.lower().replace("interstate", "i"))
            # incidents on that road (by road number or street name), within ~25 miles of where it was found
            incs = [i for i in incs if key and i["dist_m"] < 40000 and
                    key in re.sub(r"[^a-z0-9]", "", f"{i['road']}|{i['from']}|{i['to']}".lower())]
        serious = [i for i in incs if i["magnitude"] >= 2 or i["kind"] in ("accident", "road closure")]
        shown = (serious or incs)[:4]
        for i in shown:
            on = i["road"] or i["from"]
            span = f" between {i['from']} and {i['to']}" if i["from"] and i["to"] and i["from"] != i["to"] else ""
            delay = f", about {duration_text(i['delay_s'])} delay" if i["delay_s"] >= 60 else ""
            dist = f" ({distance_text(i['dist_m'], self.imperial)} away)" if live and not road else ""
            out.append(f"{i['what'].capitalize()} on {on}{span}{delay}{dist}." if on else
                       f"{i['what'].capitalize()}{dist}.")
            markers.append({"lat": i["lat"], "lon": i["lon"], "kind": "incident"})
        if not incs:
            out.append("No accidents, closures or jams reported " + (f"on {road}." if road else f"{label}."))
        elif len(incs) > len(shown):
            more = len(incs) - len(shown)
            out.append(f"({more} more minor {'one' if more == 1 else 'ones'} not listed.)")
        if not markers:
            markers = [{"lat": focus[0], "lon": focus[1], "kind": "dest"}]
        self._map(markers + ([{"lat": focus[0], "lon": focus[1], "kind": "place"}] if road else []),
                  _caption("Traffic", ('on ' + road) if road else label), zoom=12 if len(markers) < 2 else None)
        return " ".join(out) + " A traffic map is on screen. Summarize in one or two short sentences."

    # ---- compare_travel_times
    def compare_travel_times(self, destinations, start: str = "") -> str:
        if isinstance(destinations, str):
            destinations = [d for d in re.split(r",|\bor\b|\band\b|\bvs\.?\b|\bversus\b", destinations) if d.strip()]
        destinations = [d.strip() for d in (destinations or []) if str(d).strip()][:6]
        if len(destinations) < 2:
            return "Error: give two or more places to compare."
        origin, label, live = self._origin(start)
        if origin is None:
            return "NO POSITION: no GPS fix and no home address. Ask where they're starting from."
        try:
            found = [(d, self.eta.router.geocode(self.eta._place(d), near=origin)) for d in destinations]
            missing = [d for d, g in found if not g]
            found = [(d, g) for d, g in found if g]
            drives = self.tt.matrix(origin, [(g["lat"], g["lon"]) for _, g in found])
        except Exception as e:
            log.warning("compare_travel_times failed: %s", e)
            return f"Error: the routing service didn't answer ({type(e).__name__})."
        rows = sorted(((d, g, dr) for (d, g), dr in zip(found, drives) if dr), key=lambda x: x[2]["seconds"])
        if not rows:
            return "Couldn't route to any of those."
        now = datetime.now()
        lines = [f"{d if self.eta._place(d) != d else g['name']}: {duration_text(dr['seconds'])}, "
                 f"{distance_text(dr['meters'], self.imperial)}, arriving around "
                 f"{clock(now + timedelta(seconds=dr['seconds']))}"
                 + (f" (includes {duration_text(dr['delay_s'])} of traffic)" if dr["delay_s"] >= 120 else "")
                 for d, g, dr in rows]
        if missing:
            lines.append("Not found: " + ", ".join(missing))
        self._map(([{"lat": origin[0], "lon": origin[1], "kind": "you"}] if live else []) +
                  [{"lat": g["lat"], "lon": g["lon"], "kind": "place", "label": str(n), "name": g["name"]}
                   for n, (d, g, dr) in enumerate(rows, 1)], _caption("Drive times", label))
        return (f"Drive times {'from ' + start if start else label} with live traffic, quickest first:\n" +
                "\n".join(lines) + "\nSay which is quicker and by how much, in one sentence.")

    # ---- show_map
    def show_map(self, place: str = "", traffic: bool = True) -> str:
        place = (place or "").strip()
        pos = self.eta.current()
        markers = [{"lat": pos["lat"], "lon": pos["lon"], "kind": "you"}] if pos else []
        caption = "Your location"
        trip = self.trips.trip if self.trips else None
        if place.lower() in ("route", "my route", "the route", "trip", "my trip") and trip:
            place = ""
            markers.append({"lat": trip["lat"], "lon": trip["lon"], "kind": "dest", "name": trip["name"]})
            caption = f"Route to {trip['name']}"
        elif place:
            try:
                g = self.eta.router.geocode(self.eta._place(place), near=(pos["lat"], pos["lon"]) if pos else None)
            except Exception as e:
                return f"Error: the map service didn't answer ({type(e).__name__})."
            if not g:
                return f"Couldn't find {place!r} on the map."
            name = place if self.eta._place(place) != place else g["name"]
            markers = [{"lat": g["lat"], "lon": g["lon"], "kind": "dest", "name": name}]
            caption = name
        elif not markers:
            home = self.eta.places.get("home")
            g = self.eta.router.geocode(home) if home else None
            if not g:
                return "NO POSITION: no GPS fix and no home address; ask what place to show."
            markers, caption = [{"lat": g["lat"], "lon": g["lon"], "kind": "dest", "name": "Home"}], "Home"
        self._map(markers, caption + (" — live traffic" if traffic else ""), traffic=traffic,
                  zoom=13 if len(markers) == 1 else None)
        where = "on the car screen and the HUD" if getattr(self.reg, "remote", False) else "on the HUD"
        return f"Map of {caption.lower() if caption.startswith('Your') else caption} is showing {where}" + (
            " with live traffic (green flowing, orange slow, red jammed)." if traffic else ".") + " Say so briefly."

    # ---- navigate_to
    def navigate_to(self, destination: str) -> str:
        dest = (destination or "").strip()
        pick = self._pick(dest)
        try:
            if pick is None:
                pos = self.eta.current()
                g = self.eta.router.geocode(self.eta._place(dest), near=(pos["lat"], pos["lon"]) if pos else None)
                if not g:
                    return (f"NOT FOUND: the map has nothing matching {dest!r} (don't guess another place). Say so "
                            "and ask for its street address or the town it's in.")
                pick = {"name": dest if self.eta._place(dest) != dest else g["name"],
                        "address": "", "lat": g["lat"], "lon": g["lon"]}
                if not pick["address"]:
                    try:
                        pick["address"] = self.eta.router.reverse(g["lat"], g["lon"])
                    except Exception:
                        pass
        except Exception as e:
            return f"Error: the map service didn't answer ({type(e).__name__})."
        if not getattr(self.reg, "remote", False):
            return ("NOT DONE: navigation starts on the phone, so it only works when asked from the car app. "
                    f"Found {pick['name']}; offer the drive time (get_eta) or a map (show_map) instead.")
        self._set_turn(navigate={"name": pick["name"], "address": pick.get("address", ""),
                                 "lat": pick["lat"], "lon": pick["lon"]})
        ended = ""
        old = self.trips.trip if self.trips else None
        if old and _meters({"latitude": old["lat"], "longitude": old["lon"]},
                           {"latitude": pick["lat"], "longitude": pick["lon"]}) > TripMonitor.ARRIVED_M:
            self.trips.end_trip()            # heading somewhere else now: the old trip is over
            ended = f" (The trip to {old['name']} that was being watched has ended.)"
        far = far_note(self.eta.current(), pick, self.imperial) if self.eta._place(dest) == dest else ""
        if far:
            ended += f" That's far: say where it is{far}, in case the map search picked the wrong place."
        return (f"Navigation to {pick['name']} is starting on the phone.{ended} Confirm in a few words "
                f"naming that place (e.g. 'Taking you to {pick['name'].split(',')[0]}.'). Then you may ASK whether to watch traffic on the way; only call watch_trip if they say yes, and never say it's set up before that.")

    def _pick(self, dest: str) -> dict | None:
        """'the second one' / '2' / 'the Shell' -> one of the last find_nearby results."""
        if not self.last_results:
            return None
        low = dest.lower()
        m = re.search(r"\b(\d)\b", low)
        idx = int(m.group(1)) if m else next((v for k, v in ORDINALS.items() if re.search(rf"\b{k}\b", low)), None)
        if idx is None:
            n = re.fullmatch(r"(?:the\s+)?(?:number\s+|#\s*)?(one|two|three|four|five)", low.strip(" ."))
            idx = NUMBERS[n.group(1)] if n else None
        if idx is not None:
            if idx == -1:
                return self.last_results[-1]
            if 1 <= idx <= len(self.last_results):
                return self.last_results[idx - 1]
        if low in ("it", "there", "that", "that one", "this one", "that place"):
            return self.last_results[0]
        bare = re.sub(r"^(?:the|that|this|a)\s+", "", low).strip(" .")
        for r in self.last_results:
            if bare and (bare in r["name"].lower() or r["name"].lower() in bare):
                return r
        return None


def register(reg: ToolRegistry, eta: Eta, trips: TripMonitor | None) -> Explorer | None:
    if not eta.router.traffic:
        return None
    tt = TomTom(eta.router)
    MAPS.tt = tt
    ex = Explorer(reg, eta, trips, tt)
    reg.explorer = ex
    reg.add("find_nearby",
            "Find places near the user (or near a town/address): gas stations, coffee, restaurants, a store "
            "by name (Walmart, Speedway), hotels, rest areas, hospitals, EV chargers (with free plugs). Ranked "
            "by live drive time, with opening hours; shows a map. on_route=true (or 'on the way') searches "
            "along the trip being watched. Fuel prices and parking availability aren't available.",
            params({"what": {"type": "string"},
                    "near": {"type": "string", "description": "a town, address or saved place; empty = the user"},
                    "on_route": {"type": "boolean"},
                    "count": {"type": "integer", "description": "how many (1-5, default 3)"}}, ["what"]),
            ex.find_nearby)
    reg.add("traffic_report",
            "Live traffic on a road ('how's traffic on I-55?', 'is Dodge Street backed up?') or in an area "
            "('any accidents downtown?', 'how's traffic?'): speed vs normal, accidents, closures, road "
            "works. Shows a traffic map. For the user's own trip use trip_status / get_eta.",
            params({"road": {"type": "string", "description": "e.g. 'I-55', 'Dodge Street'; empty for an area"},
                    "area": {"type": "string", "description": "a town or place; empty = around the user"}}),
            ex.traffic_report)
    reg.add("compare_travel_times",
            "Compare driving times with live traffic to two or more places ('which is quicker, Costco or "
            "Walmart?', 'how far are the airport and downtown?'). Starts from the user, or `start`.",
            params({"destinations": {"type": "array", "items": {"type": "string"}},
                    "start": {"type": "string"}}, ["destinations"]),
            ex.compare_travel_times)
    reg.add("show_map",
            "Show a map with live traffic on the HUD and the car screen: around the user (empty place), a "
            "place or address, or 'route' for the trip being watched. Not for weather: use show_radar.",
            params({"place": {"type": "string"}, "traffic": {"type": "boolean"}}), ex.show_map)
    reg.add("navigate_to",
            "Start turn-by-turn navigation on the phone (car app only): an address, a place, a saved place, or "
            "one of the find_nearby results ('take me to the second one', 'navigate there').",
            params({"destination": {"type": "string"}}, ["destination"]), ex.navigate_to)
    from . import radar

    radar.register(reg, eta, trips, tt, MAPS)
    return ex
