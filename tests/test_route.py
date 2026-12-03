import time
from types import SimpleNamespace

import httpx

from jarvis.tools import ToolRegistry
from jarvis.tools import route


def test_parse_location():
    p = route.parse_location({"lat": 39.6, "lon": -89.5, "accuracy_m": 8, "speed_mps": 29.1,
                              "heading_deg": 182, "altitude_m": 370, "age_s": 3, "time": "2026-11-23T20:41:07Z"})
    assert p["lat"] == 39.6 and p["lon"] == -89.5 and p["speed_mps"] == 29.1
    assert abs(p["at"] - (time.time() - 3)) < 1
    assert route.parse_location(None) is None
    assert route.parse_location({"lat": "x", "lon": 1}) is None
    assert route.parse_location({"lat": 95, "lon": 1}) is None
    assert route.parse_location({"lat": 0, "lon": 0}) is None          # "no fix" placeholder
    assert route.parse_location({"latitude": 39.6, "longitude": -89.5})["lon"] == -89.5


def test_position_note():
    p = route.parse_location({"lat": 39.6, "lon": -89.5, "accuracy_m": 8, "speed_mps": 29.1, "heading_deg": 182})
    note = route.position_note(p, in_car=True)
    assert "39.6" not in note and "driving at about 65 mph heading south" in note   # no coordinates
    assert "get_eta" in note and "where_am_i" in note
    assert route.position_note(p, True, place="home").startswith(" The user is at home right now, driving")
    parked = route.parse_location({"lat": 39.6, "lon": -89.5, "speed_mps": 0})
    assert "stopped" in route.position_note(parked, in_car=True)
    assert route.position_note(None, True) == ""


class FakeRouter:
    traffic = True

    def __init__(self):
        self.calls = []

    def geocode(self, q, near=None):
        self.calls.append(("geo", q, near))
        return {"lat": 39.61, "lon": -89.54, "name": "Springfield, IL"} if "nowhere" not in q else None

    def route(self, a, b):
        self.calls.append(("route", a, b))
        return {"seconds": 24 * 60, "meters": 30000, "delay_s": 180, "traffic": True}


def _eta(places=None):
    reg = ToolRegistry()
    r = FakeRouter()
    return reg, r, route.Eta(reg, r, places if places is not None else {"home": "123 Main St, Springfield NE"})


def test_eta_from_car_position():
    reg, r, eta = _eta()
    reg.position = route.parse_location({"lat": 39.2, "lon": -89.0, "age_s": 2})
    out = eta.get_eta("home")
    assert out.startswith("Driving to home from the user's current position: 24 minutes, 19 miles; arriving around")
    assert "3 minutes of traffic delay" in out
    assert r.calls[0] == ("geo", "123 Main St, Springfield NE", (39.2, -89.0))   # saved place, biased near the car
    assert r.calls[1][1] == (39.2, -89.0)


def test_eta_without_position_starts_at_home():
    reg, r, eta = _eta()
    out = eta.get_eta("Springfield airport")
    assert "from home" in out and r.calls[0][1] == "123 Main St, Springfield NE"
    reg.position = {"lat": 39.2, "lon": -89.0, "at": time.time() - 3600}   # stale fix: not "now"
    assert "from home" in eta.get_eta("Springfield airport")


def test_eta_errors():
    reg, r, eta = _eta(places={})
    assert eta.get_eta("Springfield").startswith("NO POSITION")
    reg.position = route.parse_location({"lat": 39.2, "lon": -89.0})
    assert "Couldn't find 'nowhere land'" in eta.get_eta("nowhere land")


def test_formatting():
    assert route.duration_text(60 * 95) == "1 hour 35 minutes" and route.duration_text(20) == "1 minute"
    assert route.distance_text(1609.344 * 3.25, True) == "3.2 miles" and route.distance_text(25000, False) == "25 km"


