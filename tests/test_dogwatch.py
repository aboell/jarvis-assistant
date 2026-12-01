"""DogWatch fence monitor with fake network / Pi-hole (nothing real is contacted)."""
import io
import json
import urllib.error

from jarvis.tools import dogwatch, home, home_view


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


def make(up=True, pihole=None):
    clock = Clock()
    state = {"up": up}

    def connect():
        if not state["up"]:
            raise OSError("timed out")

    fw = dogwatch.DogWatch({"host": "192.168.1.3", "alert_minutes": 5}, connect=connect, clock=clock)
    fw.pihole = pihole
    return fw, state, clock


class FakePiHole:
    def __init__(self, t):
        self.t = t

    def last_lookup(self, client, domain):
        assert (client, domain) == ("192.168.1.3", "dogwatch.thoughtsynth.net")
        if isinstance(self.t, Exception):
            raise self.t
        return self.t


def test_status_texts_and_states():
    fw, state, clock = make()
    dev = fw.devices[0]
    text = fw.act(dev, "status", "")
    assert text == "online (answers on the network)" and home_view.state_of("fence", text) == "idle"
    fw.pihole = FakePiHole(clock.t - 20)
    text = fw.act(dev, "status", "")
    assert text == "online, checked in with DogWatch 20 seconds ago" and home_view.state_of("fence", text) == "idle"
    fw.pihole = FakePiHole(clock.t - 600)
    text = fw.act(dev, "status", "")
    assert text.startswith("error: on the network but not checking in with DogWatch (last 10 minutes ago")
    assert home_view.state_of("fence", text) == "alert"
    state["up"] = False
    clock.t += 120
    text = fw.act(dev, "status", "")
    assert text.startswith("offline: the transmitter doesn't answer") and "Last seen 2 minutes ago" in text
    assert home_view.state_of("fence", text) == "offline"
    fw.pihole = FakePiHole(RuntimeError("Pi-hole refused the app password"))
    state["up"] = True
    assert "couldn't read Pi-hole" in fw.act(dev, "status", "")
    assert "only be checked" in fw.act(dev, "off", "")


def test_alerts_after_limit_and_recovery():
    fw, state, clock = make(up=False)
    said = []

    class Stop:                           # each loop step advances the clock a minute
        n = 0

        def is_set(self):
            return self.n >= 8

        def wait(self, t=None):
            clock.t += 60
            self.n += 1
            if self.n == 6:
                state["up"] = True
            return self.is_set()

    fw.watch(said.append, interval=60, stop=Stop()).join(5)
    assert len(said) == 2
    assert said[0].startswith("Sir, the Dog fence transmitter is offline - for about 5 minutes")
    assert said[1] == "The Dog fence transmitter is back online."


def test_pihole_api_login_and_query():
    calls = []

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def opener(req, timeout=None):
        calls.append((req.get_method(), req.full_url, req.get_header("X-ftl-sid")))
        if req.full_url.endswith("/api/auth"):
            assert json.loads(req.data) == {"password": "app-pw"}
            return Resp(b'{"session": {"valid": true, "sid": "S1"}}')
        if len(calls) == 2:                    # first query: session expired
            raise urllib.error.HTTPError(req.full_url, 401, "x", {}, io.BytesIO(b""))
        return Resp(json.dumps({"queries": [{"time": 1234.5, "domain": "dogwatch.thoughtsynth.net"}]}).encode())

    p = dogwatch.PiHole("http://pihole:8088/", "app-pw", opener=opener)
    assert p.last_lookup("192.168.1.3", "dogwatch.thoughtsynth.net") == 1234.5
    assert calls[1][1] == "http://pihole:8088/api/queries?client_ip=192.168.1.3&domain=dogwatch.thoughtsynth.net&length=1"
    assert [c[0] for c in calls] == ["POST", "GET", "POST", "GET"] and calls[-1][2] == "S1"


def test_fence_words_group_and_prefetch():
    h = home.Home({"devices": [{"name": "Kitchen speaker", "kind": "cast", "host": ""}],
                   "dogwatch": {"host": "192.0.2.1"}})
    assert [d.name for d in h.find("the dog fence")] == ["Dog fence"]
    assert home_view.group_of(h.dogwatch.devices[0]) == "security"
    assert home.status_question("is the dog fence ok?", h) == "dog fence"
    assert "DOG FENCE" in home.describe(h)
