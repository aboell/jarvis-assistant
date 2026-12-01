"""Govee scenes, patterns, music mode, HOME card presets and 'the Govee lights' (a fake Govee cloud)."""
import io
import json
from types import SimpleNamespace

from jarvis.tools import ToolRegistry, govee, home, home_view

CAPS = [
    {"type": govee.ON_OFF, "instance": "powerSwitch"},
    {"type": govee.RANGE, "instance": "brightness", "parameters": {"range": {"min": 1, "max": 100}}},
    {"type": govee.COLOR, "instance": "colorRgb"},
    {"type": govee.SEGMENT, "instance": "segmentedColorRgb",
     "parameters": {"fields": [{"fieldName": "segment", "elementRange": {"min": 0, "max": 14}},
                               {"fieldName": "rgb"}]}},
    {"type": govee.SCENE, "instance": "lightScene", "parameters": {"options": []}},
    {"type": govee.SCENE, "instance": "diyScene", "parameters": {"options": []}},
    {"type": govee.SCENE, "instance": "snapshot",
     "parameters": {"options": [{"name": "Sunrise", "value": 0}, {"name": "Sunset", "value": 1}]}},
    {"type": govee.MUSIC, "instance": "musicMode",
     "parameters": {"fields": [{"fieldName": "musicMode", "options": [{"name": "Shiny", "value": 1},
                                                                      {"name": "Energic", "value": 6}]},
                               {"fieldName": "sensitivity"},
                               {"fieldName": "autoColor", "options": [{"name": "on", "value": 1},
                                                                      {"name": "off", "value": 0}]}]}},
]


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def fake_cloud(power=0):
    sent = []
    state = {"online": True, "powerSwitch": power, "brightness": 100, "colorRgb": 255, "colorTemperatureK": 0,
             "lightScene": ""}

    def opener(req, timeout=None):
        url = req.full_url
        if url.endswith("/user/devices"):
            return Resp(json.dumps({"code": 200, "data": [
                {"sku": "H706C", "device": "AA", "deviceName": "Front Yard Lights",
                 "type": "devices.types.light", "capabilities": CAPS}]}).encode())
        body = json.loads(req.data)["payload"]
        if url.endswith("/device/scenes"):
            opts = [{"name": n, "value": {"id": i, "paramId": i + 100}}
                    for i, n in enumerate(["Sunrise", "Thanksgiving", "Christmas", "Christmas Eve",
                                           "Beer�Festival", "Candlelight"])]
            return Resp(json.dumps({"code": 200, "payload": {"capabilities": [
                {"type": govee.SCENE, "instance": "lightScene", "parameters": {"options": opts}}]}}).encode())
        if url.endswith("/device/diy-scenes"):
            return Resp(json.dumps({"code": 200, "payload": {"capabilities": [
                {"type": govee.SCENE, "instance": "diyScene", "parameters": {"options": [
                    {"name": "Go Team!", "value": 129}, {"name": "Red White Blue", "value": 123}]}}]}}).encode())
        if url.endswith("/device/state"):
            caps = [{"instance": k, "state": {"value": v}} for k, v in state.items()]
            return Resp(json.dumps({"code": 200, "payload": {"capabilities": caps}}).encode())
        sent.append(body["capability"])
        if body["capability"]["instance"] == "powerSwitch":
            state["powerSwitch"] = body["capability"]["value"]
        return Resp(b'{"code": 200}')

    return opener, sent, state


def test_scenes_diy_first_fuzzy_names_and_status():
    opener, sent, state = fake_cloud(power=1)
    g = govee.Govee({"api_key": "k"}, opener=opener)
    (lamp,) = g.load()
    assert g.act(lamp, "scene", "team") == "set to the Go Team! scene"
    assert sent[-1] == {"type": govee.SCENE, "instance": "diyScene", "value": 129}
    assert g.act(lamp, "scene", "the christmas scene") == "set to the Christmas scene"
    assert sent[-1]["value"] == {"id": 2, "paramId": 102}
    assert g.act(lamp, "scene", "beer festival") == "set to the Beer�Festival scene"
    assert g.act(lamp, "scene", "Sunset") == "set to the Sunset scene"          # a snapshot
    assert sent[-1] == {"type": govee.SCENE, "instance": "snapshot", "value": 1}
    assert g.act(lamp, "status", "") == "on at 100%, scene Sunset"
    assert g.act(lamp, "color", "red") == "set to red"                         # a colour replaces the scene
    assert g.act(lamp, "status", "") == "on at 100%, blue"                     # (the fake cloud keeps blue)
    assert g.act(lamp, "scene", "zzz").startswith("no scene called 'zzz'. Some it has: Go Team!")


