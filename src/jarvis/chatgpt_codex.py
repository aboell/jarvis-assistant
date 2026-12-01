"""Optional ChatGPT tier, using the user's ChatGPT plan via OpenAI's Codex CLI.

Jarvis runs the official `codex exec` non-interactively, signed in with the user's ChatGPT account
(`codex login`; usage counts against the plan's limits, no API key and no per-token bill). As with the
Claude tier, Jarvis's own tools are offered through the small MCP server inside Jarvis (127.0.0.1, per-launch
bearer token), so tool calls run here with the usual confirmations and HUD events.

Codex's own tools (shell, browser, computer use, image generation, web search...) are switched off, its
sandbox is read-only, it never asks for approvals, it ignores the user's own ~/.codex/config.toml (its
sign-in is still used), and it may only use a ChatGPT sign-in, never an API key.

This tier is opt-in: Jarvis never requires it.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import threading
import time
from typing import Callable

from .claude_code import _TOOL_NOTE, ToolBridge, render_transcript
from .config import PROJECT_ROOT

log = logging.getLogger(__name__)
WORK_DIR = PROJECT_ROOT / "data" / "codex-cwd"         # neutral working folder, not a code project
# Never let Codex fall back to API-key billing.
_STRIP_ENV = ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL")
TOKEN_ENV = "JARVIS_MCP_TOKEN"
# Codex's built-in tools: off, so it only uses Jarvis's (unknown names are ignored by older versions)
BUILTIN_TOOLS_OFF = ("shell_tool", "unified_exec", "browser_use", "browser_use_external", "computer_use",
                     "in_app_browser", "image_generation", "apps", "view_image", "tool_suggest", "multi_agent",
                     "sleep_tool")


def find_codex() -> str | None:
    found = shutil.which("codex")
    if found:
        return found
    npm = os.path.expandvars(r"%APPDATA%\npm\codex.cmd")
    return npm if os.path.isfile(npm) else None


def parse_event(line: str) -> tuple[str, object] | None:
    """One `codex exec --json` line -> ("text", str) | ("tool", dict) | ("usage", dict) | ("error", str) | None."""
    try:
        ev = json.loads(line)
    except ValueError:
        return None
    t = ev.get("type")
    item = ev.get("item") or {}
    if t == "item.completed" and item.get("type") == "agent_message":
        return "text", item.get("text") or ""
    if t == "item.completed" and item.get("type") == "mcp_tool_call":
        return "tool", item
    if t == "turn.completed":
        return "usage", ev.get("usage") or {}
    if t == "turn.failed":
        return "error", str((ev.get("error") or {}).get("message") or "turn failed")
    if t == "error" and not str(ev.get("message", "")).startswith("Reconnecting"):
        return "error", str(ev.get("message"))
    return None


class CodexChatGPT:
    def __init__(self, settings: dict, tools, on_tool=None):
        self.model = str(settings.get("model") or "")          # "" = Codex's default for the plan
        self.effort = str(settings.get("reasoning_effort") or "low")
        self.timeout = float(settings.get("timeout", 150))
        self.auto_fallback = bool(settings.get("auto_fallback", True))
        self.exe = settings.get("exe") or find_codex()
        self.bridge = ToolBridge(tools, on_tool)
        self._status_cache: tuple[float, dict] | None = None
        self._lock = threading.Lock()
        self.last_turn: dict = {}

    @property
    def label(self) -> str:
        return f"ChatGPT {self.model}".strip() if self.model else "ChatGPT"

    def _env(self) -> dict:
        env = {k: v for k, v in os.environ.items() if k not in _STRIP_ENV}
        env[TOKEN_ENV] = self.bridge.token
        return env

    def command(self, instructions_file: str) -> list[str]:
        c = lambda k, v: ["-c", f"{k}={json.dumps(v)}"]  # noqa: E731  (JSON strings are valid TOML strings)
        cmd = [self.exe, "exec", "--json", "--skip-git-repo-check", "--ephemeral", "--ignore-user-config",
               "-s", "read-only", "-C", str(WORK_DIR),
               *c("approval_policy", "never"), *c("web_search", "disabled"), *c("forced_login_method", "chatgpt"),
               *c("model_instructions_file", instructions_file), *c("model_reasoning_effort", self.effort),
               *c("mcp_servers.jarvis.url", self.bridge.url),
               *c("mcp_servers.jarvis.bearer_token_env_var", TOKEN_ENV),
               *c("mcp_servers.jarvis.default_tools_approval_mode", "approve")]   # Jarvis tools confirm themselves
        for f in BUILTIN_TOOLS_OFF:
            cmd += ["-c", f"features.{f}=false"]
        if self.model:
            cmd += ["-m", self.model]
        return cmd + ["-"]                                   # the prompt comes on stdin

    def status(self) -> dict:
        """Signed-in state (cached 2 min). An API-key sign-in isn't counted as usable."""
        now = time.time()
        if self._status_cache and now - self._status_cache[0] < 120:
            return self._status_cache[1]
        st = {"status": "offline", "detail": "Codex CLI not found (npm install -g @openai/codex)"}
        if self.exe:
            try:
                p = subprocess.run([self.exe, "login", "status"], capture_output=True, text=True, encoding="utf-8",
                                   errors="replace", env=self._env(), timeout=20,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                text = (p.stdout + p.stderr).lower()             # never logged: may include a key prefix
                if "chatgpt" in text and "logged in" in text:
                    st = {"status": "online", "detail": "your ChatGPT plan"}
                elif "api key" in text and "logged in" in text:
                    st = {"status": "missing", "detail": "signed in with an API key, not a ChatGPT plan (codex login)"}
                else:
                    st = {"status": "offline", "detail": "not signed in (run: codex login)"}
            except Exception as e:  # noqa: BLE001
                st = {"status": "offline", "detail": f"status check failed: {type(e).__name__}"}
        self._status_cache = (now, st)
        return st

    def warm(self, system_prompt: str) -> None:
        """Nothing to warm (each question is one `codex exec`); start the tool bridge early."""
        if self.exe:
            self.bridge.start()

    def reset(self) -> None:
        pass

    def ask(self, system_prompt: str, history: list[dict], on_text: Callable[[str], None] | None = None) -> str:
        """Answer the last user message in `history` (the agent's full history)."""
        if not self.exe:
            raise RuntimeError("Codex CLI not found (install it: npm install -g @openai/codex, then codex login)")
        st = self.status()
        if st["status"] != "online":
            raise RuntimeError(f"ChatGPT isn't available: {st['detail']}")
        self.bridge.start()
        WORK_DIR.mkdir(parents=True, exist_ok=True)
        instructions = WORK_DIR / "instructions.md"
        instructions.write_text(system_prompt + _TOOL_NOTE, encoding="utf-8")   # the answer is spoken whole
        prompt = render_transcript(history[-30:])
        t0 = time.time()
        texts, usage, errors = [], {}, []
        with self._lock:
            proc = subprocess.Popen(self.command(str(instructions)), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                                    cwd=str(WORK_DIR), env=self._env(),
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            timer = threading.Timer(self.timeout, proc.kill)
            timer.start()
            try:
                proc.stdin.write(prompt)
                proc.stdin.close()
                for line in proc.stdout:
                    parsed = parse_event(line)
                    if not parsed:
                        continue
                    kind, val = parsed
                    if kind == "text" and val:
                        texts.append(val)
                    elif kind == "usage":
                        usage = val
                    elif kind == "error":
                        errors.append(val)
                proc.wait(timeout=10)
            finally:
                timer.cancel()
        reply = (texts[-1] if texts else "").strip()             # the final message is the answer
        if not reply:
            detail = errors[-1] if errors else f"exit {proc.returncode}"
            raise RuntimeError(f"ChatGPT gave no answer ({detail[:300]})")
        self.last_turn = {"seconds": round(time.time() - t0, 1), "usage": usage}
        log.info("ChatGPT (Codex) turn: %.1fs, %s input / %s output tokens of plan usage",
                 time.time() - t0, usage.get("input_tokens"), usage.get("output_tokens"))
        if on_text:
            on_text(reply)
        return reply

    def stop(self) -> None:
        self.bridge.stop()
