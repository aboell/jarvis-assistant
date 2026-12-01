import struct
from types import SimpleNamespace

import pytest

from jarvis.tools import ToolRegistry
from jarvis.tools import home

CONF = {"devices": [
    {"name": "Master Bedroom TV", "kind": "roku", "host": "10.0.0.1", "aliases": ["bedroom tv"]},
    {"name": "Garage TV", "kind": "roku", "host": "10.0.0.2"},
    {"name": "Basement TV", "kind": "androidtv", "host": "10.0.0.3"},
    {"name": "Basement soundbar", "kind": "bose", "host": "10.0.0.4", "aliases": ["bose"]},
    {"name": "Kitchen speaker", "kind": "cast", "host": "10.0.0.5"},
    {"name": "Sam's Office speaker", "kind": "cast", "host": "10.0.0.6"},
    {"name": "Alex's Office speaker", "kind": "cast", "host": "10.0.0.7"},
    {"name": "Printer", "kind": "printer", "host": "10.0.0.8"},
]}


@pytest.fixture
def house():
    return home.Home(CONF)


def names(devs):
    return [d.name for d in devs]


def test_find_by_name_alias_and_room(house):
    assert names(house.find("kitchen speaker")) == ["Kitchen speaker"]
    assert names(house.find("bedroom tv")) == ["Master Bedroom TV"]
    assert names(house.find("the garage tv")) == ["Garage TV"]
    assert names(house.find("Sam's office speaker")) == ["Sam's Office speaker"]
    assert names(house.find("bose")) == ["Basement soundbar"]


def test_find_groups_and_ambiguity(house):
    assert len(house.find("all speakers")) == 4                 # three Cast speakers and the Bose
    assert set(names(house.find("tvs"))) == {"Master Bedroom TV", "Garage TV", "Basement TV"}
    assert set(names(house.find("office speaker"))) == {"Sam's Office speaker", "Alex's Office speaker"}
    assert house.find("lights") == []                            # no Lutron here
    assert names(house.find("printer")) == ["Printer"]


def test_pct():
    assert home.pct("40") == 40
    assert home.pct("40%") == 40
    assert home.pct("up", 30, 10) == 40
    assert home.pct("down 5", 30) == 25
    assert home.pct("150") == 100
    assert home.pct("loud") is None


def test_ipp_request_and_parse():
    req = home.Printer.request("10.0.0.8")
    assert req[:4] == bytes([1, 1, 0, 0x0B]) and req.endswith(b"\x03")

    def attr(tag, name, value):
        n = name.encode()
        v = struct.pack(">i", value) if isinstance(value, int) else value.encode()
        return bytes([tag]) + struct.pack(">H", len(n)) + n + struct.pack(">H", len(v)) + v

    resp = struct.pack(">BBHI", 1, 1, 0, 1) + b"\x04" + attr(0x23, "printer-state", 3) + \
        attr(0x44, "printer-state-reasons", "media-empty") + attr(0x41, "marker-names", "black") + \
        attr(0x41, "", "cyan") + attr(0x21, "marker-levels", 40) + attr(0x21, "", 5) + b"\x03"
    a = home.Printer.parse(resp)
    assert a["printer-state"] == [3]
    assert a["marker-names"] == ["black", "cyan"] and a["marker-levels"] == [40, 5]


def test_roku_limited_mode_and_launch(monkeypatch):
    calls = []

    def fake(method, url, body=None, ctype="text/xml"):
        calls.append((method, url))
        return (403, "ECP command not allowed in Limited mode.") if "keypress" in url else (200, "")

    monkeypatch.setattr(home, "http", fake)
    r = home.Roku(home.Device("Garage TV", "roku", "10.0.0.2"))
    assert r.act("off", "").startswith("NOT DONE") and "Control by mobile apps" in r.act("off", "")
    assert r.act("launch", "Netflix") == "ok" and calls[-1] == ("POST", "http://10.0.0.2:8060/launch/12")
    assert "don't know" in r.act("launch", "some obscure app")
    assert "up or down" in r.act("volume", "40")


