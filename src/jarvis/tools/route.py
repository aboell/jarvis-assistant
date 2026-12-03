"""Driving time (ETA) from where the user is now.

The phone app sends its GPS fix with each question (POST /v1/ask "location"); web/remote.py
stores it on the registry as `reg.position` for that turn. At the desk there is no fix, so the
trip starts from the saved "home" place.

Routing service (config [remote.route]; older configs: [route]):
* TomTom (traffic-aware; free key, 2,500 requests a day) when `tomtom_key` is set
* otherwise OSRM's public server + OpenStreetMap Nominatim: free, no key, but NO traffic

Only the trip's start and destination go to the routing service; nothing else about the user.
"""

from __future__ import annotations

import json
import logging
import math
import re
import threading
import time
from datetime import datetime, timedelta
from urllib.parse import quote

import httpx

from ..config import PROJECT_ROOT
from . import ToolRegistry, params
from ..persona import name as _name

log = logging.getLogger(__name__)

USER_AGENT = "JarvisLocalAssistant/0.1 (personal desktop assistant)"
POSITION_MAX_AGE = 15 * 60          # a car fix older than this isn't "where the user is now"
LATLON_RX = re.compile(r"^\s*(-?\d{1,2}(?:\.\d+)?)\s*,\s*(-?\d{1,3}(?:\.\d+)?)\s*$")

# ---------------------------------------------------------------- does a map result match what was asked?
# A map search always answers with something: "the Corner Cup in Riverton Illinois", which it doesn't know,
# came back as a gym in another town. A result is only used when its name (or street, or kind of place)
# matches the words that were asked for.
STATES = {
    "AL": "alabama", "AK": "alaska", "AZ": "arizona", "AR": "arkansas", "CA": "california", "CO": "colorado",
    "CT": "connecticut", "DE": "delaware", "FL": "florida", "GA": "georgia", "HI": "hawaii", "ID": "idaho",
    "IL": "illinois", "IN": "indiana", "IA": "iowa", "KS": "kansas", "KY": "kentucky", "LA": "louisiana",
    "ME": "maine", "MD": "maryland", "MA": "massachusetts", "MI": "michigan", "MN": "minnesota",
    "MS": "mississippi", "MO": "missouri", "MT": "montana", "NE": "nebraska", "NV": "nevada",
    "NH": "new hampshire", "NJ": "new jersey", "NM": "new mexico", "NY": "new york", "NC": "north carolina",
    "ND": "north dakota", "OH": "ohio", "OK": "oklahoma", "OR": "oregon", "PA": "pennsylvania",
    "RI": "rhode island", "SC": "south carolina", "SD": "south dakota", "TN": "tennessee", "TX": "texas",
    "UT": "utah", "VT": "vermont", "VA": "virginia", "WA": "washington", "WV": "west virginia",
    "WI": "wisconsin", "WY": "wyoming", "DC": "district of columbia",
}
# a state at the end of what was said: ", Illinois" / " IL" / " IL 62701". Names in any case; two-letter codes
# only in capitals, so "near me" or "drop in" isn't Maine or Indiana.
_STATE_END = re.compile(r"(?:,\s*|\s+)((?i:" + "|".join(sorted(STATES.values(), key=len, reverse=True)) + r")|"
                        + "|".join(STATES) + r")(?=\s*(?:\d{5}(?:-\d{4})?)?\s*$)")
_FILLER = {"the", "a", "an", "of", "at", "to", "in", "near", "on", "and", "please", "now", "my", "our",
           "apt", "apartment", "unit", "suite", "ste", "usa", "us"}
_ABBREV = {"st": "street", "ave": "avenue", "av": "avenue", "rd": "road", "dr": "drive", "blvd": "boulevard",
           "ln": "lane", "ct": "court", "hwy": "highway", "pkwy": "parkway", "pl": "place", "cir": "circle",
           "n": "north", "s": "south", "e": "east", "w": "west", "mt": "mount", "ft": "fort"}
_SAME = {"gas": "petrol", "fuel": "petrol", "coffee": "cafe", "store": "shop"}


def state_of(text: str) -> str:
    """'102 Main St, Springfield, NE 68031' -> 'NE'; '' when no state is named at the end."""
    m = _STATE_END.search(text or "")
    if not m:
        return ""
    s = m.group(1).lower()
    return s.upper() if len(s) == 2 else next(k for k, v in STATES.items() if v == s)


def state_code(text: str) -> str:
    """'Nebraska' / 'ne' / 'NE' -> 'NE'; '' for anything else."""
    t = (text or "").strip()
    if t.upper() in STATES:
        return t.upper()
    return next((k for k, v in STATES.items() if v == t.lower()), "")


def names_where(query: str) -> bool:
    """Does the request say where ('... in Riverton', 'Main St, Springfield', '..., IL')? If not, the default town
    and state apply."""
    q = query or ""
    return bool(state_of(q) or "," in q or re.search(r"\s(?:in|near|at)\s+\S", q, re.I))


def in_town(res: dict, town: str) -> bool:
    a = res.get("address") or {}
    have = set(_words(" ".join(a.get(k) or "" for k in ("municipality", "municipalitySubdivision", "freeformAddress"))))
    want = _words(town)
    return bool(want) and all(w in have for w in want)


def _words(text: str) -> list[str]:
    out = []
    text = re.sub(r"\b(\d{5})-\d{4}\b", r"\1", text or "")          # ZIP+4 -> ZIP (a house number stays)
    for w in re.findall(r"[a-z0-9]+", (text or "").lower().replace("'", "").replace("\u2019", "")):
        w = _ABBREV.get(w, w)
        w = _SAME.get(w, w)
        if w not in _FILLER:
            out.append(w[:-1] if len(w) > 4 and w.endswith("s") and not w.endswith("ss") else w)
    return out


def _hit(want: list[str], have: set[str]) -> float:
    """Share of the asked-for words found in the result (a word also counts as found inside a longer one); 0 unless
    enough are: every word of a one- or two-word name, two of three, three of four... ("Corner Cup" isn't
    Corner Grove Lane)."""
    if not want:
        return 0.0
    found = sum(1 for w in want if w in have or (len(w) >= 4 and any(w in h for h in have)))
    return found / len(want) if found >= len(want) - len(want) // 3 else 0.0


