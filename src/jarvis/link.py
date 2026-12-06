"""LINK TO ...: this Jarvis (say, on a laptop) linked to another one works as if sitting at that PC.

With [link] in config.toml and LINK TO <name> on in the HUD:
  * the HUD's calendar, weather, home, focus and FrameworkMapper-style views show the linked Jarvis's (this
    PC's server forwards those calls: web/server.py), FILESYSTEM switches between THIS PC and the linked one,
    and SETTINGS can show the linked Jarvis's settings, read-only;
  * its announcements, reminders and new-mail notices are spoken here, and its yes/no questions asked here;
  * AUTO lets the linked Jarvis answer (its AI, everything it has); LOCAL, SERVER, CLAUDE, CHATGPT and REMOTE
    JARVIS answer with their own AI, using the linked Jarvis's tools (calendar, email, home, memory...) next to
    this PC's own (apps, files, clipboard, music stay here).
The microphone, speaker, Phone Link texts and this PC's sensors stay this PC's.

The linked Jarvis needs [remote] enabled with link = true, this PC's network in its allow list and a key for
it ([remote] key, or its own in [[remote.devices]]). Only addresses on your network or a VPN are used.
Remote Jarvis ([llm.remote_jarvis]) is a separate thing: it only borrows another Jarvis's AI.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
import threading
import time
from pathlib import Path
from urllib.parse import quote, urlparse

import httpx

from .remote_jarvis import RemoteJarvis, check_url

log = logging.getLogger(__name__)
RELAY = threading.local()          # set while saying a linked Jarvis's announcement: not passed on again
# this PC's own tools that stay this PC's even when the linked Jarvis has one by that name (its versions are
# offered as linked_<name>)
KEEP_LOCAL = {"search_files", "file_info", "show_file_map", "open_file", "system_status", "clipboard",
              "open_app", "open_url", "open_web_search", "play_music", "media_control", "now_playing",
              "change_setting", "get_settings", "where_am_i"}
HANDOVER_MAX = 200 * 1024 * 1024   # a linked file opened here: at most 200 MB
DOWNLOADS = Path(__import__("tempfile").gettempdir()) / "jarvis-linked-files"


def known_views() -> list[str]:
    """The views this PC's HUD has (the linked Jarvis sends the markup of any others it has)."""
    import re

    try:
        page = (Path(__file__).parent / "web" / "static" / "index.html").read_text(encoding="utf-8")
    except OSError:
        return []
    return sorted(set(re.findall(r'data-view="([\w-]+)"', page)))


def _controls_path() -> Path:
    from .web.hub import CONTROLS_PATH

    return CONTROLS_PATH


def saved(key: str, default=None):
    try:
        return json.loads(_controls_path().read_text(encoding="utf-8")).get(key, default)
    except (OSError, ValueError, AttributeError):
        return default


def save(key: str, value) -> None:
    p = _controls_path()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    data[key] = value
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data), encoding="utf-8")
    except OSError as e:
        log.warning("couldn't save %s: %s", key, e)