def test_bose_volume_and_power(monkeypatch):
    posts = []

    def fake(method, url, body=None, ctype="text/xml"):
        if method == "POST":
            posts.append((url.rsplit("/", 1)[1], body.decode()))
            return 200, ""
        if url.endswith("/volume"):
            return 200, "<volume><actualvolume>20</actualvolume><muteenabled>false</muteenabled></volume>"
        return 200, '<nowPlaying source="STANDBY"></nowPlaying>'

    monkeypatch.setattr(home, "http", fake)
    b = home.Bose(home.Device("Basement soundbar", "bose", "10.0.0.4"))
    assert b.act("status", "") == "off (standby)"
    assert b.act("off", "") == "already off"
    assert b.act("volume", "up") == "volume 25" and posts[-1] == ("volume", "<volume>25</volume>")
    assert b.act("on", "") == "ok" and "POWER" in posts[-1][1]


def test_tool_asks_when_ambiguous_and_caps_calls(monkeypatch):
    reg = ToolRegistry()
    reg.turn_at = 1.0
    home.register(reg, SimpleNamespace(raw={"home": CONF}))
    monkeypatch.setattr(home.Home, "control", lambda self, d, a, v: f"did {a}")
    r = reg.run("home", {"device": "office speaker", "action": "pause"})
    assert r.startswith("NOT DONE") and "Sam's Office speaker" in r
    assert reg.run("home", {"device": "all speakers", "action": "pause"}).count("did pause") == 4
    assert reg.run("home", {"device": "kitchen speaker", "action": "turn off"}) == "Kitchen speaker: did off"
    for _ in range(home.MAX_CALLS_PER_TURN):
        reg.run("home", {"device": "kitchen speaker", "action": "status"})
    assert reg.run("home", {"device": "kitchen speaker", "action": "status"}).startswith("NOT DONE")
    reg.turn_at = 2.0                                            # a new request resets the count
    assert reg.run("home", {"device": "kitchen speaker", "action": "status"}) == "Kitchen speaker: did status"


def test_not_registered_without_devices():
    reg = ToolRegistry()
    home.register(reg, SimpleNamespace(raw={}))
    assert reg.get("home") is None


def test_lights_named_in_description_and_tv_redirect(house):
    import time

    lights = [home.Device("Living Room Main Lights", "light", "", [], 2),
              home.Device("Exterior Front Lights", "light", "", [], 4)]
    house.devices.append(home.Device("Living Room TV", "androidtv", "10.0.0.9"))
    house.lutron = SimpleNamespace(devices=lights, paired=lambda: True, scenes={})
    house._lutron_loaded = time.time()
    d = home.describe(house)
    assert "Living Room Main Lights (light)" in d and "Exterior Front Lights (light)" in d
    tv = house.find("Living Room TV")
    assert home.lights_not_tv(house, "Living Room TV", tv, "turn on the living room lights") == [lights[0]]
    # the user really did mean the TV
    assert home.lights_not_tv(house, "Living Room TV", tv, "turn off the front lights and the living room tv") == tv
    assert home.lights_not_tv(house, "Living Room TV", tv, "turn on the living room tv") == tv


def test_lg_state_parsing_and_words():
    from jarvis.tools import lg

    st = lg.parse_state([{"runState": {"currentState": "RUNNING"}, "timer": {"remainHour": 1, "remainMinute": 5}}])
    assert st == {"state": "RUNNING", "remaining": 65, "error": None}
    assert lg.describe("Dryer", st) == "running, 1 hr 5 min left"
    assert lg.describe("Washer", lg.parse_state({"runState": {"currentState": "END"},
                                                 "timer": {"remainHour": 0, "remainMinute": 0}})) == "finished"
    assert lg.describe("Washer", lg.parse_state({})) == "unknown"


def test_laundry_finds_washer_and_dryer(house):
    import time

    house.lg = SimpleNamespace(devices=[home.Device("Washer", "washer", "", ["washer"], "w1"),
                                        home.Device("Dryer", "dryer", "", ["dryer"], "d1")])
    house._lg_loaded = time.time()
    assert set(names(house.find("laundry"))) == {"Washer", "Dryer"}
    assert names(house.find("the dryer")) == ["Dryer"]


