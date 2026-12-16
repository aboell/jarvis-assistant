"""aiohttp server for the Jarvis HUD. Binds to 127.0.0.1 only.

Security: every API call and the WebSocket must carry the per-launch token
that is embedded in the page. Other websites open in the same browser can't
read that page (same-origin policy), so they can't drive Jarvis. The WebSocket
also checks the Origin header.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import subprocess
import threading
import time
from pathlib import Path

from aiohttp import WSMsgType, web

from . import fs, preview
from .fsmap import PC, FsMap
from .hub import Controller, Hub
from ..persona import name as _name

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"


class WebServer:
    def __init__(self, cfg, hub: Hub, ctl: Controller, host: str = "127.0.0.1", port: int = 8765):
        self.cfg, self.hub, self.ctl = cfg, hub, ctl
        self.host, self.port = host, port
        self.token = secrets.token_urlsafe(24)
        # Identifies this run (not secret). An open HUD page compares it via /alive and
        # reloads itself after a restart, since the restart also changed the token.
        self.launch = secrets.token_hex(6)
        self.scan_jobs: dict[str, dict] = {}
        self._runner = None
        self._thread: threading.Thread | None = None
        self.ready = threading.Event()
        self.extra_status = {}  # filled by the session (e.g. calendar/weather helpers)
        self.status_wired = False   # set once the session has filled extra_status
        self.link = None            # LINK TO ... (link.py): the linked views' calls go to that Jarvis
        fs.set_allowed(cfg.filesystem_allowed)
        # instant maps from the file index (summed in the background)
        self.fsmap = FsMap(str(cfg.db_path.parent / "file_index.db"), fs._allowed)
        self.fsmap.start()
        self.finder = None
        try:   # let Jarvis's file tools drive the HUD's FILESYSTEM view
            from ..tools import files as file_tools

            file_tools.map_provider = self.fsmap.tree
            self.finder = file_tools.NameFinder(str(cfg.db_path.parent / "file_index.db"))   # the search box
            file_tools.view_listeners.append(lambda p: hub.publish({"type": "fs_show", "path": p}))
        except ImportError:
            pass
        try:   # maps from find_nearby / traffic_report / show_map appear in the HUD log
            from ..tools.explore import MAPS

            MAPS.listeners.append(lambda m: hub.publish({"type": "map", **m}))
        except ImportError:
            pass
        try:   # VIP list / focus mode changes and the briefing hints reach the HUD as they happen
            from ..tools import briefing, focus

            focus.LISTENERS.append(hub.publish)
            briefing.LISTENERS.append(hub.publish)
        except ImportError:
            pass
        try:   # new texts: the TEXT MESSAGES panel reloads
            from ..tools import texts

            texts.LISTENERS.append(hub.publish)
        except ImportError:
            pass
        try:   # "show home status": the HUD switches to the HOME screen
            from ..tools import home_view

            home_view.VIEW_LISTENERS.append(lambda: hub.publish({"type": "home_show"}))
        except ImportError:
            pass
        try:   # "SyncBack: Movie sync finished." when a run Jarvis started ends
            from ..tools import syncback

            syncback.LISTENERS.append(lambda text, ok: hub.publish({"type": "notice", "text": text}))
        except ImportError:
            pass

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}/"

    # ------------------------------------------------------------ lifecycle
    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True, name="web")
        self._thread.start()
        for _ in range(100):           # up to 10 s; stop waiting at once if the server thread died (port taken)
            if self.ready.wait(0.1) or not self._thread.is_alive():
                break
        try:   # read every home device in the background, so the HOME screen opens with a ready snapshot
            from ..tools import home_history, home_view

            hconf = (getattr(self.cfg, "raw", {}) or {}).get("home", {})
            if hconf.get("devices") and (hconf.get("history") or {}).get("enabled", True):
                try:   # keep what the HOME screen sees: graphs, and "how long was the TV on today"
                    home_history.start(self.cfg.assistant.home_location, self.cfg.assistant.units)
                except Exception:
                    log.warning("home history couldn't start", exc_info=True)
            home_view.keep_warm(self._home)
        except ImportError:
            pass
        try:   # custom pages (SETTINGS > PAGES): each read in the background at its own interval
            from .. import pages

            pages.keep_warm()
        except Exception:
            log.warning("custom pages couldn't start", exc_info=True)

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self.hub.loop = loop
        app = web.Application(middlewares=[self._auth, self._link_proxy])
        app.add_routes([
            web.get("/", self.index),
            web.get("/ws", self.ws),
            web.get("/alive", self.alive),
            web.get("/api/state", self.state),
            web.post("/api/settings", self.settings),
            web.post("/api/message", self.message),
            web.post("/api/talk", self.talk),
            web.post("/api/stop", self.stop_speaking),
            web.get("/api/languages", self.languages_get),
            web.post("/api/languages/sample", self.languages_sample),
            web.post("/api/presence", self.presence),
            web.post("/api/confirm", self.confirm),
            web.get("/api/telemetry", self.telemetry),
            web.get("/api/backends", self.backends),
            web.get("/api/agenda", self.agenda),
            web.get("/api/weather", self.weather),
            web.get("/api/map/{id}.png", self.map_png),
            web.get("/api/vips", self.vips_get),
            web.get("/api/texts", self.texts_get),
            web.post("/api/vips", self.vips_post),
            web.post("/api/focus", self.focus_post),
            web.get("/api/hints", self.hints),
            web.get("/api/home", self.home_get),
            web.post("/api/home/control", self.home_control),
            web.get("/api/home/camera", self.home_camera),
            web.get("/api/home/history", self.home_history),
            web.get("/api/fs/roots", self.fs_roots),
            web.post("/api/fs/scan", self.fs_scan),
            web.get("/api/fs/scan/{job}", self.fs_job),
            web.get("/api/fs/preview", self.fs_preview),
            web.get("/api/fs/list", self.fs_list),
            web.get("/api/fs/find", self.fs_find),
            web.get("/api/fs/image", self.fs_image),
            web.get("/api/fs/clip", self.fs_clip),
            web.get("/api/fs/pdf", self.fs_pdf),
            web.get("/api/fs/doc", self.fs_doc),
            web.get("/api/fs/sheet", self.fs_sheet),
            web.post("/api/fs/open", self.fs_open),
            web.get("/api/config", self.config_get),
            web.post("/api/config", self.config_post),
            web.post("/api/restart", self.restart_post),
            web.get("/api/setup", self.setup_get),
            web.post("/api/setup/probe", self.setup_probe),
            web.post("/api/setup", self.setup_post),
            web.post("/api/setup/model-info", self.setup_model_info),
            web.get("/api/llm/models", self.llm_models),
            web.post("/api/llm/grow", self.llm_grow),
            web.post("/api/quit", self.quit_post),
            web.post("/api/open_url", self.open_url_post),
            web.get("/api/fs/file", self.fs_file),
            web.get("/api/link/views", self.link_views),
            web.post("/api/link/open", self.link_open),
            web.get("/link/static/{file}", self.link_static),
            web.post("/api/home/scan", self.home_scan_post),
            web.post("/api/home/add", self.home_add_post),
            web.post("/api/home/check", self.home_check_post),
            web.post("/api/home/accounts", self.home_accounts_post),
            web.post("/api/home/nest/signin", self.nest_signin_post),
            web.get("/api/home/nest/signin", self.nest_signin_get),
            web.get("/api/pages", self.pages_list),
            web.get("/api/pages/data", self.pages_data),
            web.get("/api/pages/config", self.pages_config_get),
            web.post("/api/pages/config", self.pages_config_post),
            web.post("/api/pages/catalog", self.pages_catalog),
            web.post("/api/pages/signin", self.pages_signin),
            web.post("/api/pages/try", self.pages_try),
            web.static("/static", STATIC),
        ])
        self._runner = web.AppRunner(app, access_log=None)
        loop.run_until_complete(self._runner.setup())
        site = web.TCPSite(self._runner, self.host, self.port)
        loop.run_until_complete(site.start())
        self.ready.set()
        log.info("Web UI at %s", self.url)
        loop.run_forever()

    def stop(self) -> None:
        loop = self.hub.loop
        if loop and self._runner:
            asyncio.run_coroutine_threadsafe(self._runner.cleanup(), loop)

    # ------------------------------------------------------------ security
    @web.middleware
    async def _auth(self, request: web.Request, handler):
        p = request.path
        if p == "/alive":
            return await handler(request)
        if p == "/" or p.startswith("/static/") or p.startswith("/link/static/"):
            resp = await handler(request)
            if p.startswith("/static/"):
                # always revalidate, so an update to the HUD's scripts/styles shows on the next reload
                resp.headers["Cache-Control"] = "no-cache"
            return resp
        tok = request.headers.get("X-Jarvis-Token") or request.query.get("token")
        if not tok or not secrets.compare_digest(tok, self.token):
            return web.json_response({"error": "forbidden"}, status=403)
        return await handler(request)

    # ------------------------------------------------------------ LINK TO ...: the linked Jarvis's views
    LINKED = re.compile(r"/api/(agenda|weather|vips|focus|fm(/[\w-]+)?|home(/control|/camera|/history)?)")

    def _linked_call(self, request) -> bool:
        lk = self.link
        if lk is None or not lk.active:
            return False
        p = request.path
        if p == "/api/texts":                # the linked Jarvis's texts, when it shares them ([remote] link_texts)
            return "texts" in (getattr(lk, "info", None) or {}).get("views", [])
        return (bool(self.LINKED.fullmatch(p)) or (p.startswith("/api/fs/") and p != "/api/fs/open" and lk.fs_source == "link")
                or (p == "/api/config" and request.method == "GET" and request.query.get("linked") == "1"))

    @web.middleware
    async def _link_proxy(self, request: web.Request, handler):
        if not self._linked_call(request):
            return await handler(request)
        return await self._forward(request, request.path[len("/api/"):])

    async def _forward(self, request, tail: str):
        """This HUD call, answered by the linked Jarvis (its /v1/link/api/...), streamed back as it comes."""
        import aiohttp

        lk = self.link
        try:
            url = await asyncio.to_thread(lk.api_url, tail)
        except Exception as e:  # noqa: BLE001
            return web.json_response({"error": f"{lk.name} can't be reached: {e}"[:300]}, status=502)
        query = [(k, v) for k, v in request.query.items() if k not in ("token", "linked")]
        body = await request.read() if request.can_read_body else None
        headers = dict(lk._headers())
        if body and request.content_type:
            headers["Content-Type"] = request.content_type
        session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_connect=8, sock_read=150))
        try:
            r = await session.request(request.method, url, params=query, data=body, headers=headers)
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            await session.close()
            lk._refresh_soon()
            return web.json_response({"error": f"{lk.name} can't be reached ({type(e).__name__})"}, status=502)
        out = web.StreamResponse(status=r.status, headers={
            k: v for k, v in r.headers.items()
            if k.lower() in ("content-type", "cache-control", "content-disposition", "x-snapshot-note")})
        out.headers["X-Jarvis-Linked"] = lk.name
        try:
            await out.prepare(request)
            async for chunk in r.content.iter_chunked(64 * 1024):
                await out.write(chunk)
            await out.write_eof()
        finally:
            r.release()
            await session.close()
        return out

    async def link_static(self, request):
        """A script or style sheet of the linked Jarvis's HUD (its extra views)."""
        lk = self.link
        name = request.match_info["file"]
        if lk is None or not lk.active or not re.fullmatch(r"[\w-]+\.(js|css)", name):
            raise web.HTTPNotFound()
        import httpx

        try:
            r = await asyncio.to_thread(lambda: httpx.get(f"{lk.base}/v1/link/static/{name}",
                                                          headers=lk._headers(), timeout=15))
        except Exception:  # noqa: BLE001
            raise web.HTTPBadGateway() from None
        if r.status_code != 200:
            raise web.HTTPNotFound()
        return web.Response(body=r.content, content_type="text/javascript" if name.endswith(".js") else "text/css",
                            headers={"Cache-Control": "no-cache"})

    async def link_views(self, request):
        """The linked Jarvis's views this HUD doesn't have (FrameworkMapper...): their tab, markup, styles."""
        lk = self.link
        if lk is None or not lk.active:
            return web.json_response({"views": []})
        if not lk.info:
            try:
                await asyncio.to_thread(lk.hello)
            except Exception as e:  # noqa: BLE001
                return web.json_response({"views": [], "error": str(e)[:200]})
        return web.json_response({"views": lk.info.get("extra_views", []), "name": lk.name})

    async def link_open(self, request):
        """OPEN HERE in FILESYSTEM (showing the linked PC): copy the file over and open it on this PC."""
        if not self._origin_ok(request):
            return web.json_response({"error": "forbidden"}, status=403)
        lk = self.link
        if lk is None or not lk.active:
            return web.json_response({"ok": False, "message": "Not linked."})
        data = await request.json()
        msg = await asyncio.to_thread(lk.open_file, str(data.get("path", "")))
        return web.json_response({"ok": not msg.startswith("NOT DONE"), "message": msg})

    async def fs_file(self, request):
        """One file as it is (a linked device copies it over to open it there): allowed folders only, 200 MB."""
        import os

        try:
            p = await asyncio.to_thread(preview._check, request.query.get("path", ""))
        except PermissionError as e:
            raise web.HTTPForbidden(text=str(e))
        except FileNotFoundError as e:
            raise web.HTTPNotFound(text=str(e))
        if os.path.getsize(p) > 200 * 1024 * 1024:
            raise web.HTTPRequestEntityTooLarge(max_size=200 * 1024 * 1024, actual_size=os.path.getsize(p))
        name = os.path.basename(p).replace('"', "")
        return web.FileResponse(p, headers={"Content-Disposition": f'attachment; filename="{name}"',
                                            "Cache-Control": "no-store"})

    def _origin_ok(self, request: web.Request) -> bool:
        origin = request.headers.get("Origin")
        return origin in (None, f"http://{self.host}:{self.port}", f"http://localhost:{self.port}")

    # ------------------------------------------------------------ pages
    async def index(self, request):
        import html as _html

        from .. import persona

        page = (STATIC / "index.html").read_text(encoding="utf-8")
        name = persona.name() if persona.NAME != "Jarvis" else (self.cfg.assistant.name or "Jarvis")
        wake = persona.WAKE
        # the page's own globals (a JS string literal), then the visible text (HTML-escaped)
        page = page.replace('"__JARVIS_NAME__"', json.dumps(name)).replace('"__JARVIS_WAKE__"', json.dumps(wake))
        try:                                   # the commands list's examples for the home brands that are set up
            from ..tools import home_brands

            cmds = home_brands.commands((getattr(self.cfg, "raw", None) or {}).get("home") or {}, name)
        except Exception:
            log.exception("home brand commands")
            cmds = []
        page = page.replace('"__JARVIS_HOME_CMDS__"', json.dumps(cmds).replace("</", "<\\/"))
        # the on-screen text in the HUD's language: the switch's language, else the main one (i18n.js)
        from .. import languages

        ctl = getattr(self, "ctl", None)
        ui_lang = (ctl.forced_language() if hasattr(ctl, "forced_language") else None) \
            or languages.enabled(self.cfg)[0].code
        page = page.replace('"__JARVIS_UI__"', json.dumps(languages.ui_text(ui_lang), ensure_ascii=False)
                            .replace("</", "<\\/"))
        page = page.replace('<html lang="en">', f'<html lang="{ui_lang}">')
        for key, value in (("__JARVIS_NAME_UP__", name.upper()), ("__JARVIS_NAME__", name),
                           ("__JARVIS_WAKE_UP__", wake.upper()), ("__JARVIS_WAKE__", wake)):
            page = page.replace(key, _html.escape(value))
        html = page.replace("__JARVIS_TOKEN__", self.token).replace("__JARVIS_LAUNCH__", self.launch)
        # stamp script/style URLs with their file's change time: a changed file is never served from cache
        html = re.sub(r'(/static/[\w./-]+\.(?:js|css))"',
                      lambda m: f'{m.group(1)}?v={int((STATIC / m.group(1)[8:]).stat().st_mtime)}"'
                      if (STATIC / m.group(1)[8:]).is_file() else m.group(0), html)
        return web.Response(text=html, content_type="text/html",
                            headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY"})

    async def alive(self, request):
        """Unauthenticated, reveals nothing but which run this is (for page auto-reload)."""
        return web.json_response({"launch": self.launch}, headers={"Cache-Control": "no-store"})

    async def ws(self, request):
        if not self._origin_ok(request):
            return web.Response(status=403)
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        self.hub.clients.add(ws)
        await ws.send_str(json.dumps({"type": "hello", "settings": self.ctl.settings(),
                                      "state": self.hub.state, "history": list(self.hub.recent),
                                      "name": self.cfg.assistant.name}, default=str))
        try:
            async for msg in ws:
                if msg.type == WSMsgType.ERROR:
                    break
        finally:
            self.hub.clients.discard(ws)
        return ws

    # ------------------------------------------------------------ API
    async def state(self, request):
        return web.json_response({"settings": self.ctl.settings(), "state": self.hub.state})

    async def settings(self, request):
        data = await request.json()
        return web.json_response(self.ctl.update(data))

    async def message(self, request):
        data = await request.json()
        text = str(data.get("text", "")).strip()[:2000]
        if not text:
            return web.json_response({"error": "empty"}, status=400)
        self.ctl.inbox.put(text)
        return web.json_response({"queued": True})

    async def talk(self, request):
        if not self.ctl.voice_enabled:
            return web.json_response({"error": "voice not running"}, status=409)
        self.ctl.mic_enabled.set()
        self.ctl.talk_requested.set()
        return web.json_response({"ok": True})

    async def stop_speaking(self, request):
        return web.json_response({"stopped": self.ctl.request_stop()})

    # ------------------------------------------------------------ SETTINGS > VOICE > LANGUAGES
    async def languages_get(self, request):
        """Every language Jarvis has a module for, with its voices (the picker's choices)."""
        from .. import languages

        cat = languages.catalog(self.cfg)
        for item in cat["languages"]:
            item["defaults"] = dict(languages.get(item["code"]).voices)
        return web.json_response(cat, headers={"Cache-Control": "no-store"})

    async def languages_sample(self, request):
        """▶ in the picker: Jarvis says the language's sample line with that voice on this PC."""
        if not self._origin_ok(request):
            return web.json_response({"error": "forbidden"}, status=403)
        body = await request.json()
        play = getattr(self.ctl, "on_sample", None)
        if play is None:
            return web.json_response({"ok": False, "error": "The voice isn't running (text mode)."}, status=409)
        try:
            said = await asyncio.to_thread(play, str(body.get("code", "")), str(body.get("voice", "")))
        except (KeyError, ValueError) as e:
            return web.json_response({"ok": False, "error": str(e).strip("'\"")}, status=400)
        except Exception as e:  # noqa: BLE001 - e.g. a voice that couldn't be loaded
            log.warning("voice sample failed: %s", e)
            return web.json_response({"ok": False, "error": f"Couldn't play it: {e}"}, status=500)
        return web.json_response({"ok": True, "said": said})

    # ------------------------------------------------------------ SETTINGS (config.toml)
    async def config_get(self, request):
        from .. import config_editor, restart

        from ..persona import named

        snap = await asyncio.to_thread(config_editor.snapshot)
        snap["can_restart"] = restart.available()
        for sec in (snap.get("schema") or {}).get("sections", []):      # the help text says the assistant's name
            sec["help"] = named(sec.get("help"))
            for f in sec.get("fields", []):
                f["help"] = named(f.get("help"))
        return web.json_response(snap, headers={"Cache-Control": "no-store"})

    async def config_post(self, request):
        """Save the SETTINGS screen ({"data": ...} or {"raw": text}) to config.toml."""
        from .. import config_editor
        from ..config import ConfigError

        if not self._origin_ok(request):
            return web.json_response({"error": "forbidden"}, status=403)
        body = await request.json()
        try:
            if isinstance(body.get("raw"), str):
                res = await asyncio.to_thread(config_editor.save, None, body["raw"])
            else:
                res = await asyncio.to_thread(config_editor.save, body.get("data") or {})
        except ConfigError as e:
            return web.json_response({"ok": False, "error": str(e)}, status=400)
        except Exception as e:  # noqa: BLE001
            log.warning("config save failed: %s", type(e).__name__)
            return web.json_response({"ok": False, "error": f"Couldn't save: {type(e).__name__}: {e}"}, status=400)
        return web.json_response(res)

    # ------------------------------------------------------------ SETUP (first run)
    async def setup_get(self, request):
        from .. import setup_wizard

        return web.json_response(await asyncio.to_thread(setup_wizard.status), headers={"Cache-Control": "no-store"})

    async def setup_probe(self, request):
        from .. import setup_wizard

        try:
            body = await request.json()
            url, model = str(body.get("url", "")), str(body.get("model", ""))
            out = await asyncio.to_thread(setup_wizard.probe, url, model)
        except Exception as e:  # noqa: BLE001
            log.exception("setup probe failed")
            out = {"error": f"The check failed ({type(e).__name__}: {e})."}
            url = model = "?"
        log.warning("setup probe %s %s -> %s", url, model or "(models)",
                    out.get("error") or f"{len(out.get('models', []))} models" + (", answered" if out.get("ok") else ""))
        return web.json_response(out)

    async def setup_model_info(self, request):
        """SETUP: details of the model picked (own network only, read-only)."""
        from .. import llm_info, setup_wizard
        from ..config import ConfigError

        body = await request.json()
        try:
            url = setup_wizard._check_url(str(body.get("url", "")))
        except ConfigError as e:
            return web.json_response({"error": str(e)})
        return web.json_response(await asyncio.to_thread(llm_info.describe, url, str(body.get("model", ""))))

    async def llm_models(self, request):
        """SETTINGS: the AI servers Jarvis is using now, and what each says about its model (read-only)."""
        from .. import llm_info
        from ..agent import backend_label

        agent = self.ctl.agent
        if agent is not None:
            backends = [(n, str(c.base_url), m) for n, c, m, _ in agent.backends]
        else:
            llm = self.cfg.llm
            backends = [("primary", llm.base_url, llm.model)]
            fb = (self.cfg.raw.get("llm", {}) or {}).get("fallback") or {}
            if fb.get("base_url"):
                backends.append(("fallback", fb["base_url"], fb.get("model", "")))

        def run():
            out = []
            for name, url, model in backends:
                d = llm_info.describe(url, model)
                d.update(role=name, url=url, label=backend_label(url, self.cfg.llm.tunnel if name == "primary" else None))
                out.append(d)
            llm_info.suggest(out, {"ollama_context": self.cfg.llm.ollama_context})
            return out
        return web.json_response(await asyncio.to_thread(run))

    async def llm_grow(self, request):
        """SETTINGS: make a 16k-context copy of an Ollama model (the user confirmed it in the page)."""
        from .. import setup_wizard

        if not self._origin_ok(request):
            return web.json_response({"error": "forbidden"}, status=403)
        body = await request.json()
        try:
            new = await asyncio.to_thread(setup_wizard.ollama_with_context, str(body.get("url", "")),
                                          str(body.get("model", "")), setup_wizard.WANT_CONTEXT)
        except Exception as e:  # noqa: BLE001
            return web.json_response({"error": f"Couldn't make the copy: {e}"[:300]})
        return web.json_response({"model": new})

    @staticmethod
    def _home_saved() -> dict:
        """[home] as saved in config.toml now (devices added since the start count too)."""
        import tomllib

        from .. import config_editor

        text, _ = config_editor._current_text()
        return (tomllib.loads(text) if text else {}).get("home") or {}

    async def home_scan_post(self, request):
        """+ ADD DEVICES: {} = listen for devices on this network; {"range": "192.168.20.0/24"} = check an
        address range; {"host": "192.168.20.40"} = one address. Read-only; plus the cloud accounts' state."""
        from .. import home_scan

        body = await request.json() if request.can_read_body else {}
        home = await asyncio.to_thread(self._home_saved)
        configured = home.get("devices") or []

        def run():
            if body.get("host"):
                return home_scan._merge(home_scan.probe(str(body["host"]).strip()), configured)
            if body.get("range"):
                return home_scan._merge(home_scan.scan_range(str(body["range"])), configured)
            return home_scan.scan(configured)
        try:
            found = await asyncio.to_thread(run)
        except ValueError as e:
            return web.json_response({"error": str(e)})
        except Exception as e:  # noqa: BLE001
            log.exception("home scan failed")
            return web.json_response({"error": f"The scan failed ({type(e).__name__}: {e})."[:300]})
        log.warning("home scan %s: %d found, %d addable", body.get("range") or body.get("host") or "(network)",
                    len(found), sum(1 for f in found if f["supported"] and not f.get("configured")))
        out = {"found": found, "accounts": home_scan.accounts(home), "kinds": home_scan.SUPPORTED,
               "networks": await asyncio.to_thread(home_scan.local_networks)}
        if not body.get("range") and not body.get("host") and not found:     # a network scan heard nothing: why?
            from ..persona import name

            out["hint"] = home_scan.empty_scan_hint(await asyncio.to_thread(home_scan.network_profiles), name())
        return web.json_response(out)

    async def home_check_post(self, request):
        """CHECK one home service with the saved settings ({"key": "lg"}): settings filled in, signed in, its
        device list. Reads only. Also the accounts list again, so + ADD DEVICES shows the new state."""
        from .. import home_scan
        from ..tools import home_brands

        if not self._origin_ok(request):
            return web.json_response({"error": "forbidden"}, status=403)
        body = await request.json() if request.can_read_body else {}
        key = str(body.get("key") or "")
        home = await asyncio.to_thread(self._home_saved)
        if home_brands.get(key) is None:                  # e.g. the FortiGate: its settings are all it needs
            acc = next((a for a in home_scan.accounts(home) if a["key"] == key), None)
            res = {"ok": bool(acc and acc["configured"]), "step": "done" if acc and acc["configured"] else "settings",
                   "message": "Its settings are filled in." if acc and acc["configured"] else
                   f"Fill in {acc['field'] if acc else 'its settings'} in [home.{key}] and SAVE."}
        else:
            try:
                res = await asyncio.wait_for(asyncio.to_thread(home_brands.check, key, home), 60)
            except asyncio.TimeoutError:
                res = {"ok": False, "step": "connect", "message": "No answer after a minute."}
            except Exception as e:  # noqa: BLE001
                log.exception("home check %s", key)
                res = {"ok": False, "step": "connect", "message": f"The check failed ({type(e).__name__}: {e})."[:300]}
        if res.get("ok"):
            res["message"] += " Restart to start using it." if key not in self._home_running() else ""
        res["accounts"] = home_scan.accounts(home)
        return web.json_response(res)

    async def nest_signin_post(self, request):
        """RE-AUTHORIZE NEST (SETTINGS > home > nest): open Google's sign-in page in this PC's browser and wait
        on localhost:8089 for its answer. Only from this PC: that's where Google sends the browser back."""
        import webbrowser

        from ..tools import nest

        if not self._origin_ok(request):
            return web.json_response({"error": "forbidden"}, status=403)
        if request.remote not in ("127.0.0.1", "::1"):
            return web.json_response({"ok": False, "error": "Re-authorize from a browser on the PC running "
                                      f"{self.cfg.assistant.name}: Google sends its answer to localhost there."})
        home = await asyncio.to_thread(self._home_saved)
        try:
            url = await asyncio.to_thread(nest.SIGNIN.begin, home.get("nest") or {}, self._nest_signed_in)
        except nest.NestError as e:
            return web.json_response({"ok": False, "error": str(e)})
        except OSError:
            return web.json_response({"ok": False, "error": "localhost:8089 is in use (is python -m "
                                      "jarvis.tools.nest auth running in a terminal?). Close it and try again."})
        opened = await asyncio.to_thread(webbrowser.open_new_tab, url)
        return web.json_response({"ok": True, "url": url, "opened": bool(opened)})

    async def nest_signin_get(self, request):
        """The sign-in in progress (or the last one), and whether the thermostat is signed in now."""
        from ..tools import home_brands, nest

        st = {k: v for k, v in nest.SIGNIN.status.items() if k != "url"}
        home = await asyncio.to_thread(self._home_saved)
        st["account"], st["problem"] = await asyncio.to_thread(home_brands.account_state, "nest", home)
        st["since"] = nest.signed_in_since()
        if st.get("ok") and "nest" not in self._home_running():
            st["message"] += " Restart to start using it."
        return web.json_response(st)

    def _nest_signed_in(self) -> None:
        """A new Nest sign-in was saved: the running thermostat uses it and reads its device list again."""
        try:
            home, _ = self._home()
        except Exception:  # noqa: BLE001
            return
        drv = (getattr(home, "drivers", None) or {}).get("nest") if home is not None else None
        if drv is None:
            return
        drv.forget()
        home._retry.pop("nest", None)
        home._loaded.pop("nest", None)

    async def home_accounts_post(self, request):
        """The cloud accounts and whether each is set up, from the saved settings (+ ADD DEVICES)."""
        from .. import home_scan

        home = await asyncio.to_thread(self._home_saved)
        return web.json_response({"accounts": home_scan.accounts(home)})

    def _home_running(self) -> set:
        """The home services this running copy has started (a service set up since needs a restart)."""
        try:
            home, _ = self._home()
        except Exception:  # noqa: BLE001
            home = None
        return set(getattr(home, "drivers", {}) or {})

    async def home_add_post(self, request):
        """+ ADD DEVICES: write the chosen devices into [[home.devices]] (the page confirmed it)."""
        from .. import home_scan, restart
        from ..config import ConfigError

        if not self._origin_ok(request):
            return web.json_response({"error": "forbidden"}, status=403)
        body = await request.json()
        try:
            res = await asyncio.to_thread(home_scan.add, list(body.get("devices") or []))
        except (ValueError, ConfigError) as e:
            return web.json_response({"ok": False, "error": str(e)}, status=400)
        res["can_restart"] = restart.available()
        return web.json_response(res)

    async def open_url_post(self, request):
        """A web address in the HUD's help text: open it in this PC's default browser, in a new tab."""
        import urllib.parse
        import webbrowser

        if not self._origin_ok(request):
            return web.json_response({"error": "forbidden"}, status=403)
        body = await request.json() if request.can_read_body else {}
        url = str(body.get("url") or "").strip()
        p = urllib.parse.urlsplit(url)
        if p.scheme not in ("http", "https") or not p.hostname or len(url) > 2000 or any(c.isspace() for c in url):
            return web.json_response({"ok": False, "error": "Only http and https web addresses can be opened."})
        ok = await asyncio.to_thread(webbrowser.open_new_tab, url)
        return web.json_response({"ok": bool(ok)})

    async def quit_post(self, request):
        """QUIT: stop Jarvis completely (the page confirmed it). Exit handlers run first, so an SSH
        tunnel Jarvis opened is closed too."""
        if not self._origin_ok(request):
            return web.json_response({"error": "forbidden"}, status=403)
        import atexit
        import os

        log.warning("quit from the HUD")
        self.hub.publish({"type": "notice", "text": f"{self.cfg.assistant.name} is shutting down."})

        def bye():
            try:
                atexit._run_exitfuncs()
            finally:
                os._exit(0)
        threading.Timer(0.8, bye).start()
        return web.json_response({"ok": True})

    async def setup_post(self, request):
        from .. import restart, setup_wizard
        from ..config import ConfigError

        if not self._origin_ok(request):
            return web.json_response({"error": "forbidden"}, status=403)
        try:
            res = await asyncio.to_thread(setup_wizard.save, await request.json())
        except ConfigError as e:
            return web.json_response({"ok": False, "error": str(e)}, status=400)
        res["can_restart"] = restart.available()
        return web.json_response(res)

    # ------------------------------------------------------------ custom pages (SETTINGS > PAGES)
    async def pages_list(self, request):
        from .. import pages

        return web.json_response({"pages": await asyncio.to_thread(pages.page_list)},
                                 headers={"Cache-Control": "no-store"})

    async def pages_data(self, request):
        from .. import pages

        try:
            snap = await asyncio.to_thread(pages.snapshot, request.query.get("id", ""), request.query.get("fresh") == "1",
                                           request.query.get("recheck") == "1")
        except KeyError:
            return web.json_response({"error": "no such page"}, status=404)
        return web.json_response(snap, headers={"Cache-Control": "no-store"})

    async def pages_config_get(self, request):
        from .. import pages

        data = await asyncio.to_thread(pages.for_hud)
        data["calls_per_day"] = pages.calls_per_day(data)
        return web.json_response(data, headers={"Cache-Control": "no-store"})

    async def pages_config_post(self, request):
        from .. import pages

        if not self._origin_ok(request):
            return web.json_response({"error": "forbidden"}, status=403)
        body = await request.json()
        try:
            await asyncio.to_thread(pages.save, body.get("data") or {}, body.get("secrets") or {})
        except (ValueError, TypeError) as e:
            return web.json_response({"ok": False, "error": str(e)}, status=400)
        self.hub.publish({"type": "pages"})
        return web.json_response({"ok": True})

    async def _pages_call(self, request, fn):
        if not self._origin_ok(request):
            return web.json_response({"error": "forbidden"}, status=403)
        body = await request.json()
        try:
            return web.json_response(await asyncio.to_thread(fn, body))
        except Exception as e:  # noqa: BLE001 - shown in the builder
            log.info("pages builder: %s: %s", type(e).__name__, e)
            return web.json_response({"error": f"{type(e).__name__}: {str(e)[:300]}"}, status=400)

    async def pages_catalog(self, request):
        from .. import pages

        # LOAD TOOLS is a click: ask the server again, so tools added since show up
        return await self._pages_call(request, lambda b: pages.catalog(str(b.get("connection", "")), fresh=True))

    async def pages_signin(self, request):
        from .. import pages

        return await self._pages_call(request, lambda b: pages.start_sign_in(str(b.get("connection", ""))))

    async def pages_try(self, request):
        from .. import pages

        return await self._pages_call(request, lambda b: pages.try_call(str(b.get("connection", "")), b.get("call") or {},
                                                                        b.get("panel")))

    async def restart_post(self, request):
        from .. import restart

        if not self._origin_ok(request):
            return web.json_response({"error": "forbidden"}, status=403)
        try:
            restart.restart()
        except Exception as e:  # noqa: BLE001
            return web.json_response({"ok": False, "error": str(e)}, status=400)
        return web.json_response({"ok": True})

    async def presence(self, request):
        """The HUD page says whether it's the window in front (the mini window shows when it isn't)."""
        data = await request.json()
        self.ctl.set_presence(bool(data.get("focused")))
        return web.json_response({"ok": True})

    async def confirm(self, request):
        data = await request.json()
        ok = self.ctl.answer_confirm(str(data.get("id", "")), bool(data.get("answer")))
        return web.json_response({"ok": ok})

    async def telemetry(self, request):
        from ..tools.system import system_status

        data = await asyncio.to_thread(system_status)
        data["mic_level"] = round(self.ctl.mic_level, 3)
        return web.json_response(data)

    async def backends(self, request):
        agent = self.ctl.agent
        if agent is None:
            return web.json_response([])
        return web.json_response(await asyncio.to_thread(agent.backend_status))

    def _started(self) -> bool:
        return self.status_wired

    async def agenda(self, request):
        fn = self.extra_status.get("calendar")
        if not fn:
            # the page often connects before Jarvis has finished starting: tell it to ask again
            if not self._started():
                return web.json_response({"text": "Loading calendars…", "pending": True})
            return web.json_response({"text": "Calendars not configured."})
        try:
            text = await asyncio.to_thread(fn, 0, 2)
        except Exception as e:
            text = f"Calendar unavailable: {e}"
        try:
            nxt = await asyncio.to_thread(self._next_events)
        except Exception as e:
            log.warning("next appointment unavailable: %s", e)
            nxt = {}
        return web.json_response({"text": text, **nxt})

    def _next_events(self) -> dict:
        """The user's meeting in progress and the next one (for the collapsed agenda's countdown).
        All-day items and ones only on a colleague's calendar don't count."""
        from datetime import datetime, timedelta

        from ..tools.meeting import events_between

        sources = getattr(self._reg(), "calendar_sources", None)
        if not sources:
            return {}
        now = datetime.now().astimezone()
        evs = [e for e in events_between(sources, now - timedelta(hours=12), now + timedelta(days=4))
               if not e["all_day"] and e["end"] > now]
        pick = lambda e: e and {"subject": e["subject"], "start": e["start"].isoformat(), "end": e["end"].isoformat(),
                                "location": e.get("location"), "calendar": e.get("calendar")}
        cur = next((e for e in evs if e["start"] <= now), None)
        nxt = next((e for e in evs if e["start"] > now), None)
        return {"current": pick(cur), "next": pick(nxt)}

    async def weather(self, request):
        fn = self.extra_status.get("weather")
        if not fn:
            return web.json_response({"error": "no weather", "pending": not self._started()})
        try:
            return web.json_response(await asyncio.to_thread(fn))
        except Exception as e:
            return web.json_response({"error": str(e)})

    # ---- the HOME screen: every home device, and buttons that act on them
    def _home(self):
        reg = self._reg()
        return getattr(reg, "home", None), getattr(reg, "fortigate", None)

    def _home_device(self, name: str):
        home, _ = self._home()
        if home is None:
            return None, None
        return home, next((d for d in home.all() if d.name == name), None)

    async def home_get(self, request):
        from ..tools import home_view

        home, fg = self._home()
        if home is None:
            return web.json_response({"groups": [], "network": None, "pending": self._reg() is None})
        try:
            max_age = float(request.query.get("max_age", home_view.SERVE_SECONDS))
        except ValueError:
            max_age = home_view.SERVE_SECONDS
        snap = await asyncio.to_thread(home_view.snapshot, home, fg, request.query.get("fresh") == "1", max_age)
        return web.json_response(snap)

    async def home_control(self, request):
        """A HOME screen button (allowed actions: home_view.CONTROL_ACTIONS, shared with the car app)."""
        from ..tools import home_view

        body = await request.json()
        action = str(body.get("action", "")).lower()
        if action not in home_view.CONTROL_ACTIONS:
            return web.json_response({"error": f"{action!r} isn't available from the HUD"}, status=400)
        home, dev = self._home_device(str(body.get("name", "")))
        if dev is None:
            return web.json_response({"error": "no such device"}, status=404)
        text = await asyncio.to_thread(home.control, dev, action, str(body.get("value", "")))
        item = await asyncio.to_thread(home_view._item, home, dev)
        home_view.update_item(item)
        return web.json_response({"text": text, "item": item})

    async def home_history(self, request):
        """A card's history panel: ?name=<device> (or @network) &range=24h|7d|30d|1y."""
        from ..tools.home_history import history_payload

        return web.json_response(await asyncio.to_thread(history_payload, request.query.get("name", ""),
                                                         request.query.get("range", "24h")))

    async def home_camera(self, request):
        home, dev = self._home_device(request.query.get("name", ""))
        if dev is None or dev.kind != "camera" or not getattr(home, "ring", None):
            return web.json_response({"error": "no such camera"}, status=404)
        img, note = await asyncio.to_thread(home.ring.snapshot_bytes, dev)
        if not img:
            return web.json_response({"error": note}, status=502)
        return web.Response(body=img, content_type="image/jpeg",
                            headers={"Cache-Control": "no-store", "X-Snapshot-Note": note[:200]})

    # ---- focus mode and the VIP list (HUD panel), briefing hints
    def _reg(self):
        return self.ctl.agent.tools if self.ctl.agent is not None else None

    def _vip_state(self) -> dict:
        reg = self._reg()
        vips, focus = getattr(reg, "vips", None), getattr(reg, "focus", None)
        if vips is None:
            return {"items": [], "focus": None, "pending": reg is None}
        return {"items": vips.snapshot(), "focus": focus.state() if focus else None}

    async def texts_get(self, request):
        """The texts of the last [texts] show (24 hours unless set) for the HUD's TEXT MESSAGES panel."""
        from ..tools.texts import span_tag, span_words
        link = getattr(self._reg(), "texts", None)
        if link is None:
            return web.json_response({"available": False, "pending": self._reg() is None, "items": []})
        items = await asyncio.to_thread(link.recent)
        ok = await asyncio.to_thread(link.available)
        return web.json_response({"available": ok, "items": items, "note": "" if ok else link.note(),
                                  "span": span_words(link.show_hours), "tag": span_tag(link.show_hours)})

    async def vips_get(self, request):
        return web.json_response(self._vip_state())

    async def vips_post(self, request):
        reg = self._reg()
        vips = getattr(reg, "vips", None)
        if vips is None:
            return web.json_response({"error": f"{_name()} is still starting"}, status=503)
        data = await request.json()
        a = str(data.get("action", ""))
        try:
            vid = int(data.get("id") or 0)
        except (TypeError, ValueError):
            vid = 0
        try:
            if a == "add":
                vips.add(str(data.get("name", ""))[:120], str(data.get("email", ""))[:200])
            elif a == "remove":
                vips.remove(vid)
            elif a == "toggle":
                vips.update(vid, enabled=bool(data.get("enabled")))
            elif a in ("all_on", "all_off"):
                vips.set_all(a == "all_on")
            else:
                return web.json_response({"error": "unknown action"}, status=400)
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        return web.json_response(self._vip_state())

    async def focus_post(self, request):
        focus = getattr(self._reg(), "focus", None)
        if focus is None:
            return web.json_response({"error": f"{_name()} is still starting"}, status=503)
        data = await request.json()
        if data.get("action") == "stop":
            summary = focus.stop()
            announce = getattr(self._reg(), "announce", None)
            if summary and announce:          # said aloud (off the web thread: speaking takes a while)
                threading.Thread(target=announce, args=(summary,), daemon=True, name="focus-end").start()
            elif summary:
                self.hub.publish({"type": "notice", "text": summary})
        else:
            try:
                focus.start(float(data.get("minutes") or 60))
            except (TypeError, ValueError):
                return web.json_response({"error": "minutes must be a number"}, status=400)
        return web.json_response(self._vip_state())

    async def hints(self, request):
        b = getattr(self._reg(), "briefing", None)
        if b is None:
            return web.json_response({"type": "hints", "pending": True})
        return web.json_response(b.state.hints())

    async def fs_roots(self, request):
        return web.json_response(await asyncio.to_thread(fs.roots))

    async def fs_scan(self, request):
        data = await request.json()
        path = str(data.get("path", "")).strip()
        refresh = bool(data.get("refresh"))
        try:   # how many levels to keep below the mapped folder (deeper for the orb view's levels slider)
            depth = max(2, min(fs.MAX_DEPTH, int(data.get("depth") or 4)))
        except (TypeError, ValueError):
            depth = 4
        # answered instantly from the file index unless a fresh disk scan is asked for
        if path == PC or (not refresh and path and fs.is_allowed(path)):
            result = await asyncio.to_thread(self.fsmap.tree, path, depth)
            if result is not None:
                return web.json_response({"result": result})
            if path == PC:
                return web.json_response({"error": "The file index is still being built; try again shortly.",
                                          "pending": True}, status=503)
        if not path or not fs.is_allowed(path):
            return web.json_response(
                {"error": f"{path or '(empty)'} is outside the folders {_name()} may map. "
                          "Allowed: " + ", ".join(fs._allowed or ["none configured"])}, status=403)
        deep = bool(data.get("deep"))
        job = secrets.token_hex(6)
        info = {"status": "running", "path": path, "started": time.time(), "result": None, "error": None}
        self.scan_jobs[job] = info

        def run():
            try:
                info["result"] = fs.scan(path, keep_depth=depth, time_limit=300 if deep else 45, refresh=refresh)
                info["status"] = "done"
            except Exception as e:
                info["status"], info["error"] = "error", str(e)
            self.hub.publish({"type": "fs_scan", "job": job, "status": info["status"]})

        threading.Thread(target=run, daemon=True, name="fs-scan").start()
        return web.json_response({"job": job})

    async def map_png(self, request):
        """A map picture a tool made (tools/explore.py); <img> sends the token as ?token=."""
        from ..tools.explore import MAPS

        try:
            w, h = int(request.query.get("w", 640)), int(request.query.get("h", 400))
        except ValueError:
            w, h = 640, 400
        png = await asyncio.to_thread(MAPS.png, request.match_info["id"], w, h,
                                      request.query.get("theme", "dark") != "light")
        if png is None:
            raise web.HTTPNotFound(text="no such map")
        return web.Response(body=png, content_type="image/png", headers={"Cache-Control": "private, max-age=600"})

    # ---- file previews (allowed folders only; images and clips use ?token= since <img>/<video> can't send headers)
    async def _preview_call(self, fn, request):
        path = request.query.get("path", "")
        try:
            return await asyncio.to_thread(fn, path)
        except PermissionError as e:
            raise web.HTTPForbidden(text=str(e))
        except FileNotFoundError as e:
            raise web.HTTPNotFound(text=str(e))
        except (preview.PreviewError, subprocess.TimeoutExpired) as e:
            log.warning("preview of %s failed: %s", path, e)
            raise web.HTTPUnprocessableEntity(text=f"Couldn't make a preview: {e}")

    async def fs_list(self, request):
        """A folder's own files and folders (what a map's "N smaller items" stands for)."""
        return web.json_response(await self._preview_call(
            lambda p: fs.list_folder(p, size_of=self.fsmap.folder_size), request))

    async def fs_find(self, request):
        """Files and folders by name from the file index, close spellings too (the FILESYSTEM search box)."""
        if self.finder is None:
            return web.json_response({"items": [], "error": "File search isn't available."})
        return web.json_response(await asyncio.to_thread(self.finder.find, request.query.get("q", "")))

    async def fs_preview(self, request):
        return web.json_response(await self._preview_call(preview.describe, request))

    async def fs_image(self, request):
        f = await self._preview_call(preview.image_file, request)
        return web.FileResponse(f, headers={"Cache-Control": "private, max-age=300"})

    async def fs_clip(self, request):
        f = await self._preview_call(preview.video_clip, request)
        return web.FileResponse(f, headers={"Cache-Control": "private, max-age=300",
                                            "Content-Type": "video/mp4"})

    async def fs_pdf(self, request):
        f = await self._preview_call(preview.pdf_file, request)
        name = f.name.replace('"', "")
        return web.FileResponse(f, headers={"Cache-Control": "private, max-age=300", "Content-Type": "application/pdf",
                                            "Content-Disposition": f'inline; filename="{name}"'})

    async def fs_doc(self, request):
        return web.json_response(await self._preview_call(preview.docx_html, request))

    async def fs_sheet(self, request):
        return web.json_response(await self._preview_call(preview.sheet_data, request))

    async def fs_open(self, request):
        """Double-click / OPEN in FILESYSTEM: open the file in its usual program on this computer."""
        if not self._origin_ok(request):
            return web.json_response({"error": "forbidden"}, status=403)
        data = await request.json()
        try:
            out = await asyncio.to_thread(preview.open_default, str(data.get("path", "")))
        except (PermissionError, FileNotFoundError) as e:
            out = {"ok": False, "message": str(e)}
        return web.json_response(out)

    async def fs_job(self, request):
        info = self.scan_jobs.get(request.match_info["job"])
        if not info:
            return web.json_response({"error": "unknown job"}, status=404)
        out = {k: v for k, v in info.items() if k != "result"}
        if info["status"] == "done":
            out["result"] = info["result"]
        else:
            out["elapsed"] = round(time.time() - info["started"], 1)
        return web.json_response(out)
