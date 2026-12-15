"""Command-line entry point.

  uv run jarvis                 typed chat
  uv run jarvis --voice         push-to-talk voice mode
  uv run jarvis --wake          hands-free: say "hey jarvis"
  uv run jarvis --wake --overlay   ...with the always-on-top status orb
  uv run jarvis --calendar-login   sign in to the Microsoft 365 calendars
"""

from __future__ import annotations

import argparse
import logging
import sys

from rich.console import Console
from rich.markdown import Markdown

from . import switching
from .config import PROJECT_ROOT, ConfigError, load_config

console = Console()


def _confirm_text(question: str) -> bool:
    ans = console.input(f"[bold yellow]Confirm:[/] {question} [y/N] ").strip().lower()
    return ans in ("y", "yes")


def _show_tool(name: str, args: str, result: str) -> None:
    short = result if len(result) < 160 else result[:157] + "..."
    console.print(f"[dim]  ↳ {name}({args}) → {short}[/]")


def build(cfg, voice: bool, confirm, debug_tools: bool = True):
    from openai import OpenAI

    from .agent import Agent
    from .memory import Memory
    from .tools import build_registry

    embed_client = OpenAI(base_url=cfg.embed_base_url or cfg.llm.base_url, api_key=(cfg.llm.api_key or "local-no-key"),
                          timeout=30, max_retries=0)
    memory = Memory(cfg.db_path, embed_client, cfg.embed_model)
    from . import pronounce

    from . import persona

    persona.attach(cfg)              # "sir", a name, or neither ([assistant] user_name)
    pronounce.watch(memory)          # "Siobhan is pronounced Shivawn" notes change what the voice says
    tools = build_registry(cfg, confirm=confirm, memory=memory)
    agent = Agent(cfg, tools, voice=voice, on_tool=_show_tool if debug_tools else None)
    return agent, memory


_tunnel = None


def start_tunnel(cfg) -> None:
    """Open the SSH port-forward to the model server, if one is configured."""
    global _tunnel
    t = cfg.llm.tunnel
    if not t.get("ssh_host") or _tunnel is not None:
        return
    import atexit

    from .tunnel import SSHTunnel

    _tunnel = SSHTunnel(t["ssh_host"], int(t.get("local_port", 11435)), int(t.get("remote_port", 11434)),
                        t.get("remote_host", "127.0.0.1"))
    with console.status(f"[cyan]Opening SSH tunnel to {t['ssh_host']}...[/]"):
        ok = _tunnel.start()
    if not ok:
        console.print(f"[yellow]SSH tunnel to {t['ssh_host']} didn't come up; will keep retrying.[/]")
    atexit.register(_tunnel.stop)


def start_watch(cfg) -> None:
    """Watch the way to the model server (tunnel.LinkWatch) when it runs through a tunnel or a VPN."""
    from . import tunnel

    if tunnel.WATCH is not None or not (_tunnel is not None or (cfg.llm.vpn or {}).get("check_host")):
        return
    tunnel.WATCH = tunnel.LinkWatch(cfg.llm.base_url, _tunnel, cfg.llm.vpn)
    tunnel.WATCH.start()


def _models_at(base_url: str, api_key: str = "") -> list[str] | None:
    import httpx

    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    try:
        r = httpx.get(base_url.rstrip("/") + "/models", timeout=8, headers=headers)
        r.raise_for_status()
        return [m["id"] for m in r.json().get("data", [])]
    except Exception:
        return None


def check_server(cfg) -> bool:
    start_tunnel(cfg)
    start_watch(cfg)
    ok = False
    ids = _models_at(cfg.llm.base_url, cfg.llm.api_key)
    if ids is None:
        console.print(f"[yellow]Primary model server {cfg.llm.base_url} is unreachable.[/]")
    elif cfg.llm.model not in ids:
        console.print(f"[red]Model {cfg.llm.model!r} isn't on the primary server. It has: {', '.join(ids)}[/]")
    else:
        ok = True
    fb = cfg.llm.fallback
    if fb.get("base_url"):
        fb_ids = _models_at(fb["base_url"], fb.get("api_key") or cfg.llm.api_key)
        if fb_ids is not None and fb.get("model") in fb_ids:
            if not ok:
                console.print(f"[yellow]Using fallback model {fb['model']} until the primary is back.[/]")
            return True
        if not ok:
            console.print(f"[red]Fallback server {fb['base_url']} isn't usable either. "
                          "Start LM Studio (`lms server start`) or check the AI server.[/]")
    return ok