def match_score(query: str, res: dict) -> float:
    """0 (not what was asked) .. 1 for a TomTom search result. 'X in Town' needs the name to match X and the
    address to match Town; otherwise most of the words asked for must be in the name, address or kind of place."""
    addr, poi = res.get("address") or {}, res.get("poi") or {}
    name = poi.get("name") or ""
    kinds = " ".join(poi.get("categories") or []) + " " + " ".join(
        n.get("name", "") for c in poi.get("classifications") or [] for n in c.get("names") or [])
    street = " ".join(x for x in (addr.get("streetNumber"), addr.get("streetName")) if x)
    where = " ".join(x for x in (addr.get("municipality"), addr.get("municipalitySubdivision"),
                                 addr.get("countrySecondarySubdivision"), addr.get("postalCode")) if x)
    if res.get("type") == "Geography":
        name = name or addr.get("freeformAddress", "").split(",")[0]
    q = _STATE_END.sub("", query or "").strip(" ,")
    have_all = set(_words(" ".join((name, kinds, street, where, addr.get("freeformAddress", "")))))
    num = re.match(r"\s*(\d+)\s+(?:(?:n|s|e|w|north|south|east|west)\.?\s+)?([a-z0-9]+)", q, re.I)
    if num and num.group(1) not in have_all | set(_words(street)):
        num = None                           # not an address after all ("7 Brew", "66 Diner")
    if num and _words(num.group(2)) and _words(num.group(2))[0] not in set(_words(street + " " + name)):
        return 0.0                           # 1502 Oak Ave isn't 1502 Elm Ave
    whole = _hit(_words(q), have_all)
    parts = re.split(r"\s+(?:in|near|at)\s+", q, maxsplit=1, flags=re.I)
    if len(parts) == 2 and _words(parts[0]) and _words(parts[1]):
        what, town = _words(parts[0]), _words(parts[1])
        if _hit(town, set(_words(where + " " + addr.get("freeformAddress", "")))) >= 0.5:
            split = _hit(what, set(_words(" ".join((name, kinds, street)))))
            return max(split, whole if whole >= 0.75 else 0.0)
        return whole if whole >= 0.75 else 0.0
    return whole


def in_state(res: dict, state: str) -> bool:
    a = res.get("address") or {}
    have = {(a.get(k) or "").upper() for k in ("countrySubdivision", "countrySubdivisionCode", "countrySubdivisionName")}
    return state.upper() in have or STATES.get(state.upper(), "~").upper() in have


def best_match(query: str, results: list[dict], home_state: str = "") -> dict | None:
    """The first result (the search's own order: relevance, then nearness) that matches what was asked: in the
    state that was named, or, with no state named, in the home state when one there matches."""
    ok = [r for r in results if match_score(query, r) >= 0.5]
    named = state_of(query)
    if named:
        return next((r for r in ok if in_state(r, named)), None)
    if home_state:
        home = next((r for r in ok if in_state(r, home_state)), None)
        if home:
            return home
    return ok[0] if ok else None


# ---------------------------------------------------------------- the phone's position
def parse_location(raw) -> dict | None:
    """The app's "location" object -> {lat, lon, accuracy_m, speed_mps, heading_deg, age_s, at}
    (at = when the fix was taken, epoch seconds), or None if it's missing or nonsense."""
    if not isinstance(raw, dict):
        return None

    def num(k):
        v = raw.get(k)
        try:
            f = float(v)
        except (TypeError, ValueError):
            return None
        return f if math.isfinite(f) else None

    lat, lon = num("lat") if num("lat") is not None else num("latitude"), \
        num("lon") if num("lon") is not None else (num("lng") if num("lng") is not None else num("longitude"))
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
        return None
    age = num("age_s")
    age = max(0.0, age) if age is not None else 0.0
    return {"lat": round(lat, 6), "lon": round(lon, 6), "accuracy_m": num("accuracy_m"),
            "speed_mps": num("speed_mps"), "heading_deg": num("heading_deg"), "age_s": age,
            "at": time.time() - age}


