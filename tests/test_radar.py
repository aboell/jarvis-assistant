"""Weather radar (tools/radar.py) against fake IEM tiles: nothing here touches the network."""
import io
import json
import time
import urllib.request

import httpx
import numpy as np
from PIL import Image

from jarvis.tools import ToolRegistry, radar, route

HERE = (39.80, -89.65)


def _blobs_transport(blobs, temp_f=50.0, down=False):
    """IEM tiles with rain discs [(lat, lon, radius_km, dBZ)]; the composite's time; Open-Meteo's temperature."""
    calls = []

    def handler(req: httpx.Request):
        calls.append(str(req.url))
        if down:
            return httpx.Response(503)
        if "open-meteo" in req.url.host:
            return httpx.Response(200, json={"current": {"temperature_2m": temp_f}})
        if req.url.path.endswith("n0q_0.json"):
            return httpx.Response(200, json={"meta": {"valid": "2026-06-01T14:35:00Z"}})
        z, x, y = (int(v) for v in req.url.path.rsplit("/", 3)[-3:-1] + [req.url.path.rsplit("/", 1)[-1][:-4]])
        idx = np.zeros((256, 256), np.uint8)
        gy, gx = np.mgrid[0:256, 0:256]
        for lat, lon, r_km, dbz in blobs:
            bx, by = radar._px(lat, lon, z)
            rp = r_km * 1000 / radar._mpp(lat, z)
            inside = (gx + x * 256 - bx) ** 2 + (gy + y * 256 - by) ** 2 <= rp * rp
            idx[inside] = int((dbz + 32.5) * 2)
        pal = np.frombuffer(radar._PALETTE, np.uint8).reshape(256, 3)
        rgba = np.zeros((256, 256, 4), np.uint8)
        rgba[..., :3] = pal[idx]
        rgba[..., 3] = np.where(idx > 0, 255, 0)
        buf = io.BytesIO()
        Image.fromarray(rgba, "RGBA").save(buf, "PNG")
        return httpx.Response(200, content=buf.getvalue())

    return httpx.MockTransport(handler), calls


def _radar(blobs=(), **kw):
    transport, calls = _blobs_transport(list(blobs), **kw)
    return radar.Radar(http=httpx.Client(transport=transport)), calls


def _offset(km_north, km_east, at=HERE):
    return at[0] + km_north / 111.0, at[1] + km_east / (111.0 * 0.768)


def test_intensity_levels_and_palette():
    assert radar.dbz_of_index(105) == 20.0 and radar.dbz_of_index(0) is None
    assert [radar.level(d) for d in (None, 19.5, 20, 34.5, 35, 49.5, 50, 65)] == \
        ["", "", "light", "light", "moderate", "moderate", "heavy", "heavy"]
    # the tiles' colours read back as their palette index exactly
    pal = np.frombuffer(radar._PALETTE, np.uint8).reshape(256, 3)
    rgba = np.zeros((1, 256, 4), np.uint8)
    rgba[0, :, :3], rgba[0, :, 3] = pal, 255
    rgba[0, 0, 3] = 0
    got = np.asarray(radar.to_index(Image.fromarray(rgba, "RGBA")))
    assert list(got[0]) == [0] + list(range(1, 256))
    assert radar.compass(0) == "north" and radar.compass(310) == "northwest"
    assert radar.town_of("12 Oak St, Shelbyville, IL") == "Shelbyville" and radar.town_of("Ogdenville, IL") == "Ogdenville"
    assert radar.town_of("County Road 12") == ""


def test_area_summary_clear_rain_and_snow():
    r, _ = _radar()
    assert r.area_text(*HERE, 50) == "All clear within 50 miles."
    r, _ = _radar([(*_offset(23, -23), 8, 40)])        # centre ~20 mi northwest, its near edge ~15 mi
    s = r.area_text(*HERE, 50)
    assert s.startswith("Moderate rain to the northwest, about ") and s.endswith(" miles away.")
    assert 14 <= int(s.split("about ")[1].split()[0]) <= 16
    r, _ = _radar([(*HERE, 6, 25), (*_offset(0, 40), 6, 55)], temp_f=28)   # light here, heavy to the east
    s = r.area_text(*HERE, 50)                          # the heavy cell's near edge is ~21 miles east
    assert s.startswith("Light snow where you are, heavy to the east about 2") and s.endswith(" miles away.")
    r, _ = _radar([(*_offset(0, 40), 6, 25)])
    assert r.area_text(*HERE, 20) == "All clear within 20 miles."          # outside the radius
    r, _ = _radar(down=True)
    try:
        r.area_text(*HERE, 50)
        raise AssertionError("expected RadarDown")
    except radar.RadarDown:
        pass


