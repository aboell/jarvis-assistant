import json
from datetime import datetime

import httpx

from jarvis.tools import ToolRegistry
from jarvis.tools import explore, route

HERE = {"lat": 39.4333, "lon": -89.4981, "age_s": 2, "accuracy_m": 8}


def _poi(name, lat, lon, dist, hours=None, charging=None, street="1 Main St", town="Springfield"):
    p = {"name": name}
    if hours:
        p["openingHours"] = hours
    out = {"poi": p, "address": {"streetNameAndNumber": street, "municipality": town},
           "position": {"lat": lat, "lon": lon}, "dist": dist}
    if charging:
        out["dataSources"] = {"chargingAvailability": {"id": charging}}
    return out


def _hours(start, end):
    def p(t):
        return {"date": t.strftime("%Y-%m-%d"), "hour": t.hour, "minute": t.minute}
    return {"mode": "nextSevenDays", "timeRanges": [{"startTime": p(start), "endTime": p(end)}]}


def _tomtom(handler):
    calls = []

    def h(req: httpx.Request):
        calls.append(req)
        return handler(req)

    router = route.Router("k" * 32, http=httpx.Client(transport=httpx.MockTransport(h)))
    return router, calls


def _explorer(handler, remote=True):
    router, calls = _tomtom(handler)
    reg = ToolRegistry()
    reg.remote = remote
    reg.position = route.parse_location(HERE)
    eta = route.Eta(reg, router, {"home": "39.5, -89.6"})
    trips = route.TripMonitor(eta)
    maps = explore.MapStore()
    ex = explore.Explorer(reg, eta, trips, explore.TomTom(router), maps)
    return ex, reg, calls, maps


def test_open_text():
    now = datetime(2026, 11, 23, 14, 0)
    assert explore.open_text(_hours(datetime(2026, 11, 23, 6), datetime(2026, 11, 23, 21)), now) == "open until 9 PM"
    assert explore.open_text(_hours(datetime(2026, 11, 23, 0), datetime(2026, 11, 30, 0)), now) == "open 24 hours"
    assert explore.open_text(_hours(datetime(2026, 11, 24, 6, 30), datetime(2026, 11, 24, 21)), now) == \
        "closed, opens tomorrow at 6:30 AM"
    assert explore.open_text(None, now) == ""


def test_find_nearby_ranks_by_drive_time_with_map_and_places():
    def handler(req):
        if "/search/2/search/" in req.url.path:
            assert req.url.params["idxSet"] == "POI" and req.url.params["lat"] == "39.4333"
            return httpx.Response(200, json={"results": [
                _poi("Far Shell", 39.40, -89.40, 900),          # closest as the crow flies ...
                _poi("Speedway", 39.44, -89.50, 1500, hours=_hours(datetime(2026, 1, 1), datetime(2030, 1, 1)))]})
        if req.url.path == "/routing/matrix/2":
            body = json.loads(req.content)
            assert len(body["destinations"]) == 2 and body["options"]["traffic"] == "live"
            return httpx.Response(200, json={"data": [   # ... but slower to drive to
                {"destinationIndex": 0, "routeSummary": {"travelTimeInSeconds": 900, "lengthInMeters": 9000}},
                {"destinationIndex": 1, "routeSummary": {"travelTimeInSeconds": 240, "lengthInMeters": 1600}}]})
        raise AssertionError(req.url)

    ex, reg, calls, maps = _explorer(handler)
    out = ex.find_nearby("gas station")
    assert out.index("1. Speedway") < out.index("2. Far Shell")
    assert "4 minutes drive (1.0 miles)" in out and "open" in out
    assert "39.4" not in out                                    # no coordinates for the model to read out
    assert reg.turn_places[0]["name"] == "Speedway" and reg.turn_places[0]["drive_minutes"] == 4
    assert reg.turn_map["id"] in maps.specs
    kinds = [m["kind"] for m in maps.specs[reg.turn_map["id"]]["markers"]]
    assert kinds == ["you", "place", "place"]
    # "take me to the second one" -> the phone gets the destination
    assert "starting on the phone" in ex.navigate_to("the second one")
    assert reg.turn_navigate["name"] == "Far Shell" and reg.turn_navigate["lat"] == 39.40
    # a new navigation somewhere else ends the trip still being watched
    ex.trips.trip = {"name": "Eppley Airfield", "lat": 39.3, "lon": -88.89}
    assert "trip to Eppley Airfield that was being watched has ended" in ex.navigate_to("number one")
    assert ex.trips.trip is None
    for said, name in [("number one", "Speedway"), ("2", "Far Shell"), ("the last one", "Far Shell"),
                       ("that one", "Speedway"), ("the Shell", "Far Shell")]:
        assert ex._pick(said)["name"] == name, said


def test_find_nearby_ev_chargers_show_free_plugs():
    def handler(req):
        if "/search/2/search/" in req.url.path:
            assert "electric vehicle station" in req.url.path
            return httpx.Response(200, json={"results": [_poi("ChargePoint", 39.44, -89.5, 300, charging="abc")]})
        if req.url.path == "/routing/matrix/2":
            return httpx.Response(200, json={"data": [
                {"destinationIndex": 0, "routeSummary": {"travelTimeInSeconds": 120, "lengthInMeters": 800}}]})
        if req.url.path.endswith("chargingAvailability.json"):
            return httpx.Response(200, json={"connectors": [
                {"total": 4, "availability": {"current": {"available": 3},
                                              "perPowerLevel": [{"powerKW": 50.0}]}}]})
        raise AssertionError(req.url)

    ex, *_ = _explorer(handler)
    assert "3 of 4 plugs free, up to 50 kW" in ex.find_nearby("EV charger")


