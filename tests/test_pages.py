"""Custom pages (SETTINGS > PAGES): definitions, secrets, date tokens, panel shaping and the read-only sources.
No network: sources are fakes, and the MCP/web sources are checked without calling out."""

import json
from datetime import datetime

import pytest

from jarvis import page_sources, pages


@pytest.fixture(autouse=True)
def _store(tmp_path, monkeypatch):
    monkeypatch.setattr(page_sources, "PAGES_DIR", tmp_path)
    monkeypatch.setattr(pages, "_cache", {})
    monkeypatch.setattr(pages, "_sources", {})
    monkeypatch.setattr(pages, "_signin", {})
    return tmp_path


CONN = {"api": {"type": "web", "name": "Example API", "url": "https://api.example.com/v1", "auth": "bearer"}}


def page(**panel):
    return {"id": "ops", "title": "ops", "refresh_min": 2,
            "panels": [{"id": "p1", "title": "Sign-ins", "connection": "api", "call": {"path": "/users"},
                        "rows": "users", "columns": [{"path": "name", "label": "NAME"}], **panel}]}


ANSWER = {"count": 3, "server": {"version": "2.1", "up": True},
          "users": [{"name": "Alex", "org": {"name": "Springfield"}, "seen": "2026-12-05T15:00:00Z", "n": 4, "secret": "x"},
                    {"name": "Sam", "org": {"name": "Shelbyville"}, "seen": "2026-12-06T09:00:00Z", "n": 9, "secret": "y"},
                    {"name": "Kim", "org": {"name": "Riverton"}, "seen": None, "n": 1, "secret": "z"}]}


class FakeSource:
    kind = "web"

    def __init__(self, answer=ANSWER, fail=None):
        self.answer, self.fail, self.calls = answer, fail, []

    def signed_in(self):
        return True

    def fetch(self, call):
        self.calls.append(call)
        if self.fail:
            raise RuntimeError(self.fail)
        return self.answer


# ---------------------------------------------------------------- definitions and secrets
def test_validate_cleans_and_refuses():
    clean = pages.validate({"connections": CONN, "pages": [page(type="weird", limit=99999, junk=1)]})
    p = clean["pages"][-1]
    assert p["title"] == "OPS" and p["refresh_min"] == pages.MIN_REFRESH        # at least 5 minutes
    x = p["panels"][0]
    assert x["type"] == "table" and x["limit"] == pages.MAX_ROWS and "junk" not in x
    assert x["columns"] == [{"path": "name", "label": "NAME", "format": "text"}]
    with pytest.raises(ValueError, match="http"):
        pages.validate({"connections": {"bad": {"type": "web", "url": "file:///etc"}}, "pages": []})
    with pytest.raises(ValueError, match="connection"):
        pages.validate({"connections": CONN, "pages": [page(connection="nope")]})
    with pytest.raises(ValueError, match="mcp or web"):
        pages.validate({"connections": {"x": {"type": "ftp", "url": "https://a"}}, "pages": []})
    assert pages.validate({"connections": {"m": {"type": "mcp", "url": "https://a", "auth": "header"}}, "pages": []}
                          )["connections"]["m"]["auth"] == "none"                # not an MCP sign-in type


def test_secrets_kept_apart_and_never_sent_to_the_hud(_store):
    pages.save({"connections": CONN, "pages": [page()]}, {"api": {"token": "s3cret"}})
    assert "s3cret" not in (_store / "pages.json").read_text()
    assert json.loads((_store / "secrets.json").read_text()) == {"api": {"token": "s3cret"}}
    hud = pages.for_hud()
    assert "s3cret" not in json.dumps(hud) and hud["connections"]["api"]["secrets_set"] == {"token": True, "password": False}
    pages.save(pages.load(), {"api": {"token": ""}})                              # blank keeps it
    assert pages.secrets()["api"]["token"] == "s3cret"
    pages.save(pages.load(), {"api": {"token": None}})                            # None clears it
    assert "api" not in pages.secrets()
    pages.save({"connections": CONN, "pages": []}, {"api": {"token": "t"}, "gone": {"token": "u"}})
    assert set(pages.secrets()) == {"api"}                                        # no secrets for unknown connections


