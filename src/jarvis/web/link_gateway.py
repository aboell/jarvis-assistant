"""Linked devices: another Jarvis (say, on a laptop) LINKED to this one works as if sitting at this PC.

It shows this Jarvis's views (calendar, home, files, focus, connected services such as FrameworkMapper),
speaks its announcements, answers its yes/no questions, and its AI can use this Jarvis's tools. Turned on with
[remote] link = true; the device then links with LINK TO ... in its HUD ([link] in its config.toml).

Every request has already passed the remote API's checks (an allowed network, a valid key). A linked device
may use only:
  * the HUD API calls in LINK_API: reading, home control, focus and its VIPs, file previews and downloads, and
    (with [remote] link_settings, on by default) reading the settings. Never saving settings, restarting,
    quitting, adding devices or opening things on this PC's screen;
  * this Jarvis's tools, except LOCAL_ONLY_TOOLS (the phone's texts, this PC's own screen, clipboard, apps and
    sensors: the linked device has its own);
  * with [remote] link_texts = true (off by default: they're private), the phone's texts too: the TEXT
    MESSAGES panel (GET /api/texts), read_texts, and the "texts" event when new ones arrive;
  * the event stream (LINK_EVENTS).

Endpoints (behind the remote API's key):
  GET  /v1/link/hello?device=Laptop&known=core,fs  -> {"name", "views", "extra_views", "settings", "version"}
  ANY  /v1/link/api/<path>?...                 -> this Jarvis's HUD call /api/<path> (LINK_API only)
  GET  /v1/link/static/<file>                  -> a HUD script or style sheet (for extra views)
  GET  /v1/link/events?device=Laptop           -> WebSocket of LINK_EVENTS as JSON
  POST /v1/link/confirm {"id", "answer"}       -> answer a yes/no question this Jarvis is asking
  GET  /v1/link/tools                          -> {"tools": [tool schema...]}
  POST /v1/link/tool {"name", "args"}          -> {"result"}: run one of this Jarvis's tools here
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import time
from pathlib import Path

import aiohttp
from aiohttp import web

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"
VERSION = 1
DEVICE = web.RequestKey("jarvis_device", object)   # the [[remote.devices]] name its key belongs to

# (method, path under /api/) a linked device may call
LINK_API = [
    ("GET", r"(agenda|weather|vips|hints)"),
    ("GET", r"home(/camera|/history)?"),
    ("POST", r"home/control"),
    ("GET", r"fs/(roots|preview|image|clip|pdf|doc|sheet|file|list|find)"),
    ("POST", r"fs/scan"),
    ("GET", r"fs/scan/[\w-]+"),
    ("GET", r"fm(/[\w-]+)?"),
    ("POST", r"(focus|vips)"),
    ("GET", r"map/[\w-]+\.png"),
]
SETTINGS_API = ("GET", r"config")
TEXTS_API = ("GET", r"texts")
TEXTS_TOOL = "read_texts"
# what a linked device hears and sees as it happens
LINK_EVENTS = {"announce", "confirm", "confirm_done", "vips", "mail", "reminder", "traffic", "home_show"}
# tools that act on this PC's own screen, sensors or phone: the linked device uses its own instead
LOCAL_ONLY_TOOLS = {"read_texts", "texts", "system_status", "clipboard", "open_app", "open_file", "open_url",
                    "open_web_search", "open_gmail", "show_file_map", "show_map", "media_control", "now_playing",
                    "play_music", "change_setting", "get_settings", "where_am_i", "screenshot", "lock_pc"}
# views every linked device can show from here (its HUD has them); extra views come with their own markup
BUILT_IN_VIEWS = {"chat", "core", "fs", "home", "settings", "time"}


def allowed(method: str, path: str, settings_ok: bool, texts_ok: bool = False) -> bool:
    rules = LINK_API + ([SETTINGS_API] if settings_ok else []) + ([TEXTS_API] if texts_ok else [])
    return any(method == m and re.fullmatch(p, path) for m, p in rules)


def extra_views(known: set[str]) -> list[dict]:
    """The views this Jarvis's HUD has that the linked device's doesn't (FrameworkMapper, ...): each with
    its tab label, its section's markup, its script and its styles, so the device can show it."""
    try:
        page = (STATIC / "index.html").read_text(encoding="utf-8")
        css = (STATIC / "style.css").read_text(encoding="utf-8")
    except OSError:
        return []
    out = []
    for m in re.finditer(r'<button class="tab" data-view="([\w-]+)"[^>]*>([^<]+)</button>', page):
        vid, label = m.group(1), m.group(2).strip()
        if vid in known or vid in BUILT_IN_VIEWS:
            continue
        sec = re.search(rf'(<section class="view" id="view-{re.escape(vid)}">.*?\n  </section>)', page, re.S)
        if not sec:
            continue
        script = f"{vid}.js" if (STATIC / f"{vid}.js").is_file() else None
        out.append({"id": vid, "title": label, "html": sec.group(1), "script": script, "css": styles_for(css, vid)})
    return out