def test_router_tomtom_and_osrm():
    seen = []

    def handler(req: httpx.Request):
        seen.append(req.url)
        if "tomtom.com/search" in str(req.url):
            return httpx.Response(200, json={"results": [{"type": "POI", "position": {"lat": 39.3, "lon": -88.9},
                                                          "poi": {"name": "Eppley Airfield", "categories": ["airport"]},
                                                          "address": {"municipality": "Springfield",
                                                                      "freeformAddress": "1 Airport Rd, Springfield"}}]})
        if "tomtom.com/routing" in str(req.url):
            return httpx.Response(200, json={"routes": [{"summary": {"travelTimeInSeconds": 1500,
                                                                     "lengthInMeters": 40000, "trafficDelayInSeconds": 60}}]})
        if "project-osrm.org" in str(req.url):
            return httpx.Response(200, json={"code": "Ok", "routes": [{"duration": 1400, "distance": 39000}]})
        return httpx.Response(404)

    http = httpx.Client(transport=httpx.MockTransport(handler))
    tt = route.Router("KEY", http=http)
    assert tt.geocode("Springfield airport", near=(39.6, -89.5))["name"] == "Eppley Airfield, Springfield"
    assert tt.route((39.6, -89.5), (39.3, -88.9)) == {"seconds": 1500, "meters": 40000, "delay_s": 60, "traffic": True}
    assert "traffic=true" in str(seen[-1]) and "39.6,-89.5:39.3,-88.9" in str(seen[-1])
    free = route.Router("", http=http)
    assert free.route((39.6, -89.5), (39.3, -88.9))["traffic"] is False
    assert "-89.5,39.6;-88.9,39.3" in str(seen[-1])                          # OSRM is lon,lat
    assert free.geocode("39.25, -88.94") == {"lat": 39.25, "lon": -88.94, "name": "39.25, -88.94"}


def test_registered_with_home_default():
    cfg = SimpleNamespace(raw={}, assistant=SimpleNamespace(home_location="Springfield, Illinois", units="imperial"))
    reg = ToolRegistry()
    route.register(reg, cfg)
    assert "get_eta" in reg.names() and "home" in reg.get("get_eta").description
    # no TomTom key: no watch_trip, and get_eta doesn't point at it
    assert "watch_trip" not in reg.names() and "watch_trip" not in reg.get("get_eta").description


def test_departures_start_a_trip_and_questions_get_the_eta():
    cfg = SimpleNamespace(raw={"route": {"tomtom_key": "k"}},
                          assistant=SimpleNamespace(home_location="Springfield, Illinois", units="imperial"))
    reg = ToolRegistry()
    route.register(reg, cfg)
    watch, eta = reg.get("watch_trip").description, reg.get("get_eta").description
    assert "driving" in watch and "on their way" in watch and "beginning a trip" in watch
    assert "wants to hear about traffic" not in watch and "Don't wait to be asked" in watch
    assert "don't also call get_eta" in watch
    assert "use watch_trip instead" in eta and "Only for questions" in eta


# ---------------------------------------------------------------- watching a trip
class Clock:
    def __init__(self):
        self.t = time.time()

    def __call__(self):
        return self.t


class TrafficRouter:
    """Each route() answers with the next scripted (seconds, incidents)."""
    traffic = True

    def __init__(self, script):
        self.script, self.calls = list(script), 0

    def geocode(self, q, near=None):
        return {"lat": 39.30, "lon": -88.89, "name": "Eppley Airfield"}

    def route(self, a, b, detail=False):
        self.calls += 1
        secs, inc = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        return {"seconds": secs, "meters": 60000, "delay_s": sum(i["delay_s"] for i in inc), "traffic": True,
                "incidents": inc}


def _jam(id_, delay, ahead=9000, kind="jam", road="I-680"):
    return {"id": id_, "kind": kind, "delay_s": delay, "ahead_m": ahead, "road": road}


def _trip(script, clock):
    reg = ToolRegistry()
    router = TrafficRouter(script)
    eta = route.Eta(reg, router, {"home": "x"})
    got = []
    mon = route.TripMonitor(eta, on_alert=got.append, clock=clock)
    mon._ensure_thread = lambda: None          # drive check() by hand
    mon.set_position({"lat": 39.43, "lon": -89.49, "at": clock()})
    return mon, router, got