# ---------------------------------------------------------------- tokens and paths
def test_date_tokens_move_with_the_day():
    now = datetime(2026, 12, 6, 0, 30).astimezone()
    out = pages.fill({"since": "{midnight_yesterday}", "q": ["{date}", "x {days_ago:7} y"], "n": 3, "h": "{hours_ago:1}"}, now)
    back = lambda s: datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=__import__("datetime").timezone.utc).astimezone()
    assert (back(out["since"]).day, back(out["since"]).hour) == (5, 0)
    assert out["q"][0] == "2026-12-06" and out["q"][1].startswith("x ") and out["n"] == 3
    assert back(out["h"]).hour == 23
    assert pages.fill("{unknown}") == "{unknown}"


def test_paths_and_shapes():
    assert pages.get(ANSWER, "users.1.org.name") == "Shelbyville" and pages.get(ANSWER, "") is ANSWER
    assert pages.get(ANSWER, "users.9.name") is None and pages.get(ANSWER, "count.x") is None
    found = pages.shapes(ANSWER)
    users = next(s for s in found if s["path"] == "users")
    assert users["count"] == 3 and "org.name" in users["fields"] and "name" in users["fields"]
    assert next(s for s in found if s.get("object"))["fields"] == ["count", "server.version", "server.up"]


# ---------------------------------------------------------------- panels
def panel(**kw):
    return pages.validate({"connections": CONN, "pages": [page(**kw)]})["pages"][-1]["panels"][0]


def test_table_keeps_only_the_chosen_fields_sorted_and_grouped():
    out = pages.shape_panel(panel(columns=[{"path": "name", "label": "NAME"}, {"path": "org.name", "label": "ORG"}],
                                  sort={"path": "seen", "desc": True}, group_by_day="seen", limit=2), ANSWER)
    assert out["total"] == 3 and [r["c"] for r in out["rows"]] == [["Sam", "Shelbyville"], ["Alex", "Springfield"]]
    assert out["rows"][0]["g"] == "2026-12-06T09:00:00Z" and out["group_by_day"]
    assert "secret" not in json.dumps(out)
    asc = pages.shape_panel(panel(sort={"path": "n"}), ANSWER)
    assert [r["c"][0] for r in asc["rows"]] == ["Kim", "Alex", "Sam"]          # numbers sort as numbers
    nulls = pages.shape_panel(panel(sort={"path": "seen"}), ANSWER)
    assert nulls["rows"][-1]["c"] == ["Kim"]                                     # missing values last


def test_tile_kv_and_bars():
    assert pages.shape_panel(panel(type="tile", value={"path": "count"}), ANSWER)["value"] == 3
    assert pages.shape_panel(panel(type="tile"), ANSWER)["value"] == 3          # no path: how many rows
    kv = pages.shape_panel(panel(type="kv", rows="server", columns=[{"path": "version", "label": "VERSION"}]), ANSWER)
    assert kv["items"] == [{"label": "VERSION", "value": "2.1", "format": "text"}]
    bars = pages.shape_panel(panel(type="bars", label_path="name", value_path="n"), ANSWER)
    assert bars["items"][1] == {"label": "Sam", "value": 9}


def test_snapshot_reads_each_panel_and_reuses_the_copy(monkeypatch):
    pages.save({"connections": CONN, "pages": [page(), {"id": "two", "title": "two", "panels": []}]})
    src = FakeSource()
    monkeypatch.setattr(page_sources, "make_source", lambda *a, **k: src)
    snap = pages.snapshot("ops")
    assert snap["panels"]["p1"]["rows"][0]["c"] == ["Alex"] and not snap["errors"]
    assert snap["layout"][0]["title"] == "Sign-ins" and snap["refresh_min"] == 5
    pages.snapshot("ops")
    assert len(src.calls) == 1                                                   # younger than the refresh: reused
    assert [p["id"] for p in pages.page_list()] == ["home", "ops"]              # a page with no panels has no tab
    assert pages.calls_per_day() == {"api": 288}
    with pytest.raises(KeyError):
        pages.snapshot("nope")


