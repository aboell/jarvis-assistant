"""The home brand registry: every brand's BRAND declaration is complete, and a brand plugged in through the
registry alone is found, controlled, described, grouped, prefetched, listed on the HUD and in + ADD DEVICES."""

import json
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


# ---------------------------------------------------------------- a service that can't be reached
def test_classify_names_the_cause():
    c = home_brands.classify
    assert c(RuntimeError('Google sign-in failed (400): {"error": "invalid_grant", "error_description": '
                          '"Token has been expired or revoked."}')) == "signin"
    assert c(RuntimeError("FORBIDDEN: [POST] https://discovery.example.com/v3/globalconfig")) == "refused"
    assert c(TimeoutError()) == "no_answer" and c(OSError("Connection reset by peer")) == "no_answer"
    assert c(ValueError("odd reply")) == "error"


class Flaky(Porch):
    """Porch, whose cloud can be made to fail."""
    fail = None

    def load(self):
        if Flaky.fail:
            raise Flaky.fail
        super().load()

    def act(self, dev, action, value):
        if Flaky.fail:
            raise Flaky.fail
        return super().act(dev, action, value)


FLAKY = home_brands.HomeBrand(
    key="glowco", title="GlowCo porch lights", summary="on/off", setup="python -m jarvis.tools.glowco auth",
    needs="api_key", connect=lambda conf, ctx: Flaky(conf), kinds={"glow": {"glow", "glows"}},
    groups={"glow": "lights"}, prompt="GLOWCO LIGHTS: {names} (status | on | off).",
    commands=[("Turn on the porch glow", "GlowCo lights")])
EXPIRED = RuntimeError('sign-in failed (400): {"error": "invalid_grant"}')


@pytest.fixture
def flaky(monkeypatch):
    """A registered Jarvis with the flaky brand; returns (home, cfg, said, retry) - retry() makes the next
    home.all() try the device list again."""
    monkeypatch.setattr(home_brands, "_brands", [FLAKY])
    words = {k: set(v) for k, v in home.KIND_WORDS.items()}
    words["glow"] = {"glow", "glows"}
    monkeypatch.setattr(home, "KIND_WORDS", words)
    Flaky.fail = None
    said = []
    monkeypatch.setattr(home_view, "push_alert", lambda cat, text: said.append(text))
    # a device with no driver: the HOME snapshot never reaches out to the network
    cfg = {"devices": [{"name": "Test gadget", "kind": "gadget", "host": ""}], "glowco": {"api_key": "k"}}
    made = []
    real = home.Home
    monkeypatch.setattr(home, "Home", lambda conf, announce=None: made.append(real(conf, announce)) or made[-1])
    reg = ToolRegistry()
    reg.turn_at = 1.0
    home.register(reg, SimpleNamespace(raw={"home": cfg}))
    h = made[0]
    import threading

    for th in threading.enumerate():                          # register's first device-list read
        if th.name == "home-devices":
            th.join(10)
    h.all()

    def retry():
        h._loaded["glowco"] = 0.0
        h._retry.clear()
    return h, cfg, said, retry, reg


def test_an_expired_sign_in_is_said_once_shown_and_told(flaky):
    h, cfg, said, retry, reg = flaky
    assert [d.name for d in h.glowco.devices] == ["Porch light"] and said == []
    Flaky.fail = EXPIRED
    retry()
    h.all()
    assert said == ["The GlowCo porch lights sign-in has expired, so I can't reach it. Sign in again to reconnect it."]
    retry()
    h.all()
    assert len(said) == 1                                     # once per outage
    text = home.describe(h)
    assert "UNAVAILABLE NOW" in text and "python -m jarvis.tools.glowco auth" in text
    assert "UNAVAILABLE" in reg.get("home").description       # the model is told without waiting for a call
    snap = home_view.snapshot(h, fresh=True)
    tile = next(i for g in snap["groups"] for i in g["items"] if i["name"] == "Porch light")
    assert tile["state"] == "noaccess" and tile["access"] == {"network": True, "allowed": False}
    assert "sign-in has expired" in tile["text"]
    assert "GlowCo porch lights: UNAVAILABLE" in h.listing()

    Flaky.fail = None                                         # signed in again
    retry()
    h.all()
    assert said[-1] == "The GlowCo porch lights is reachable again." and "UNAVAILABLE" not in home.describe(h)