def test_trip_alerts_on_slower_faster_and_new_slowdowns():
    clk = Clock()
    mon, router, got = _trip([(50 * 60, [])], clk)
    out = mon.watch_trip("Eppley Airfield")
    assert out.startswith("Now watching traffic to Eppley Airfield: 50 minutes") and "Traffic is light" in out

    def step(secs, inc, minutes=2):
        clk.t += minutes * 60
        mon.set_position({"lat": 39.43, "lon": -89.49, "at": clk.t})
        router.script = [(secs, inc)]
        mon.check()

    step(48 * 60, [])                                   # on schedule: 2 min passed, 2 min less to go
    assert got == []
    step(53 * 60, [_jam("j1", 7 * 60)])                 # a jam: arrival 7 min later
    assert len(got) == 1 and got[0].startswith("Traffic update: a traffic jam on I-680 about 5.6 miles ahead, "
                                               "adding about 7 minutes. You'll now reach Eppley Airfield around")
    assert "about 7 minutes later" in got[0]
    step(51 * 60, [_jam("j1", 7 * 60)])                 # same jam, nothing new
    assert len(got) == 1
    step(51 * 60 - 60 * 4, [_jam("j1", 7 * 60), _jam("w2", 200, kind="road work", road="US-275")])
    assert got[1].startswith("Heads up: road work on US-275") and "Still arriving" in got[1]
    step(36 * 60, [])                                   # cleared: 7+ minutes earlier
    assert got[2].startswith("Good news, traffic has eased") and "earlier" in got[2]
    assert [a["kind"] for a in mon.take_alerts()] == ["slower", "incident", "faster"] and mon.take_alerts() == []


def test_trip_checks_are_rate_limited_and_end_on_arrival_or_silence():
    clk = Clock()
    mon, router, got = _trip([(30 * 60, [])], clk)
    mon.watch_trip("airport")
    calls = router.calls
    clk.t += 30
    mon.check()
    assert router.calls == calls                        # not due yet (every 2 minutes)
    mon.set_position({"lat": 39.3001, "lon": -88.8901, "at": clk.t + 200})
    clk.t += 200
    mon.check()
    assert mon.trip is None                             # arrived (within 400 m)
    # a phone that stops reporting ends the trip after 30 minutes
    mon.set_position({"lat": 39.43, "lon": -89.49, "at": clk.t})
    mon.watch_trip("airport")
    clk.t += 31 * 60
    mon.check()
    assert mon.trip is None and got == []


def test_trip_ends_on_the_first_fix_at_the_destination():
    """The phone stops sending soon after parking, so arrival is checked on every fix, not on the 2-minute
    traffic check, and a stop near a big destination (a lot, an airport) counts too."""
    clk = Clock()
    mon, router, _ = _trip([(30 * 60, [])], clk)
    mon.watch_trip("airport")                           # Eppley Airfield is at 39.30, -88.89
    clk.t += 20                                         # long before the next traffic check
    mon.set_position({"lat": 39.3015, "lon": -88.8905, "speed_mps": 12, "at": clk.t})     # ~170 m, still moving
    assert mon.trip is None
    mon.watch_trip("airport")
    mon.set_position({"lat": 39.306, "lon": -88.89, "speed_mps": 15, "at": clk.t})        # ~670 m, driving past
    assert mon.trip is not None
    mon.set_position({"lat": 39.306, "lon": -88.89, "speed_mps": 0.3, "at": clk.t})       # parked there
    assert mon.trip is None
    mon.watch_trip("airport")
    mon.set_position({"lat": 39.3015, "lon": -88.8905, "at": clk.t - 20 * 60})           # an old fix: no
    assert mon.trip is not None


def test_ways_of_saying_home_go_to_the_saved_home():
    eta = route.Eta(ToolRegistry(), FakeRouter(), {"home": "39.6, -89.5", "work": "Springfield"})
    for said in ["home", "Home.", "my home", "my house", "the house", "our house", "back home", "take me home",
                 "go home", "navigate home", "home address", "Take me back home please", "home base"]:
        assert eta._place(said) == "39.6, -89.5", said
    for said in ["House of Pizza", "the home depot", "Peoria", "work"]:
        assert eta._place(said) != "39.6, -89.5", said
    assert route.Eta(ToolRegistry(), FakeRouter(), {})._place("my house") == "my house"   # no home set


def test_a_far_match_is_flagged():
    clk = Clock()
    mon, router, _ = _trip([(3 * 3600, [])], clk)
    router.geocode = lambda q, near=None: {"lat": 37.83, "lon": -87.82, "name": "Country Club, MO"}
    out = mon.watch_trip("the country club")
    assert "Country Club, MO (about 1" in out and "picked the wrong place" in out
    router.geocode = lambda q, near=None: {"lat": 39.30, "lon": -88.89, "name": "Eppley Airfield"}
    assert "away" not in mon.watch_trip("airport")       # ~50 km: nothing said


