"""Optional Claude tier, using the user's Claude subscription via Claude Code.

Jarvis runs the official `claude` CLI in print mode, signed in with the
user's claude.ai account (no API key; usage counts against the plan's limits).
Jarvis's own tools are offered to Claude through a small MCP server that runs
inside Jarvis, bound to 127.0.0.1 and protected by a per-launch bearer token,
so tool calls execute here with the usual confirmations and UI events.

This tier is opt-in: Jarvis never requires it.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

from .config import PROJECT_ROOT
from .persona import name as _name

log = logging.getLogger(__name__)
WORK_DIR = PROJECT_ROOT / "data" / "claude-cwd"   # neutral cwd: no project CLAUDE.md
# Never let Claude Code fall back to API-key billing: strip these from its env.
_STRIP_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL")


# ---------------------------------------------------------------- MCP tool bridge
class ToolBridge:
    """Serves a ToolRegistry as an MCP server (streamable HTTP) on 127.0.0.1."""

    def __init__(self, tools, on_tool: Callable[[str, str, str], None] | None = None):
        self.tools = tools
        self.on_tool = on_tool
        self.token = secrets.token_urlsafe(24)
        self.port = 0
        self._server = None
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/mcp"

    def start(self, timeout: float = 15.0) -> None:
        if self._thread and self._thread.is_alive():
            return
        import anyio
        import uvicorn
        from mcp import types
        from mcp.server.lowlevel import Server

        tools = self.tools

        async def list_tools(ctx, params):
            return types.ListToolsResult(tools=[
                types.Tool(name=t["function"]["name"], description=t["function"]["description"],
                           input_schema=t["function"]["parameters"])
                for t in tools.schemas()
            ])

        async def call_tool(ctx, params):
            name, args = params.name, params.arguments or {}
            result = await anyio.to_thread.run_sync(lambda: tools.run(name, args))
            if self.on_tool:
                try:
                    self.on_tool(name, json.dumps(args), result)
                except Exception:
                    log.debug("on_tool failed", exc_info=True)
            return types.CallToolResult(content=[types.TextContent(type="text", text=result)],
                                        is_error=result.startswith("Error"))

        server = Server("jarvis", version="1", on_list_tools=list_tools, on_call_tool=call_tool,
                        instructions="Tools of the user's desktop assistant.")
        inner = server.streamable_http_app(stateless_http=True, json_response=True)
        token = self.token

        async def app(scope, receive, send):  # bearer-token gate in front of MCP
            if scope["type"] == "http":
                hdrs = dict(scope.get("headers") or [])
                if hdrs.get(b"authorization", b"").decode() != f"Bearer {token}":
                    # read the request first: closing with its body unread resets the connection on
                    # Windows, and the caller sees "connection aborted" instead of the 401
                    while True:
                        msg = await receive()
                        if msg.get("type") != "http.request" or not msg.get("more_body"):
                            break
                    await send({"type": "http.response.start", "status": 401,
                                "headers": [(b"content-type", b"text/plain")]})
                    await send({"type": "http.response.body", "body": b"unauthorized"})
                    return
            await inner(scope, receive, send)

        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        self.port = s.getsockname()[1]
        s.close()
        cfg = uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning",
                             lifespan="on", access_log=False)
        self._server = uvicorn.Server(cfg)
        self._server.install_signal_handlers = lambda: None  # not the main thread
        self._thread = threading.Thread(target=self._server.run, daemon=True, name="mcp-bridge")
        self._thread.start()
        deadline = time.time() + timeout
        while time.time() < deadline and not getattr(self._server, "started", False):
            time.sleep(0.05)
        if not getattr(self._server, "started", False):
            raise RuntimeError("Jarvis MCP bridge failed to start")
        log.info("MCP tool bridge on %s", self.url)

    def stop(self) -> None:
        if self._server:
            self._server.should_exit = True

    def mcp_config(self) -> str:
        return json.dumps({"mcpServers": {"jarvis": {
            "type": "http", "url": self.url, "headers": {"Authorization": f"Bearer {self.token}"}}}})


# ---------------------------------------------------------------- stream parsing
def parse_stream_line(line: str) -> tuple[str, object] | None:
    """Turn one stream-json line from `claude -p` into (kind, value):
    ("text", delta) | ("result", dict) | ("retry", dict) | None."""
    line = line.strip()
    if not line:
        return None
    try:
        ev = json.loads(line)
    except json.JSONDecodeError:
        return None
    t = ev.get("type")
    if t == "stream_event":
        e = ev.get("event") or {}
        d = e.get("delta") or {}
        if e.get("type") == "content_block_delta" and d.get("type") == "text_delta":
            return ("text", d.get("text", ""))
        return None
    if t == "result":
        return ("result", ev)
    if t == "system" and ev.get("subtype") == "api_retry":
        return ("retry", ev)
    return None


def render_transcript(history: list[dict]) -> str:
    """Flatten Jarvis's chat history (any backend) into a prompt for one CLI call."""
    lines = transcript_lines(history)
    if len(lines) == 1 and lines[0].startswith("User: "):
        return lines[0][len("User: "):]
    return ("Conversation so far (most recent last):\n" + "\n".join(lines) +
            "\n\nReply to the user's last message.")