def compass(deg: float | None) -> str:
    if deg is None:
        return ""
    names = ["north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest"]
    return names[int(((deg % 360) + 22.5) // 45) % 8]


def speed_text(mps: float | None, imperial: bool) -> str:
    if mps is None:
        return ""
    return f"{round(mps * 2.23694)} mph" if imperial else f"{round(mps * 3.6)} km/h"


def motion_text(pos: dict, in_car: bool, imperial: bool) -> str:
    """', driving at about 65 mph heading south' / ', in the car (stopped)' / ''"""
    if pos.get("speed_mps") is not None and pos["speed_mps"] >= 2:
        how = f", {'driving' if in_car else 'moving'} at about {speed_text(pos['speed_mps'], imperial)}"
        return how + (f" heading {compass(pos['heading_deg'])}" if compass(pos.get("heading_deg")) else "")
    return ", in the car (stopped)" if in_car else ""


def position_note(pos: dict | None, in_car: bool, imperial: bool = True, place: str = "") -> str:
    """Context for the model about where the user is (added to the car request). No coordinates:
    the model only repeats them; tools read the position themselves."""
    if not pos:
        return ""
    where = f"The user is at {place} right now" if place else "The phone has the user's GPS position"
    return (f" {where}{motion_text(pos, in_car, imperial)}. For 'where am I' use where_am_i (never read out "
            "coordinates unless the user asks for them); for travel time use get_eta (it starts from here).")


# ---------------------------------------------------------------- routing services
class Router:
    def __init__(self, tomtom_key: str = "", http: httpx.Client | None = None, home_state: str = "",
                 default_city: str = ""):
        self.tomtom_key = tomtom_key.strip()
        self.home_state = home_state            # "NE": a place asked for without a state is looked for there first
        self.default_city = default_city.strip()   # ...and one asked for without a town, in this town
        self._town_at: tuple[float, float] | None = None   # where default_city is (looked up once)
        self.http = http or httpx.Client(timeout=8, headers={"User-Agent": USER_AGENT})

    @property
    def traffic(self) -> bool:
        return bool(self.tomtom_key)

    def geocode(self, query: str, near: tuple[float, float] | None = None) -> dict | None:
        """'1600 Pennsylvania Ave, Washington DC' -> {lat, lon, name}; biased toward `near`. None when nothing
        found matches what was asked (see best_match), rather than the search's nearest guess."""
        m = LATLON_RX.match(query)
        if m:
            return {"lat": float(m.group(1)), "lon": float(m.group(2)), "name": query.strip()}
        if self.tomtom_key:
            res = self._search(query, near)
            best = best_match(query, res, self.home_state)
            if not names_where(query) and (self.default_city or self.home_state):
                best = self._default_area(query, near, res) or best
            if best is None:
                log.warning("map search: nothing matching %d words asked for", len(_words(query)))
                return None
            pos, addr, poi = best["position"], best.get("address", {}), best.get("poi", {})
            name = poi.get("name") or addr.get("freeformAddress") or query
            if poi.get("name") and addr.get("municipality"):
                name += f", {addr['municipality']}"
            return {"lat": pos["lat"], "lon": pos["lon"], "name": name}
        p = {"q": query, "format": "jsonv2", "limit": 1, "countrycodes": "us"}
        if near:   # prefer results within roughly 300 km
            d = 3.0
            p.update(viewbox=f"{near[1]-d},{near[0]+d},{near[1]+d},{near[0]-d}")
        r = self.http.get("https://nominatim.openstreetmap.org/search", params=p)
        r.raise_for_status()
        res = r.json()
        if not res:
            return None
        return {"lat": float(res[0]["lat"]), "lon": float(res[0]["lon"]),
                "name": res[0].get("name") or res[0].get("display_name", query).split(",")[0]}

    def _search(self, query: str, near: tuple[float, float] | None) -> list[dict]:
        p = {"key": self.tomtom_key, "limit": 10, "countrySet": "US"}
        if near:
            p.update(lat=near[0], lon=near[1])
        r = self.http.get(f"https://api.tomtom.com/search/2/search/{quote(query, safe='')}.json", params=p)
        r.raise_for_status()
        return r.json().get("results") or []

    def _default_area(self, query: str, near, first: list[dict]) -> dict | None:
        """A place asked for with no town or state ("navigate to the Corner Cup", "123 Main St"): a match in the
        default town (else the default state), searched for there if the first search, made near the user, had
        none. Used only within FAR_M of the user, so "the nearest Walmart" on a road trip stays the nearest."""
        town, state = self.default_city, self.home_state
        ok = [r for r in first if match_score(query, r) >= 0.5]
        pick = next((r for r in ok if in_town(r, town)), None) if town else None
        if pick is None and (town or not (state and any(in_state(r, state) for r in ok))):
            where = ", ".join(x for x in (town, state) if x)
            # searched from the default town itself: from the user, the search only finds what's near them
            centre = self._town_centre() if town else None
            more = [r for r in self._search(f"{query}, {where}", centre or near) if match_score(query, r) >= 0.5]
            pick = next((r for r in more if (in_town(r, town) if town else in_state(r, state))), None)
        if pick is None and state:
            pick = next((r for r in ok if in_state(r, state)), None)
        if pick is not None and near is not None:
            p = pick.get("position") or {}
            far = _meters({"latitude": near[0], "longitude": near[1]},
                          {"latitude": p.get("lat", near[0]), "longitude": p.get("lon", near[1])})
            if far > FAR_M:
                return None
        return pick

    def _town_centre(self) -> tuple[float, float] | None:
        if self._town_at is None and self.default_city:
            where = ", ".join(x for x in (self.default_city, self.home_state) if x)
            hit = next((r for r in self._search(where, None) if r.get("type") == "Geography"
                        and in_town(r, self.default_city)
                        and (not self.home_state or in_state(r, self.home_state))), None)
            self._town_at = (hit["position"]["lat"], hit["position"]["lon"]) if hit else (0.0, 0.0)
        return self._town_at if self._town_at and self._town_at != (0.0, 0.0) else None

    def reverse(self, lat: float, lon: float) -> str:
        """Coordinates -> '123 Main St, Springfield, IL' (or the nearest road / town)."""
        if self.tomtom_key:
            r = self.http.get(f"https://api.tomtom.com/search/2/reverseGeocode/{lat},{lon}.json",
                              params={"key": self.tomtom_key})
            r.raise_for_status()
            res = r.json().get("addresses") or []
            if not res:
                return ""
            a = res[0].get("address", {})
            town = ", ".join(x for x in (a.get("municipality"), a.get("countrySubdivision")) if x)
            street = a.get("streetNameAndNumber") or a.get("street") or ""
            return ", ".join(x for x in (street, town) if x) or a.get("freeformAddress", "")
        r = self.http.get("https://nominatim.openstreetmap.org/reverse",
                          params={"lat": lat, "lon": lon, "format": "jsonv2", "zoom": 18})
        r.raise_for_status()
        a = r.json().get("address", {})
        street = " ".join(x for x in (a.get("house_number"), a.get("road")) if x)
        town = a.get("city") or a.get("town") or a.get("village") or a.get("county") or ""
        return ", ".join(x for x in (street, town, a.get("state", "")) if x)

    def route(self, a: tuple[float, float], b: tuple[float, float], detail: bool = False) -> dict:
        """Driving route a -> b: {seconds, meters, delay_s (traffic, or None), traffic: bool}.
        detail=True (TomTom only) adds "incidents": the traffic slowdowns along the route, nearest first:
        [{id, kind ("jam", "road work", "road closure", "slow traffic"), delay_s, ahead_m, road}]."""
        if self.tomtom_key:
            p = {"key": self.tomtom_key, "traffic": "true", "travelMode": "car", "routeType": "fastest"}
            if detail:
                p.update(sectionType="traffic", instructionsType="text")
            else:
                p["routeRepresentation"] = "summaryOnly"
            r = self.http.get(f"https://api.tomtom.com/routing/1/calculateRoute/{a[0]},{a[1]}:{b[0]},{b[1]}/json",
                              params=p)
            r.raise_for_status()
            rt = r.json()["routes"][0]
            s = rt["summary"]
            out = {"seconds": s["travelTimeInSeconds"], "meters": s["lengthInMeters"],
                   "delay_s": s.get("trafficDelayInSeconds", 0), "traffic": True}
            if detail:
                out["incidents"] = incidents_on(rt)
            return out
        r = self.http.get(f"https://router.project-osrm.org/route/v1/driving/{a[1]},{a[0]};{b[1]},{b[0]}",
                          params={"overview": "false"})
        r.raise_for_status()
        data = r.json()
        if data.get("code") != "Ok" or not data.get("routes"):
            raise RuntimeError(data.get("message") or "no route found")
        return {"seconds": data["routes"][0]["duration"], "meters": data["routes"][0]["distance"],
                "delay_s": None, "traffic": False}

    def guide(self, a: tuple[float, float], b: tuple[float, float]) -> dict:
        """Turn-by-turn route a -> b for JarvisAuto (TomTom only): {duration_s, distance_m, traffic_delay_s,
        points [[lat, lon]...], steps [{offset_m, lat, lon, maneuver, text, street, exit?, signpost?,
        roundabout_exit?, turn_angle?}]}. Raises if there's no TomTom key or no route."""
        if not self.tomtom_key:
            raise RuntimeError("turn-by-turn needs a TomTom key")
        p = {"key": self.tomtom_key, "traffic": "true", "travelMode": "car", "routeType": "fastest",
             "instructionsType": "text", "language": "en-US", "sectionType": "traffic"}
        r = self.http.get(f"https://api.tomtom.com/routing/1/calculateRoute/{a[0]},{a[1]}:{b[0]},{b[1]}/json",
                          params=p)
        r.raise_for_status()
        rt = r.json()["routes"][0]
        s = rt["summary"]
        # every point, unthinned: the app measures progress and spots leaving the route with them
        points = [[round(q["latitude"], 5), round(q["longitude"], 5)]
                  for leg in rt.get("legs", []) for q in leg.get("points", [])]
        steps = []
        for i in rt.get("guidance", {}).get("instructions", []):
            pt = i.get("point", {})
            st = {"offset_m": i.get("routeOffsetInMeters", 0), "lat": pt.get("latitude"), "lon": pt.get("longitude"),
                  "maneuver": i.get("maneuver", ""), "text": i.get("message", ""), "street": i.get("street", "")}
            for src, dst in (("exitNumber", "exit"), ("signpostText", "signpost"),
                             ("roundaboutExitNumber", "roundabout_exit"), ("turnAngleInDecimalDegrees", "turn_angle")):
                if i.get(src) not in (None, ""):
                    st[dst] = i[src]
            steps.append(st)
        if len(points) < 2 or not steps:
            raise RuntimeError("route came back without guidance")
        return {"duration_s": s["travelTimeInSeconds"], "distance_m": s["lengthInMeters"],
                "traffic_delay_s": s.get("trafficDelayInSeconds", 0), "points": points, "steps": steps}


KINDS = {"JAM": "jam", "ROAD_WORK": "road work", "ROAD_CLOSURE": "road closure", "OTHER": "slow traffic"}


def _meters(p: dict, q: dict) -> float:
    """Distance between two {latitude, longitude} points (haversine)."""
    la1, la2 = math.radians(p["latitude"]), math.radians(q["latitude"])
    dla, dlo = la2 - la1, math.radians(q["longitude"] - p["longitude"])
    h = math.sin(dla / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin(dlo / 2) ** 2
    return 2 * 6371000 * math.asin(math.sqrt(h))


def incidents_on(rt: dict) -> list[dict]:
    """Traffic sections of a TomTom route -> [{id, kind, delay_s, ahead_m, road}], nearest first."""
    pts = [p for leg in rt.get("legs", []) for p in leg.get("points", [])]
    along = [0.0]
    for i in range(1, len(pts)):
        along.append(along[-1] + _meters(pts[i - 1], pts[i]))
    roads = [(i.get("pointIndex", 0), ((i.get("roadNumbers") or [None])[0] or i.get("street") or ""))
             for i in (rt.get("guidance") or {}).get("instructions", [])]
    out = []
    for s in rt.get("sections", []):
        if s.get("sectionType") != "TRAFFIC":
            continue
        start = s.get("startPointIndex", 0)
        road = ""
        for idx, name in roads:                 # the road the route is on where the slowdown starts
            if idx > start:
                break
            road = name or road
        out.append({"id": s.get("eventId") or f"{start}-{s.get('simpleCategory')}",
                    "kind": KINDS.get(s.get("simpleCategory", ""), "slow traffic"),
                    "delay_s": int(s.get("delayInSeconds") or 0),
                    "ahead_m": along[start] if start < len(along) else 0.0,
                    "road": re.sub(r"\s+[NSEW]$", "", road).strip()})   # "I-55 W" -> "I-55"
    return sorted(out, key=lambda x: x["ahead_m"])


# ---------------------------------------------------------------- the tool
def duration_text(seconds: float) -> str:
    mins = max(1, round(seconds / 60))
    if mins < 60:
        return f"{mins} minute{'s' if mins != 1 else ''}"
    h, m = divmod(mins, 60)
    return f"{h} hour{'s' if h != 1 else ''}" + (f" {m} minute{'s' if m != 1 else ''}" if m else "")


def distance_text(meters: float, imperial: bool) -> str:
    if imperial:
        mi = meters / 1609.344
        return f"{mi:.1f} miles" if mi < 10 else f"{round(mi)} miles"
    km = meters / 1000
    return f"{km:.1f} km" if km < 10 else f"{round(km)} km"


def clock(t: datetime) -> str:
    return t.strftime("%I:%M %p").lstrip("0")


SAVED_PLACES = PROJECT_ROOT / "data" / "places.json"
AT_PLACE_M = 150          # within this of a saved spot = "at" it


def _place_key(name: str) -> str:
    return re.sub(r"^(my|the)\s+", "", name.strip().lower()).strip(" .?!")


# Ways of saying "home" that a map search would otherwise send to a business ("my house" -> My House History,
# Independence MO; "take me home" -> Take Me Home Real Estate): all mean the saved home.
HOME_SAID = re.compile(r"(?:(?:go|take me|bring me|get me|head(?:ing)?|drive|driving|navigate|directions)\s+)?"
                       r"(?:back\s+)?(?:to\s+)?(?:my\s+|our\s+|the\s+)?"
                       r"(?:home|house|home address|residence|home base|home sweet home)"
                       r"(?:\s+(?:please|now))?")
FAR_M = 80_000                      # a destination this far away gets its distance spoken, to catch a wrong match


def far_note(pos: dict | None, d: dict, imperial: bool) -> str:
    """' (about 180 miles away)' when the place found is far from the user, else ''."""
    if not pos:
        return ""
    m = _meters({"latitude": pos["lat"], "longitude": pos["lon"]}, {"latitude": d["lat"], "longitude": d["lon"]})
    return f" (about {distance_text(m, imperial)} away)" if m >= FAR_M else ""


class Eta:
    def __init__(self, reg: ToolRegistry, router: Router, places: dict[str, str], imperial: bool = True,
                 saved_path=None):
        self.reg, self.router, self.imperial = reg, router, imperial
        self.places = {k.strip().lower(): v for k, v in places.items() if str(v).strip()}
        if not getattr(router, "home_state", "x"):     # places asked for without a state: the home state first
            router.home_state = state_of(self.places.get("home", ""))
        # spots saved from the phone's GPS ("save this as home"): exact, and they win over config addresses
        self.saved_path = saved_path
        self.saved: dict[str, dict] = {}
        if saved_path is not None:
            try:
                self.saved = json.loads(saved_path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                pass
            except Exception as e:
                log.warning("saved places unreadable: %s", e)
        for k, v in self.saved.items():
            self.places[k] = f"{v['lat']}, {v['lon']}"

    def _place(self, name: str) -> str:
        key = _place_key(name)
        if key not in self.places and "home" in self.places and HOME_SAID.fullmatch(key):
            key = "home"
        return self.places.get(key, name)

    def place_at(self, pos: dict | None) -> str:
        """The saved place the user is at ('home'), or ''."""
        if not pos:
            return ""
        here = {"latitude": pos["lat"], "longitude": pos["lon"]}
        best = min(((_meters(here, {"latitude": v["lat"], "longitude": v["lon"]}), k) for k, v in self.saved.items()),
                   default=(1e9, ""))
        return best[1] if best[0] <= AT_PLACE_M + min(pos.get("accuracy_m") or 0, 100) else ""

    def save_place(self, name: str) -> str:
        key = _place_key(name or "")
        if not key:
            return "Error: say what to call this place (e.g. 'home', 'work', 'the gym')."
        pos = self.current()
        if pos is None:
            return ("NO POSITION: there's no fresh GPS fix from the phone, so this spot can't be saved. Tell the user "
                    "to say it in the car app with location allowed.")
        if (pos.get("accuracy_m") or 0) > 100:
            return (f"NOT SAVED: the GPS fix is only accurate to about {round(pos['accuracy_m'])} m. Ask the user to "
                    "try again in a moment (outside, or with precise location on).")
        self.saved[key] = {"lat": pos["lat"], "lon": pos["lon"], "saved": datetime.now().isoformat(timespec="seconds")}
        self.places[key] = f"{pos['lat']}, {pos['lon']}"
        if self.saved_path is not None:
            self.saved_path.parent.mkdir(parents=True, exist_ok=True)
            self.saved_path.write_text(json.dumps(self.saved, indent=1), encoding="utf-8")
        return f"Saved this spot as '{key}'. 'Where am I' and travel times to {key} now use it."

    def where_am_i(self) -> str:
        pos = self.current()
        if pos is None:
            return ("No GPS fix from the phone right now (the question didn't come from the car app with location "
                    "on). If they're at the desk, they're at home.")
        motion = motion_text(pos, False, self.imperial).lstrip(", ")
        place = self.place_at(pos)
        if place:
            return f"The user is at {place} (a saved place)" + (f", {motion}." if motion else ".")
        try:
            addr = self.router.reverse(pos["lat"], pos["lon"])
        except Exception as e:
            log.warning("reverse geocode failed: %s", e)
            addr = ""
        if not addr:
            return "Couldn't look up an address for the user's position. Say you're not sure exactly where they are."
        exact = (pos.get("accuracy_m") or 0) <= 50 and not motion
        return (f"The user is {'at' if exact else 'near'} {addr}" + (f", {motion}" if motion else "") +
                ". Say the place, not coordinates. If this is somewhere they go often, they can say 'save this as "
                "<name>' (e.g. home).")

    def current(self) -> dict | None:
        pos = getattr(self.reg, "position", None)
        if pos and time.time() - pos.get("at", 0) <= POSITION_MAX_AGE:
            return pos
        return None

    def get_eta(self, destination: str, start: str = "") -> str:
        destination = (destination or "").strip()
        if not destination:
            return "Error: say where to (an address, a place, or a saved place like 'home')."
        if start.strip():
            origin_q, origin, origin_label = self._place(start), None, f"from {start.strip()}"
        else:
            origin, origin_q, origin_label = self.current(), None, "from the user's current position"
            if origin is None:
                origin_label = "from home"
                if "home" not in self.places:
                    return ("NO POSITION: the user's current location isn't known (no GPS fix from the phone) and "
                            "no home address is set. Ask where they're starting from.")
                origin_q = self.places["home"]
        try:
            near = (origin["lat"], origin["lon"]) if origin else None
            if origin is None:
                o = self.router.geocode(origin_q)
                if not o:
                    return f"Couldn't find the starting point {start or origin_q!r}."
                origin = o
                near = (o["lat"], o["lon"])
            dest_q = self._place(destination)
            d = self.router.geocode(dest_q, near=near)
            if not d:
                return f"Couldn't find {destination!r} on the map. Ask the user for a fuller address."
            r = self.router.route((origin["lat"], origin["lon"]), (d["lat"], d["lon"]))
        except httpx.HTTPError as e:
            log.warning("ETA lookup failed: %s", e)
            return f"Error: the routing service didn't answer ({type(e).__name__}). Tell the user to try again."
        except Exception as e:
            log.warning("ETA lookup failed: %s", e)
            return f"Error: couldn't work out a route: {e}"
        arrive = datetime.now() + timedelta(seconds=r["seconds"])
        saved = self._place(destination) != destination
        dest_name = destination.strip() if saved else d["name"]
        out = (f"Driving to {dest_name} {origin_label}: {duration_text(r['seconds'])}, "
               f"{distance_text(r['meters'], self.imperial)}; arriving around {clock(arrive)}.")
        if r["traffic"]:
            delay = r.get("delay_s") or 0
            out += (f" Includes about {duration_text(delay)} of traffic delay." if delay >= 120
                    else " Traffic is light.")
        else:
            out += " (Without live traffic.)"
        return out + " Answer in one or two short sentences, e.g. 'About 24 minutes. You'll be home around 3:05.'"


# ---------------------------------------------------------------- watching a trip for traffic changes
def slowdown_text(i: dict, imperial: bool) -> str:
    """{kind, road, ahead_m, delay_s} -> 'a jam on I-55 about 6 miles ahead, adding about 7 minutes'"""
    what = {"jam": "a traffic jam", "road closure": "a road closure"}.get(i["kind"], i["kind"])
    where = f" on {i['road']}" if i.get("road") else ""
    ahead = "just ahead" if i["ahead_m"] < 800 else f"about {distance_text(i['ahead_m'], imperial)} ahead"
    cost = f", adding about {duration_text(i['delay_s'])}" if i["delay_s"] >= 60 else ""
    return f"{what}{where} {ahead}{cost}"


class TripError(Exception):
    """TripMonitor.start() couldn't start the trip. `kind` says why (no_tomtom, no_position, not_found,
    routing); `status` is the HTTP status POST /v1/trip answers with."""

    STATUS = {"no_tomtom": 501, "no_position": 400, "not_found": 422, "routing": 502}

    def __init__(self, message: str, kind: str, exc: str = ""):
        super().__init__(message)
        self.kind, self.status, self.exc = kind, self.STATUS[kind], exc


_BARE_COORDS = re.compile(r"^\s*-?\d{1,3}(?:\.\d+)?\s*,\s*-?\d{1,3}(?:\.\d+)?\s*$")


class TripMonitor:
    """A drive the user asked Jarvis to watch ("I'm heading to the airport, keep an eye on traffic").

    While it's active, a background thread re-routes from the phone's latest GPS fix every
    `check_every` seconds (TomTom, live traffic) and raises an alert when
      * the arrival time moves by `shift_s` or more (later or earlier), or
      * a new slowdown appears ahead that costs `incident_s` or more (or a road closure).
    Alerts go to `on_alert(text)` (HUD) and wait in `alerts` for the phone (POST /v1/heartbeat, or the
    start of the next /v1/ask reply). The trip ends on arrival, after `stale_s` without a GPS fix,
    after 8 hours, or when the user says so."""

    ARRIVED_M = 400
    STOPPED_NEAR_M = 800        # parked this close (speed under 2 m/s) also counts: big lots, the phone's last fix

    def __init__(self, eta: Eta, on_alert=None, check_every: float = 120, shift_s: float = 300,
                 incident_s: float = 180, stale_s: float = 30 * 60, clock=time.time):
        self.eta, self.on_alert, self.clock = eta, on_alert, clock
        self.check_every, self.shift_s, self.incident_s, self.stale_s = check_every, shift_s, incident_s, stale_s
        self.trip: dict | None = None
        self.position: dict | None = None          # the phone's latest fix (any request)
        self.alerts: list[dict] = []               # not yet delivered to the phone
        self.weather = None     # fn(trip, pos) -> [alert text]: heavy rain ahead (tools/radar.py), kind "weather"
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._n = 0

    # ---- inputs
    def set_position(self, pos: dict | None) -> None:
        if pos:
            with self._lock:
                self.position = pos
            self.arrived(pos)

    def arrived(self, pos: dict | None) -> bool:
        """End the trip if this fresh fix is at the destination. Checked on every fix the phone sends (ask,
        heartbeat, route), not only on the 2-minute traffic check: the phone stops sending soon after parking,
        and a trip left running makes Jarvis think the drive is still on."""
        t = self.trip
        if not t or not pos or self.clock() - pos.get("at", 0) > 5 * 60:
            return False
        to_go = _meters({"latitude": pos["lat"], "longitude": pos["lon"]}, {"latitude": t["lat"], "longitude": t["lon"]})
        speed = pos.get("speed_mps")
        stopped = speed is not None and speed < 2
        if to_go < self.ARRIVED_M + min(pos.get("accuracy_m") or 0, 200) or (stopped and to_go < self.STOPPED_NEAR_M):
            with self._lock:
                if self.trip is not t:
                    return False
                self.trip = None
            log.warning("trip to %s: arrived", t["name"])
            return True
        return False

    def _pos(self) -> dict | None:
        pos = getattr(self.eta.reg, "position", None) or self.position
        if pos and self.clock() - pos.get("at", 0) <= 10 * 60:
            return pos
        return None

    # ---- outputs
    def take_alerts(self) -> list[dict]:
        with self._lock:
            out, self.alerts = self.alerts, []
        return out

    def _alert(self, text: str, kind: str) -> None:
        self._n += 1
        a = {"id": f"trip-{int(self.clock())}-{self._n}", "text": text, "kind": kind, "at": self.clock()}
        with self._lock:
            self.alerts = (self.alerts + [a])[-5:]
        log.warning("%s alert: %s", "weather" if kind == "weather" else "traffic", text)
        if self.on_alert:
            try:
                self.on_alert(text)
            except Exception:
                log.exception("traffic alert callback failed")

    def summary(self) -> dict | None:
        """For the phone: the trip being watched, or None."""
        t = self.trip
        if not t:
            return None
        return {"destination": t["name"], "arrive": datetime.fromtimestamp(t["told_arrive"]).astimezone().isoformat(
            timespec="seconds"), "minutes_left": max(0, round((t["told_arrive"] - self.clock()) / 60))}

    # ---- tools
    def _pin_name(self, lat: float, lon: float) -> str:
        try:
            return self.eta.router.reverse(lat, lon) or "the dropped pin"
        except Exception:
            return "the dropped pin"

    def start(self, destination: str, lat: float | None = None, lon: float | None = None) -> dict:
        """Start (or replace) the watched trip: the watch_trip tool and POST /v1/trip (a place the driver picked
        in the car app; with lat/lon it goes exactly there, no geocoding). Returns router.route(detail=True)
        plus name, arrive and big (the slowdowns worth mentioning). Raises TripError."""
        if not self.eta.router.traffic:
            raise TripError("Directions need a TomTom key ([remote.route] tomtom_key).", "no_tomtom")
        pos = self._pos()
        if pos is None:
            raise TripError("No GPS position from the phone.", "no_position")
        try:
            if lat is not None and lon is not None:
                name = destination.strip()
                if not name or _BARE_COORDS.match(name):
                    name = self._pin_name(lat, lon)
                d = {"lat": float(lat), "lon": float(lon), "name": name}
            else:
                d = self.eta.router.geocode(self.eta._place(destination), near=(pos["lat"], pos["lon"]))
                if not d:
                    raise TripError(f"Couldn't find {destination.strip()} on the map. Try its street address.",
                                    "not_found")
                name = destination.strip() if self.eta._place(destination) != destination else d["name"]
            r = self.eta.router.route((pos["lat"], pos["lon"]), (d["lat"], d["lon"]), detail=True)
        except TripError:
            raise
        except Exception as e:
            log.warning("start trip failed: %s", type(e).__name__)
            raise TripError(f"The routing service didn't answer ({type(e).__name__}).", "routing",
                            type(e).__name__) from e
        now = self.clock()
        arrive = now + r["seconds"]
        big = [i for i in r["incidents"] if i["delay_s"] >= self.incident_s or i["kind"] == "road closure"]
        with self._lock:
            self.trip = {"name": name, "lat": d["lat"], "lon": d["lon"], "started": now, "last_check": now,
                         "told_arrive": arrive, "told": {i["id"] for i in big}}
        self._ensure_thread()
        return {**r, "name": name, "arrive": arrive, "big": big}

    def watch_trip(self, destination: str) -> str:
        try:
            r = self.start(destination)
        except TripError as e:
            if e.kind == "no_tomtom":
                return ("NOT AVAILABLE: watching traffic needs a TomTom key ([remote.route] tomtom_key in config.toml). "
                        "Give the ETA with get_eta instead.")
            if e.kind == "no_position":
                return ("NO POSITION: there's no fresh GPS fix from the phone, so a trip can't be watched. Tell the "
                        "user to ask from the car app with location allowed.")
            if e.kind == "not_found":
                return f"Couldn't find {destination!r} on the map. Ask the user for a fuller address."
            return f"Error: the routing service didn't answer ({e.exc}). Tell the user to try again."
        name, arrive, big = r["name"], r["arrive"], r["big"]
        t = self.trip
        far = far_note(self._pos(), t, self.eta.imperial) if t and self.eta._place(destination) == destination else ""
        out = (f"Now watching traffic to {name}{far}: {duration_text(r['seconds'])}, "
               f"{distance_text(r['meters'], self.eta.imperial)}, arriving around {clock(datetime.fromtimestamp(arrive))}.")
        if big:
            out += " Ahead: " + "; ".join(slowdown_text(i, self.eta.imperial) for i in big[:2]) + "."
        elif (r.get("delay_s") or 0) < 120:
            out += " Traffic is light."
        if far:
            out += f" That's far: say where it is{far}, in case the map search picked the wrong place."
        return (out + f" {_name()} will speak up if the arrival time changes by {round(self.shift_s / 60)} minutes or "
                "more, or something new comes up ahead. Confirm briefly with the ETA.")

    def trip_status(self) -> str:
        if not self.trip:
            return "No trip is being watched. For a one-off travel time use get_eta."
        pos = self._pos()
        if pos is None:
            return (f"Watching the trip to {self.trip['name']}, but there's no fresh GPS fix; last estimate: arriving "
                    f"around {clock(datetime.fromtimestamp(self.trip['told_arrive']))}.")
        try:
            r = self.eta.router.route((pos["lat"], pos["lon"]), (self.trip["lat"], self.trip["lon"]), detail=True)
        except Exception as e:
            return f"Error: the routing service didn't answer ({type(e).__name__})."
        now = self.clock()
        with self._lock:
            t = self.trip
            if not t:
                return "The trip just ended."
            old, t["told_arrive"], t["last_check"] = t["told_arrive"], now + r["seconds"], now
            t["told"] |= {i["id"] for i in r["incidents"]}
        shift = t["told_arrive"] - old
        out = (f"To {t['name']}: {duration_text(r['seconds'])} left, "
               f"{distance_text(r['meters'], self.eta.imperial)}, arriving around "
               f"{clock(datetime.fromtimestamp(t['told_arrive']))}")
        out += (f" ({duration_text(abs(shift))} {'later' if shift > 0 else 'earlier'} than before)."
                if abs(shift) >= 120 else ".")
        ahead = [i for i in r["incidents"] if i["delay_s"] >= 60 or i["kind"] == "road closure"]
        out += (" Ahead: " + "; ".join(slowdown_text(i, self.eta.imperial) for i in ahead[:3]) + "."
                if ahead else " No slowdowns ahead.")
        return out

    def end_trip(self) -> str:
        with self._lock:
            t, self.trip = self.trip, None
        return f"Stopped watching traffic to {t['name']}." if t else "No trip was being watched."

    # ---- the background check
    def check(self) -> None:
        with self._lock:
            t = self.trip
        if not t:
            return
        now = self.clock()
        pos = self._pos()
        if now - t["started"] > 8 * 3600 or (pos is None and now - max(t["last_check"], (self.position or {}).get(
                "at", 0)) > self.stale_s):
            log.warning("trip to %s ended (no recent position / too long)", t["name"])
            self.end_trip()
            return
        if pos is None or self.arrived(pos) or now - t["last_check"] < self.check_every:
            return
        if self.weather is not None:
            try:
                for text in self.weather(t, pos):
                    self._alert(text, "weather")
            except Exception:
                log.exception("weather check on the trip failed")
        try:
            r = self.eta.router.route((pos["lat"], pos["lon"]), (t["lat"], t["lon"]), detail=True)
        except Exception as e:
            log.warning("trip check failed: %s", e)
            t["last_check"] = now          # don't hammer a failing service
            return
        t["last_check"] = now
        if r["seconds"] < 90:
            self.end_trip()
            return
        arrive = now + r["seconds"]
        shift = arrive - t["told_arrive"]
        new = [i for i in r["incidents"] if i["id"] not in t["told"]
               and (i["delay_s"] >= self.incident_s or i["kind"] == "road closure")]
        t["told"] |= {i["id"] for i in new}    # small ones stay unmarked: they're announced if they grow
        at = clock(datetime.fromtimestamp(arrive))
        imp = self.eta.imperial
        if shift >= self.shift_s:
            cause = (slowdown_text(new[0], imp) if new else "traffic has slowed on your route")
            text = (f"Traffic update: {cause}. You'll now reach {t['name']} around {at}, "
                    f"about {duration_text(shift)} later.")
            kind = "slower"
        elif shift <= -self.shift_s:
            text = (f"Good news, traffic has eased. You'll now reach {t['name']} around {at}, "
                    f"about {duration_text(-shift)} earlier.")
            kind = "faster"
        elif new:
            text = f"Heads up: {slowdown_text(new[0], imp)}. Still arriving around {at}."
            kind = "incident"
        else:
            return
        t["told_arrive"] = arrive
        self._alert(text[0].upper() + text[1:], kind)

    def _ensure_thread(self) -> None:
        if self._thread and self._thread.is_alive():
            return

        def run():
            while self.trip is not None:
                try:
                    self.check()
                except Exception:
                    log.exception("trip check crashed")
                time.sleep(15)

        self._thread = threading.Thread(target=run, daemon=True, name="trip-watch")
        self._thread.start()


def route_settings(raw_cfg: dict) -> tuple[dict, dict]:
    """([remote.route], [remote.places]); configs from before they moved under [remote] use [route] / [places]."""
    remote = raw_cfg.get("remote") or {}
    route = remote.get("route") if isinstance(remote.get("route"), dict) else raw_cfg.get("route", {})
    places = remote.get("places") if isinstance(remote.get("places"), dict) else raw_cfg.get("places", {})
    return dict(route or {}), dict(places or {})


def register(reg: ToolRegistry, cfg) -> None:
    raw, places = route_settings(cfg.raw)
    if raw.get("enabled", True) is False:
        return
    if "home" not in {k.lower() for k in places} and cfg.assistant.home_location:
        places["home"] = cfg.assistant.home_location
    router = Router(str(raw.get("tomtom_key", "")), home_state=state_code(str(raw.get("default_state", ""))),
                    default_city=str(raw.get("default_city", "")))
    eta = Eta(reg, router, places, imperial=cfg.assistant.units != "metric", saved_path=SAVED_PLACES)
    saved = ", ".join(sorted(eta.places)) or "none"
    trips = TripMonitor(eta, check_every=float(raw.get("check_seconds", 120)),
                        shift_s=60 * float(raw.get("alert_minutes", 5)),
                        incident_s=60 * float(raw.get("incident_minutes", 3)))
    reg.trips = trips
    reg.add("where_am_i",
            "Where the user is right now (street address, or a saved place like home), from the phone's GPS. "
            "Use for 'where am I', 'what town is this', 'am I close to ...'.", params({}), eta.where_am_i)
    reg.add("save_place",
            "Save where the user is right now under a name ('save this as home', 'remember this spot as work'), "
            "for 'where am I' and travel times.", params({"name": {"type": "string"}}, ["name"]), eta.save_place)
    if router.traffic:
        reg.add("watch_trip",
                "Start a trip: use whenever the user says they're setting off, driving or on their way somewhere "
                "('I'm driving to the airport', 'heading to work', 'on my way to Mom's', 'I'm beginning a trip to "
                "Peoria', 'leaving for church now'). Don't wait to be asked to watch traffic, and don't ask first. "
                "It registers the trip: the car app's turn-by-turn directions and traffic alerts follow it, and the "
                "reply already includes the drive time, distance and arrival time, so don't also call get_eta. "
                "If a different trip is being watched, this replaces it. "
                f"destination: an address, business, town or saved place ({saved}).",
                params({"destination": {"type": "string"}}, ["destination"]), trips.watch_trip)
        reg.add("trip_status",
                "The trip being watched: time left, arrival time, and slowdowns ahead ('how's traffic?', "
                "'am I still on time?').", params({}), trips.trip_status)
        reg.add("end_trip",
                "Stop watching the trip for traffic: 'cancel the trip', 'stop the traffic updates', 'I'm not going "
                "anymore'. Only one trip is ever watched, so call this whatever destination name the user says "
                "(even misspelled). Never tell the user a trip is cancelled without calling this.",
                params({}), trips.end_trip)
    reg.add(
        "get_eta",
        "Driving time, distance and arrival time to a destination, "
        + ("with live traffic, " if router.traffic else "")
        + "starting from the user's current position (from the car app), or from home at the desk. "
        f"destination: an address, a business or town, or a saved place ({saved}). "
        "start: only if the user names a different starting point."
        + (" Only for questions ('how long to the airport?', 'how far is Peoria?', 'when would I get to work?'). "
           "If the user says they're leaving for, driving to or on their way to the place, use watch_trip instead."
           if router.traffic else ""),
        params({"destination": {"type": "string"}, "start": {"type": "string"}}, ["destination"]),
        eta.get_eta,
    )
    try:
        from . import explore

        explore.register(reg, eta, trips)
    except Exception:
        log.exception("nearby search / traffic / map tools disabled")