class Link:
    def __init__(self, settings: dict, publish=lambda ev: None):
        u = settings.get("url", "")
        self.urls = [s.rstrip("/") for s in (str(x).strip() for x in (u if isinstance(u, (list, tuple)) else [u])) if s]
        self.key = str(settings.get("key", ""))
        self.name_setting = str(settings.get("name", "")).strip()
        self.device = str(settings.get("device") or socket.gethostname() or "device").strip()[:40]
        self.timeout = float(settings.get("timeout", 120))
        self.publish = publish
        self.base = ""                     # the address that answered
        self.info: dict = {}               # its hello
        self.active = False                # LINK TO ... is on
        self.fs_source = "local"           # FILESYSTEM shows THIS PC ("local") or the linked one ("link")
        self.agent = None
        self._status: tuple[float, dict] | None = None
        self._events: threading.Thread | None = None
        self._stop = threading.Event()
        self._replaced: dict[str, object] = {}      # tool name -> this PC's own tool it stands in for
        self._added: set[str] = set()
        self.confirm_ids: set[str] = set()
        self.on_change = lambda: None      # online / offline changed: the session republishes the HUD settings
        self._checking = False
        self._checking_lock = threading.Lock()

    # ------------------------------------------------------------ state
    @property
    def configured(self) -> bool:
        return bool(self.urls) and len(self.key) >= 32

    @property
    def name(self) -> str:
        return self.name_setting or str(self.info.get("name") or "") or "Jarvis"

    def state(self) -> dict:
        st = self.status() if self.configured else {"status": "offline", "detail": "set url and key in [link]"}
        return {"configured": self.configured, "name": self.name, "linked": self.active,
                "online": st["status"] == "online", "detail": st["detail"], "fs": self.fs_source,
                "views": self.info.get("views", []), "settings": bool(self.info.get("settings")),
                "extra_views": [{"id": v["id"], "title": v["title"]} for v in self.info.get("extra_views", [])]}

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.key}", "X-Jarvis-Device": self.device}

    def hello(self) -> dict:
        """Find the address that answers and ask what it offers. Raises with a readable reason."""
        last = "no address set in [link] url"
        for url in self.urls:
            try:
                base = check_url(url)
                r = httpx.get(base + "/v1/link/hello", params={"device": self.device, "known": ",".join(known_views())},
                              headers=self._headers(), timeout=5)
            except ValueError as e:
                last = str(e).replace("Remote Jarvis", "[link]")
                continue
            except (httpx.ConnectError, httpx.TimeoutException):
                last = f"can't reach {urlparse(url).hostname} (is it on, with [remote] enabled?)"
                continue
            if r.status_code == 401:
                raise RuntimeError("it refused the key ([link] key must be its [remote] key or one of its "
                                   "[[remote.devices]] keys)")
            if r.status_code == 403:
                raise RuntimeError("it doesn't allow this PC (add this PC's network to its [remote] allow)")
            if r.status_code == 404:
                raise RuntimeError("it doesn't accept linked devices yet (set link = true in its [remote])")
            r.raise_for_status()
            self.base, self.info = base, r.json()
            return self.info
        raise RuntimeError(last)

    def status(self) -> dict:
        """Can it be reached? Never waits: the last answer, re-checked in the background every 15-30 s
        (on_change() is called when it changes)."""
        now = time.time()
        if not self._status or now - self._status[0] >= (15 if self.active else 30):
            self._refresh_soon()
        return self._status[1] if self._status else {"status": "checking", "detail": f"looking for {self.name}…"}

    def check_now(self) -> dict:
        try:
            info = self.hello()
            st = {"status": "online", "detail": f"{self.name_setting or info.get('name') or 'Jarvis'} at "
                                                f"{urlparse(self.base).hostname}"}
        except Exception as e:  # noqa: BLE001
            st = {"status": "offline", "detail": str(e)[:200]}
        old = self._status[1] if self._status else None
        self._status = (time.time(), st)
        if old != st:
            self.on_change()
        return st

    def _refresh_soon(self) -> None:
        with self._checking_lock:
            if self._checking:
                return
            self._checking = True

        def run():
            try:
                self.check_now()
            finally:
                self._checking = False
        threading.Thread(target=run, daemon=True, name="link-check").start()

    # ------------------------------------------------------------ switching it on and off
    def attach(self, agent) -> None:
        """The agent is ready: link again if LINK TO ... was on when this Jarvis last stopped."""
        self.agent = agent
        agent.link = self
        self.fs_source = saved("link_fs", "local") if saved("link_fs") in ("local", "link") else "local"
        if self.active:                    # LINK was switched on before the agent was ready: its tools now
            threading.Thread(target=self.apply_tools, daemon=True, name="link-tools").start()
        elif saved("linked", False) and self.configured:
            threading.Thread(target=self.set_active, args=(True, False), daemon=True, name="link-on").start()

    def set_active(self, on: bool, remember: bool = True) -> None:
        on = bool(on) and self.configured
        if remember:
            save("linked", on)
        if on == self.active:
            return
        self.active = on
        if on:
            self._stop.clear()
            self._events = threading.Thread(target=self._event_loop, daemon=True, name="link-events")
            self._events.start()
            threading.Thread(target=self.apply_tools, daemon=True, name="link-tools").start()
        else:
            self._stop.set()
            self.remove_tools()
        log.warning("link to %s %s", self.name, "on" if on else "off")

    def set_fs(self, source: str) -> None:
        if source in ("local", "link"):
            self.fs_source = source
            save("link_fs", source)

    # ------------------------------------------------------------ asking it (AUTO)
    def ask(self, text: str, on_text=None) -> str:
        if not self.base:
            self.hello()
        rj = RemoteJarvis({"url": self.base, "key": self.key, "timeout": self.timeout})
        return rj.ask(text, on_text)

    # ------------------------------------------------------------ its HUD calls (used by web/server.py)
    def api_url(self, tail: str) -> str:
        if not self.base:
            self.hello()
        return f"{self.base}/v1/link/api/{tail}"

    def answer_confirm(self, cid: str, answer: bool) -> bool:
        try:
            r = httpx.post(f"{self.base}/v1/link/confirm", json={"id": cid, "answer": bool(answer)},
                           headers=self._headers(), timeout=10)
            return bool(r.json().get("ok"))
        except Exception as e:  # noqa: BLE001
            log.warning("linked yes/no not sent: %s", e)
            return False

    # ------------------------------------------------------------ its events: spoken / shown here
    def _event_loop(self) -> None:
        delay = 3.0
        while not self._stop.is_set():
            try:
                if not self.base:
                    self.hello()
                asyncio.run(self._listen())
                delay = 3.0
            except Exception as e:  # noqa: BLE001
                log.info("link events: %s; again in %.0f s", e, delay)
                threading.Thread(target=self.check_now, daemon=True).start()
            if self._stop.wait(delay):
                return
            delay = min(delay * 2, 30.0)

    async def _listen(self) -> None:
        import aiohttp

        url = self.base.replace("http", "ws", 1) + "/v1/link/events?" + f"device={quote(self.device)}"
        async with aiohttp.ClientSession() as s, s.ws_connect(url, headers=self._headers(), heartbeat=25) as ws:
            if not (self._status and self._status[1]["status"] == "online"):
                threading.Thread(target=self.check_now, daemon=True).start()
            log.warning("link to %s: listening for its announcements", self.name)
            while not self._stop.is_set():
                try:
                    msg = await ws.receive(timeout=1.0)
                except asyncio.TimeoutError:
                    continue
                if msg.type != aiohttp.WSMsgType.TEXT:
                    if msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                        raise ConnectionError("the linked Jarvis closed the connection")
                    continue
                try:
                    self.on_event(json.loads(msg.data))
                except Exception:  # noqa: BLE001
                    log.exception("linked event not handled")

    def on_event(self, ev: dict) -> None:
        t = ev.get("type")
        if t == "announce":
            self.say(str(ev.get("text", "")))
        elif t in ("confirm", "confirm_done"):
            cid = str(ev.get("id", ""))
            if t == "confirm":
                self.confirm_ids.add(cid)
                ev = {**ev, "question": f"{self.name}: {ev.get('question', '')}"}
            else:
                self.confirm_ids.discard(cid)
            self.publish({**ev, "id": f"link:{cid}"})
        elif t in ("vips", "mail", "reminder", "traffic", "home_show", "texts"):
            self.publish(ev)

    def say(self, text: str) -> None:
        if not text:
            return
        fn = getattr(getattr(self.agent, "tools", None), "announce", None)
        RELAY.on = True
        try:
            if fn:
                fn(text)
            else:
                self.publish({"type": "notice", "text": text})
        finally:
            RELAY.on = False

    # ------------------------------------------------------------ its tools, used by this PC's AI
    def _tools_list(self) -> list[dict]:
        r = httpx.get(f"{self.base}/v1/link/tools", headers=self._headers(), timeout=10)
        r.raise_for_status()
        return list(r.json().get("tools") or [])

    def run_tool(self, name: str, args: dict) -> str:
        said = getattr(getattr(self.agent, "tools", None), "turn_text", "") or ""
        try:
            r = httpx.post(f"{self.base}/v1/link/tool", json={"name": name, "args": args, "said": said},
                           headers=self._headers(), timeout=self.timeout)
        except (httpx.ConnectError, httpx.TimeoutException) as e:
            self._refresh_soon()
            return f"NOT DONE: {self.name} can't be reached ({type(e).__name__})."
        if r.status_code >= 400:
            return f"NOT DONE: {self.name} refused it ({r.json().get('error', r.status_code)})."
        return str(r.json().get("result", ""))

    def apply_tools(self) -> None:
        """Offer the linked Jarvis's tools to this PC's AI. Its tools stand in for this PC's by the same name,
        except KEEP_LOCAL (files, apps, clipboard...), whose linked versions get the name linked_<name>."""
        from .tools import Tool

        reg = getattr(self.agent, "tools", None)
        if reg is None or not self.active:
            return
        try:
            if not self.base:
                self.hello()
            schemas = self._tools_list()
        except Exception as e:  # noqa: BLE001
            log.warning("link to %s: its tools aren't available (%s)", self.name, e)
            return
        self.remove_tools()
        for s in schemas:
            fn = s.get("function") or s
            name = str(fn.get("name", ""))
            if not name:
                continue
            local = reg.get(name)
            here = f"linked_{name}" if local is not None and name in KEEP_LOCAL else name
            desc = str(fn.get("description", ""))
            if here != name:
                desc = f"On {self.name} (the linked Jarvis's PC), not this one: {desc}"
            tool = Tool(here, desc, fn.get("parameters") or {"type": "object", "properties": {}},
                        lambda _n=name, **args: self.run_tool(_n, args))
            if here == name and local is not None:
                self._replaced[name] = local
            else:
                self._added.add(here)
            reg.register(tool)
        reg.register(Tool("open_linked_file", f"Open a file from {self.name} (the linked Jarvis's PC) here, on this "
                          "PC: it's copied over and opened with its usual program. path: the full path as that PC "
                          "shows it (from linked_search_files or the FILESYSTEM view).",
                          {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
                          lambda path="", **_: self.open_file(path)))
        self._added.add("open_linked_file")
        log.warning("link to %s: %d of its tools in use here", self.name, len(schemas))

    def remove_tools(self) -> None:
        reg = getattr(self.agent, "tools", None)
        if reg is None:
            return
        for name in list(self._added):
            reg._tools.pop(name, None)
        for name, tool in self._replaced.items():
            reg.register(tool)
        self._added.clear()
        self._replaced.clear()

    # ------------------------------------------------------------ its files, opened here
    def fetch_file(self, path: str) -> Path:
        """Copy one of the linked PC's files here (its allowed folders only, at most HANDOVER_MAX)."""
        if not self.base:
            self.hello()
        DOWNLOADS.mkdir(parents=True, exist_ok=True)
        name = Path(path.replace("\\", "/")).name or "file"
        dest = DOWNLOADS / name
        with httpx.stream("GET", f"{self.base}/v1/link/api/fs/file", params={"path": path},
                          headers=self._headers(), timeout=self.timeout) as r:
            if r.status_code == 403:
                raise PermissionError("that file isn't in a folder the linked Jarvis shares")
            if r.status_code == 404:
                raise FileNotFoundError("the linked Jarvis can't find that file")
            r.raise_for_status()
            size = 0
            with open(dest, "wb") as f:
                for chunk in r.iter_bytes(256 * 1024):
                    size += len(chunk)
                    if size > HANDOVER_MAX:
                        raise ValueError("it's over 200 MB: too big to copy over")
                    f.write(chunk)
        return dest

    def open_file(self, path: str) -> str:
        try:
            dest = self.fetch_file(path)
        except Exception as e:  # noqa: BLE001
            return f"NOT DONE: {e}"
        from . import platforms as osx
        from .platforms.common import is_runnable

        try:
            if is_runnable(str(dest)):     # a program or script is shown, never run
                osx.reveal(str(dest))
                return f"Copied {dest.name} here (from {self.name}); it's a program or script, so I've shown it " \
                       f"in {osx.FILE_MANAGER} instead of running it."
            osx.open_path(str(dest))       # its usual program
        except Exception as e:  # noqa: BLE001
            return f"Copied it here ({dest}) but couldn't open it: {e}"
        return f"Opened {dest.name} here (copied from {self.name})."


def make(cfg, publish) -> Link | None:
    settings = (getattr(cfg, "raw", {}) or {}).get("link") or {}
    if not settings or settings.get("enabled") is False:
        return None
    return Link(settings, publish)          # LINK TO ... shows in the HUD once url and key are set
