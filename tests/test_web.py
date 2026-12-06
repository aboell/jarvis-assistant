import json
import re
import socket
import time
import urllib.error
import urllib.request

from jarvis.config import load_config
from jarvis.web import fs
from jarvis.web.hub import Controller, Hub
from jarvis.web.server import WebServer


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _req(url, token=None, body=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Jarvis-Token"] = token
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers), timeout=10)
    return json.loads(r.read())


def test_server_token_settings_and_message_queue():
    hub = Hub()
    ctl = Controller(hub, voice_enabled=False)
    srv = WebServer(load_config(), hub, ctl, port=_free_port())
    srv.start()
    base = srv.url.rstrip("/")
    html = urllib.request.urlopen(base + "/", timeout=10).read().decode()
    token = re.search(r'token: "([^"]+)"', html).group(1)
    assert token == srv.token

    # no / wrong token -> 403
    for tok in (None, "nope"):
        try:
            _req(base + "/api/state", tok)
            raise AssertionError("expected 403")
        except urllib.error.HTTPError as e:
            assert e.code == 403

    assert _req(base + "/api/state", token)["settings"]["mode"] == "auto"
    s = _req(base + "/api/settings", token, {"mode": "local", "mic": True})
    assert s["mode"] == "local" and s["mic"] is False  # no voice pipeline -> mic stays off
    _req(base + "/api/message", token, {"text": "hello"})
    assert ctl.inbox.get(timeout=2) == "hello"
    srv.stop()


def test_speak_off_is_kept_across_restarts():
    from jarvis.web import hub as hub_mod

    ctl = Controller(Hub(), voice_enabled=True)
    assert ctl.speak_replies is True                    # default: on
    ctl.update({"speak": False})
    assert hub_mod.CONTROLS_PATH.exists()               # the test's tmp copy (conftest), never data/
    assert Controller(Hub(), voice_enabled=True).speak_replies is False     # after a restart: still off
    ctl.update({"speak": True})
    assert Controller(Hub(), voice_enabled=True).speak_replies is True
    assert Controller(Hub(), voice_enabled=False).speak_replies is False    # no voice pipeline at all


def test_confirm_round_trip():
    hub = Hub()
    ctl = Controller(hub, voice_enabled=False)
    import threading

    result = {}
    t = threading.Thread(target=lambda: result.setdefault("a", ctl.ask_confirm("Delete?", timeout=5)))
    t.start()
    for _ in range(50):
        if ctl._confirms:
            break
        time.sleep(0.02)
    cid = next(iter(ctl._confirms))
    assert ctl.answer_confirm(cid, True)
    t.join(3)
    assert result["a"] is True


def test_fs_allowlist(tmp_path):
    inside = tmp_path / "ok"
    inside.mkdir()
    outside = tmp_path / "secret"
    outside.mkdir()
    fs.set_allowed([str(inside)])
    assert fs.is_allowed(str(inside))
    assert fs.is_allowed(str(inside / "sub"))
    assert not fs.is_allowed(str(outside))
    assert not fs.is_allowed(str(inside) + r"\..\secret")      # no climbing out
    assert not fs.is_allowed(str(inside) + "-evil")            # prefix trick
    try:
        fs.scan(str(outside))
        raise AssertionError("expected PermissionError")
    except PermissionError:
        pass
    # a junction (Windows) or symlink (Mac) inside the allowed folder that points outside is refused
    import subprocess
    import sys
    link = inside / "link"
    if sys.platform == "win32":
        made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)],
                              capture_output=True).returncode == 0
    else:
        link.symlink_to(outside, target_is_directory=True)
        made = True
    if made:
        assert not fs.is_allowed(str(link))
    fs.set_allowed([])
    assert not fs.is_allowed(str(inside))                      # empty list = nothing