def test_find_nearby_unavailable_and_along_route():
    ex, *_ = _explorer(lambda req: httpx.Response(500))
    assert ex.find_nearby("cheapest gas prices").startswith("NOT AVAILABLE")
    assert ex.find_nearby("free parking spots").startswith("NOT AVAILABLE")
    assert ex.find_nearby("coffee").startswith("Error: the map service")

    def handler(req):
        if "/calculateRoute/" in req.url.path:
            return httpx.Response(200, json={"routes": [{"legs": [{"points": [
                {"latitude": 39.4 - i / 100, "longitude": -89.4} for i in range(900)]}]}]})
        if "searchAlongRoute" in req.url.path:
            assert len(json.loads(req.content)["route"]["points"]) <= 452
            return httpx.Response(200, json={"results": [{**_poi("Cubby's", 39.3, -88.9, 58000), "detourTime": 125}]})
        if req.url.path == "/routing/matrix/2":
            return httpx.Response(200, json={"data": [
                {"destinationIndex": 0, "routeSummary": {"travelTimeInSeconds": 2700, "lengthInMeters": 58000}}]})
        raise AssertionError(req.url)

    ex, *_ = _explorer(handler)
    ex.trips.trip = {"name": "Eppley Airfield", "lat": 39.3, "lon": -88.89}
    out = ex.find_nearby("gas on the way")
    assert "along the way to Eppley Airfield" in out and "a 2 minutes detour" in out


def test_traffic_report_for_a_road():
    def handler(req):
        p = req.url.path
        if "/search/2/search/" in p:
            assert req.url.params["idxSet"] == "Str"
            return httpx.Response(200, json={"results": [{"address": {"streetName": "I-55 West", "municipality": "Springfield"},
                                                          "position": {"lat": 39.22, "lon": -89.0}}]})
        if "flowSegmentData" in p:
            assert req.url.params["unit"] == "MPH"
            return httpx.Response(200, json={"flowSegmentData": {"currentSpeed": 30, "freeFlowSpeed": 65}})
        if "incidentDetails" in p:
            return httpx.Response(200, json={"incidents": [
                {"geometry": {"coordinates": [[-89.01, 39.221], [-89.0, 39.22]]},
                 "properties": {"iconCategory": 1, "magnitudeOfDelay": 3, "events": [{"description": "Accident"}],
                                "from": "72nd St", "to": "84th St", "roadNumbers": ["I-55"], "delay": 540}},
                {"geometry": {"coordinates": [[-89.2, 39.3]]},
                 "properties": {"iconCategory": 9, "magnitudeOfDelay": 0, "events": [{"description": "Roadworks"}],
                                "from": "Maple", "to": "Blondo", "roadNumbers": []}}]})
        raise AssertionError(req.url)

    ex, reg, calls, maps = _explorer(handler)
    out = ex.traffic_report(road="I-55")
    assert "I-55 near Springfield: slow, about 30 mph (normally 65)" in out
    assert "Accident on I-55 between 72nd St and 84th St, about 9 minutes delay" in out
    assert "Roadworks" not in out                       # not on I-55
    assert reg.turn_map is not None


def test_compare_travel_times_and_navigate_at_desk():
    def handler(req):
        if "/search/2/search/" in req.url.path:
            name = req.url.path.split("/")[-1].removesuffix(".json")
            lat = 39.1 if "Costco" in name else 39.2
            return httpx.Response(200, json={"results": [{"poi": {"name": name}, "address": {"municipality": "Springfield"},
                                                          "position": {"lat": lat, "lon": -89.0}}]})
        if req.url.path == "/routing/matrix/2":
            return httpx.Response(200, json={"data": [
                {"destinationIndex": 0, "routeSummary": {"travelTimeInSeconds": 1800, "lengthInMeters": 40000}},
                {"destinationIndex": 1, "routeSummary": {"travelTimeInSeconds": 1200, "lengthInMeters": 30000,
                                                         "trafficDelayInSeconds": 300}}]})
        raise AssertionError(req.url)

    ex, reg, *_ = _explorer(handler, remote=False)
    out = ex.compare_travel_times("Costco or Walmart")
    assert out.index("Walmart, Springfield: 20 minutes") < out.index("Costco, Springfield: 30 minutes")
    assert "includes 5 minutes of traffic" in out
    assert ex.navigate_to("Walmart").startswith("NOT DONE")     # navigation needs the phone
    assert reg.turn_navigate is None


def test_map_render_and_store():
    maps = explore.MapStore()
    seen = []
    maps.listeners.append(seen.append)
    spec = maps.add([{"lat": 39.43, "lon": -89.5, "kind": "you"},
                     {"lat": 39.30, "lon": -88.89, "kind": "place", "label": "1", "name": "Eppley"}], "Test")
    assert seen == [{"id": spec["id"], "caption": "Test"}]
    png = maps.png(spec["id"], 320, 200)                  # no TomTom: markers on a plain background
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert maps.png("nope") is None
    assert explore.fit_zoom(spec["markers"], 640, 400) < explore.fit_zoom(spec["markers"][:1], 640, 400)


def test_registered_only_with_tomtom_key():
    reg = ToolRegistry()
    eta = route.Eta(reg, route.Router(""), {})
    assert explore.register(reg, eta, None) is None and reg.get("find_nearby") is None
    eta = route.Eta(reg, route.Router("k" * 32), {})
    assert explore.register(reg, eta, route.TripMonitor(eta)) is not None
    for name in ("find_nearby", "traffic_report", "compare_travel_times", "show_map", "navigate_to"):
        assert reg.get(name) is not None, name