def run_text(cfg) -> None:
    from .memory import ReminderWatcher

    agent, memory = build(cfg, voice=False, confirm=_confirm_text)
    name = cfg.assistant.name

    def on_due(r):
        console.print(f"\n[bold magenta]⏰ Reminder:[/] {r['text']}")
        console.bell()

    watcher = ReminderWatcher(memory, on_due)
    watcher.start()

    with console.status("[cyan]Warming up the model...[/]") as status:
        agent.warm_up(progress=lambda text: status.update(f"[cyan]{text}...[/]"))
    console.print(f"[bold cyan]{name}[/] online (model: {cfg.llm.model}"
                  + (f", fallback: {cfg.llm.fallback.get('model')}" if cfg.llm.fallback.get("model") else "")
                  + "). "
                  "Type /help for commands, /quit to exit.")
    while True:
        try:
            text = console.input("[bold green]You:[/] ").strip()
        except (EOFError, KeyboardInterrupt):
            console.print()
            break
        if not text:
            continue
        if text.startswith("/"):
            cmd = text.lower()
            if cmd in ("/quit", "/exit", "/q"):
                break
            if cmd == "/reset":
                agent.reset()
                console.print("[dim]Conversation cleared (long-term memory kept).[/]")
            elif cmd == "/tools":
                console.print(", ".join(agent.tools.names()))
            else:
                console.print("/reset  clear conversation   /tools  list tools   /quit  exit")
            continue
        sw = switching.parse(text)
        if sw is not None:
            console.print(f"[bold cyan]{name}:[/] {switching.apply(sw, agent)}")
            if not sw.rest:
                continue
            text = sw.rest
        try:
            with console.status(f"[cyan]{name} is thinking...[/]"):
                reply = agent.ask(text)
        except Exception as e:
            console.print(f"[red]Error talking to the model: {e}[/]")
            continue
        console.print(f"[bold cyan]{name}:[/]", Markdown(reply or "_(no reply)_"))
    watcher.stop()


def main() -> None:
    parser = argparse.ArgumentParser(prog="jarvis", description="Local-AI desktop assistant")
    parser.add_argument("--voice", action="store_true", help="push-to-talk voice mode")
    parser.add_argument("--wake", action="store_true", help='hands-free mode with "hey jarvis" wake word')
    parser.add_argument("--overlay", action="store_true", help="show the always-on-top status orb (voice modes)")
    parser.add_argument("--web", action="store_true",
                        help="serve the HUD web interface on http://127.0.0.1:8765 (with voice + wake word)")
    parser.add_argument("--no-voice", action="store_true", help="with --web: text only, no microphone")
    parser.add_argument("--port", type=int, default=8765, help="web HUD port (default 8765)")
    parser.add_argument("--no-browser", action="store_true", help="with --web: don't open a browser tab")
    parser.add_argument("--calendar-login", nargs="?", const="", default=None, metavar="ACCOUNT",
                        help="sign in to the Microsoft 365 calendar accounts in config.toml (or just one)")
    parser.add_argument("--email-login", action="store_true",
                        help="set up sending email: Microsoft sign-in with send permission, Gmail app passwords")
    parser.add_argument("--config", help="path to a config.toml")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[logging.FileHandler(PROJECT_ROOT / "jarvis.log", encoding="utf-8")]
        + ([logging.StreamHandler()] if args.verbose else []),
    )
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    try:
        from pathlib import Path

        cfg = load_config(Path(args.config) if args.config else None)
        from .config import assert_local_llm

        assert_local_llm(cfg.llm)
    except ConfigError as e:
        console.print(f"[red]Config error:[/] {e}")
        sys.exit(2)
    from . import persona

    persona.attach(cfg)              # the name, wake phrase and form of address, before anything is shown

    if args.calendar_login is not None:
        from .tools.calendar import login_all

        login_all(cfg, args.calendar_login)
        return
    if args.email_login:
        from .tools.mail import login_all as email_login

        email_login(cfg)
        return

    if not check_server(cfg):
        claude = bool((cfg.llm.claude or {}).get("enabled"))
        if not args.web and not claude:
            sys.exit(1)
        # the HUD still starts: its SETUP / SETTINGS screens are where the AI server is set up, and Claude
        # (when enabled) can answer meanwhile
        console.print("[yellow]Starting anyway: set the AI server up in the HUD (SETTINGS > SETUP).[/]")

    if args.web:
        from .web.session import run_web

        run_web(cfg, voice=not args.no_voice, wake=True, overlay=args.overlay,
                open_browser=not args.no_browser, port=args.port)
    elif args.voice or args.wake:
        from .voice.loop import run_voice

        run_voice(cfg, wake=args.wake, overlay=args.overlay)
    else:
        run_text(cfg)
