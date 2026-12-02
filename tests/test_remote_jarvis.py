"""Remote Jarvis: questions go to another Jarvis's remote API; its reply is used here."""

import httpx
import pytest

from jarvis import agent as agent_mod
from jarvis import remote_jarvis as rjm

KEY = "k" * 40


class R:
    def __init__(self, code, data=None):
        self.status_code, self.data = code, data or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("x", request=None, response=None)

    def json(self):
        return self.data


def make(monkeypatch, responder):
    calls = []

    def request(method, url, json=None, timeout=None, headers=None):
        calls.append((method, url, json, headers))
        return responder(method, url)

    monkeypatch.setattr(rjm.httpx, "request", request)
    return rjm.RemoteJarvis({"enabled": True, "url": "http://192.168.1.20:8765", "key": KEY}), calls


def test_only_private_or_vpn_addresses():
    assert rjm.check_url("http://192.168.1.20:8765/") == "http://192.168.1.20:8765"
    assert rjm.check_url("http://100.99.1.2:8765") == "http://100.99.1.2:8765"            # a VPN (CGNAT) address
    for bad in ("http://8.8.8.8:8765", "ftp://192.168.1.20", "192.168.1.20:8765"):
        with pytest.raises(ValueError):
            rjm.check_url(bad)


def test_status_explains_each_problem(monkeypatch):
    for code, word in ((200, "online"), (401, "key"), (403, "allow"), (503, "starting")):
        rj, _ = make(monkeypatch, lambda m, u, c=code: R(c, {"ok": True, "name": "Jarvis"}))
        st = rj.status()
        assert (st["status"] == "online") if word == "online" else (word in st["detail"]), (code, st)

    def down(m, u):
        raise httpx.ConnectError("refused")
    rj, _ = make(monkeypatch, down)
    assert rj.status()["status"] == "offline" and "can't reach" in rj.status()["detail"]
    rj.key = "short"
    rj._status_cache = None
    assert "set url and key" in rj.status()["detail"]


def test_ask_sends_what_the_user_said_with_the_key(monkeypatch):
    rj, calls = make(monkeypatch, lambda m, u: R(200, {"reply": "One hundred forty-four.", "backend": "primary"}))
    spoken = []
    assert rj.ask("What is 12 times 12?", spoken.append) == "One hundred forty-four." and spoken
    method, url, body, headers = calls[-1]
    assert (method, url) == ("POST", "http://192.168.1.20:8765/v1/ask")
    assert body == {"text": "What is 12 times 12?", "voice": False, "open_here": True}
    assert headers["Authorization"] == f"Bearer {KEY}"


def test_agent_routes_to_remote_jarvis_and_falls_back(monkeypatch):
    a = object.__new__(agent_mod.Agent)
    a.claude = a.chatgpt = None
    a.history = [{"role": "user", "content": "hi\n\n(Current time: noon)"}]
    a.on_event = None
    a.tools = type("T", (), {"turn_text": "hi", "declined": False})()
    asked = []

    class RJ:
        label = "Remote Jarvis at 192.168.1.20"

        def __init__(self, ok):
            self.ok = ok

        def ask(self, text, on_text=None):
            asked.append(text)
            if not self.ok:
                raise RuntimeError("can't reach the other Jarvis")
            return "hello from home"

    a.remote_jarvis = RJ(True)
    assert a._cloud_chain(["remote_jarvis"], None, last_resort=False) == "hello from home"
    assert asked == ["hi"]                                         # what the user said, not the added context
    a.remote_jarvis = RJ(False)
    assert a._cloud_chain(["remote_jarvis"], None, last_resort=False) is None      # AUTO moves on
    assert "couldn't reach the other Jarvis" in a._cloud_chain(["remote_jarvis"], None, last_resort=True)
    assert agent_mod.auto_order(type("L", (), {"order": ["remote_jarvis", "local"]})()) == ["remote_jarvis", "local"]