def test_one_failing_panel_shows_its_error(monkeypatch):
    two = page()
    two["panels"].append({**two["panels"][0], "id": "p2", "connection": "bad"})
    conns = {**CONN, "bad": {"type": "web", "url": "https://down.example.com"}}
    pages.save({"connections": conns, "pages": [two]})
    monkeypatch.setattr(page_sources, "make_source",
                        lambda cid, *a, **k: FakeSource(fail="HTTP 500") if cid == "bad" else FakeSource())
    snap = pages.snapshot("ops", fresh=True)
    assert snap["panels"]["p1"]["rows"] and "HTTP 500" in snap["errors"]["p2"]


def test_try_call_shows_the_answer_the_lists_and_the_preview(monkeypatch):
    pages.save({"connections": CONN, "pages": []})
    src = FakeSource()
    monkeypatch.setattr(page_sources, "make_source", lambda *a, **k: src)
    out = pages.try_call("api", {"path": "/users", "query": {"since": "{date}"}},
                         {"title": "x", "rows": "users", "columns": [{"path": "name", "label": "N"}]})
    assert "Springfield" in out["sample"] and any(s["path"] == "users" for s in out["lists"])
    assert out["panel"]["rows"][0]["c"] == ["Alex"]
    assert src.calls[0]["query"]["since"] == datetime.now().strftime("%Y-%m-%d")   # tokens filled


# ---------------------------------------------------------------- the sources stay read-only
def test_mcp_offers_and_calls_only_read_tools(_store):
    src = page_sources.MCPSource("m", {"url": "https://mcp.example.com/mcp", "auth": "bearer"}, {"token": "t"}, _store)
    src.tools = [{"name": "list_items", "annotations": {"readOnlyHint": True}, "inputSchema": {"properties": {"q": {}}}},
                 {"name": "delete_item", "annotations": {"readOnlyHint": True}},       # read-only claim, write name
                 {"name": "get_secret_thing"}]                                          # no read-only mark
    cat = src.catalog()
    assert [t["name"] for t in cat["tools"]] == ["list_items"]
    assert {s["name"] for s in cat["skipped"]} == {"delete_item", "get_secret_thing"}
    src.refresh_tools = lambda: src.tools                                        # no network
    for name in ("delete_item", "get_secret_thing", "anything"):
        with pytest.raises(PermissionError):
            src.fetch({"tool": name})
    assert src.signed_in()                                                       # bearer: nothing to sign in to
    oauth = page_sources.MCPSource("o", {"url": "https://mcp.example.com/mcp", "auth": "oauth"}, None, _store)
    assert not oauth.signed_in()


def test_web_is_get_only_with_its_sign_in_headers():
    w = page_sources.WebSource("w", {"url": "https://api.example.com/v1/", "auth": "header", "header": "X-Key"}, {"token": "k"})
    assert w.url_for({"path": "/items", "query": {"state": "open", "empty": ""}}) == "https://api.example.com/v1/items?state=open"
    assert w.headers()["X-Key"] == "k" and "Authorization" not in w.headers()
    b = page_sources.WebSource("b", {"url": "https://a.example.com", "auth": "basic", "username": "alex"}, {"password": "pw"})
    assert b.headers()["Authorization"] == "Basic YWxleDpwdw=="
    with pytest.raises(ValueError):
        page_sources.WebSource("f", {"url": "file:///etc"}).url_for({})
    assert not hasattr(w, "post") and not hasattr(w, "put")


# ---------------------------------------------------------------- HOME, a built-in page
def test_home_is_a_built_in_page_placed_named_and_shown_from_pages():
    assert pages.load()["pages"] == [{"id": "home", "builtin": True, "title": "HOME", "enabled": True}]   # nothing saved yet
    assert pages.page_list() == [{"id": "home", "title": "HOME", "builtin": True, "enabled": True}]
    pages.save({"connections": CONN, "pages": [page(), {"id": "home", "builtin": True, "title": "house", "enabled": False,
                                                        "panels": [{"id": "junk"}], "refresh_min": 1}]})
    saved = pages.load()["pages"]
    assert [p["id"] for p in saved] == ["ops", "home"]                           # moved after the custom page
    assert saved[1] == {"id": "home", "builtin": True, "title": "HOUSE", "enabled": False}   # nothing else kept
    assert pages.page_list()[1] == {"id": "home", "title": "HOUSE", "builtin": True, "enabled": False}
    pages.save({"connections": CONN, "pages": [page()]})                         # can't be removed: it comes back
    assert [p["id"] for p in pages.load()["pages"]] == ["home", "ops"]
    with pytest.raises(KeyError):
        pages.snapshot("home")                                                   # its screen is its own
    assert pages.calls_per_day() == {"api": 288}
    with pytest.raises(ValueError, match="built-in"):
        pages.validate({"connections": {}, "pages": [{"id": "garage", "builtin": True}]})