def test_nest_setpoints_and_status(monkeypatch):
    from jarvis.tools import nest

    n = nest.Nest({"project_id": "p", "client_id": "c", "client_secret": "s", "units": "F"})
    dev = home.Device("Hallway thermostat", "thermostat", "", [], "enterprises/p/devices/t1")
    traits = {nest.T + "ThermostatMode": {"mode": "HEAT"}, nest.T + "ThermostatHvac": {"status": "HEATING"},
              nest.T + "Temperature": {"ambientTemperatureCelsius": 20.0},
              nest.T + "Humidity": {"ambientHumidityPercent": 41},
              nest.T + "ThermostatTemperatureSetpoint": {"heatCelsius": 20.0}}
    sent = []
    monkeypatch.setattr(n, "traits", lambda d: traits)
    monkeypatch.setattr(n, "command", lambda d, cmd, params: sent.append((cmd, params)))
    assert n.act(dev, "status", "") == "68°F inside, 41% humidity, heat set to 68°F, heating now"
    assert n.act(dev, "level", "70") == "heat set to 70°F"
    assert sent[-1] == ("ThermostatTemperatureSetpoint.SetHeat", {"heatCelsius": 21.11})
    assert n.act(dev, "level", "down 2") == "heat set to 66°F"
    assert n.act(dev, "mode", "cool") == "mode set to cool" and sent[-1][1] == {"mode": "COOL"}
    assert n.act(dev, "fan", "15 minutes") == "fan on for 15 minutes" and sent[-1][1]["duration"] == "900s"
    traits[nest.T + "ThermostatEco"] = {"mode": "MANUAL_ECO"}
    assert n.act(dev, "level", "72").startswith("NOT DONE")


def test_status_questions_prefetch_the_reading():
    devs = [SimpleNamespace(kind="thermostat"), SimpleNamespace(kind="washer"), SimpleNamespace(kind="dryer")]
    h = SimpleNamespace(all=lambda: devs)
    assert home.status_question("What's the temperature inside?", h) == "thermostat"
    assert home.status_question("Is the heat on?", h) == "thermostat"
    assert home.status_question("What's the temperature outside?", h) is None      # weather
    assert home.status_question("Is the laundry done?", h) == "laundry"
    assert home.status_question("How long is left on the dryer?", h) == "dryer"
    assert home.status_question("Pause the Nest Mini", h) is None
    assert home.status_question("Is the laundry done?", SimpleNamespace(all=lambda: [])) is None


def test_ring_status_motion_and_siren_confirm(monkeypatch):
    import asyncio
    from datetime import datetime, timedelta, timezone

    from jarvis.tools import ring

    class Cam:
        id, name, battery_life, wifi_signal_category, connection_status = 7, "Backyard", 81, "good", "online"
        motion_detection = True
        calls = []

        def has_capability(self, c):
            return c == "siren"

        async def async_update_health_data(self):
            pass

        async def async_history(self, limit=1, kind=None):
            return [{"kind": "motion", "created_at": datetime.now(timezone.utc) - timedelta(minutes=12)}]

        async def async_set_motion_detection(self, on):
            self.calls.append(("motion", on))

        async def async_set_siren(self, secs):
            self.calls.append(("siren", secs))

    loop = SimpleNamespace(run=lambda coro, timeout=None: asyncio.run(coro))
    asked = []
    reg = SimpleNamespace(remote=False, confirm=lambda q: asked.append(q) or False, declined=False)
    r = ring.Ring({}, loop, reg=reg)

    async def no_session():
        return None

    monkeypatch.setattr(r, "_session", no_session)
    cam = Cam()
    dev = home.Device("Backyard camera", "camera", "", [], 7)
    r._cams = {"7": cam}
    assert r.act(dev, "status", "") == ("online, battery 81%, wifi good, motion detection on, "
                                        "last motion 12 minutes ago")
    assert r.act(dev, "motion", "off") == "motion detection off" and cam.calls[-1] == ("motion", False)
    assert r.act(dev, "siren", "").startswith("Not done") and asked and "siren" in asked[0]
    assert ("siren", 30) not in cam.calls                   # declined -> nothing sounded
    assert "no power switch" in r.act(dev, "off", "")


