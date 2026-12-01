"""B-hyve sprinklers with a fake cloud and websocket (nothing real is contacted)."""
import asyncio
import datetime as dt
import io
import json
from types import SimpleNamespace

from jarvis.tools import ToolRegistry, bhyve, home, home_view

NOW = dt.datetime(2026, 11, 25, 16, 0, tzinfo=dt.timezone.utc)
DEVICE = {
    "id": "dev1", "name": "Springfield Home", "type": "sprinkler_timer", "is_connected": True,
    "zones": [{"station": 1, "name": "Front Yard Sidewalk"}, {"station": 5, "name": "Patio"},
              {"station": 7, "name": "Back Yard Main"}],
    "status": {"run_mode": "auto", "watering_status": None, "rain_delay": 19, "rain_delay_weather_type": "freeze",
               "rain_delay_started_at": "2026-11-25T15:14:23.000Z", "next_start_time": "2106-02-07T00:28:15-06:00"},
}
HISTORY = [{"date": "2026-11-04", "irrigation": [{"station": 1, "status": "skipped",
                                                  "start_time": "2026-11-04T17:56:49.000Z"}]},
           {"date": "2026-10-06", "irrigation": [{"station": 7, "status": "complete",
                                                  "start_time": "2026-10-06T11:00:00.000Z"}]}]


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def make(monkeypatch, device=None):
    dev = json.loads(json.dumps(device or DEVICE))
    sent = []

    def opener(req, timeout=None):
        assert req.get_header("Orbit-session-token") == "tok"
        if "/v1/devices" in req.full_url:
            return Resp(json.dumps([dev, {"id": "x", "type": "bridge"}]).encode())
        if "/v1/watering_events/dev1" in req.full_url:
            return Resp(json.dumps(HISTORY).encode())
        raise AssertionError(req.full_url)

    async def sender(msg):
        sent.append(msg)

    b = bhyve.BhyveHome({}, SimpleNamespace(run=lambda coro, timeout=None: asyncio.run(coro)),
                        opener=opener, sender=sender)
    monkeypatch.setattr(b, "token", lambda: "tok")
    return b, dev, sent


def test_status_rain_delay_next_and_last(monkeypatch):
    b, dev, sent = make(monkeypatch)
    (d,) = b.load()
    assert d.name == "Sprinklers" and "Patio" in d.aliases and "Springfield Home" in d.aliases
    text = b.describe(b.raw["dev1"], now=NOW)
    assert text.startswith("idle, schedule on (auto), rain delay (freeze) until ")
    assert "no watering scheduled" in text and "last watered" in text and "(Back Yard Main)" in text
    assert home_view.state_of("sprinkler", text) == "idle"

    dev["status"]["watering_status"] = {"current_station": 5, "started_watering_station_at": "2026-11-25T15:56:00Z",
                                        "stations": [{"station": 5, "run_time": 10}, {"station": 7, "run_time": 8}]}
    b._fresh = 0
    text = b.describe(b._devices()[0], now=NOW)
    assert text == "watering Patio, 6 min left, then 1 more zone"
    assert home_view.state_of("sprinkler", text) == "on"
    dev["is_connected"] = False
    b._fresh = 0
    assert b.describe(b._devices()[0], now=NOW).startswith("offline")


def test_stop_and_rain_delay(monkeypatch):
    b, dev, sent = make(monkeypatch)
    (d,) = b.load()
    assert b.act(d, "stop", "") == "stopped watering"
    assert sent[-1]["event"] == "change_mode" and sent[-1]["stations"] == [] and sent[-1]["device_id"] == "dev1"
    assert b.act(d, "rain_delay", "2 days") == "rain delay set for 48 hours"
    assert sent[-1] == {"event": "rain_delay", "device_id": "dev1", "delay": 48}
    assert b.act(d, "rain_delay", "24") == "rain delay set for 24 hours"
    assert b.act(d, "rain_delay", "cancel") == "rain delay cancelled" and sent[-1]["delay"] == 0


def test_watering_asks_first(monkeypatch):
    b, dev, sent = make(monkeypatch)
    (d,) = b.load()
    assert b.act(d, "water", "patio 10").startswith("NOT DONE")          # no voice confirmation available
    asked = []
    reg = ToolRegistry(confirm=lambda q: asked.append(q) or False)
    b.reg = reg
    assert b.act(d, "water", "patio for 12 minutes") == "Not done: the user declined."
    assert asked == ["Turn on the Patio sprinklers for 12 minutes?"] and not sent
    reg.confirm = lambda q: True
    assert b.act(d, "water", "zone 7 for 5 minutes") == "watering Back Yard Main for 5 minutes"
    assert sent[-1]["mode"] == "manual" and sent[-1]["stations"] == [{"station": 7, "run_time": 5}]
    assert b.act(d, "water", "the front yard sidewalk") == "watering Front Yard Sidewalk for 10 minutes"
    assert b.act(d, "water", "garage").startswith("which zone?")


def test_finished_alert(monkeypatch):
    b, dev, sent = make(monkeypatch)
    b.load()
    said = []

    class Stop:
        n = 0

        def is_set(self):
            return self.n >= 3

        def wait(self, t=None):
            self.n += 1
            dev["status"]["watering_status"] = None if self.n >= 2 else {"current_station": 5}
            return self.is_set()

    dev["status"]["watering_status"] = {"current_station": 5}
    b.watch(said.append, stop=Stop()).join(5)
    assert said == ["The sprinklers have finished watering."]


def test_words_group_and_prefetch(monkeypatch):
    b, dev, sent = make(monkeypatch)
    b.load()
    h = home.Home({"devices": [{"name": "Kitchen speaker", "kind": "cast", "host": ""}]})
    h.bhyve, h._bhyve_loaded = b, 9e18
    assert [x.name for x in h.find("the sprinklers")] == ["Sprinklers"]
    assert home_view.group_of(b.devices[0]) == "yard"
    assert home.status_question("when do the sprinklers run next?", h) == "sprinklers"
    assert home.status_question("stop the sprinklers", h) is None
    assert "SPRINKLERS" in home.describe(h) and "Patio" in home.describe(h)
    assert "rain_delay" in home_view.CONTROL_ACTIONS
