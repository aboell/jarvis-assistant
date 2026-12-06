"""LINK TO ...: the gateway on the Jarvis being linked to (web/link_gateway.py) and the linking side (link.py).
Everything runs on 127.0.0.1 with fake HUDs, tools and announcements; nothing reaches a real Jarvis."""

import asyncio
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import aiohttp
import pytest
from aiohttp import web

from jarvis import agent as agent_mod
from jarvis import link as link_mod
from jarvis.tools import ToolRegistry, params
from jarvis.web import link_gateway as gw
from jarvis.web.hub import Controller, Hub
from jarvis.web.remote import RemoteServer

KEY, DEV_KEY = "k" * 40, "d" * 40


def free_port():
    import socket

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def call(port, path, body=None, key=KEY):
    import urllib.error
    import urllib.request

    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}",
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except ValueError:
            return e.code, {}


def make_registry():
    reg = ToolRegistry(confirm=lambda q: False)
    reg.add("todo", "the to-do list", params({"action": {"type": "string"}}), lambda action="list": f"todo {action}")
    reg.add("forget", "forget a memory", params({}), lambda: "forgot it", confirm=True,
            confirm_prompt=lambda a: "Forget that?")
    reg.add("clipboard", "this PC's clipboard", params({}), lambda: "clip")
    reg.add("read_texts", "the phone's texts", params({}), lambda: "texts")
    return reg


class FakeHud:
    """Stands in for the HUD server: echoes each call, and refuses a missing token."""

    def __init__(self):
        self.port, self.token = free_port(), "hud-token"
        self.seen = []
        ready = threading.Event()

        def run():
            loop = asyncio.new_event_loop()

            async def any_call(request):
                if request.headers.get("X-Jarvis-Token") != self.token:
                    return web.json_response({"error": "forbidden"}, status=403)
                self.seen.append((request.method, request.path, dict(request.query)))
                return web.json_response({"path": request.path, "query": dict(request.query),
                                          "body": (await request.text()) or None})

            app = web.Application()
            app.router.add_route("*", "/{tail:.*}", any_call)
            runner = web.AppRunner(app)
            loop.run_until_complete(runner.setup())
            loop.run_until_complete(web.TCPSite(runner, "127.0.0.1", self.port).start())
            ready.set()
            loop.run_forever()

        threading.Thread(target=run, daemon=True).start()
        ready.wait(5)


def start(settings=None):
    port = free_port()
    hub = Hub()
    ctl = Controller(hub, voice_enabled=False)
    ctl.agent = SimpleNamespace(tools=make_registry(), mode="auto", claude_first=False)
    conf = {"host": "127.0.0.1", "port": port, "allow": ["127.0.0.0/8"], "key": KEY, "link": True,
            "devices": [{"name": "Laptop", "key": DEV_KEY}], **(settings or {})}
    srv = RemoteServer(SimpleNamespace(assistant=SimpleNamespace(name="Jarvis")), ctl, hub, conf)
    srv.web = FakeHud()
    srv.start()
    time.sleep(0.5)
    return port, srv, ctl, hub


# ---------------------------------------------------------------- the gateway
def test_only_listed_hud_calls_are_passed_on():
    port, srv, ctl, hub = start()
    st, out = call(port, "/v1/link/api/agenda?token=leak&when=today")
    assert st == 200 and out["path"] == "/api/agenda" and out["query"] == {"when": "today"}    # token dropped
    assert call(port, "/v1/link/api/home/control", {"name": "Lamp", "action": "on"})[1]["path"] == "/api/home/control"
    assert call(port, "/v1/link/api/config")[0] == 200                     # read-only settings: on by default
    for path, body in [("/v1/link/api/config", {"data": {}}), ("/v1/link/api/restart", {}), ("/v1/link/api/quit", {}),
                       ("/v1/link/api/home/add", {"devices": []}), ("/v1/link/api/open_url", {"url": "https://x.com"}),
                       ("/v1/link/api/message", {"text": "hi"})]:
        assert call(port, path, body)[0] == 403, path
    assert all(p != "/api/restart" for _, p, _ in srv.web.seen)


def test_settings_can_be_kept_from_linked_devices():
    port, *_ = start({"link_settings": False})
    assert call(port, "/v1/link/api/config")[0] == 403


