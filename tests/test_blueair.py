"""Blueair purifiers with a fake device (no cloud calls)."""
import asyncio
from types import SimpleNamespace

from jarvis.tools import blueair, home, home_view


class FakePurifier:
    def __init__(self):
        self.uuid, self.name = "u1", "Bedroom Purifier"
        self.standby, self.fan_auto_mode, self.night_mode = False, True, False
        self.fan_speed, self.fan_speed_count = 37.0, 91
        self.pm2_5, self.voc, self.temperature, self.humidity = 4, NotImplemented, 21, 40
        self.filter_usage_percentage, self.wifi_working = 42, True
        self.calls = []

    async def refresh(self):
        self.calls.append("refresh")

    async def set_standby(self, v):
        self.standby = v
        self.calls.append(("standby", v))

    async def set_fan_auto_mode(self, v):
        self.fan_auto_mode = v
        self.calls.append(("auto", v))

    async def set_night_mode(self, v):
        self.night_mode = v
        self.calls.append(("night", v))

    async def set_fan_speed(self, v):
        self.fan_speed = v
        self.calls.append(("speed", v))


def setup():
    b = blueair.BlueairHome({}, SimpleNamespace(run=lambda coro, timeout=None: asyncio.run(coro)))
    p = FakePurifier()
    b._raw = {"u1": p}
    dev = home.Device("Bedroom Purifier", "purifier", "", [], "u1")
    b.devices = [dev]
    return b, p, dev


def test_status_air_quality_and_filter():
    b, p, dev = setup()
    text = b.act(dev, "status", "")
    assert text == "on, auto, fan 41%, air good (PM2.5 4), 70°F, 40% humidity, filter 42% used"
    assert home_view.state_of("purifier", text) == "on" and home_view.level_of("purifier", text) == 41
    p.pm2_5, p.filter_usage_percentage, p.standby = 40, 97, True
    b._fresh.clear()
    text = b.act(dev, "status", "")
    assert text.startswith("off (standby), air unhealthy for sensitive groups (PM2.5 40)")
    assert "filter needs replacing" in text and home_view.state_of("purifier", text) == "alert"
    p.wifi_working = False
    b._fresh.clear()
    assert b.act(dev, "status", "").startswith("offline")


def test_controls():
    b, p, dev = setup()
    assert b.act(dev, "on", "") == "already on"
    assert b.act(dev, "off", "") == "turned off" and p.standby is True
    assert b.act(dev, "fan", "high") == "fan set to 100%"
    assert ("standby", False) in p.calls and ("auto", False) in p.calls and p.fan_speed == 91
    assert b.act(dev, "level", "50") == "fan set to 50%" and p.fan_speed == 46
    assert b.act(dev, "mode", "auto") == "auto mode on" and p.fan_auto_mode is True
    assert b.act(dev, "mode", "night") == "night mode on" and p.night_mode is True
    assert b.act(dev, "fan", "0") == "turned off"
    assert b.act(dev, "fan", "sideways").startswith("say a fan speed")


def test_saved_session_is_used_instead_of_a_password():
    async def go():
        api = blueair._api_class()({"username": "a@b.c", "region": "us", "session_token": "t",
                                    "session_secret": "s"})
        await api.refresh_session()
        assert (api.session_token, api.session_secret) == ("t", "s")
        none = blueair._api_class()({"username": "a@b.c", "region": "us"})
        try:
            await none.refresh_session()
            raise AssertionError("should need a sign-in")
        except blueair.NeedsSignIn:
            pass
        for a in (api, none):
            await a.cleanup_client_session()

    asyncio.run(go())


def test_purifier_words_and_group():
    h = home.Home({"devices": [{"name": "Kitchen speaker", "kind": "cast", "host": ""}]})
    b, p, dev = setup()
    h.blueair = b
    h._blueair_loaded = 9e18                      # never read the real device list
    assert [d.name for d in h.find("the air purifier")] == ["Bedroom Purifier"]
    assert [d.name for d in h.find("blueair")] == ["Bedroom Purifier"]
    assert "AIR PURIFIERS" in home.describe(h)
    assert home_view.group_of(dev) == "climate"