def test_trip_status_and_no_position():
    clk = Clock()
    mon, router, got = _trip([(40 * 60, [_jam("j1", 240)])], clk)
    assert "No trip is being watched" in mon.trip_status()
    first = mon.watch_trip("airport")
    assert "Ahead: a traffic jam on I-680" in first
    router.script = [(44 * 60, [_jam("j1", 240), _jam("j2", 90, ahead=500, road="")])]
    st = mon.trip_status()
    assert st.startswith("To Eppley Airfield: 44 minutes left") and "4 minutes later than before" in st
    assert "a traffic jam just ahead, adding about 2 minutes" in st
    assert mon.end_trip().startswith("Stopped watching") and mon.trip is None
    mon.position = None
    assert mon.watch_trip("airport").startswith("NO POSITION")


def test_incidents_from_tomtom_route():
    pts = [{"latitude": 39.0, "longitude": -89.0}, {"latitude": 39.01, "longitude": -89.0},
           {"latitude": 39.02, "longitude": -89.0}]
    rt = {"legs": [{"points": pts}],
          "guidance": {"instructions": [{"pointIndex": 0, "street": "Main St"},
                                        {"pointIndex": 1, "street": "Dodge St", "roadNumbers": ["US-6 W"]}]},
          "sections": [{"sectionType": "TRAVEL_MODE"},
                       {"sectionType": "TRAFFIC", "startPointIndex": 2, "simpleCategory": "ROAD_WORK",
                        "delayInSeconds": 200, "eventId": "E1"}]}
    (i,) = route.incidents_on(rt)
    assert i["id"] == "E1" and i["kind"] == "road work" and i["road"] == "US-6" and 2200 < i["ahead_m"] < 2250


def test_save_place_and_where_am_i(tmp_path):
    reg = ToolRegistry()

    class Rev(FakeRouter):
        def reverse(self, lat, lon):
            return "1200 Main St, Springfield, Illinois"

    eta = route.Eta(reg, Rev(), {"home": "Springfield, Illinois"}, saved_path=tmp_path / "places.json")
    assert "No GPS fix" in eta.where_am_i() and eta.save_place("home").startswith("NO POSITION")
    reg.position = route.parse_location({"lat": 39.6089, "lon": -89.5604, "accuracy_m": 10, "speed_mps": 0})
    w = eta.where_am_i()
    assert w.startswith("The user is at 1200 Main St, Springfield, Illinois") and "39.6" not in w
    assert eta.save_place("my Home").startswith("Saved this spot as 'home'")
    assert eta.where_am_i().startswith("The user is at home (a saved place)")
    # 100 m away still counts as home; a mile away doesn't
    assert eta.place_at({"lat": 39.6098, "lon": -89.5604, "accuracy_m": 10}) == "home"
    assert eta.place_at({"lat": 39.63, "lon": -89.5604, "accuracy_m": 10}) == ""
    # kept across restarts, and travel times to "home" use the exact spot
    again = route.Eta(reg, FakeRouter(), {"home": "Springfield, Illinois"}, saved_path=tmp_path / "places.json")
    assert again._place("home") == "39.6089, -89.5604"
    reg.position = route.parse_location({"lat": 39.6, "lon": -89.5, "accuracy_m": 300})
    assert eta.save_place("work").startswith("NOT SAVED")


def test_guide_returns_points_and_steps():
    payload = {"routes": [{
        "summary": {"travelTimeInSeconds": 600, "lengthInMeters": 5000, "trafficDelayInSeconds": 30},
        "legs": [{"points": [{"latitude": 39.123456, "longitude": -89.1}, {"latitude": 39.2, "longitude": -89.2}]}],
        "guidance": {"instructions": [
            {"routeOffsetInMeters": 0, "point": {"latitude": 39.1, "longitude": -89.1},
             "maneuver": "DEPART", "message": "Leave from Main Street", "street": "Main Street"},
            {"routeOffsetInMeters": 2000, "point": {"latitude": 39.15, "longitude": -89.15},
             "maneuver": "ROUNDABOUT_RIGHT", "message": "Take the 2nd exit", "roundaboutExitNumber": 2},
            {"routeOffsetInMeters": 5000, "point": {"latitude": 39.2, "longitude": -89.2},
             "maneuver": "ARRIVE_RIGHT", "message": "Your destination is on the right"}]}}]}
    seen = {}

    def handler(req):
        seen.update(req.url.params)
        return httpx.Response(200, json=payload)

    r = route.Router("key", http=httpx.Client(transport=httpx.MockTransport(handler)))
    g = r.guide((39.1, -89.1), (39.2, -89.2))
    assert seen["instructionsType"] == "text"
    assert g["duration_s"] == 600 and g["distance_m"] == 5000 and g["traffic_delay_s"] == 30
    assert g["points"][0] == [39.12346, -89.1]
    assert [s["maneuver"] for s in g["steps"]] == ["DEPART", "ROUNDABOUT_RIGHT", "ARRIVE_RIGHT"]
    assert g["steps"][1]["roundabout_exit"] == 2 and "exit" not in g["steps"][1]
    assert g["steps"][2]["street"] == ""