# ---------------------------------------------------------------- tools added to a server later
def test_a_tool_added_later_is_found_hourly_or_at_once_with_refresh(_store, monkeypatch):
    from types import SimpleNamespace
    src = page_sources.MCPSource("m", {"url": "https://mcp.example.com/mcp", "auth": "bearer"}, {"token": "t"}, _store)
    offered = [{"name": "list_items", "annotations": {"readOnlyHint": True}}]
    lists = []

    def relist():                                                                # no network
        lists.append(1)
        src.tools = list(offered)
        src._listed_at = page_sources.time.time()
        return src.tools

    src.refresh_tools = relist
    src.tools, src._listed_at = list(offered), page_sources.time.time()
    offered.append({"name": "report_new", "annotations": {"readOnlyHint": True}})
    with pytest.raises(PermissionError):
        src.fetch({"tool": "report_new"})                                        # listed within the hour: not yet
    assert lists == []
    src.recheck()                                                                # REFRESH on the page
    monkeypatch.setattr(src, "_session", lambda fn: fn)
    monkeypatch.setattr(src, "_run", lambda c: SimpleNamespace(content=[SimpleNamespace(text='{"ok": 1}')],
                                                               is_error=False, structured_content=None))
    assert src.fetch({"tool": "report_new"}) == {"ok": 1} and lists == [1]
    src.recheck()
    src.fetch({"tool": "report_new"})
    assert lists == [1]                                                          # listed now: nothing to fetch
    src._listed_at -= page_sources.TOOLS_RECHECK + 1
    offered.append({"name": "get_other", "annotations": {"readOnlyHint": True}})
    src.fetch({"tool": "get_other"})
    assert lists == [1, 1]                                                       # after the hour, on its own
    src.catalog(fresh=True)                                                      # LOAD TOOLS asks again
    assert lists == [1, 1, 1]


def test_page_refresh_rechecks_its_connections(monkeypatch):
    pages.save({"connections": CONN, "pages": [page()]})
    src = FakeSource()
    src.rechecked = 0
    src.recheck = lambda: setattr(src, "rechecked", src.rechecked + 1)
    monkeypatch.setattr(page_sources, "make_source", lambda *a, **k: src)
    pages.snapshot("ops", fresh=True)
    assert src.rechecked == 0                                                    # the background re-read: no
    pages._cache.clear()
    pages.snapshot("ops", fresh=True, recheck=True)
    assert src.rechecked == 1


# ---------------------------------------------------------------- widths and rows
def test_panels_take_quarter_half_or_full_width_on_numbered_rows():
    def pn(i, **kw):
        return page(**kw)["panels"][0] | {"id": f"p{i}", **kw}
    old = [pn(1), pn(2, width="half"), pn(3, width="half"), pn(4, width="quarter"), pn(5)]
    got = pages.validate({"connections": CONN, "pages": [{**page(), "panels": old}]})["pages"][-1]["panels"]
    assert [(x["width"], x["row"]) for x in got] == [("full", 1), ("half", 2), ("half", 2), ("quarter", 3), ("full", 4)]
    placed = [pn(1, width="quarter", row=2), pn(2, width="half", row=2), pn(3, width="quarter", row=2),
              pn(4, row=1), pn(5, width="weird", row=99), pn(6, type="tile", row=3)]
    got = pages.validate({"connections": CONN, "pages": [{**page(), "panels": placed}]})["pages"][-1]["panels"]
    assert [(x["width"], x.get("row")) for x in got] == [("quarter", 2), ("half", 2), ("quarter", 2), ("full", 1),
                                                        ("full", 3), ("full", None)]   # bad row: placed; a tile: none