def test_link_needs_turning_on():
    port, *_ = start({"link": False})
    assert call(port, "/v1/link/hello")[0] == 404
    assert call(port, "/v1/ping")[1]["link"] is False


def test_device_keys_name_the_linked_device():
    port, srv, ctl, hub = start()
    assert call(port, "/v1/link/hello", key="x" * 40)[0] == 401
    st, out = call(port, "/v1/link/hello?known=core,fs,home,settings,chat,time", key=DEV_KEY)
    assert st == 200 and out["name"] and out["settings"] is True and out["version"] == 1
    assert ctl.linked_devices == ["Laptop"]               # shown on this HUD (settings)
    assert call(port, "/v1/ping")[1]["link"] is True                       # the main key still works


def test_tools_except_this_pcs_own_and_yes_no_from_the_linked_device():
    port, srv, ctl, hub = start()
    names = [t["function"]["name"] for t in call(port, "/v1/link/tools")[1]["tools"]]
    assert names == ["forget", "todo"]                                     # not the clipboard or the phone's texts
    assert call(port, "/v1/link/tool", {"name": "clipboard"})[0] == 403
    assert call(port, "/v1/link/tool", {"name": "todo", "args": {"action": "list"}})[1]["result"] == "todo list"
    asked = []

    def answer(ev):                    # the linked device answers the yes/no question this Jarvis asks
        if ev.get("type") == "confirm":
            asked.append(ev["question"])
            threading.Thread(target=lambda: call(port, "/v1/link/confirm", {"id": ev["id"], "answer": True})).start()
    hub.listeners.append(answer)
    assert call(port, "/v1/link/tool", {"name": "forget", "args": {}})[1]["result"] == "forgot it"
    assert asked == ["Forget that?"]
    reg = ctl.agent.tools
    assert reg.remote is False and reg.confirm("x") is False and reg.turn_actions == []   # put back afterwards


def test_events_reach_the_linked_device_but_not_relayed_ones():
    port, srv, ctl, hub = start()
    got = []

    async def listen():
        async with aiohttp.ClientSession() as s, s.ws_connect(
                f"ws://127.0.0.1:{port}/v1/link/events?device=Laptop", headers={"Authorization": f"Bearer {KEY}"}) as ws:
            await asyncio.sleep(0.3)
            hub.publish({"type": "notice", "text": "a HUD-only notice"})
            link_mod.RELAY.on = True
            hub.publish({"type": "announce", "text": "said for another Jarvis"})       # not passed on again
            link_mod.RELAY.on = False
            hub.publish({"type": "announce", "kind": "notice", "text": "The dryer has finished."})
            hub.publish({"type": "confirm", "id": "c1", "question": "Water the patio?", "timeout": 30})
            end = time.time() + 5
            while time.time() < end and len(got) < 2:
                try:
                    m = await ws.receive(timeout=1)
                except asyncio.TimeoutError:
                    continue
                got.append(json.loads(m.data))
            assert "Laptop" in ctl.linked_devices
    asyncio.run(listen())
    assert [(e["type"], e.get("text") or e.get("question")) for e in got] == [
        ("announce", "The dryer has finished."), ("confirm", "Water the patio?")]


def test_extra_views_come_with_their_markup_and_styles(tmp_path, monkeypatch):
    (tmp_path / "index.html").write_text(
        '<nav><button class="tab" data-view="core" role="tab">CORE</button>\n'
        '<button class="tab" data-view="crm" role="tab">CRM</button></nav>\n<main>\n'
        '  <section class="view" id="view-crm">\n    <div id="crm-grid"></div>\n  </section>\n</main>', encoding="utf-8")
    (tmp_path / "style.css").write_text("body { margin: 0; }\n/* ==== CRM screen (crm.js) ==== */\n#view-crm { gap: 4px; }\n"
                                        "/* other things */\n.x { color: red; }\n", encoding="utf-8")
    (tmp_path / "crm.js").write_text("// crm", encoding="utf-8")
    monkeypatch.setattr(gw, "STATIC", tmp_path)
    [v] = gw.extra_views({"core"})
    assert v["id"] == "crm" and v["title"] == "CRM" and v["script"] == "crm.js" and 'id="crm-grid"' in v["html"]
    assert "#view-crm { gap: 4px; }" in v["css"] and ".x" not in v["css"]
    assert gw.extra_views({"core", "crm"}) == []