def test_tiles_are_cached_between_refreshes():
    r, calls = _radar([(*HERE, 5, 30)])
    r.dbz(*HERE)
    n = len(calls)
    r.dbz(*HERE)
    r.valid()
    r.valid()
    assert len(calls) == n + 1                        # the tile again from the cache; the time once
    clock = [time.time()]
    r.clock = lambda: clock[0]
    clock[0] += radar.TILE_TTL + 1
    r.dbz(*HERE)
    assert len(calls) == n + 2                        # stale: fetched again


def _samples(levels, every_s=120):
    return [{"lat": 39 + k / 100, "lon": -89, "m": k * radar.STEP_M, "s": k * every_s, "dbz": d}
            for k, d in enumerate(levels)]


def test_rain_on_route_wording():
    names = {}

    def name(s):
        return names.get(round(s["lat"], 2), "")

    assert radar.route_text([], name, "rain") == "No rain on your route right now."
    # light rain samples 10-11 (20-22 min ahead) near Shelbyville, then dry
    lv = [None] * 10 + [25, 30] + [None] * 5
    names.update({39.10: "Shelbyville", 39.11: "Shelbyville"})
    found = radar.stretches(_samples(lv))
    assert len(found) == 1 and not found[0]["at_start"] and not found[0]["to_end"]
    assert radar.route_text(found, name, "rain") == "Light rain near Shelbyville, about 20 minutes ahead. Clear after that."
    # heavy from Ogdenville to Riverton, 36 minutes ahead, to the end; a one-sample gap doesn't split it
    lv = [None] * 18 + [52, 40, None, 45, 38]
    names.update({39.18: "Ogdenville", 39.22: "Riverton"})
    found = radar.stretches(_samples(lv))
    assert len(found) == 1 and found[0]["to_end"] and found[0]["max"] == 52
    assert radar.route_text(found, name, "rain") == \
        "Heavy rain right now from Ogdenville to Riverton, starting about 36 minutes ahead."
    # raining where the car is
    found = radar.stretches(_samples([30, 30, None, None, None]))
    names.update({39.01: "Capital City"})
    assert radar.route_text(found, name, "snow") == "Light snow where you are now, until about Capital City. Clear after that."


def test_samples_follow_the_route_with_etas():
    r, _ = _radar([(*_offset(30, 0), 4, 45)])          # moderate on the road ~30 km north
    pts = [HERE, _offset(60, 0)]                        # 60 km due north, an hour's drive
    s = r.samples(pts, 3600)
    assert abs(len(s) - 60 / 3.2187) < 2 and s[0]["s"] == 0
    found = radar.stretches(s)
    assert len(found) == 1 and radar.level(found[0]["max"]) == "moderate"
    assert 25 <= found[0]["first"]["s"] / 60 <= 30


class FakeTT:
    """explore.TomTom stand-in: no base tiles; a route straight to the destination."""

    def __init__(self):
        self.routes = 0

    def tile(self, *a):
        return None

    def _get(self, path, **p):
        self.routes += 1
        a, b = path.split("calculateRoute/")[1].split("/json")[0].split(":")
        (la, lo), (lb, lob) = (tuple(map(float, x.split(","))) for x in (a, b))
        pts = [{"latitude": la + (lb - la) * k / 40, "longitude": lo + (lob - lo) * k / 40} for k in range(41)]
        return {"routes": [{"summary": {"travelTimeInSeconds": 3600}, "legs": [{"points": pts}]}]}