def styles_for(css: str, vid: str) -> str:
    """A view's styles from style.css: every block whose heading comment (at the start of a line) names its
    script, e.g. "/* ==== FRAMEWORKMAPPER screen (fm.js) ==== */", up to the next heading comment."""
    blocks = re.split(r"(?m)^(?=/\*)", css)
    return "\n".join(b.strip() for b in blocks if re.match(rf"/\*[^\n]*\b{re.escape(vid)}\.js\b", b))


class LinkGateway:
    """The /v1/link/* routes of the remote API."""

    def __init__(self, remote, settings: dict):
        self.remote = remote                      # web.remote.RemoteServer
        self.settings_ok = settings.get("link_settings", True) is not False
        self.texts_ok = settings.get("link_texts", False) is True     # private: only when turned on
        self.devices: dict[str, dict] = {}        # device name -> {"peer", "since", "seen", "events"}
        self._lock = threading.Lock()

    def routes(self) -> list:
        return [
            web.get("/v1/link/hello", self.hello),
            web.route("*", "/v1/link/api/{tail:.+}", self.api),
            web.get("/v1/link/static/{file}", self.static),
            web.get("/v1/link/events", self.events),
            web.post("/v1/link/confirm", self.confirm),
            web.get("/v1/link/tools", self.tools_get),
            web.post("/v1/link/tool", self.tool_post),
        ]

    # ------------------------------------------------------------ who is linked (shown on this HUD)
    def _device(self, request) -> str:
        name = (request.get(DEVICE) or request.query.get("device") or request.headers.get("X-Jarvis-Device")
                or "").strip()[:40]
        return re.sub(r"[^\w .'-]", "", name) or (request.remote or "device")

    def _touch(self, request, events: int = 0) -> None:
        name, now = self._device(request), time.time()
        with self._lock:
            d = self.devices.setdefault(name, {"peer": request.remote, "since": now, "events": 0})
            changed = d.get("events", 0) == 0 and events > 0 or now - d.get("seen", 0) > 300
            d["seen"], d["peer"] = now, request.remote
            d["events"] = max(0, d.get("events", 0) + events)
        if changed:
            self._publish()

    def linked(self) -> list[str]:
        """Devices linked now: an open event stream, or a request in the last 2 minutes."""
        now = time.time()
        with self._lock:
            return sorted(n for n, d in self.devices.items() if d.get("events", 0) > 0 or now - d.get("seen", 0) < 120)

    def _publish(self) -> None:
        ctl = self.remote.ctl
        ctl.linked_devices = self.linked()
        try:
            ctl.hub.publish({"type": "settings", **ctl.settings()})
        except Exception:  # noqa: BLE001
            log.debug("linked devices: settings not published", exc_info=True)

    # ------------------------------------------------------------ endpoints
    async def hello(self, request):
        try:
            from ..persona import name as _name
        except ImportError:                         # a copy without the persona module: [assistant] name
            def _name():
                return self.remote.cfg.assistant.name
        self._touch(request)
        known = {v for v in request.query.get("known", "").split(",") if v}
        tools = getattr(getattr(self.remote.ctl, "agent", None), "tools", None)
        views = ["calendar", "weather", "fs", "focus"]
        if tools is not None and getattr(tools, "home", None) is not None:
            views.append("home")
        if self.texts_ok and tools is not None and getattr(tools, "texts", None) is not None:
            views.append("texts")
        log.warning("linked device %s says hello from %s", self._device(request), request.remote)
        return web.json_response({"name": _name(), "views": views, "settings": self.settings_ok,
                                  "extra_views": await asyncio.to_thread(extra_views, known), "version": VERSION})

    def _hud(self):
        web_server = getattr(self.remote, "web", None)
        if web_server is None:
            raise web.HTTPServiceUnavailable(text="the HUD isn't running here")
        return web_server

    async def api(self, request):
        tail = request.match_info["tail"]
        if not allowed(request.method, tail, self.settings_ok, self.texts_ok):
            log.warning("linked device %s: %s /api/%s isn't allowed", self._device(request), request.method, tail)
            return web.json_response({"error": "not available to a linked device"}, status=403)
        self._touch(request)
        hud = self._hud()
        query = [(k, v) for k, v in request.query.items() if k not in ("token", "device")]
        url = f"http://127.0.0.1:{hud.port}/api/{tail}"
        body = await request.read() if request.can_read_body else None
        headers = {"X-Jarvis-Token": hud.token, "Origin": f"http://127.0.0.1:{hud.port}"}
        if request.content_type and body:
            headers["Content-Type"] = request.content_type
        timeout = aiohttp.ClientTimeout(total=None, sock_read=120)
        session = aiohttp.ClientSession(timeout=timeout)
        try:
            r = await session.request(request.method, url, params=query, data=body, headers=headers)
        except aiohttp.ClientError as e:
            await session.close()
            return web.json_response({"error": f"the HUD didn't answer ({e})"}, status=502)
        out = web.StreamResponse(status=r.status, headers={
            k: v for k, v in r.headers.items()
            if k.lower() in ("content-type", "cache-control", "content-disposition", "x-snapshot-note")})
        try:
            await out.prepare(request)
            async for chunk in r.content.iter_chunked(64 * 1024):
                await out.write(chunk)
            await out.write_eof()
        finally:
            r.release()
            await session.close()
        return out

    async def static(self, request):
        name = request.match_info["file"]
        if not re.fullmatch(r"[\w-]+\.(js|css)", name) or not (STATIC / name).is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(STATIC / name, headers={"Cache-Control": "no-cache"})

    async def events(self, request):
        ws = web.WebSocketResponse(heartbeat=25)
        await ws.prepare(request)
        loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue(maxsize=500)

        def listener(ev: dict) -> None:            # any thread
            from ..link import RELAY

            if getattr(RELAY, "on", False):        # saying another Jarvis's announcement: not passed on again
                return
            if ev.get("type") in LINK_EVENTS or (self.texts_ok and ev.get("type") == "texts"):
                try:
                    loop.call_soon_threadsafe(q.put_nowait, dict(ev))
                except (RuntimeError, asyncio.QueueFull):
                    pass

        hub = self.remote.hub
        hub.listeners.append(listener)
        self._touch(request, events=1)
        log.warning("linked device %s is listening for events", self._device(request))
        sender = asyncio.ensure_future(self._send_events(ws, q))
        try:
            async for _ in ws:                    # nothing is expected from the device; this waits for it to go
                pass
        finally:
            sender.cancel()
            try:
                hub.listeners.remove(listener)
            except ValueError:
                pass
            self._touch(request, events=-1)
            log.warning("linked device %s stopped listening", self._device(request))
        return ws

    @staticmethod
    async def _send_events(ws, q: asyncio.Queue) -> None:
        while not ws.closed:
            ev = await q.get()
            try:
                await ws.send_str(json.dumps(ev, default=str))
            except (ConnectionError, RuntimeError):
                return

    async def confirm(self, request):
        data = await request.json()
        ok = self.remote.ctl.answer_confirm(str(data.get("id", "")), bool(data.get("answer")))
        return web.json_response({"ok": ok})

    # ------------------------------------------------------------ tools
    def _local_only(self, name: str) -> bool:
        return name in LOCAL_ONLY_TOOLS and not (self.texts_ok and name == TEXTS_TOOL)

    def _tools(self):
        agent = getattr(self.remote.ctl, "agent", None)
        if agent is None:
            raise web.HTTPServiceUnavailable(text="still starting")
        return agent.tools

    async def tools_get(self, request):
        self._touch(request)
        reg = self._tools()
        out = [t.schema() for n, t in sorted(reg._tools.items()) if not self._local_only(n)]
        return web.json_response({"tools": out})

    async def tool_post(self, request):
        data = await request.json()
        name, args = str(data.get("name", "")), data.get("args") or {}
        if self._local_only(name) or not isinstance(args, dict):
            return web.json_response({"error": "not available to a linked device"}, status=403)
        self._touch(request)
        reg = self._tools()
        if reg.get(name) is None:
            return web.json_response({"error": f"there is no tool named {name}"}, status=404)
        device = self._device(request)
        result = await asyncio.to_thread(self._run_tool, reg, name, args, device, str(data.get("said", "")))
        return web.json_response({"result": result})

    def _run_tool(self, reg, name: str, args: dict, device: str, said: str) -> str:
        """One tool call for a linked device, as if asked at this desk: a yes/no question goes to this HUD
        and the linked device (LINK_EVENTS), whichever answers first."""
        ctl = self.remote.ctl
        if not ctl.agent_lock.acquire(timeout=90):
            return "NOT DONE: busy with another request; try again in a moment."
        saved = (reg.remote, reg.confirm, reg.turn_text, reg.turn_actions)
        try:
            reg.remote, reg.confirm = False, ctl.ask_confirm
            reg.turn_text, reg.turn_actions = said or f"(asked from {device})", []
            log.warning("linked device %s runs %s", device, name)
            return reg.run(name, args)
        finally:
            reg.remote, reg.confirm, reg.turn_text, reg.turn_actions = saved
            ctl.agent_lock.release()