def test_patterns_spread_colours_across_sections_and_turn_on():
    opener, sent, state = fake_cloud(power=0)
    g = govee.Govee({"api_key": "k"}, opener=opener)
    (lamp,) = g.load()
    assert g.act(lamp, "pattern", "red and green") == "set to a red and green pattern"
    assert sent[0] == {"type": govee.ON_OFF, "instance": "powerSwitch", "value": 1}
    assert sent[1]["value"] == {"segment": [0, 2, 4, 6, 8, 10, 12, 14], "rgb": 0xFF0000}
    assert sent[2]["value"] == {"segment": [1, 3, 5, 7, 9, 11, 13], "rgb": 0x00FF00}
    sent.clear()
    assert g.act(lamp, "pattern", "candy cane") == "set to a red and white pattern"
    assert g.act(lamp, "pattern", "red white and blue") == "set to a red, white and blue pattern"
    assert sent[-1]["value"]["segment"] == [2, 5, 8, 11, 14]
    assert g.act(lamp, "pattern", "blue").startswith("say two or more colors")


def test_music_mode_and_presets():
    opener, sent, state = fake_cloud(power=1)
    g = govee.Govee({"api_key": "k"}, opener=opener)
    (lamp,) = g.load()
    assert g.act(lamp, "music", "").startswith("music mode Energic")
    assert sent[-1] == {"type": govee.MUSIC, "instance": "musicMode",
                        "value": {"musicMode": 6, "sensitivity": 80, "autoColor": 1}}
    assert g.act(lamp, "music", "shiny").startswith("music mode Shiny")
    p = g.presets(lamp)
    assert p["scenes"][:2] == ["Go Team!", "Red White Blue"]                 # your DIY scenes first
    assert "Thanksgiving" in p["scenes"] and "Fireworks" not in p["scenes"]   # only scenes the light has
    assert "red and green" in p["patterns"] and p["music"] == [] and p["colors"] == []   # voice-only by default
    g2 = govee.Govee({"api_key": "k", "presets": {"scenes": ["Christmas"], "music": ["Shiny"]}}, opener=opener)
    (lamp2,) = g2.load()
    assert g2.presets(lamp2)["scenes"] == ["Christmas"]


def test_govee_lights_keyword_scene_routing_and_wide_card(monkeypatch):
    opener, sent, state = fake_cloud(power=1)
    h = home.Home({"devices": [{"name": "Exterior Front Lights", "kind": "switch", "host": ""}]})
    h.govee = govee.Govee({"api_key": "k", "aliases": {"Front Yard Lights": ["outdoor lights"]}}, opener=opener)
    h.govee.load()
    h._govee_loaded = 9e18
    assert [d.name for d in h.find("the Govee lights")] == ["Front Yard Lights"]
    assert [d.name for d in h.find("govee")] == ["Front Yard Lights"]
    assert [d.name for d in h.find("outdoor lights")] == ["Front Yard Lights"]
    assert [d.name for d in h.find("exterior front lights")] == ["Exterior Front Lights"]

    reg = ToolRegistry()
    reg.turn_at = 1.0
    monkeypatch.setattr(home, "Home", lambda *a, **k: h)
    home.register(reg, SimpleNamespace(raw={"home": {"devices": [{"name": "x", "kind": "roku"}]}}))
    out = reg.run("home", {"device": "Govee lights", "action": "scene", "value": "Christmas"})
    assert out == "Front Yard Lights: set to the Christmas scene"           # not sent to Lutron
    assert "GOVEE" in home.describe(h) and "pattern" in home.describe(h)

    item = home_view._item(h, h.govee.devices[0])
    assert item["wide"] is True and item["presets"]["scenes"][0] == "Go Team!"
    assert {"scene", "pattern", "music", "color"} <= home_view.CONTROL_ACTIONS