# ---------------------------------------------------------------- the linking side
def make_link(**kw):
    ev = []
    lk = link_mod.Link({"name": "Home Jarvis", "url": ["http://127.0.0.1:1"], "key": KEY, "device": "Laptop", **kw},
                       publish=ev.append)
    return lk, ev


def test_link_events_are_said_and_asked_here():
    lk, published = make_link()
    said = []

    def announce(text):
        said.append((text, getattr(link_mod.RELAY, "on", False)))
    lk.agent = SimpleNamespace(tools=SimpleNamespace(announce=announce))
    lk.on_event({"type": "announce", "text": "The dryer has finished."})
    assert said == [("The dryer has finished.", True)] and not link_mod.RELAY.on     # relayed: not passed on
    lk.on_event({"type": "confirm", "id": "c9", "question": "Water the patio?"})
    assert published[-1]["id"] == "link:c9" and published[-1]["question"] == "Home Jarvis: Water the patio?"
    lk.on_event({"type": "notice", "text": "not for linked devices"})
    assert len(published) == 1


def test_linked_tools_stand_in_and_go_away(monkeypatch):
    lk, _ = make_link()
    reg = ToolRegistry()
    reg.add("search_files", "this PC's files", params({}), lambda: "local files")
    reg.add("todo", "this PC's to-do list", params({}), lambda: "local todo")
    lk.agent = SimpleNamespace(tools=reg)
    lk.active, lk.base = True, "http://127.0.0.1:1"
    ran = []
    monkeypatch.setattr(lk, "_tools_list", lambda: [
        {"type": "function", "function": {"name": n, "description": d, "parameters": {"type": "object", "properties": {}}}}
        for n, d in (("todo", "its to-do list"), ("search_files", "its files"), ("calendar_add", "its calendar"))])
    monkeypatch.setattr(lk, "run_tool", lambda name, args: ran.append((name, args)) or f"{name} there")
    lk.apply_tools()
    assert reg.run("todo", {}) == "todo there"                         # its to-do list stands in for this PC's
    assert reg.run("search_files", {}) == "local files"                # files stay this PC's...
    assert reg.run("linked_search_files", {}) == "search_files there"  # ...its files under another name
    assert reg.run("calendar_add", {}) == "calendar_add there"
    assert "On Home Jarvis" in reg.get("linked_search_files").description and reg.get("open_linked_file")
    lk.remove_tools()
    assert reg.run("todo", {}) == "local todo" and reg.get("calendar_add") is None and reg.get("open_linked_file") is None


def test_link_switch_and_files_source_are_remembered(monkeypatch):
    lk, _ = make_link()
    hub = Hub()
    ctl = Controller(hub, voice_enabled=False)
    ctl.link = lk
    monkeypatch.setattr(lk, "_event_loop", lambda: None)
    monkeypatch.setattr(lk, "apply_tools", lambda: None)
    ctl.update({"linked": True, "fs_source": "link"})
    assert lk.active and lk.fs_source == "link"
    assert link_mod.saved("link_fs") == "link"                          # the FILESYSTEM choice is kept
    sent = []
    monkeypatch.setattr(lk, "answer_confirm", lambda cid, ans: sent.append((cid, ans)) or True)
    assert ctl.answer_confirm("link:c9", True) and sent == [("c9", True)]
    ctl.update({"linked": False})
    assert not lk.active and link_mod.saved("link_fs") == "link"


def test_a_restart_starts_unlinked(monkeypatch):
    lk, _ = make_link()
    link_mod.save("linked", True)                      # what an older version remembered
    turned_on = []
    monkeypatch.setattr(lk, "set_active", lambda *a, **k: turned_on.append(a))
    lk.attach(SimpleNamespace(tools=None))
    time.sleep(0.2)
    assert turned_on == [] and not lk.active


def test_not_configured_link_has_no_button():
    lk, _ = make_link(key="short")
    assert not lk.configured
    lk.set_active(True)
    assert not lk.active