def test_guide_needs_tomtom():
    import pytest
    with pytest.raises(RuntimeError):
        route.Router("").guide((0, 0), (1, 1))


def test_watch_trip_replies():
    """The tool's replies, pinned (start() shares its code path with POST /v1/trip)."""
    clock = Clock()
    mon, router, _ = _trip([(1800, [])], clock)
    out = mon.watch_trip("Eppley")
    assert out.startswith("Now watching traffic to Eppley Airfield: 30 min") and "Traffic is light." in out
    assert out.endswith("Jarvis will speak up if the arrival time changes by 5 minutes or more, or something new "
                        "comes up ahead. Confirm briefly with the ETA.")
    assert mon.summary()["destination"] == "Eppley Airfield"

    router.geocode = lambda q, near=None: None
    assert mon.watch_trip("Nowhere") == "Couldn't find 'Nowhere' on the map. Ask the user for a fuller address."

    def down(*a, **k):
        raise ConnectionError("x")

    router.geocode = down
    assert mon.watch_trip("Eppley") == ("Error: the routing service didn't answer (ConnectionError). Tell the user "
                                        "to try again.")
    mon.position = None
    assert mon.watch_trip("Eppley").startswith("NO POSITION: there's no fresh GPS fix from the phone")
    router.traffic = False
    assert mon.watch_trip("Eppley").startswith("NOT AVAILABLE: watching traffic needs a TomTom key")


# ---------------------------------------------------------------- map results must match what was asked
def _poi(name, town, state="IL", cats=("restaurant",), kind="POI"):
    return {"type": kind, "position": {"lat": 39.8, "lon": -89.6}, "poi": {"name": name, "categories": list(cats)},
            "address": {"municipality": town, "countrySubdivision": state,
                        "freeformAddress": f"1 Main Street, {town}, {state}"}}


def test_best_match_refuses_a_place_that_isnt_what_was_asked():
    # an unknown cafe: the search's nearest guesses (a gym elsewhere, a drive-in in the right town, a street with
    # one word the same) are all refused
    guesses = [_poi("Fit in the City", "Shelbyville", cats=("fitness club",)),
               _poi("Starlite Drive-in Theater", "Riverton", cats=("cinema",)),
               {"type": "Street", "position": {"lat": 39.8, "lon": -89.6},
                "address": {"streetName": "Corner Grove Lane", "municipality": "Springfield", "countrySubdivision": "IL",
                            "freeformAddress": "Corner Grove Lane, Springfield, IL"}}]
    assert route.best_match("the Corner Cup in Riverton Illinois", guesses) is None
    assert route.best_match("Corner Cup", guesses) is None
    # the real thing is taken, wherever the search ranked it
    real = _poi("The Corner Cup", "Riverton", cats=("cafe",))
    assert route.best_match("the Corner Cup in Riverton Illinois", guesses + [real]) is real
    assert route.best_match("corner cup", [real]) is real