def _tools(blobs=(), geocode=None, position=True, down=False, temp_f=50.0):
    r, calls = _radar(blobs, down=down, temp_f=temp_f)
    store = radar.RadarStore(r)

    def handler(req):
        q = req.url.path.rsplit("/", 1)[-1]
        if "reverseGeocode" in req.url.path:
            return httpx.Response(200, json={"addresses": [{"address": {"municipality": "Shelbyville",
                                                                        "countrySubdivision": "IL"}}]})
        hit = (geocode or {}).get(q.removesuffix(".json").replace("%20", " ").replace("%2C", ","))
        return httpx.Response(200, json={"results": [hit] if hit else []})

    router = route.Router("k" * 32, http=httpx.Client(transport=httpx.MockTransport(handler)))
    reg = ToolRegistry()
    reg.remote = True
    reg.position = route.parse_location({"lat": HERE[0], "lon": HERE[1], "age_s": 1}) if position else None
    eta = route.Eta(reg, router, {})
    trips = route.TripMonitor(eta)
    trips._ensure_thread = lambda: None
    store.tt, store.trips, store.eta = FakeTT(), trips, eta
    seen = []
    maps = type("Maps", (), {"listeners": [seen.append]})()
    return radar.RadarTools(reg, eta, trips, maps, store), reg, store, trips, seen, calls


def test_show_radar_map_fields_zoom_and_centres():
    rt, reg, store, _, seen, _ = _tools([(*_offset(23, -23), 8, 25)], geocode={
        "Ogdenville": {"type": "Geography", "position": {"lat": 39.40, "lon": -88.80},
                    "address": {"municipality": "Ogdenville", "countrySubdivision": "IL", "freeformAddress": "Ogdenville, IL"}}})
    out = rt.show_radar()
    m = reg.turn_map
    assert m["kind"] == "radar" and m["refresh_s"] == 300 and m["url"] == f"/v1/radar/{m['id']}.png"
    assert m["id"].startswith("radar-") and m["caption"].startswith("Radar · ")
    assert seen == [{"id": m["id"], "caption": m["caption"]}]               # the HUD gets it too
    assert "Light rain to the northwest" in out and "50 miles each way" in out
    assert store.specs[m["id"]]["live"]
    rt.show_radar(zoom="in")
    assert rt.last["radius_mi"] == 25
    rt.show_radar(zoom="in")
    rt.show_radar(zoom="in")
    assert rt.last["radius_mi"] == 10                                         # 6.25 -> the minimum
    assert "as far as it goes" in rt.show_radar(zoom="in")
    rt.show_radar(zoom="out")
    assert rt.last["radius_mi"] == 20
    rt.show_radar(radius_mi=900)
    assert rt.last["radius_mi"] == 250
    out = rt.show_radar(center="Ogdenville")
    assert "around Ogdenville" in out and "All clear within 50 miles." in out
    assert not store.specs[reg.turn_map["id"]]["live"]
    rt.show_radar(zoom="out")                                                 # keeps Ogdenville
    assert rt.last["label"] == "Ogdenville" and rt.last["radius_mi"] == 100 and round(rt.last["lat"], 1) == 39.4
    assert rt.show_radar(center="Nowhere Special").startswith("NOT FOUND")


def test_show_radar_without_position_or_radar():
    rt, reg, *_ = _tools(position=False)
    assert rt.show_radar().startswith("NO POSITION") and reg.turn_map is None
    rt, reg, store, *_ = _tools(down=True)
    out = rt.show_radar()
    assert "isn't answering" in out and reg.turn_map["caption"] == "Radar"   # the map still shows
    img = store.image(reg.turn_map["id"], 640, 400)
    assert img[:2] == b"\xff\xd8"                                              # the base map, "Radar unavailable"


def test_radar_image_follows_the_car_and_expires():
    rt, reg, store, *_ = _tools([(*HERE, 10, 45)])
    rt.show_radar()
    mid = reg.turn_map["id"]
    img = store.image(mid, 1280, 600, True, 40.0, -89.9, 90.0)
    assert img[:2] == b"\xff\xd8" and Image.open(io.BytesIO(img)).size == (1280, 600)
    assert (store.specs[mid]["lat"], store.specs[mid]["lon"]) == (40.0, -89.9)   # re-centred on the car
    png = store.image(mid, 320, 200, fmt="PNG")
    assert png[:4] == b"\x89PNG"
    store.specs[mid]["used"] = time.time() - radar.KEEP_S - 1
    assert store.image(mid) is None
    assert store.image("radar-nope") is None


