"""Start the web HUD together with a voice session (or a text-only session)."""

from __future__ import annotations

import logging
import queue
import threading
import time
from rich.console import Console

from .appwindow import open_hud
from .appwindow import wanted as app_window_wanted
from .hub import Controller, Hub
from .server import WebServer
from ..persona import name as _name

log = logging.getLogger(__name__)
console = Console()


def _wire_status_helpers(server: WebServer, agent) -> None:
    """Give the HUD direct (non-AI) access to calendar and weather data."""
    cal = agent.tools.get("calendar_events")
    if cal:
        server.extra_status["calendar"] = cal.func
    wx = agent.tools.get("get_weather")
    if wx:
        server.extra_status["weather"] = wx.func
    server.status_wired = True      # from now on a missing helper really means "not configured"


def _text_session(cfg, ctl: Controller, hub: Hub, server: WebServer, stop: threading.Event) -> None:
    from ..cli import _show_tool, build
    from ..memory import ReminderWatcher

    from ..startup_progress import StartupProgress

    progress = StartupProgress(lambda text: hub.publish({"type": "state", "status": "thinking", "detail": text + "…"}))
    progress.step("Setting up the tools and connections")
    agent, memory = build(cfg, voice=False, confirm=ctl.ask_confirm)
    ctl.agent = agent
    agent.mode = ctl.mode
    ctl.update({})  # publish settings (e.g. whether Claude is available)
    agent.on_event = hub.publish

    def on_tool(name, args, result):
        _show_tool(name, args, result)
        hub.publish({"type": "tool", "name": name, "args": args, "result": result[:600]})

    agent.on_tool = on_tool
    _wire_status_helpers(server, agent)
    if ctl.link is not None:
        ctl.link.attach(agent)
    agent.warm_up(progress=progress.step)
    progress.done()
    def on_due(r):
        hub.publish({"type": "reminder", "text": r["text"]})
        hub.publish({"type": "announce", "kind": "reminder", "text": f"Reminder: {r['text']}"})   # linked devices

    watcher = ReminderWatcher(memory, on_due)
    watcher.start()
    from ..productivity import start_background

    notice = lambda text: hub.publish({"type": "notice", "text": text})

    def announce(text):                                  # no voice here: the HUD, and linked devices say it
        notice(text)
        hub.publish({"type": "announce", "kind": "notice", "text": text})

    start_background(agent.tools, announce, notice)
    hub.publish({"type": "notice", "text": f"{cfg.assistant.name} online (text mode)."})
    hub.publish({"type": "state", "status": "idle", "detail": "Type a message"})
    while not stop.is_set():
        try:
            text = ctl.inbox.get(timeout=0.25)
        except queue.Empty:
            continue
        hub.publish({"type": "user", "text": text, "source": "web"})
        hub.publish({"type": "state", "status": "thinking", "detail": text})
        t0 = time.perf_counter()
        try:
            with ctl.agent_lock:
                reply = agent.ask(text, on_text=lambda d: hub.publish({"type": "delta", "text": d}))
        except Exception as e:
            log.exception("agent failed")
            from ..agent import explain_llm_error

            reply = explain_llm_error(e) or f"Sorry, something went wrong: {e}"
        hub.publish({"type": "assistant", "text": reply, "backend": agent.last_backend,
                     "seconds": round(time.perf_counter() - t0, 2)})
        hub.publish({"type": "state", "status": "idle", "detail": ""})
    watcher.stop()


def _launcher() -> str:
    from .. import platforms as osx

    return osx.LAUNCHER if osx.WINDOWS else f"./{osx.LAUNCHER}"


def _jarvis_already_running(port: int) -> bool:
    """Is a Jarvis HUD already answering on this port?"""
    import urllib.request

    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/alive", timeout=1.5) as r:
            return r.status == 200
    except Exception:
        return False