def test_auto_lets_the_linked_jarvis_answer():
    a = object.__new__(agent_mod.Agent)
    a.history = [{"role": "user", "content": "hi"}]
    a.on_event = None
    a.tools = SimpleNamespace(turn_text="what's on my calendar?", declined=False)
    a.link = SimpleNamespace(name="Home Jarvis", ask=lambda text, on_text=None: f"from home: {text}")
    assert a._ask_link(None) == "from home: what's on my calendar?" and a.last_backend == "link"
    a.link = SimpleNamespace(name="Home Jarvis", ask=lambda text, on_text=None: (_ for _ in ()).throw(RuntimeError("off")))
    with pytest.raises(RuntimeError):
        a._ask_link(None)


def test_hud_forwards_only_the_linked_views():
    from jarvis.web.server import WebServer

    s = object.__new__(WebServer)
    s.link = SimpleNamespace(active=True, fs_source="local")
    req = lambda path, method="GET", q=None: SimpleNamespace(path=path, method=method, query=q or {})   # noqa: E731
    assert s._linked_call(req("/api/agenda")) and s._linked_call(req("/api/home/control", "POST"))
    assert s._linked_call(req("/api/fm/detail")) and s._linked_call(req("/api/focus", "POST"))
    assert not s._linked_call(req("/api/fs/roots"))                    # FILESYSTEM shows THIS PC...
    s.link.fs_source = "link"
    assert s._linked_call(req("/api/fs/roots"))                        # ...or the linked one
    assert not s._linked_call(req("/api/config")) and s._linked_call(req("/api/config", q={"linked": "1"}))
    assert not s._linked_call(req("/api/config", "POST", {"linked": "1"}))   # never saves there
    for p in ("/api/home/add", "/api/home/scan", "/api/restart", "/api/backends", "/api/message", "/api/state"):
        assert not s._linked_call(req(p, "POST")), p
    s.link.active = False
    assert not s._linked_call(req("/api/agenda"))


def test_texts_reach_a_linked_device_only_when_shared():
    port, srv, ctl, hub = start()
    ctl.agent.tools.texts = object()
    assert "texts" not in call(port, "/v1/link/hello")[1]["views"]
    assert call(port, "/v1/link/api/texts")[0] == 403                       # private: off by default
    assert call(port, "/v1/link/tool", {"name": "read_texts"})[0] == 403
    names = [t["function"]["name"] for t in call(port, "/v1/link/tools")[1]["tools"]]
    assert "read_texts" not in names

    port, srv, ctl, hub = start({"link_texts": True})
    ctl.agent.tools.texts = object()
    assert "texts" in call(port, "/v1/link/hello")[1]["views"]
    st, out = call(port, "/v1/link/api/texts")
    assert st == 200 and out["path"] == "/api/texts"
    assert call(port, "/v1/link/tool", {"name": "read_texts"})[1]["result"] == "texts"
    assert call(port, "/v1/link/tool", {"name": "clipboard"})[0] == 403    # the rest stays this PC's
    got = []

    async def listen():
        async with aiohttp.ClientSession() as s, s.ws_connect(
                f"ws://127.0.0.1:{port}/v1/link/events?device=Laptop", headers={"Authorization": f"Bearer {KEY}"}) as ws:
            await asyncio.sleep(0.3)
            hub.publish({"type": "texts"})
            m = await ws.receive(timeout=5)
            got.append(json.loads(m.data))
    asyncio.run(listen())
    assert [e["type"] for e in got] == ["texts"]


def test_hud_forwards_texts_when_the_linked_jarvis_shares_them():
    from jarvis.web.server import WebServer

    s = object.__new__(WebServer)
    s.link = SimpleNamespace(active=True, fs_source="local", info={"views": ["calendar", "fs"]})
    req = SimpleNamespace(path="/api/texts", method="GET", query={})
    assert not s._linked_call(req)                                          # not shared: this PC's own
    s.link.info["views"].append("texts")
    assert s._linked_call(req)
    s.link.active = False
    assert not s._linked_call(req)
    lk = link_mod.Link({"url": "http://127.0.0.1:1", "key": KEY})
    seen = []
    lk.publish = seen.append
    lk.on_event({"type": "texts"})
    assert seen == [{"type": "texts"}]