def test_rain_on_route_tool_and_heads_up():
    # heavy rain on the road from 25 km ahead: ~17 minutes (the trip is 90 km, 60 minutes, straight north)
    dest = _offset(90, 0)
    rt, reg, store, trips, *_ = _tools([(*_offset(30, 0), 5, 55)])
    out = rt.rain_on_route()
    assert out.startswith("No trip is being watched, so around the user: Heavy rain to the north")
    trips.trip = {"name": "Riverton", "lat": dest[0], "lon": dest[1], "started": time.time(),
                  "last_check": 0, "told": set(), "told_arrive": time.time() + 3600}
    out = rt.rain_on_route()
    assert "Heavy rain near Shelbyville, about 17 minutes ahead. Clear after that." in out and "hail" in out
    alerts = rt.trip_weather(trips.trip, reg.position)
    assert alerts == ["Heavy rain ahead near Shelbyville, in about 17 minutes."]
    trips.trip["radar_at"] = 0
    assert rt.trip_weather(trips.trip, reg.position) == []                  # once per stretch
    assert store.tt.routes == 1                                              # one route, reused

    # the trip monitor delivers it with the traffic alerts, kind "weather"
    trips.weather = lambda t, p: ["Heavy rain ahead near Ogdenville, in about 15 minutes."]
    trips.eta.router.route = lambda a, b, detail=False: {               # traffic unchanged
        "seconds": trips.trip["told_arrive"] - time.time(), "meters": 1, "delay_s": 0, "traffic": True, "incidents": []}
    trips.trip["last_check"] = 0
    trips.check()
    got = trips.take_alerts()
    assert [(a["kind"], a["text"]) for a in got] == [("weather", "Heavy rain ahead near Ogdenville, in about 15 minutes.")]


def test_radar_endpoint_and_reply_map(monkeypatch):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).parent))
    from test_remote import call, free_port, start

    port = free_port()
    srv, fake = start(["127.0.0.0/8"], port)
    r, _ = _radar([(*HERE, 10, 45)])
    store = radar.RadarStore(r)
    monkeypatch.setattr(radar, "RADARS", store)
    spec = store.add(*HERE, 50, True, "Radar · 9:35 AM")

    def ask(text, on_text=None):
        fake.tools.turn_map = {"id": spec["id"], "caption": spec["caption"], "url": f"/v1/radar/{spec['id']}.png",
                               "kind": "radar", "refresh_s": 300}
        return "Here's the radar."

    fake.ask = ask
    st, out = call(port, "/v1/ask", {"text": "show me the radar"})
    assert st == 200 and out["map"] == {"id": spec["id"], "url": f"/v1/radar/{spec['id']}.png",
                                        "caption": "Radar · 9:35 AM", "kind": "radar", "refresh_s": 300}

    def get(path):
        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers={"Authorization": "Bearer " + "k" * 40})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.status, resp.headers.get("Content-Type"), resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers.get("Content-Type"), e.read()

    st, ctype, body = get(f"/v1/radar/{spec['id']}.png?w=800&h=480&theme=dark&lat=39.9&lon=-89.7&heading=270")
    assert st == 200 and ctype == "image/jpeg" and Image.open(io.BytesIO(body)).size == (800, 480)
    assert (spec["lat"], spec["lon"]) == (39.9, -89.7)
    st, _, body = get(f"/v1/radar/{spec['id']}.png?lat=abc&lon=999")           # bad numbers: ignored
    assert st == 200
    st, _, body = get("/v1/radar/radar-gone.png")
    assert st == 404 and "expired" in json.loads(body)["error"]
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/radar/{spec['id']}.png")
    try:
        urllib.request.urlopen(req, timeout=10)
        raise AssertionError("no key must be refused")
    except urllib.error.HTTPError as e:
        assert e.code in (401, 403)
