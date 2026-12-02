"""The home brand registry: every brand's BRAND declaration is complete, and a brand plugged in through the
registry alone is found, controlled, described, grouped, prefetched, listed on the HUD and in + ADD DEVICES."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from jarvis import home_scan
from jarvis.tools import ToolRegistry, home, home_brands, home_view

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = (ROOT / "config.example.toml").read_text(encoding="utf-8")


def test_every_module_in_the_list_loads():
    assert [b.key for b in home_brands.brands()] == home_brands.MODULES


@pytest.mark.parametrize("brand", home_brands.brands(), ids=lambda b: b.key)
def test_brand_declaration_is_complete(brand):
    assert home_brands.validate(brand) == []
    assert f"[home.{brand.key}]" in EXAMPLE, f"add a commented-out [home.{brand.key}] section to config.example.toml"


def test_brand_kinds_reach_the_shared_words_and_groups():
    for b in home_brands.brands():
        for kind, words in b.kinds.items():
            assert words <= home.KIND_WORDS[kind]
        for kind, gid in b.groups.items():
            assert home_view.group_of(home.Device("x", kind)) == gid or kind in {"light", "switch", "plug"}


def test_the_template_is_a_valid_brand():
    import types

    src = (ROOT / "docs" / "home-brand-template.py").read_text(encoding="utf-8")
    src = src.replace("<brand>", "examplebrand").replace("<Brand>", "Example").replace("<BRAND>", "EXAMPLE")
    mod = types.ModuleType("jarvis.tools._template")
    mod.__package__ = "jarvis.tools"
    exec(compile(src, "home-brand-template.py", "exec"), mod.__dict__)
    assert home_brands.validate(mod.BRAND) == []
    drv = mod.BRAND.connect({"api_key": "k"}, SimpleNamespace(loop=None))
    assert drv.signed_in() and drv.devices == []


# ---------------------------------------------------------------- a new brand, through the registry only
class Porch:
    def __init__(self, conf):
        self.conf, self.on, self.devices, self.loads, self.said = conf, False, [], 0, None

    def signed_in(self):
        return bool(self.conf.get("api_key"))

    def load(self):
        self.loads += 1
        self.devices = [home.Device("Porch light", "glow", "", ["porch glow"], "p1")]

    def act(self, dev, action, value):
        if action == "status":
            return "on" if self.on else "off"
        if action in ("on", "off"):
            self.on = action == "on"
            return f"turned {action}"
        return "NOT DONE: status, on or off"

    def watch(self, say):
        self.said = say

    def card(self, dev):
        return {"glow": True}


GLOW = home_brands.HomeBrand(
    key="glowco", title="GlowCo porch lights", summary="on/off", setup="an API key in SETTINGS > home > glowco",
    needs="api_key", connect=lambda conf, ctx: Porch(conf),
    kinds={"glow": {"glow", "glows"}}, groups={"glow": "lights"},
    prompt="GLOWCO LIGHTS: {names} (status | on | off).",
    commands=[("Turn on the porch glow", "GlowCo lights by name; {name} says when they come on")],
    read_first=lambda text: "glows" if "glow" in text.lower() else None,
    alert="glow")


@pytest.fixture
def glow(monkeypatch):
    monkeypatch.setattr(home_brands, "_brands", [*home_brands.brands(), GLOW])
    words = {k: set(v) for k, v in home.KIND_WORDS.items()}
    words["glow"] = set(GLOW.kinds["glow"])
    monkeypatch.setattr(home, "KIND_WORDS", words)
    cfg = {"devices": [{"name": "Kitchen speaker", "kind": "cast", "host": ""}], "glowco": {"api_key": "k"}}
    return home.Home(cfg), cfg


def test_a_new_brand_works_end_to_end(glow):
    h, cfg = glow
    assert home_brands.validate(GLOW) == []
    drv = h.glowco
    assert isinstance(drv, Porch) and h.ring is None           # brands not set up read as None
    assert [d.name for d in h.find("the glows")] == ["Porch light"]
    assert drv.loads == 1
    dev = drv.devices[0]
    assert h.control(dev, "on", "") == "turned on" and drv.on
    assert h.control(dev, "status", "") == "on"
    assert "GLOWCO LIGHTS: Porch light (status | on | off)." in home.describe(h)
    assert home.status_question("is the porch glow on?", h) == "glows"
    assert home_view.group_of(dev) == "lights"
    assert home_view._item(h, dev)["glow"] is True              # card extras
    assert home_brands.commands(cfg, "Friday") == [["Turn on the porch glow",
                                                    "GlowCo lights by name; Friday says when they come on"]]
    assert home_brands.commands({}, "Friday") == []             # not set up: no examples on the HUD
    acc = {a["key"]: a for a in home_scan.accounts(cfg)}
    assert acc["glowco"]["configured"] and acc["glowco"]["title"] == "GlowCo porch lights"
    assert not {a["key"]: a for a in home_scan.accounts({"glowco": {}})}["glowco"]["configured"]   # needs api_key


def test_a_new_brand_alerts_start_with_jarvis(glow, monkeypatch):
    h, cfg = glow
    reg = ToolRegistry()
    said = []
    reg.announce = said.append
    monkeypatch.setattr(home, "Home", lambda conf, announce=None: h)
    queued = []
    monkeypatch.setattr(home_view, "push_alert", lambda cat, text: queued.append((cat, text)))   # not the real queue
    home.register(reg, SimpleNamespace(raw={"home": cfg}))
    assert callable(h.glowco.said)
    h.glowco.said("The porch light came on.")
    assert any("porch light came on" in s for s in said) and queued[0][0] == "glow"


def test_a_brand_that_fails_to_connect_leaves_the_rest(monkeypatch):
    bad = home_brands.HomeBrand(key="broken", title="Broken", summary="x", setup="x",
                                connect=lambda conf, ctx: 1 / 0, prompt="x", commands=[("a", "b")])
    monkeypatch.setattr(home_brands, "_brands", [bad, GLOW])
    h = home.Home({"devices": [], "broken": {}, "glowco": {"api_key": "k"}})
    assert h.broken is None and h.glowco is not None


def test_validate_names_the_problems():
    bad = home_brands.HomeBrand(key="Bad Key", title="", summary="x", setup="x", connect=None,
                                groups={"x": "garage"}, kinds={"x": {"Two Words"}})
    problems = " ".join(home_brands.validate(bad))
    for bit in ("key must be", "title is empty", "connect must", "prompt is empty", "commands is empty",
                "isn't a HOME group", "single words"):
        assert bit in problems


def test_nest_takes_heat_and_cool_as_modes(monkeypatch):
    from jarvis.tools import nest

    n = nest.Nest({"project_id": "p", "client_id": "c", "client_secret": "s"})
    sent = []
    monkeypatch.setattr(n, "command", lambda dev, cmd, params: sent.append((cmd, params)))
    n.act(home.Device("Hallway", "thermostat", "", [], "t1"), "heat", "")
    assert sent and sent[0][0] == "ThermostatMode.SetMode" and sent[0][1] == {"mode": "HEAT"}


def test_hud_page_carries_the_home_examples(monkeypatch):
    from jarvis.web import server as srv

    monkeypatch.setattr(home_brands, "_brands", [GLOW])
    s = object.__new__(srv.WebServer)
    s.cfg = SimpleNamespace(raw={"home": {"glowco": {"api_key": "k"}}}, assistant=SimpleNamespace(name="Jarvis"))
    s.token, s.launch = "t", "l"
    import asyncio

    page = asyncio.run(s.index(None)).text
    assert '"homeCmds": ' not in page and 'homeCmds: [["Turn on the porch glow"' in page
