"""Web pages go where the user is: a Remote Jarvis question gets them back instead of this PC opening them."""

import webbrowser

from jarvis import browser
from jarvis import remote_jarvis as rjm


def test_pages_open_here_unless_captured(monkeypatch):
    opened = []
    monkeypatch.setattr(webbrowser, "open", opened.append)
    from jarvis.tools.system import open_url
    from jarvis.tools.web import open_web_search

    open_url("example.com")
    assert opened == ["https://example.com"]                         # normal: opens on this PC
    with browser.capturing() as pages:
        open_url("example.com")
        open_web_search("cheap flights")
        open_url("example.com")                                       # same page twice: handed over once
    assert opened == ["https://example.com"]                         # nothing more opened here
    assert [p["url"] for p in pages] == ["https://example.com", "https://www.google.com/search?q=cheap+flights"]
    assert browser.hand_over("https://x.example") is False             # capture ended


def test_music_pages_are_handed_over(monkeypatch):
    from jarvis.tools import music

    launched = []
    monkeypatch.setattr(music.webbrowser, "open", launched.append)
    monkeypatch.setattr(music.subprocess, "Popen", lambda *a, **k: launched.append(a))
    with browser.capturing() as pages:
        music.open_music("https://music.youtube.com/watch?v=x", profile="someone@example.com")
    assert launched == [] and pages == [{"url": "https://music.youtube.com/watch?v=x"}]


def test_remote_jarvis_opens_only_web_addresses_here(monkeypatch):
    opened = []
    monkeypatch.setattr(webbrowser, "open", opened.append)
    got = rjm.RemoteJarvis.open_pages([{"url": "https://example.com/a"}, {"url": "file:///C:/Windows/notepad.exe"},
                                       {"url": "javascript:alert(1)"}, "nonsense", {"url": "http://intranet.lan/x"}])
    assert got == opened == ["https://example.com/a", "http://intranet.lan/x"]


def test_remote_jarvis_asks_for_pages_and_opens_them(monkeypatch):
    sent, opened = [], []
    monkeypatch.setattr(webbrowser, "open", opened.append)

    class R:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"reply": "Opened example.com.", "open": [{"url": "https://example.com"}]}

    monkeypatch.setattr(rjm.httpx, "request", lambda m, u, json=None, timeout=None, headers=None: sent.append(json) or R())
    rj = rjm.RemoteJarvis({"enabled": True, "url": "http://192.168.1.20:8765", "key": "k" * 40})
    assert rj.ask("open example.com") == "Opened example.com."
    assert sent[0]["open_here"] is True and opened == ["https://example.com"]