def run_web(cfg, voice: bool = True, wake: bool = True, overlay: bool = False,
            open_browser: bool = True, port: int = 8765) -> None:
    if _jarvis_already_running(port):
        from .. import platforms as osx

        where = "jarvis.exe in Task Manager" if osx.WINDOWS else "Python in Activity Monitor"
        console.print(f"[red]{_name()} is already running[/] (its HUD is at http://127.0.0.1:{port}/). Close that one "
                      f"first: its window, or {where}. Two copies would both listen and answer.")
        raise SystemExit(1)
    hub = Hub()
    ctl = Controller(hub, voice_enabled=voice)
    server = WebServer(cfg, hub, ctl, port=port)
    server.start()
    if not server.ready.is_set():
        console.print(f"[red]The HUD couldn't start on port {port}[/] (another program is using it?). "
                      f"Start {_name()} with a different port, e.g. {_launcher()} --web --port {port + 1}")
        raise SystemExit(1)
    url = f"{server.url}"
    console.print(f"[bold cyan]{_name()} HUD:[/] {url}  [dim](this PC only)[/]")
    if open_browser:
        def open_if_no_page():
            # An already-open HUD page notices the restart (it checks every 1.5 s), reloads
            # and reconnects; only open a new tab if none does within a few seconds.
            deadline = time.time() + 6
            while time.time() < deadline:
                if hub.clients:
                    log.warning("HUD page already open (it reconnected); not opening a new tab")
                    return
                time.sleep(0.25)
            log.warning("no HUD page open; opening one")
            open_hud(url, app_window_wanted(cfg))
        threading.Thread(target=open_if_no_page, daemon=True, name="open-hud").start()
    stop = threading.Event()

    try:                    # LINK TO ... ([link]): this Jarvis working as if at another one's PC
        from ..link import make as make_link

        ctl.link = server.link = make_link(cfg, hub.publish)
        if ctl.link is not None:
            ctl.link.on_change = lambda: hub.publish({"type": "settings", **ctl.settings()})
    except Exception as e:  # noqa: BLE001
        log.warning("link not set up: %s", e)

    remote = cfg.raw.get("remote", {})
    if remote.get("enabled"):
        from .remote import RemoteServer

        try:
            srv = RemoteServer(cfg, ctl, hub, remote)
            srv.web = server                  # linked devices use the HUD's API through it
            srv.start()
            where = ", ".join(f"http://{h}:{srv.port}/v1/" for h in srv.hosts)
            console.print(f"[bold cyan]Remote API:[/] {where}  "
                          f"[dim](only {', '.join(remote.get('allow', []))}, key required)[/]")
        except Exception as e:
            log.error("remote API not started: %s", e)
            console.print(f"[red]Remote API not started: {e}[/]")

    if not voice:
        try:
            _text_session(cfg, ctl, hub, server, stop)
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            server.stop()
        return

    from ..voice import loop as vloop

    from .. import platforms as osx

    try:   # the small always-on-top window shown whenever the HUD page isn't in front
        if osx.MINI_WINDOW:
            from .minihud import start as start_mini

            start_mini(cfg, ctl, hub, url)
    except Exception as e:
        log.warning("mini HUD not started: %s", e)

    try:   # microphone and voice off during Zoom / Teams calls ([meetings])
        from ..meetings import start as start_meetings

        start_meetings(cfg, ctl, hub)
    except Exception as e:
        log.warning("meeting mute not started: %s", e)

    # wire status helpers once the voice session has built its agent
    def wire_when_ready():
        while not stop.is_set() and ctl.agent is None:
            time.sleep(0.2)
        if ctl.agent is not None:
            _wire_status_helpers(server, ctl.agent)
            if ctl.link is not None:
                ctl.link.attach(ctl.agent)

    threading.Thread(target=wire_when_ready, daemon=True).start()
    try:
        try:
            vloop.run_voice(cfg, wake=wake, overlay=overlay, ctl=ctl, hub=hub, stop=stop)
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception as e:
            # Voice couldn't start (a model, the microphone, ...): keep the HUD working, typing only,
            # so SETTINGS and SETUP stay reachable and the problem can be fixed from there.
            log.exception("voice failed; continuing in text mode")
            console.print(f"[red]Voice stopped: {type(e).__name__}: {e}[/]\n[yellow]The HUD keeps working, typing only.[/]")
            ctl.voice_enabled = False
            ctl.mic_enabled.clear()
            ctl.speak_replies = False
            hub.publish({"type": "notice", "text": f"Voice couldn't start ({type(e).__name__}: {str(e)[:160]}). "
                                                   "Typing still works; see jarvis.log, then restart."})
            ctl.update({})
            _text_session(cfg, ctl, hub, server, stop)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        server.stop()