def test_network_routing_and_presence(monkeypatch):
    import time

    from jarvis.tools import fortigate

    assert fortigate.wanted("Is Sam home?") == {"action": "who", "person": "Sam"}
    assert fortigate.wanted("who's home") == {"action": "who"}
    assert fortigate.wanted("Is the internet down?") == {"action": "internet"}
    assert fortigate.wanted("any new devices on the network?") == {"action": "new_devices"}
    assert fortigate.wanted("is the kitchen light on") is None
    assert fortigate.wanted("is it going to rain") is None

    fg = fortigate.FortiGate({"host": "x", "token": "t", "people": {"Sam": ["192.168.1.20"], "Alex": ["aa:bb"]}})
    monkeypatch.setattr(fg, "clients", lambda: [
        {"ip": "192.168.1.20", "mac": "c4", "online": True, "seen": time.time(), "name": "phone", "where": "IoT"},
        {"ip": "192.168.1.9", "mac": "aa:bb", "online": False, "seen": time.time() - 3 * 3600, "name": "iPhone",
         "where": "IoT"}])
    assert fg.who() == "Home: Sam. Away: Alex. (Based on whose phone is on the Wi-Fi.)"
    assert fg.who("alex").startswith("Alex's phone isn't on the home network (last seen 3 hr ago")


def test_meross_plug_on_off_and_power():
    import asyncio

    from jarvis.tools import meross

    class Plug:
        uuid, name, online_status = "u1", "Lamp", "ONLINE"
        on = False

        async def async_update(self):
            pass

        def is_on(self, channel=0):
            return self.on

        async def async_turn_on(self, channel=0):
            self.on = True

        async def async_turn_off(self, channel=0):
            self.on = False

        async def async_get_instant_metrics(self, channel=0):
            return SimpleNamespace(power=42.4)

    m = meross.Meross({}, SimpleNamespace(run=lambda coro, timeout=None: asyncio.run(coro)))

    async def mgr():
        return None

    m._manager = mgr
    p = Plug()
    m._raw = {"u1": p}
    dev = home.Device("Lamp plug", "plug", "", ["Lamp"], ("u1", 0))
    assert m.act(dev, "status", "") == "off, using 42 W"
    assert m.act(dev, "on", "") == "turned on" and p.on
    assert m.act(dev, "on", "") == "already on"
    assert m.act(dev, "off", "") == "turned off" and not p.on


def test_chargepoint_descriptions_and_questions():
    from jarvis.tools.chargepoint import ChargePointHome as CP

    base = {"connected": True, "plugged": True, "amps": 32, "status": "", "session": None}
    assert CP.describe({**base, "plugged": False}) == "the car isn't plugged in"
    assert CP.describe({**base, "connected": False}).startswith("the charger is offline")
    charging = {**base, "status": "CHARGING",
                "session": {"state": "in_use", "kw": 7.2, "kwh": 12.4, "miles": 41.6, "secs": 6300}}
    assert CP.describe(charging) == "charging at 7.2 kW, 12.4 kWh added (about 42 miles) in 1 hr 45 min"
    done = {**base, "session": {"state": "done", "kw": 0, "kwh": 30.0, "miles": 100, "secs": 0}}
    assert CP.describe(done).startswith("plugged in, not charging now; this session added 30.0 kWh")

    h = SimpleNamespace(all=lambda: [SimpleNamespace(kind="charger")])
    assert home.status_question("Is the car charging?", h) == "car charger"
    assert home.status_question("Has the EV finished charging?", h) == "car charger"
    assert home.status_question("Start charging the car", h) is None          # a command, not a question
    assert home.status_question("Is the car in the garage?", h) is None


def test_dishwasher_summary_and_question():
    from datetime import timedelta  # noqa: F401  (the library reports time left as text like 1:12:00)

    from jarvis.tools.ge import dishwasher_summary

    def reader(values):
        return lambda code: values.get(code)

    running = {"DISHWASHER_OPERATING_MODE": "Cycle Active", "DISHWASHER_CYCLE_STATE": "Main Wash",
               "DISHWASHER_TIME_REMAINING": "1:12:00", "DISHWASHER_DOOR_STATUS": "Closed",
               "DISHWASHER_CYCLE_NAME": "AutoSense"}
    assert dishwasher_summary(reader(running)) == "running (AutoSense), washing, 1 hr 12 min left, door closed"
    done = {"DISHWASHER_OPERATING_MODE": "Cycle Complete", "DISHWASHER_IS_CLEAN": True,
            "DISHWASHER_DOOR_STATUS": "Closed",
            "DISHWASHER_REMINDERS": SimpleNamespace(add_rinse_aid=True, clean_filter=False)}
    assert dishwasher_summary(reader(done)) == "finished, the dishes are clean, door closed, needs rinse aid"

    h = SimpleNamespace(all=lambda: [SimpleNamespace(kind="dishwasher")])
    assert home.status_question("Are the dishes clean?", h) == "dishwasher"
    assert home.status_question("Is the dishwasher done?", h) == "dishwasher"
    assert home.status_question("Start the dishwasher", h) is None