def test_fs_scan_sizes_and_truncation(tmp_path):
    (tmp_path / "big").mkdir()
    (tmp_path / "big" / "a.bin").write_bytes(b"x" * 5000)
    (tmp_path / "small").mkdir()
    for i in range(30):
        (tmp_path / "small" / f"f{i}.txt").write_bytes(b"y" * 10)
    fs.set_allowed([str(tmp_path)])
    r = fs.scan(str(tmp_path), top=5, refresh=True)
    root = r["root"]
    assert root["size"] == 5000 + 300 and root["files"] == 31
    assert root["children"][0]["name"] == "big"
    small = next(c for c in root["children"] if c["name"] == "small")
    assert len(small["children"]) == 6                     # top 5 + "smaller items"
    assert small["children"][-1]["other"] is True
    assert sum(c["size"] for c in small["children"]) == 300


def test_list_folder_for_the_smaller_items(tmp_path):
    import pytest

    from jarvis.web import fs

    root = tmp_path / "docs"
    (root / "sub").mkdir(parents=True)
    (root / "big.bin").write_bytes(b"x" * 5000)
    (root / "a.txt").write_text("hi")
    (root / "sub" / "inner.txt").write_text("hello")
    fs.set_allowed([str(root)])
    try:
        out = fs.list_folder(str(root), size_of=lambda p: 1234 if p.endswith("sub") else None)
        assert out["count"] == 3 and out["more"] == 0 and out["name"] == "docs"
        assert [(i["name"], i["dir"], i["size"]) for i in out["items"]] == [
            ("big.bin", False, 5000), ("sub", True, 1234), ("a.txt", False, 2)]
        assert all(i["mtime"] > 0 for i in out["items"])
        assert fs.list_folder(str(root))["items"][-1]["size"] is None          # not indexed: no size
        assert fs.list_folder(str(root), limit=1)["more"] == 2
        with pytest.raises(PermissionError):
            fs.list_folder(str(tmp_path))
        with pytest.raises(FileNotFoundError):
            fs.list_folder(str(root / "big.bin"))
    finally:
        fs.set_allowed([])


def test_pages_endpoints_save_list_and_refuse_other_origins():
    import urllib.error

    hub = Hub()
    ctl = Controller(hub, voice_enabled=False)
    srv = WebServer(load_config(), hub, ctl, port=_free_port())
    srv.start()
    base, tok = srv.url.rstrip("/"), srv.token
    try:
        home = {"id": "home", "title": "HOME", "builtin": True, "enabled": True}
        assert _req(base + "/api/pages", tok) == {"pages": [home]}
        data = {"connections": {"api": {"type": "web", "name": "Example", "url": "https://api.example.com", "auth": "bearer"}},
                "pages": [{"id": "ops", "title": "Ops", "refresh_min": 15, "panels": [
                    {"id": "p1", "title": "Items", "connection": "api", "call": {"path": "/items"}, "rows": "items",
                     "columns": [{"path": "name", "label": "NAME"}]}]}]}
        assert _req(base + "/api/pages/config", tok, {"data": data, "secrets": {"api": {"token": "s3cret"}}}) == {"ok": True}
        assert _req(base + "/api/pages", tok)["pages"] == [home, {"id": "ops", "title": "OPS", "refresh_min": 15}]
        got = _req(base + "/api/pages/config", tok)
        assert "s3cret" not in json.dumps(got) and got["connections"]["api"]["secrets_set"]["token"] is True
        assert got["calls_per_day"] == {"api": 96}
        bad = json.loads(json.dumps(data))
        bad["connections"]["api"]["url"] = "file:///x"
        try:
            _req(base + "/api/pages/config", tok, {"data": bad})
            raise AssertionError("expected 400")
        except urllib.error.HTTPError as e:
            assert e.code == 400 and "http" in json.loads(e.read())["error"]
        req = urllib.request.Request(base + "/api/pages/config", data=json.dumps({"data": data}).encode(),
                                     headers={"Content-Type": "application/json", "X-Jarvis-Token": tok,
                                              "Origin": "http://evil.example"})
        try:
            urllib.request.urlopen(req, timeout=10)
            raise AssertionError("expected 403")
        except urllib.error.HTTPError as e:
            assert e.code == 403
    finally:
        srv.stop()
