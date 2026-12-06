"""Custom pages built in SETTINGS > PAGES: each page is a tab of panels filled from a connection (an MCP server or
a web API), read in the background every few minutes.

Stored in data/pages/pages.json (connections and pages) and data/pages/secrets.json (tokens, passwords, API keys:
never sent to the HUD). A panel keeps only the fields chosen for it, so nothing else the server answers is stored
or shown.

pages.json = {"connections": {id: {"type": "mcp"|"web", "name", "url", "auth", ...}},
              "pages": [{"id", "title", "refresh_min", "enabled", "panels": [panel...]}]}
panel = {"id", "title", "connection", "call": {"tool", "args"} (MCP) | {"path", "query"} (web),
         "type": "table"|"tile"|"kv"|"bars", "rows": path to the list, "columns": [{"path", "label", "format"}],
         "value": {"path", "format"} (tile), "label_path", "value_path" (bars), "group_by_day": path,
         "sort": {"path", "desc"}, "limit", "width": "full"|"half"|"quarter", "row": 1.., "place": "main"|"tiles"}

Built-in pages (HOME) sit in the same list, so their tab's name, whether it's shown and its place among the tabs
are set in PAGES too: {"id": "home", "builtin": true, "title", "enabled"}. Their screens and settings are their
own (HOME's are the [home] sections of config.toml); they have no panels and can't be removed.

Strings in arguments can hold date tokens, worked out on every read: {now}, {today} (local midnight),
{midnight_yesterday}, {date} (YYYY-MM-DD), {days_ago:N}, {hours_ago:N}.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timedelta, timezone

from . import page_sources

log = logging.getLogger(__name__)
MIN_REFRESH = 5
DEFAULT_REFRESH = 15
MAX_ROWS = 500
SAMPLE_CHARS = 60_000
TYPES = ("table", "tile", "kv", "bars")
FORMATS = ("text", "number", "money", "percent", "date", "datetime", "time", "ago", "chip", "flag", "bytes")
CONN_TYPES = {"mcp": ("none", "bearer", "oauth"), "web": ("none", "bearer", "header", "basic")}
SECRET_KEYS = ("token", "password")
ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
SPAN = {"full": 4, "half": 2, "quarter": 1}   # a row is four quarters wide
MAX_ROW = 50
BUILTIN = {"home": "HOME"}          # built-in tabs that PAGES places, names and shows or hides

_lock = threading.Lock()
_cache: dict = {}                  # page id -> snapshot
_sources: dict = {}                # connection id -> (conf json, source)
_signin: dict = {}                 # connection id -> {"state": "running"|"done"|"failed", "message", "at"}


def store_dir():
    return page_sources.PAGES_DIR


# ---------------------------------------------------------------- storage
def _read(name: str) -> dict:
    try:
        return json.loads((store_dir() / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write(name: str, data: dict) -> None:
    d = store_dir()
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / (name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    tmp.replace(d / name)


def _with_builtins(pages_: list) -> list:
    """Every built-in page is in the list (first, the way the tabs were, until it's moved)."""
    have = {p.get("id") for p in pages_ if p.get("builtin")}
    missing = [{"id": b, "builtin": True, "title": t, "enabled": True} for b, t in BUILTIN.items() if b not in have]
    return missing + pages_


def load() -> dict:
    data = _read("pages.json")
    return {"connections": data.get("connections") or {}, "pages": _with_builtins(data.get("pages") or [])}


def secrets() -> dict:
    return _read("secrets.json")


def for_hud() -> dict:
    """The definitions for SETTINGS: secrets only as set / not set; whether each OAuth connection is signed in."""
    data, sec = load(), secrets()
    for cid, c in data["connections"].items():
        c["secrets_set"] = {k: bool((sec.get(cid) or {}).get(k)) for k in SECRET_KEYS}
        c["signed_in"] = c.get("auth") != "oauth" or _source(cid, c).signed_in()
        c["signin"] = _signin.get(cid)
    return data


def _clean_call(call) -> dict:
    call = call if isinstance(call, dict) else {}
    out = {}
    if call.get("tool"):
        out["tool"] = str(call["tool"])[:120]
        out["args"] = call.get("args") if isinstance(call.get("args"), dict) else {}
    if call.get("path") is not None:
        out["path"] = str(call["path"])[:500]
        q = call.get("query") if isinstance(call.get("query"), dict) else {}
        out["query"] = {str(k)[:80]: str(v)[:400] for k, v in q.items()}
    return out


def _clean_col(c) -> dict | None:
    if not isinstance(c, dict) or not isinstance(c.get("path"), str):
        return None
    fmt = c.get("format") if c.get("format") in FORMATS else "text"
    return {"path": c["path"][:200], "label": str(c.get("label") or c["path"])[:60], "format": fmt}


def validate(data: dict) -> dict:
    """The definitions as the builder sent them, checked and trimmed to what pages use. Raises ValueError."""
    if not isinstance(data, dict):
        raise ValueError("Nothing to save.")
    conns = {}
    for cid, c in (data.get("connections") or {}).items():
        if not ID.match(str(cid)):
            raise ValueError(f"Connection id {cid!r}: lowercase letters, digits, - and _ only.")
        kind = c.get("type")
        if kind not in CONN_TYPES:
            raise ValueError(f"Connection {cid}: type must be mcp or web.")
        url = str(c.get("url") or "").strip()
        if not re.match(r"^https?://", url):
            raise ValueError(f"Connection {cid}: the address must start with http:// or https://.")
        auth = c.get("auth") if c.get("auth") in CONN_TYPES[kind] else "none"
        out = {"type": kind, "name": str(c.get("name") or cid)[:60], "url": url[:500], "auth": auth}
        for k in ("scope", "header", "username"):
            if c.get(k):
                out[k] = str(c[k])[:200]
        if c.get("callback_port"):
            out["callback_port"] = int(c["callback_port"])
        conns[str(cid)] = out
    pages, seen = [], set()
    for p in data.get("pages") or []:
        pid = str(p.get("id") or "")
        if p.get("builtin") or pid in BUILTIN:
            if pid not in BUILTIN or pid in seen:
                raise ValueError(f"There's no built-in page {pid!r}.")
            seen.add(pid)
            pages.append({"id": pid, "builtin": True, "title": str(p.get("title") or BUILTIN[pid]).upper()[:30],
                          "enabled": p.get("enabled") is not False})
            continue
        if not ID.match(pid) or pid in seen:
            raise ValueError(f"Page id {pid!r} must be unique: lowercase letters, digits, - and _.")
        seen.add(pid)
        panels, pseen = [], set()
        for x in p.get("panels") or []:
            xid = str(x.get("id") or "")
            if not ID.match(xid) or xid in pseen:
                raise ValueError(f"Page {pid}: each panel needs its own id.")
            pseen.add(xid)
            if x.get("connection") not in conns:
                raise ValueError(f"Page {pid}, panel {x.get('title') or xid}: pick a connection.")
            panel = {"id": xid, "title": str(x.get("title") or "")[:80], "connection": x["connection"],
                     "call": _clean_call(x.get("call")), "type": x.get("type") if x.get("type") in TYPES else "table",
                     "rows": str(x.get("rows") or "")[:200],
                     "columns": [c for c in map(_clean_col, x.get("columns") or []) if c][:12],
                     "width": x.get("width") if x.get("width") in SPAN else "full",
                     "place": "tiles" if x.get("place") == "tiles" else "main",
                     "limit": max(1, min(MAX_ROWS, int(x.get("limit") or 50)))}
            if isinstance(x.get("value"), dict):
                panel["value"] = _clean_col({"label": "", **x["value"]})
            for k in ("label_path", "value_path", "group_by_day", "note"):
                if x.get(k):
                    panel[k] = str(x[k])[:200]
            if isinstance(x.get("sort"), dict) and x["sort"].get("path"):
                panel["sort"] = {"path": str(x["sort"]["path"])[:200], "desc": bool(x["sort"].get("desc"))}
            r = x.get("row")
            if isinstance(r, (int, float)) and not isinstance(r, bool) and 1 <= int(r) <= MAX_ROW:
                panel["row"] = int(r)
            panels.append(panel)
        place_rows(panels)
        pages.append({"id": pid, "title": str(p.get("title") or pid).upper()[:30],
                      "refresh_min": max(MIN_REFRESH, int(p.get("refresh_min") or DEFAULT_REFRESH)),
                      "enabled": p.get("enabled") is not False, "panels": panels})
    return {"connections": conns, "pages": _with_builtins(pages)}


def place_rows(panels: list) -> list:
    """Every main-area panel gets a row. One without a row (a page saved before rows) goes on the row of the panel
    before it while it fits, else on the next: the layout it had."""
    prev, fill = 0, {}
    for x in panels:
        if x.get("place") == "tiles" or x.get("type") == "tile":
            x.pop("row", None)
            continue
        span = SPAN.get(x.get("width"), 4)
        r = x.get("row")
        if not isinstance(r, int) or isinstance(r, bool) or not 1 <= r <= MAX_ROW:
            r = max(prev, 1)
            while fill.get(r, 0) + span > 4:
                r += 1
            r = min(r, MAX_ROW)
        fill[r] = fill.get(r, 0) + span
        prev = x["row"] = r
    return panels


def save(data: dict, new_secrets: dict | None = None) -> dict:
    """Save from the builder. new_secrets {cid: {"token": "..."}}: a blank value keeps the saved one, None clears it."""
    clean = validate(data)
    sec = secrets()
    for cid, vals in (new_secrets or {}).items():
        if cid not in clean["connections"] or not isinstance(vals, dict):
            continue
        for k in SECRET_KEYS:
            if k in vals and vals[k] is None:
                (sec.get(cid) or {}).pop(k, None)
            elif vals.get(k):
                sec.setdefault(cid, {})[k] = str(vals[k])
    sec = {cid: v for cid, v in sec.items() if cid in clean["connections"] and v}
    with _lock:
        _write("pages.json", clean)
        _write("secrets.json", sec)
        _cache.clear()
        _sources.clear()
    return clean


# ---------------------------------------------------------------- sources
def _source(cid: str, conf: dict | None = None):
    conf = conf if conf is not None else load()["connections"].get(cid)
    if conf is None:
        raise KeyError(f"no connection {cid!r}")
    key = json.dumps({k: v for k, v in conf.items() if k not in ("secrets_set", "signed_in", "signin")}, sort_keys=True)
    with _lock:
        hit = _sources.get(cid)
        if hit and hit[0] == key:
            return hit[1]
        src = page_sources.make_source(cid, conf, secrets().get(cid), store_dir())
        _sources[cid] = (key, src)
        return src


def catalog(cid: str, fresh: bool = False) -> dict:
    return _source(cid).catalog(fresh=fresh)


def start_sign_in(cid: str) -> dict:
    """SIGN IN: the OAuth sign-in in the browser, in the background (SETTINGS asks how it went)."""
    src = _source(cid)
    if getattr(src, "auth", None) != "oauth":
        return {"state": "done", "message": "This connection doesn't use a sign-in."}
    if (_signin.get(cid) or {}).get("state") == "running":
        return _signin[cid]

    def run():
        try:
            tools = src.sign_in()
            n = sum(1 for t in tools if page_sources.is_read_tool(t))
            _signin[cid] = {"state": "done", "message": f"Signed in. {n} read tools of {len(tools)}.", "at": time.time()}
        except Exception as e:
            log.info("pages: sign-in to %s failed: %s", cid, e)
            _signin[cid] = {"state": "failed", "message": f"{type(e).__name__}: {str(e)[:200]}", "at": time.time()}

    _signin[cid] = {"state": "running", "message": "Finish the sign-in in the browser.", "at": time.time()}
    threading.Thread(target=run, name=f"page-signin-{cid}", daemon=True).start()
    return _signin[cid]


# ---------------------------------------------------------------- tokens and paths
def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def tokens(now: datetime | None = None) -> dict:
    now = (now or datetime.now()).astimezone()
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return {"now": _iso(now), "today": _iso(midnight), "midnight_yesterday": _iso(midnight - timedelta(days=1)),
            "date": now.strftime("%Y-%m-%d")}


TOKEN = re.compile(r"\{(now|today|midnight_yesterday|date|days_ago:\d{1,3}|hours_ago:\d{1,4})\}")


def fill(value, now: datetime | None = None):
    """Date tokens in strings, anywhere in the arguments."""
    t = tokens(now)
    base = (now or datetime.now()).astimezone()

    def one(m):
        k = m.group(1)
        if k.startswith("days_ago:"):
            return _iso(base - timedelta(days=int(k[9:])))
        if k.startswith("hours_ago:"):
            return _iso(base - timedelta(hours=int(k[10:])))
        return t[k]

    if isinstance(value, str):
        return TOKEN.sub(one, value)
    if isinstance(value, dict):
        return {k: fill(v, now) for k, v in value.items()}
    if isinstance(value, list):
        return [fill(v, now) for v in value]
    return value


def get(data, path: str):
    """A dotted path into JSON: "users", "data.items.0.name"; "" is the whole answer."""
    cur = data
    for part in [p for p in (path or "").split(".") if p != ""]:
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return None
    return cur


def _leaves(obj, prefix="", depth=0, out=None) -> list[str]:
    out = [] if out is None else out
    if isinstance(obj, dict) and depth < 3:
        for k, v in obj.items():
            p = f"{prefix}.{k}" if prefix else str(k)
            if isinstance(v, dict):
                _leaves(v, p, depth + 1, out)
            elif not isinstance(v, list):
                out.append(p)
    return out


def shapes(data) -> list[dict]:
    """The lists of records in an answer (for the builder): their path, length and fields."""
    found = []

    def walk(x, path, depth):
        if depth > 4:
            return
        if isinstance(x, list):
            items = [i for i in x[:20] if isinstance(i, dict)]
            if items:
                fields = []
                for i in items:
                    for f in _leaves(i):
                        if f not in fields:
                            fields.append(f)
                found.append({"path": path, "count": len(x), "fields": fields[:60]})
                return
        if isinstance(x, dict):
            for k, v in x.items():
                walk(v, f"{path}.{k}" if path else str(k), depth + 1)

    walk(data, "", 0)
    top = _leaves(data) if isinstance(data, dict) else []
    return found + ([{"path": "", "count": None, "fields": top, "object": True}] if top else [])


# ---------------------------------------------------------------- one panel
def shape_panel(panel: dict, data) -> dict:
    """What the HUD draws, and only that: {"type", "rows" | "value" | "items"}."""
    kind = panel.get("type", "table")
    if kind == "tile":
        v = panel.get("value") or {}
        if v.get("path"):
            return {"type": "tile", "value": get(data, v["path"]), "format": v.get("format", "number")}
        rows = get(data, panel.get("rows", ""))
        return {"type": "tile", "value": len(rows) if isinstance(rows, list) else None, "format": "number"}
    if kind == "kv":
        obj = get(data, panel.get("rows", ""))
        return {"type": "kv", "items": [{"label": c["label"], "value": get(obj, c["path"]), "format": c["format"]}
                                        for c in panel.get("columns", [])]}
    rows = get(data, panel.get("rows", ""))
    rows = [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
    total = len(rows)
    if panel.get("sort"):
        s = panel["sort"]

        def key(r):
            v = get(r, s["path"])
            return (0, v, "") if isinstance(v, (int, float)) and not isinstance(v, bool) else (1, 0, str(v).lower())

        have = [r for r in rows if get(r, s["path"]) is not None]
        rows = sorted(have, key=key, reverse=bool(s.get("desc"))) + [r for r in rows if get(r, s["path"]) is None]
    rows = rows[:panel.get("limit", 50)]
    if kind == "bars":
        return {"type": "bars", "total": total,
                "items": [{"label": get(r, panel.get("label_path", "")), "value": get(r, panel.get("value_path", ""))}
                          for r in rows]}
    cols = panel.get("columns", [])
    out = []
    for r in rows:
        row = {"c": [get(r, c["path"]) for c in cols]}
        if panel.get("group_by_day"):
            row["g"] = get(r, panel["group_by_day"])
        out.append(row)
    return {"type": "table", "total": total, "columns": [{"label": c["label"], "format": c["format"]} for c in cols],
            "rows": out, "group_by_day": bool(panel.get("group_by_day"))}


def run_panel(panel: dict, conns: dict | None = None) -> dict:
    conns = conns if conns is not None else load()["connections"]
    src = _source(panel["connection"], conns.get(panel["connection"]))
    if not src.signed_in():
        raise page_sources.NeedsSignIn("Not signed in: SIGN IN in SETTINGS > PAGES.")
    return shape_panel(panel, src.fetch(fill(panel.get("call") or {})))


def try_call(cid: str, call: dict, panel: dict | None = None) -> dict:
    """TRY IT in the builder: the answer (cut short), the lists in it, and the panel as it would show."""
    src = _source(cid)
    if not src.signed_in():
        raise page_sources.NeedsSignIn("Not signed in yet: SIGN IN first.")
    data = src.fetch(fill(_clean_call(call)))
    sample = json.dumps(data, indent=1, default=str)
    out = {"sample": sample[:SAMPLE_CHARS], "cut": len(sample) > SAMPLE_CHARS, "lists": shapes(data)}
    if panel:
        try:
            out["panel"] = shape_panel(validate({"connections": {cid: load()["connections"][cid]},
                                                 "pages": [{"id": "x", "panels": [{**panel, "id": "x", "connection": cid}]}]}
                                                )["pages"][-1]["panels"][0], data)
        except (ValueError, KeyError) as e:
            out["panel_error"] = str(e)
    return out


# ---------------------------------------------------------------- a page
def page_list() -> list[dict]:
    """The tabs in order: custom pages that are on and have panels, and the built-in ones (shown or hidden)."""
    out = []
    for p in load()["pages"]:
        if p.get("builtin"):
            out.append({"id": p["id"], "title": p["title"], "builtin": True, "enabled": p.get("enabled", True)})
        elif p.get("enabled") and p.get("panels"):
            out.append({"id": p["id"], "title": p["title"], "refresh_min": p["refresh_min"]})
    return out


def snapshot(pid: str, fresh: bool = False, recheck: bool = False) -> dict:
    """Every panel of one page, read in parallel; the last copy while it's younger than the page's refresh.
    recheck (the page's REFRESH, pressed by someone) also looks again at once for tools a server didn't list before."""
    data = load()
    page = next((p for p in data["pages"] if p["id"] == pid and not p.get("builtin")), None)
    if page is None:
        raise KeyError(f"no page {pid!r}")
    max_age = page["refresh_min"] * 60
    with _lock:
        hit = _cache.get(pid)
        if hit and (time.time() - hit["at"] < (5 if fresh else max_age)):
            return hit
    if recheck:
        for cid in {x["connection"] for x in page["panels"]}:
            try:
                src = _source(cid, data["connections"].get(cid))
            except KeyError:
                continue
            if hasattr(src, "recheck"):
                src.recheck()
    panels, errors = {}, {}
    with ThreadPoolExecutor(max_workers=max(1, min(8, len(page["panels"])))) as ex:
        futs = {ex.submit(run_panel, x, data["connections"]): x["id"] for x in page["panels"]}
        done, _ = wait(futs, timeout=90)
        for f, xid in futs.items():
            try:
                if f not in done:
                    raise TimeoutError("didn't answer in time")
                panels[xid] = f.result()
            except Exception as e:
                errors[xid] = f"{type(e).__name__}: {str(e)[:200]}"
    snap = {"id": pid, "at": time.time(), "panels": panels, "errors": errors,
            "layout": [{k: x.get(k) for k in ("id", "title", "type", "width", "row", "place", "note")}
                       for x in place_rows([dict(x) for x in page["panels"]])],
            "title": page["title"], "refresh_min": page["refresh_min"]}
    with _lock:
        _cache[pid] = snap
    return snap


def calls_per_day(data: dict | None = None) -> dict:
    """How many reads a day each connection gets from the pages (shown in the builder)."""
    data = data or load()
    out: dict = {}
    for p in data["pages"]:
        if not p.get("enabled") or p.get("builtin"):
            continue
        for x in p["panels"]:
            out[x["connection"]] = out.get(x["connection"], 0) + round(24 * 60 / p["refresh_min"])
    return out


def keep_warm(stop: threading.Event | None = None, tick: float = 60) -> threading.Thread:
    """Re-read each enabled page when its copy is older than its refresh interval, so its tab opens at once."""
    stop = stop or threading.Event()

    def run():
        stop.wait(20)                                     # let Jarvis finish starting
        while not stop.is_set():
            for p in page_list():
                if p.get("builtin"):
                    continue
                with _lock:
                    hit = _cache.get(p["id"])
                if hit and time.time() - hit["at"] < p["refresh_min"] * 60 - tick / 2:
                    continue
                try:
                    snapshot(p["id"], fresh=True)
                except Exception:
                    log.warning("page %s not read", p["id"], exc_info=True)
            stop.wait(tick)

    t = threading.Thread(target=run, name="pages-warm", daemon=True)
    t.start()
    return t