def transcript_lines(history: list[dict]) -> list[str]:
    lines: list[str] = []
    for m in history:
        role, content = m.get("role"), (m.get("content") or "").strip()
        if role == "user":
            lines.append(f"User: {content}")
        elif role == "assistant":
            if content:
                lines.append(f"{_name()}: {content}")
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function", {})
                lines.append(f"({_name()} used tool {fn.get('name')} with {fn.get('arguments')})")
        elif role == "tool" and content:
            lines.append(f"(tool result: {content[:400]})")
    return lines


# ---------------------------------------------------------------- warm session
class ClaudeSession:
    """One long-lived `claude -p --input-format stream-json` process.

    Avoids Claude Code's ~2 s start-up on every question: after the first
    turn, answers start in well under a second. Claude keeps the conversation
    itself; turns answered by other backends are passed in with the next
    message so its context stays complete.
    """

    def __init__(self, owner: "ClaudeCode"):
        self.owner = owner
        self.proc: subprocess.Popen | None = None
        self.events: "queue.Queue[tuple[str, object] | None]" = None  # type: ignore[assignment]
        self.started_day = ""
        self.turns = 0
        self.synced = 0          # how many agent-history entries Claude has seen
        self.config: tuple | None = None
        self._api_seen = 0.0
        self._cost_seen = 0.0

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, system_prompt: str) -> None:
        import queue

        self.stop()
        o = self.owner
        o.bridge.start()
        WORK_DIR.mkdir(parents=True, exist_ok=True)
        sys_file = WORK_DIR / "system_prompt_session.txt"
        sys_file.write_text(_system_text(system_prompt), encoding="utf-8")
        self.prompt = system_prompt              # a new prompt (e.g. a note saved) restarts the session
        cmd = o._base_cmd(sys_file) + ["--input-format", "stream-json"]
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                                     errors="replace", cwd=str(WORK_DIR), env=o._env(),
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.events = queue.Queue()
        q, proc = self.events, self.proc

        def reader():
            for line in proc.stdout:
                parsed = parse_stream_line(line)
                if parsed:
                    q.put(parsed)
            q.put(None)  # process ended

        threading.Thread(target=reader, daemon=True, name="claude-session").start()
        self.started_day = time.strftime("%Y-%m-%d")
        self.turns = 0
        self.synced = 0
        self._api_seen = 0.0
        self._cost_seen = 0.0
        self.config = (o.model, o.fast_active)   # restart when either changes
        log.info("Claude Code warm session started (model %s)", o.model)

    def stop(self) -> None:
        if self.alive():
            try:
                self.proc.stdin.close()
                self.proc.wait(timeout=3)
            except Exception:
                self.proc.kill()
        self.proc = None

    def ask(self, message: str, on_text, timeout: float) -> str:
        import queue

        self.proc.stdin.write(json.dumps({"type": "user", "message": {"role": "user", "content": message}}) + "\n")
        self.proc.stdin.flush()
        deadline = time.monotonic() + timeout
        streamed: list[str] = []
        while True:
            try:
                item = self.events.get(timeout=max(0.1, deadline - time.monotonic()))
            except queue.Empty:
                self.stop()
                raise RuntimeError(f"Claude didn't answer within {timeout:.0f}s")
            if item is None:
                self.proc = None
                raise RuntimeError("Claude Code session ended unexpectedly")
            kind, val = item
            if kind == "text":
                streamed.append(val)
                if on_text:
                    on_text(val)
            elif kind == "retry":
                log.warning("Claude Code retrying: %s", val.get("error"))
            elif kind == "result":
                self.turns += 1
                if val.get("is_error"):
                    raise RuntimeError(f"Claude: {str(val.get('result') or val.get('subtype'))[:300]}")
                api_total = (val.get("duration_api_ms") or 0) / 1000   # cumulative for the session
                cost_total = float(val.get("total_cost_usd") or 0.0)   # cumulative estimate
                self.owner._record_turn(api_total - self._api_seen, cost_total - self._cost_seen,
                                        val, fast=self.config[1])
                self._api_seen, self._cost_seen = api_total, cost_total
                return (val.get("result") or "".join(streamed)).strip()