def test_after_a_restart_the_tiles_stay_and_nothing_is_said_again(flaky, monkeypatch):
    h, cfg, said, retry, reg = flaky
    Flaky.fail = RuntimeError("FORBIDDEN: [POST] https://example.com/globalconfig")
    retry()
    h.all()
    assert said == ["The GlowCo porch lights service is refusing my connection, so I can't reach it right now."]
    h2 = type(h)(cfg)                                         # a restart: a new Home, same record
    h2.health.on_change = lambda b, down: said.append("again")
    h2.all()
    assert h2.glowco.devices == [] and len(said) == 1
    snap = home_view.snapshot(h2, fresh=True)
    tile = next(i for g in snap["groups"] for i in g["items"] if i["name"] == "Porch light")
    assert tile["state"] == "noaccess" and tile["access"]["network"] is True and "refused" in tile["text"]


def test_no_answer_waits_for_a_second_failure(flaky):
    h, cfg, said, retry, reg = flaky
    Flaky.fail = TimeoutError()
    retry()
    h.all()
    assert said == []                                         # could be a blip
    retry()
    h.all()
    assert said == ["The GlowCo porch lights service isn't answering, so I can't reach it right now."]


def test_notices_can_be_silenced_by_setting_and_by_voice(flaky, monkeypatch):
    h, cfg, said, retry, reg = flaky
    saved = []
    from jarvis import config_editor

    monkeypatch.setattr(config_editor, "apply_changes", lambda ch: saved.append(ch) or {"ok": True})
    out = reg.get("home").func(device="the glowco", action="alerts", value="off")
    assert saved == [{"home.glowco.announce_unavailable": False}] and "won't announce" in out
    assert cfg["glowco"]["announce_unavailable"] is False
    Flaky.fail = EXPIRED
    retry()
    h.all()
    assert said == []                                         # silenced, still on the HOME screen
    assert home_view.snapshot(h, fresh=True)["groups"]
    out = reg.get("home").func(device="all", action="alerts", value="on")
    assert saved[-1] == {"home.announce_unavailable": None}
    assert "NOT DONE" in reg.get("home").func(device="sprinklers", action="alerts", value="off")


def test_a_service_that_never_worked_shows_a_tile_but_is_not_announced(monkeypatch):
    monkeypatch.setattr(home_brands, "_brands", [FLAKY])
    Flaky.fail = EXPIRED
    h = home.Home({"devices": [], "glowco": {"api_key": "k"}})
    said = []
    h.health.on_change = lambda b, down: said.append(down)
    h.all()
    Flaky.fail = None
    assert said == []
    tiles = home_view.unavailable_tiles(h, [])
    assert [(d.name, i["state"]) for d, i in tiles] == [("GlowCo porch lights", "noaccess")]


# ---------------------------------------------------------------- CHECK (SETTINGS' guided set-up)
def test_check_walks_through_each_step(monkeypatch):
    monkeypatch.setattr(home_brands, "_brands", [FLAKY])
    Flaky.fail = None
    check = home_brands.check
    r = check("glowco", {})
    assert not r["ok"] and r["step"] == "settings" and "add the section" in r["message"]
    r = check("glowco", {"glowco": {}})
    assert r["step"] == "settings" and "Fill in api_key" in r["message"]
    r = check("glowco", {"glowco": {"api_key": "k", "enabled": False}})
    assert "turned off" in r["message"]
    monkeypatch.setattr(Flaky, "signed_in", lambda self: False)
    r = check("glowco", {"glowco": {"api_key": "k"}})
    assert r["step"] == "signin" and r["command"] == "python -m jarvis.tools.glowco auth"
    monkeypatch.setattr(Flaky, "signed_in", lambda self: True)
    Flaky.fail = RuntimeError("FORBIDDEN")
    r = check("glowco", {"glowco": {"api_key": "k"}})
    assert not r["ok"] and r["step"] == "connect" and "refused" in r["message"]
    Flaky.fail = EXPIRED
    assert check("glowco", {"glowco": {"api_key": "k"}})["step"] == "signin"
    Flaky.fail = None
    r = check("glowco", {"glowco": {"api_key": "k"}})
    assert r["ok"] and r["devices"] == ["Porch light"] and r["message"] == "Connected: 1 device (Porch light)."
    assert not check("nosuch", {})["ok"]


def test_accounts_say_where_to_set_each_one_up(monkeypatch):
    monkeypatch.setattr(home_brands, "_brands", [FLAKY])
    acc = {a["key"]: a for a in home_scan.accounts({})}
    g = acc["glowco"]
    assert g["section"] == "home.glowco" and g["field"] == "api_key" and g["checkable"]
    assert g["command"] == "python -m jarvis.tools.glowco auth"
    assert acc["fortigate"]["field"] == "token" and not acc["fortigate"]["checkable"]