def test_dishwasher_start_pause_cancel():
    """A fake appliance and loop: the command is only 'sent' to the fake, never to SmartHQ."""
    import asyncio
    import threading

    from gehomesdk import ErdCode
    from gehomesdk.erd.values.dishwasher.remote_command import ErdRemoteCommand

    from jarvis.tools.ge import GeHome

    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()

    class FakeDW:
        def __init__(self, **vals):
            self.vals, self.sent = vals, []
            self.known_properties = {getattr(ErdCode, k) for k in vals} | {ErdCode.DISHWASHER_REMOTE_START_COMMAND}

        def get_erd_value(self, erd):
            return next(v for k, v in self.vals.items() if getattr(ErdCode, k) == erd)

        def stringify_erd_value(self, v):
            return v

        async def async_set_erd_value(self, erd, value):
            self.sent.append((erd, value))

    def make(**vals):
        g = GeHome({}, SimpleNamespace(loop=loop))
        a = FakeDW(**vals)
        g.client = SimpleNamespace(appliances={"mac": a})
        return g, a, SimpleNamespace(kind="dishwasher", ref="mac")

    idle = dict(DISHWASHER_OPERATING_MODE="Low Power", DISHWASHER_DOOR_STATUS="Closed",
                DISHWASHER_CYCLE_NAME="AutoSense")
    g, a, dev = make(**idle, DISHWASHER_REMOTE_START_ENABLE=True)
    assert "Remote Enable is on" in g.act(dev, "status", "")
    assert g.act(dev, "launch", "") == "Starting the dishwasher (AutoSense)."         # "start" arrives as launch
    assert a.sent == [(ErdCode.DISHWASHER_REMOTE_START_COMMAND, ErdRemoteCommand.START_RESUME)]

    g, a, dev = make(**idle, DISHWASHER_REMOTE_START_ENABLE=False)                  # button not pressed
    assert "Remote Enable" in g.act(dev, "launch", "") and a.sent == []
    g, a, dev = make(**{**idle, "DISHWASHER_DOOR_STATUS": "Open"}, DISHWASHER_REMOTE_START_ENABLE=True)
    assert "door is open" in g.act(dev, "launch", "") and a.sent == []
    assert "nothing to pause" in g.act(dev, "pause", "") and a.sent == []

    g, a, dev = make(**{**idle, "DISHWASHER_OPERATING_MODE": "Cycle Active"}, DISHWASHER_REMOTE_START_ENABLE=False)
    assert "already running" in g.act(dev, "launch", "") and a.sent == []
    assert g.act(dev, "pause", "") == "Pausing the dishwasher."
    assert g.act(dev, "stop", "") == "Cancelling the dishwasher cycle."
    assert [v for _, v in a.sent] == [ErdRemoteCommand.PAUSE, ErdRemoteCommand.CANCEL]

    g, a, dev = make(**{**idle, "DISHWASHER_OPERATING_MODE": "Paused"}, DISHWASHER_REMOTE_START_ENABLE=False)
    assert g.act(dev, "play", "") == "Resuming the dishwasher."                       # "resume" arrives as play
    loop.call_soon_threadsafe(loop.stop)


def test_mocreo_readings_and_alerts(monkeypatch, tmp_path):
    from jarvis.tools import mocreo

    monkeypatch.setattr(mocreo, "LATEST_FILE", tmp_path / "mocreo_latest.json")   # never the real data folder
    m = mocreo.Mocreo({"units": "F", "names": {"0030AEA4040DD000": "Garage freezer"},
                       "limits": {"Garage freezer": [-20, 10]}})

    def publish(sid, rows):
        m._message(None, None, SimpleNamespace(topic=f"mocreo/MC28372F80764C/node/{sid}/data",
                                               payload=__import__("json").dumps(rows).encode()))

    said = []
    m.watch(said.append)
    publish("0030AEA4040DD000", [{"measureId": 1, "temperature": -1743, "model": "ST5", "timestamp": 1}])
    assert m.act(home.Device("Garage freezer", "sensor", "", [], "0030AEA4040DD000"), "status", "") == "1°F"
    assert [d.name for d in m.devices] == ["Garage freezer"]
    assert said == []                                            # 1°F is inside [-20, 10]
    publish("0030AEA4040DD000", [{"measureId": 2, "temperature": -500}])        # 23°F: too warm
    publish("0030AEA4040DD000", [{"measureId": 3, "temperature": -450}])        # still warm: said once
    assert len(said) == 1 and "above your limit of 10" in said[0]
    publish("0030AEA4040DD000", [{"measureId": 4, "temperature": -1800}])       # back to normal
    publish("0030AEA4040DD000", [{"measureId": 5, "temperature": -400}])        # warm again: said again
    assert len(said) == 2

    publish("0030AEA4040AAA00", [{"measureId": 1, "waterLeak": 1, "model": "SW2"}])
    assert any("possible leak" in x for x in said)
    assert "Sensor 0AAA00" in [d.name for d in m.devices]          # a new sensor appears on its first report
    assert m.describe({"humidity": 4120, "temperature": 50}) == "33°F, 41% humidity"
    assert mocreo.is_leak({"temperature": 20}) is None and mocreo.is_leak({"leak_state": 0}) is False