_TOOL_NOTE = ("\n\nYour tools come from the 'jarvis' MCP server; use them for anything live or "
              "personal, and to take actions. Each user message ends with the current date and time.")
# Spoken mode: start talking before a (slow) tool call so the user isn't left in silence.
_VOICE_TOOL_NOTE = ("\n- Before you call a tool, first say a very short acknowledgement of two to four "
                    "words, such as \"Let me check.\" or \"One moment.\", then call the tool. Don't "
                    "repeat the acknowledgement in your answer.")


def _system_text(system_prompt: str) -> str:
    voice = "SPOKEN aloud" in system_prompt
    return system_prompt + (_VOICE_TOOL_NOTE if voice else "") + _TOOL_NOTE


# ---------------------------------------------------------------- the backend
class ClaudeCode:
    def __init__(self, settings: dict, tools, on_tool=None):
        self.model = settings.get("model", "sonnet")
        self.max_turns = int(settings.get("max_turns", 8))
        self.timeout = float(settings.get("timeout", 150))
        self.auto_fallback = bool(settings.get("auto_fallback", True))
        self.exe = settings.get("exe") or shutil.which("claude")
        self.persistent = bool(settings.get("persistent", True))
        self.max_session_turns = int(settings.get("max_session_turns", 40))
        self.bridge = ToolBridge(tools, on_tool)
        self.session = ClaudeSession(self)
        self._status_cache: tuple[float, dict] | None = None
        self._lock = threading.Lock()
        # Fast mode: Opus/Fable only. On a subscription it is paid from usage
        # credits (not plan limits) at premium rates, so it is off by default.
        self.fast = bool(settings.get("fast", False))
        self.fast_spent = 0.0        # estimated usage credits spent in fast mode this run
        self.last_turn: dict = {}

    FAST_MODELS = ("opus", "fable", "claude-opus-5-5", "claude-fable-5-2")

    @property
    def fast_active(self) -> bool:
        return self.fast and self.model in self.FAST_MODELS

    def set_options(self, model: str | None = None, fast: bool | None = None) -> None:
        """Change model / fast mode; the warm session restarts on its next turn."""
        if model in ("haiku", "sonnet", "opus"):
            self.model = model
        if fast is not None:
            self.fast = bool(fast)

    def _record_turn(self, api_s: float, cost: float, result: dict, fast: bool) -> None:
        usage = result.get("usage") or {}
        self.last_turn = {"api_s": round(api_s, 2), "cost_est": round(max(cost, 0.0), 4), "fast": fast,
                          "speed": usage.get("speed") or ("fast" if fast else "standard")}
        if fast:
            self.fast_spent += max(cost, 0.0)
        log.info("Claude warm turn: api %.1fs, est. $%.4f%s", api_s, max(cost, 0.0),
                 " (FAST: from usage credits)" if fast else " (plan usage, not billed)")

    def _base_cmd(self, sys_file: Path) -> list[str]:
        extra = ["--settings", json.dumps({"fastMode": True})] if self.fast_active else []
        return [self.exe, "-p", *extra,
                "--model", self.model,
                "--system-prompt-file", str(sys_file),
                "--tools", "",                       # no built-in Bash/Read/Edit/web tools
                "--strict-mcp-config", "--mcp-config", self.bridge.mcp_config(),
                "--allowedTools", "mcp__jarvis",     # Jarvis tools only (they do their own confirmations)
                "--permission-mode", "dontAsk",
                "--setting-sources", "",             # ignore user hooks/settings/plugins
                "--no-session-persistence",
                "--max-turns", str(self.max_turns),
                "--output-format", "stream-json", "--verbose", "--include-partial-messages"]

    def warm(self, system_prompt: str) -> None:
        """Start the warm session ahead of the first question (no message sent)."""
        if self.persistent and self.exe and not self.session.alive():
            with self._lock:
                self.session.start(system_prompt)

    def reset(self) -> None:
        with self._lock:
            self.session.stop()

    def _env(self) -> dict:
        env = {k: v for k, v in os.environ.items() if k not in _STRIP_ENV}
        env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
        return env

    def status(self) -> dict:
        """Signed-in state (cached 2 min). Never reports API-key auth as usable."""
        now = time.time()
        if self._status_cache and now - self._status_cache[0] < 120:
            return self._status_cache[1]
        st = {"status": "offline", "detail": "claude CLI not found"}
        if self.exe:
            try:
                p = subprocess.run([self.exe, "auth", "status"], capture_output=True, text=True,
                                   encoding="utf-8", env=self._env(), timeout=20,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                j = json.loads(p.stdout or "{}")
                if j.get("loggedIn") and j.get("authMethod") == "claude.ai":
                    st = {"status": "online", "detail": "your Claude subscription"}
                elif j.get("loggedIn"):
                    st = {"status": "missing", "detail": f"signed in via {j.get('authMethod')}, not a subscription"}
                else:
                    st = {"status": "offline", "detail": "not signed in (run: claude, then /login)"}
            except Exception as e:
                st = {"status": "offline", "detail": f"status check failed: {type(e).__name__}"}
        self._status_cache = (now, st)
        return st

    def ask(self, system_prompt: str, history: list[dict], on_text: Callable[[str], None] | None = None) -> str:
        """Answer the last user message in `history` (the agent's full history)."""
        if not self.exe:
            raise RuntimeError("Claude Code CLI not found on PATH")
        if self.persistent:
            try:
                return self._ask_warm(system_prompt, history, on_text)
            except Exception as e:
                log.warning("Warm Claude session failed (%s); trying a one-shot run", e)
                self.session.stop()
        return self._ask_oneshot(system_prompt, history, on_text)

    def _ask_warm(self, system_prompt, history, on_text) -> str:
        s = self.session
        with self._lock:
            restart = (not s.alive() or s.started_day != time.strftime("%Y-%m-%d")
                       or s.turns >= self.max_session_turns or s.synced > len(history)
                       or getattr(s, "config", None) != (self.model, self.fast_active)
                       or getattr(s, "prompt", system_prompt) != system_prompt)
            if restart:
                s.start(system_prompt)
            # Turns Claude hasn't seen (answered locally, or from before a restart);
            # keep the recap short so a long local stretch doesn't slow Claude down.
            missed = history[max(s.synced, len(history) - 31):-1]
            current = history[-1]["content"]
            if missed:
                recap = "\n".join(transcript_lines(missed))
                message = ("Earlier in this conversation (answered while you weren't connected):\n"
                           f"{recap}\n\nNew message from the user:\n{current}")
            else:
                message = current
            reply = s.ask(message, on_text, self.timeout)
            s.synced = len(history) + 1  # + the reply the agent is about to append
            return reply

    def _ask_oneshot(self, system_prompt, history, on_text) -> str:
        self.bridge.start()
        WORK_DIR.mkdir(parents=True, exist_ok=True)
        sys_file = WORK_DIR / "system_prompt.txt"
        sys_file.write_text(_system_text(system_prompt), encoding="utf-8")
        cmd = self._base_cmd(sys_file)
        prompt = render_transcript(history[-30:])
        with self._lock:
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, encoding="utf-8", errors="replace", cwd=str(WORK_DIR),
                                    env=self._env(), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            timer = threading.Timer(self.timeout, proc.kill)
            timer.start()
            try:
                proc.stdin.write(prompt)
                proc.stdin.close()
                result, streamed = None, []
                for line in proc.stdout:
                    parsed = parse_stream_line(line)
                    if not parsed:
                        continue
                    kind, val = parsed
                    if kind == "text":
                        streamed.append(val)
                        if on_text:
                            on_text(val)
                    elif kind == "result":
                        result = val
                    elif kind == "retry":
                        log.warning("Claude Code retrying: %s", val.get("error"))
                proc.wait(timeout=10)
            finally:
                timer.cancel()
        if result is None:
            err = (proc.stderr.read() or "").strip()[-300:] if proc.stderr else ""
            raise RuntimeError(f"Claude Code gave no result (exit {proc.returncode}) {err}")
        if result.get("is_error"):
            raise RuntimeError(f"Claude: {str(result.get('result') or result.get('subtype'))[:300]}")
        log.info("Claude Code turn: %.1fs, api %.1fs, ~$%.4f of plan usage (estimate)",
                 (result.get("duration_ms") or 0) / 1000, (result.get("duration_api_ms") or 0) / 1000,
                 result.get("total_cost_usd") or 0)
        return (result.get("result") or "".join(streamed)).strip()

    def stop(self) -> None:
        self.session.stop()
        self.bridge.stop()