def test_account_states_for_add_devices(monkeypatch):
    monkeypatch.setattr(home_brands, "_brands", [FLAKY])
    Flaky.fail = None
    state = lambda cfg: home_scan.accounts(cfg)[0]["state"]           # noqa: E731
    assert state({}) == "missing"
    monkeypatch.setattr(Flaky, "signed_in", lambda self: False)
    assert state({"glowco": {"api_key": "k"}}) == "signin"
    monkeypatch.setattr(Flaky, "signed_in", lambda self: True)
    assert state({"glowco": {"api_key": "k"}}) == "ok"
    h = home_brands.BrandHealth()
    h.fail(FLAKY, "refused")
    acc = home_scan.accounts({"glowco": {"api_key": "k"}})[0]
    assert acc["state"] == "noaccess" and "refused" in acc["problem"] and not acc["configured"]


def test_open_url_opens_only_web_addresses(monkeypatch):
    import asyncio
    import webbrowser

    from jarvis.web import server as srv

    opened = []
    monkeypatch.setattr(webbrowser, "open_new_tab", lambda url: opened.append(url) or True)
    s = object.__new__(srv.WebServer)
    s._origin_ok = lambda request: True

    class Req:
        can_read_body = True

        def __init__(self, body):
            self.body = body

        async def json(self):
            return self.body

    def call(url):
        return json.loads(asyncio.run(s.open_url_post(Req({"url": url}))).text)

    assert call("https://connect-pat.lgthinq.com")["ok"] and opened == ["https://connect-pat.lgthinq.com"]
    for bad in ("file:///C:/Windows/System32/calc.exe", "javascript:alert(1)", "https://", "https://a b.com", ""):
        assert call(bad)["ok"] is False
    assert opened == ["https://connect-pat.lgthinq.com"]


def test_nest_reauthorize_signs_in_and_reconnects(monkeypatch, tmp_path):
    """RE-AUTHORIZE NEST: the answer with this sign-in's state is taken (another is ignored), the token is
    saved, and the running driver is told. No Google: exchange and load are stand-ins."""
    import socket
    import time
    import urllib.parse
    import urllib.request

    from jarvis.tools import home_brands, nest

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    monkeypatch.setattr(nest, "PORT", port)
    monkeypatch.setattr(nest, "TOKEN_FILE", tmp_path / "nest_token.json")
    codes = []
    monkeypatch.setattr(nest.Nest, "exchange", lambda self, code: (codes.append(code),
                        nest.TOKEN_FILE.write_text('{"refresh_token": "r", "created": "2026-12-09"}')))
    monkeypatch.setattr(nest.Nest, "load", lambda self: [type("D", (), {"name": "Hallway thermostat"})()])
    done = []
    si = nest.SignIn()
    try:
        si.begin({"project_id": "p", "client_id": "c"})
        assert False, "missing client_secret should be refused"
    except nest.NestError as e:
        assert "client_secret" in str(e)
    url = si.begin({"project_id": "p", "client_id": "c", "client_secret": "s"}, lambda: done.append(1))
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
    assert q["state"] and q["redirect_uri"] == nest.REDIRECT and q["access_type"] == "offline"
    assert si.begin({"project_id": "p", "client_id": "c", "client_secret": "s"}) == url     # one at a time
    base = f"http://127.0.0.1:{port}/?"
    body = urllib.request.urlopen(base + "code=evil&state=wrong", timeout=5).read().decode()
    assert "start it again" in body and si.status["state"] == "waiting"
    body = urllib.request.urlopen(base + urllib.parse.urlencode({"code": "good", "state": q["state"]}), timeout=5).read().decode()
    assert "Signed in" in body
    for _ in range(50):
        if si.status["state"] != "waiting":
            break
        time.sleep(0.1)
    assert si.status["state"] == "done" and si.status["ok"] and "Hallway thermostat" in si.status["message"]
    assert codes == ["good"] and done == [1] and nest.signed_in_since() == "2026-12-09"

    b = home_brands.get("nest")
    assert "SETTINGS > home > nest" in home_brands.problem_text(b, {"why": "signin", "since": 0})
    assert "re-authorize in Settings, under home, nest" in home_brands.spoken(b, {"why": "signin"})