def test_home_screen_phrases_states_and_snapshot():
    from jarvis.tools import home_view as hv

    for q in ("Show home status", "show me the home screen", "Display the home dashboard", "home status",
              "open the home view"):
        assert hv.SHOW_RX.search(q), q
    for q in ("show me the backyard camera", "what's the status of the home loan", "turn on the home lights"):
        assert not hv.SHOW_RX.search(q), q

    cases = {("light", "on at 100%"): "on", ("roku", "on, on the home screen"): "on",
             ("cast", "idle, volume 36"): "off", ("cast", "YouTube Music, volume 5"): "on", ("thermostat", "69°F inside, heat set to 68°F, idle"): "idle",
             ("thermostat", "66°F inside, heat set to 68°F, heating now"): "on",
             ("sensor", "1°F"): "idle", ("dishwasher", "finished, the dishes are clean, door closed"): "off",
             ("charger", "plugged in, not charging now"): "off", ("plug", "off"): "off",
             ("androidtv", "The Basement TV didn't answer; it may be fully powered off"): "offline",
             ("sensor", "LEAK DETECTED"): "alert", ("dishwasher", "finished, needs rinse aid"): "alert"}
    for (kind, text), want in cases.items():
        assert hv.state_of(kind, text) == want, (kind, text)
    assert hv.level_of("light", "on at 40%") == 40 and hv.level_of("cast", "idle, volume 36") == 36
    assert hv.temp_of("69°F inside, heat set to 68°F") == 69

    devs = [home.Device("Front lights", "light"), home.Device("Kitchen speaker", "cast"),
            home.Device("Basement TV", "androidtv")]
    texts = {"Front lights": "on at 40%", "Kitchen speaker": "idle, volume 36",
             "Basement TV": "NOT DONE: the Basement TV isn't paired with Jarvis yet."}
    fake = SimpleNamespace(all=lambda: devs, control=lambda d, a, v: texts[d.name])
    snap = hv.snapshot(fake, None, fresh=True)
    assert [g["id"] for g in snap["groups"]] == ["lights", "tv", "audio"]
    light = snap["groups"][0]["items"][0]
    assert light["state"] == "on" and light["level"] == 40
    assert snap["alerts"] == ["Basement TV: the Basement TV isn't paired with Jarvis yet."]
    assert "1 device on (Front lights)" in hv.spoken_summary(snap)