def test_best_match_names_kinds_addresses_and_states():
    caseys = _poi("Casey's General Store", "Springfield", cats=("petrol station",))
    assert route.best_match("Caseys", [caseys]) is caseys
    assert route.best_match("gas station", [caseys]) is caseys                 # the kind of place counts
    addr = {"type": "Point Address", "position": {"lat": 39.8, "lon": -89.6},
            "address": {"streetNumber": "1502", "streetName": "Elm Avenue", "municipality": "Springfield",
                        "countrySubdivision": "IL", "postalCode": "62700",
                        "freeformAddress": "1502 Elm Avenue, Springfield, IL 62700"}}
    assert route.best_match("1502 Elm Ave. Apt #13 Springfield, IL 62700-1234", [addr]) is addr
    assert route.best_match("1502 Oak Ave Springfield", [addr]) is None
    # a state that was named is required; with none named, the home state's match comes first
    there, here = _poi("Dairy Queen", "Capital City", "WI"), _poi("Dairy Queen", "Springfield", "IL")
    assert route.best_match("Dairy Queen", [there, here], home_state="IL") is here
    assert route.best_match("Dairy Queen", [there, here]) is there
    assert route.best_match("Dairy Queen, Wisconsin", [here, there], home_state="IL") is there
    assert route.best_match("Dairy Queen in Capital City", [here, there]) is there
    town = {"type": "Geography", "position": {"lat": 39.8, "lon": -89.6},
            "address": {"municipality": "Riverton", "countrySubdivision": "IL", "freeformAddress": "Riverton, IL"}}
    assert route.best_match("Riverton, Illinois", [town]) is town


def test_state_of():
    assert route.state_of("102 Main St, Springfield, IL 62700") == "IL"
    assert route.state_of("Springfield, Illinois") == "IL"
    assert route.state_of("coffee near me") == "" and route.state_of("somewhere to drop in") == ""


def test_geocode_says_not_found_rather_than_guessing():
    def handler(req):
        return httpx.Response(200, json={"results": [_poi("Fit in the City", "Shelbyville", cats=("fitness club",))]})

    tt = route.Router("KEY", http=httpx.Client(transport=httpx.MockTransport(handler)))
    assert tt.geocode("the Corner Cup in Riverton Illinois", near=(39.8, -89.6)) is None


def test_default_city_and_state_pinpoint_a_place_said_without_them():
    from urllib.parse import unquote

    asked, town_at = [], {"lat": 40.05, "lon": -89.6}      # the default town, ~28 km from the user

    def handler(req):
        q = unquote(req.url.path.rsplit("/", 1)[-1]).removesuffix(".json")
        asked.append(q)

        def diner(town, at):
            return {"type": "POI", "position": at, "poi": {"name": "Main Street Diner", "categories": ["restaurant"]},
                    "address": {"municipality": town, "countrySubdivision": "IL",
                                "freeformAddress": f"1 Main St, {town}, IL"}}
        if q == "Shelbyville, IL":           # where the default town is
            return httpx.Response(200, json={"results": [{"type": "Geography", "position": town_at,
                                                          "address": {"municipality": "Shelbyville",
                                                                      "countrySubdivision": "IL",
                                                                      "freeformAddress": "Shelbyville, IL"}}]})
        if "Shelbyville" in q:               # the search made from the default town
            return httpx.Response(200, json={"results": [diner("Shelbyville", town_at)]})
        return httpx.Response(200, json={"results": [diner("Ogdenville", {"lat": 39.81, "lon": -89.6})]})

    def router(**kw):
        return route.Router("KEY", http=httpx.Client(transport=httpx.MockTransport(handler)), **kw)

    # no town said: the default town's diner (searched for from there), not the nearer one elsewhere
    tt = router(default_city="Shelbyville", home_state="IL")
    assert tt.geocode("Main Street Diner", near=(39.8, -89.6))["name"] == "Main Street Diner, Shelbyville"
    assert "Shelbyville, IL" in asked                      # the town was looked up once...
    asked.clear()
    tt.geocode("Main Street Diner", near=(39.8, -89.6))
    assert "Shelbyville, IL" not in asked                  # ...and remembered
    # a town said: left alone (one search)
    asked.clear()
    assert tt.geocode("Main Street Diner in Ogdenville", near=(39.8, -89.6))["name"] == "Main Street Diner, Ogdenville"
    assert len(asked) == 1
    # far from the default town (a road trip): the nearest one
    assert tt.geocode("Main Street Diner", near=(36.0, -89.6))["name"] == "Main Street Diner, Ogdenville"
    # no defaults: one search, the nearest match
    asked.clear()
    assert router().geocode("Main Street Diner", near=(39.8, -89.6))["name"] == "Main Street Diner, Ogdenville"
    assert len(asked) == 1


def test_default_state_setting_and_where_said():
    assert route.state_code("Illinois") == "IL" and route.state_code("il") == "IL" and route.state_code("Gotham") == ""
    assert route.names_where("Diner in Springfield") and route.names_where("12 Oak St, Springfield")
    assert route.names_where("Diner IL") and not route.names_where("Main Street Diner")