def test_govee_lights_list_status_and_control():
    import io
    import json as _json

    from jarvis.tools import govee

    sent = []
    state = {"powerSwitch": 1, "brightness": 40, "colorRgb": 255, "colorTemperatureK": 0, "online": True}
    devices = {"code": 200, "data": [
        {"sku": "H6008", "device": "AA:BB", "deviceName": "Desk Lamp", "type": "devices.types.light",
         "capabilities": [{"type": govee.ON_OFF, "instance": "powerSwitch"},
                          {"type": govee.RANGE, "instance": "brightness",
                           "parameters": {"range": {"min": 1, "max": 100}}},
                          {"type": govee.COLOR, "instance": "colorRgb"},
                          {"type": govee.COLOR, "instance": "colorTemperatureK",
                           "parameters": {"range": {"min": 2000, "max": 9000}}}]},
        {"sku": "H5080", "device": "CC:DD", "deviceName": "Fan Plug", "type": "devices.types.socket",
         "capabilities": [{"type": govee.ON_OFF, "instance": "powerSwitch"}]}]}

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def opener(req, timeout=None):
        assert req.get_header("Govee-api-key") == "k"
        if req.full_url.endswith("/user/devices"):
            return Resp(_json.dumps(devices).encode())
        body = _json.loads(req.data)
        sent.append(body["payload"])
        if req.full_url.endswith("/device/state"):
            caps = [{"type": "x", "instance": k, "state": {"value": v}} for k, v in state.items()]
            return Resp(_json.dumps({"code": 200, "payload": {"capabilities": caps}}).encode())
        return Resp(b'{"code": 200, "msg": "success"}')

    g = govee.Govee({"api_key": "k"}, opener=opener)
    lamp, plug = g.load()
    assert (lamp.name, lamp.kind, plug.kind) == ("Desk Lamp", "light", "plug")
    assert g.act(lamp, "status", "") == "on at 40%, blue"
    assert g.act(lamp, "level", "70") == "set to 70%"
    assert sent[-1]["capability"] == {"type": govee.RANGE, "instance": "brightness", "value": 70}
    assert g.act(lamp, "level", "down") == "set to 20%"        # from the (cached) 40%
    assert g.act(lamp, "color", "orange") == "set to orange"
    assert sent[-1]["capability"]["value"] == 0xFF8000
    assert g.act(lamp, "color", "warm white") == "set to white 2700 K"
    assert sent[-1]["capability"]["instance"] == "colorTemperatureK"
    assert g.act(plug, "off", "") == "turned off"
    assert sent[-1]["capability"] == {"type": govee.ON_OFF, "instance": "powerSwitch", "value": 0}
    assert "can't change color" in g.act(plug, "color", "red")
    state["online"] = False
    assert g.act(lamp, "status", "").startswith("offline")


def test_home_snapshot_kept_warm_with_read_times(monkeypatch):
    import threading
    import time as _time

    from jarvis.tools import home_view

    home_view.forget()
    dev = home.Device("Lamp", "light")
    reads = []

    class FakeHome:
        devices = [dev]
        mocreo = None

        def all(self):
            return [dev]

        def control(self, d, a, v):
            reads.append(a)
            return "on at 50%"

    fake = FakeHome()
    calls = iter([(None, None)] + [(fake, None)] * 100)        # Jarvis "starting" first, then ready
    monkeypatch.setattr(home_view.threading.Event, "wait", lambda self, t=None: _time.sleep(0.01) or self.is_set())
    stop = threading.Event()
    t = home_view.keep_warm(lambda: next(calls), interval=0.01, stop=stop)
    for _ in range(300):
        if reads:
            break
        _time.sleep(0.01)
    stop.set()
    t.join(2)
    snap = home_view.snapshot(fake, max_age=60)                  # served from the warm copy
    n = len(reads)
    assert n >= 1 and home_view.snapshot(fake, max_age=60) and len(reads) == n
    item = snap["groups"][0]["items"][0]
    assert item["state"] == "on" and abs(item["at"] - _time.time()) < 5
    item2 = dict(item, text="off", state="off")
    home_view.update_item(item2)                                 # a button press updates the warm copy
    assert home_view.snapshot(fake, max_age=60)["groups"][0]["items"][0]["state"] == "off"
    home_view.forget()


def test_freezer_sensors_grouped_with_appliances():
    from jarvis.tools import home_view

    assert home_view.group_of(home.Device("Garage Freezer", "sensor")) == "appliances"
    assert home_view.group_of(home.Device("Basement leak", "sensor")) == "climate"
    assert home_view.group_of(home.Device("Dryer", "dryer")) == "appliances"
    assert home_view.group_of(home.Device("Hallway thermostat", "thermostat")) == "climate"


def test_printer_supplies_split_for_the_card():
    from jarvis.tools import home_view

    class H:
        mocreo = govee = None

        def control(self, d, a, v):
            return "idle; supplies: black cartridge 40%, cyan cartridge 50%, tri-color cartridge 9%"

    it = home_view._item(H(), home.Device("Printer", "printer"))
    assert it["summary"] == "idle"
    assert it["supplies"] == [{"name": "black", "pct": 40}, {"name": "cyan", "pct": 50}, {"name": "tri-color", "pct": 9}]


def test_switches_and_access_points_summary():
    from jarvis.tools import fortigate

    fg = fortigate.FortiGate({"host": "fw", "token": "t"})
    data = {
        "monitor/switch-controller/managed-switch/status": [
            {"name": "Office", "status": "Connected", "os_version": "S108FP-v7.2.5-build453", "max_poe_budget": 130,
             "ports": [{"status": "up", "port_power": 4.5}, {"status": "up", "port_power": 2.5}, {"status": "down"}]},
            {"name": "Basement", "status": "Disconnected", "os_version": "S124DN-v7.2.5", "ports": []}],
        "monitor/wifi/managed_ap": [
            {"name": "Utility Room", "status": "connected", "os_version": "FP421E-v6.4", "clients": 11, "cpu_usage": 3,
             "mem_free": 250, "mem_total": 1000,
             "radio": [{"oper_chan": 6, "channel_utilization_percent": 10, "client_count": 7},
                       {"oper_chan": 36, "channel_utilization_percent": 2, "client_count": 4}, {"radio_id": 3}]}]}
    fg.get = lambda path: data[path]
    inf = fg.infrastructure()
    assert inf["switches"][0] == {"name": "Office", "up": True, "model": "S108FP", "ports_up": 2, "ports": 3,
                                  "poe_w": 7.0, "poe_budget": 130}
    assert inf["switches"][1]["up"] is False
    assert inf["aps"][0]["radios"] == [{"band": "2.4 GHz", "channel": 6, "util": 10, "clients": 7},
                                       {"band": "5 GHz", "channel": 36, "util": 2, "clients": 4}]
    assert inf["aps"][0]["mem"] == 75
    text = fg.infrastructure_text()
    assert "Switch Office (S108FP): connected, 2 of 3 ports up, PoE 7 W" in text
    assert "Switch Basement (S124DN): NOT connected" in text
    assert "Access point Utility Room (FP421E): 11 clients (2.4 GHz channel 6, 7 clients, 10% busy" in text
    assert fortigate.wanted("how are the access points doing?") == {"action": "infrastructure"}

    def refuse(path):
        raise RuntimeError("FortiGate refused x (401)")

    fg.get = refuse
    assert "'WiFi & Switch' read access" in fg.infrastructure_text()


def test_lutron_reload_sees_a_light_added_later(tmp_path, monkeypatch):
    """The bridge library reads devices only on connect, so each reload reconnects (old connection closed)."""
    import asyncio
    import time

    from pylutron_caseta import smartbridge

    from jarvis.tools import home as home_mod

    bridge_devices = {"2": {"device_id": "2", "name": "Living Room_Main Lights", "type": "WallDimmer"}}
    made = []

    class FakeBridge:
        def __init__(self):
            self.devices, self.closed = dict(bridge_devices), False
            made.append(self)

        @classmethod
        def create_tls(cls, *a):
            return cls()

        async def connect(self):
            pass

        def is_connected(self):
            return not self.closed

        def get_devices(self):
            return self.devices

        def get_scenes(self):
            return {}

        async def close(self):
            self.closed = True

    monkeypatch.setattr(smartbridge, "Smartbridge", FakeBridge)
    monkeypatch.setattr(home_mod, "DATA", tmp_path)
    for f in ("lutron-key.pem", "lutron-cert.pem", "lutron-ca.pem"):
        (tmp_path / f).write_text("x")
    real_sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda s: real_sleep(0))
    lut = home_mod.Lutron("192.0.2.1", home_mod.Loop())
    assert [d.name for d in lut.load()] == ["Living Room Main Lights"]
    bridge_devices["5"] = {"device_id": "5", "name": "Basement Sitting Area_Main Lights", "type": "WallDimmer"}
    assert [d.name for d in lut.load()] == ["Living Room Main Lights", "Basement Sitting Area Main Lights"]
    assert lut.bridge is made[1]
    for _ in range(50):
        if made[0].closed:
            break
        time.sleep(0.02)
    assert made[0].closed and not made[1].closed

    # a shorter name from config; the bridge's name still finds it
    named = home_mod.Lutron("192.0.2.1", home_mod.Loop(), {"Basement Sitting Area_Main Lights": "Basement Lights"})
    lights = {d.name: d for d in named.load()}
    assert set(lights) == {"Living Room Main Lights", "Basement Lights"}
    assert lights["Basement Lights"].aliases == ["Basement Sitting Area Main Lights"]
    assert lights["Living Room Main Lights"].aliases == []
