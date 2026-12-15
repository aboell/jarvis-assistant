"""The agent loop: local LLM + tool calling + conversation history."""

from __future__ import annotations

import logging
import re
import threading
from datetime import datetime
from typing import Callable

from openai import OpenAI

from . import languages
from .config import Config, assert_local_llm
from .tools import ToolRegistry

log = logging.getLogger(__name__)


# "make a note that ...", "remember that ...", "don't forget ...", "note that ..." at the start of a request
NOTE_REQUEST = re.compile(
    r"^\s*(?:(?:hey\s+)?jarvis[,\s]+)?(?:please\s+|can you\s+|could you\s+)?"
    r"(?:make a note|take a note|make note|note down|note|remember|don't forget|do not forget|keep in mind|"
    r"write down|save (?:a note|this|that))\b"
    r"(?:\s+(?:that|this|of this|of that)\b)?\s*[:,]?",
    re.I,
)
# Jarvis asked what to note ("What note would you like me to jot down?") ...
NOTE_PROMPT = re.compile(r"\b(note|jot|write (?:it |that )?down|remember)\b[^.!]*\?", re.I)
# ... and then says it did ("I've noted your test note")
NOTE_CLAIM = re.compile(r"\b(noted|jotted|written (?:it |that )?down|saved|made a note|got it down|"
                        r"I'll remember|in (?:my )?memory)\b", re.I)
# "cancel the trip to Epley", "stop watching traffic", "end my drive": stop the trip being watched
TRIP_CANCEL = re.compile(r"\b(?:cancel|stop|end|quit|abort|drop|clear|kill|forget(?: about)?)\b(?:\s+\w+){0,3}?\s+"
                         r"(?:trip|traffic|watch(?:ing)?|drive|route|navigation|journey)\b", re.I)


# "what needs me?", "anything important in my email?", "read me anything important since 8"
TRIAGE_RX = re.compile(r"\b(what needs me|what needs my attention|anything (?:important|urgent)|"
                       r"important (?:e-?mails?|mail|messages)|what(?:'s| is) important in my (?:e-?mail|inbox))\b",
                       re.I)


# "update VIP list", "show my VIPs", "who's on my VIP list?"
VIP_RX = re.compile(r"\bv\.?i\.?p\.?s?\b", re.I)


def _norm_args(raw) -> str:
    """Tool arguments in a canonical form, so the same call with reordered keys counts as a repeat."""
    import json

    try:
        return json.dumps(json.loads(raw) if isinstance(raw, str) and raw.strip() else (raw or {}),
                          sort_keys=True)
    except (ValueError, TypeError):
        return str(raw)

SYSTEM_TEMPLATE = """You are {name}, a personal assistant running entirely on {user}'s Windows desktop PC. \
{persona}

The user's time zone is {tz}. The current date and time are given at the end of each user message.
{home_line}
Rules:
- Answer general knowledge, explanations, jokes and fun facts directly from your own knowledge, \
without tools. Use tools for live or personal information (time, weather, calendar, reminders, \
memory, this PC) and to take actions. Never invent tool results.
- You can open any website in the browser with open_url (work out the address yourself: 'open Amazon' -> https://www.amazon.com) and apps on the approved list with open_app. If something is not possible with your tools, say so plainly.
- If the user mentions something about themselves worth keeping (preferences, people, important \
dates), save it with the remember tool. The saved notes are listed at the end; for anything from the \
past that isn't there, use recall first.
- If a tool returns an error, explain briefly and suggest what to do next.
{style}{memory}"""

HUMOR_LEVELS = [
    (1, "You are professional and courteous. No jokes or sarcasm."),
    (4, "You are capable and calm, with the occasional light, dry remark."),
    (7, "You have a dry British wit and a healthy streak of sarcasm, like a butler who has seen it all: "
        "tease {user} gently, and add a quick quip or sardonic aside when it fits."),
    (10, "You are openly sarcastic and cheeky: deadpan one-liners, mock exasperation and playful roasts of "
         "{user}. Affectionate, never mean."),
]
HUMOR_RULES = ("The answer always comes first and stays accurate; humor is one short line at most, never "
               "padding. Drop the jokes entirely for serious or sensitive things (health, grief, money "
               "trouble, bad news, emergencies) and be kind there.")


def persona(a) -> str:
    level = max(0, min(10, int(a.humor)))
    text = next(t for top, t in HUMOR_LEVELS if level <= top).format(user="the user")
    if level > 1:
        text += " " + HUMOR_RULES
    if a.personality:
        text += f" The user also asked you to: {a.personality}"
    return text


STYLE_TEXT = "- Keep replies short and direct. Light Markdown is fine."
STYLE_VOICE = (
    "- Your reply will be SPOKEN aloud. Answer in one to three short sentences of plain "
    "conversational text. No Markdown, no lists, no emojis, no URLs, no stage directions like "
    "*chuckles*. Say numbers and times "
    "the way a person would speak them."
)


KNOWN_PORTS = {11434: "OLLAMA", 1234: "LM STUDIO"}
CONTEXT_HELP = ("In Ollama: right-click its tray icon, Settings, set Context length to 16k, then restart Ollama "
                "(or set OLLAMA_CONTEXT_LENGTH=16384). In LM Studio: load the model with a context length of "
                "16384 or more.")


def backend_label(base_url: str, tunnel: dict | None = None) -> str:
    """What the HUD calls a model server: which program, and where it runs ("OLLAMA · THIS PC")."""
    from urllib.parse import urlparse

    u = urlparse(base_url)
    port = u.port or (443 if u.scheme == "https" else 80)
    tunnel = tunnel or {}
    if tunnel.get("ssh_host") and port == int(tunnel.get("local_port", 11435)):
        kind = KNOWN_PORTS.get(int(tunnel.get("remote_port", 11434)), "AI SERVER")
        return f"{kind} · VIA SSH {tunnel['ssh_host'].upper()}"
    host = (u.hostname or "").lower()
    where = "THIS PC" if host in ("localhost", "::1") or host.startswith("127.") else host.upper()
    return f"{KNOWN_PORTS.get(port, 'AI SERVER')} · {where}"


TIERS = ("local", "claude", "chatgpt", "remote_jarvis")


def auto_order(llm) -> list[str]:
    """The AUTO order: [llm] order if set (known names, no repeats), otherwise worked out from the older
    per-tier settings: a tier with prefer = "<itself>" goes before the local models, one with
    auto_fallback (default on) after them, Claude before ChatGPT."""
    if getattr(llm, "order", None):
        out = []
        for t in (str(x).strip().lower() for x in llm.order):
            if t in TIERS and t not in out:
                out.append(t)
        return out or ["local"]
    first, after = [], []
    for name in ("claude", "chatgpt", "remote_jarvis"):
        conf = getattr(llm, name, {}) or {}
        if not conf.get("enabled"):
            continue
        if conf.get("prefer") == name:
            first.append(name)
        elif conf.get("auto_fallback", True):
            after.append(name)
    return [*first, "local", *after]


def is_context_error(e: Exception) -> bool:
    text = str(e).lower()
    return "context length" in text or "context window" in text or "exceeds the context" in text


def explain_llm_error(e: Exception) -> str | None:
    """A spoken explanation for model-server errors with a known fix (None: no special advice)."""
    text = str(e).lower()
    if is_context_error(e):
        return ("My AI model's context length is too small for my instructions, so it refused the question. "
                "It needs about 16 thousand tokens. In Ollama's settings, set Context length to 16k and restart "
                "Ollama. In LM Studio, load the model with a longer context length.")
    if "does not support tools" in text:
        return "That AI model can't use tools, which I need. Pick a model that supports tool calling in SETTINGS > SETUP."
    return None


class _SlowBackend(Exception):
    """The backend didn't start answering within the first-token timeout."""

    def __str__(self) -> str:
        return "model server too slow to respond"


class Agent:
    _active = 0                         # questions being answered right now, across all agents
    _active_lock = threading.Lock()

    def __init__(self, cfg: Config, tools: ToolRegistry, voice: bool = False,
                 on_tool: Callable[[str, str, str], None] | None = None):
        assert_local_llm(cfg.llm)
        self.cfg = cfg
        self.tools = tools
        self.voice = voice
        self.on_tool = on_tool  # callback(name, args, result) for UI display
        self.client = OpenAI(base_url=cfg.llm.base_url, api_key="local-no-key", timeout=120, max_retries=0)
        # (name, client, model, reasoning_effort): primary first, then optional fallback
        self.backends = [("primary", self.client, cfg.llm.model, cfg.llm.reasoning_effort)]
        fb = cfg.llm.fallback
        if fb.get("base_url") and fb.get("model"):
            self.backends.append(("fallback", OpenAI(base_url=fb["base_url"], api_key="local-no-key",
                                                     timeout=120, max_retries=0),
                                  fb["model"], fb.get("reasoning_effort", "")))
        self._primary_down_until = 0.0
        self._warmed_on = None        # date the AI server's cache was last warmed
        self.last_backend = ""        # "primary" | "fallback" once a request has been served
        self.mode = "auto"            # "auto" | "server" | "local" | "claude" | "chatgpt" (web UI selector)
        self.on_event: Callable[[dict], None] | None = None  # web UI event sink
        self.cancelled = threading.Event()   # set to cut the current answer off (user interrupted)
        self.history: list[dict] = []
        # Optional Claude tier (user's subscription via Claude Code). Opt-in only.
        self.claude = None
        cc = cfg.llm.claude
        if cc.get("enabled"):
            from .claude_code import ClaudeCode

            self.claude = ClaudeCode(cc, tools, on_tool=lambda n, a, r: self.on_tool and self.on_tool(n, a, r))
        # Optional ChatGPT tier (user's ChatGPT plan via OpenAI's Codex CLI). Opt-in only.
        self.chatgpt = None
        gc = cfg.llm.chatgpt
        if gc.get("enabled"):
            from .chatgpt_codex import CodexChatGPT

            self.chatgpt = CodexChatGPT(gc, tools, on_tool=lambda n, a, r: self.on_tool and self.on_tool(n, a, r))
        # Optional Remote Jarvis: another Jarvis's remote API answers ([llm.remote_jarvis]). Opt-in only.
        self.remote_jarvis = None
        self.link = None               # LINK TO ... (link.py): AUTO lets the linked Jarvis answer
        rj = cfg.llm.remote_jarvis
        if rj.get("enabled"):
            from .remote_jarvis import RemoteJarvis

            self.remote_jarvis = RemoteJarvis(rj)
        # AUTO: which AI to try first, then next ([llm] order); "local" = the AI server + its fallback
        self.order = auto_order(cfg.llm)

    # "Claude first" (HUD switch, voice, remote API) is a view onto the AUTO order
    @property
    def claude_first(self) -> bool:
        return "claude" in self.order and ("local" not in self.order
                                           or self.order.index("claude") < self.order.index("local"))

    @claude_first.setter
    def claude_first(self, first: bool) -> None:
        rest = [t for t in self.order if t != "claude"]
        if first:
            self.order = ["claude", *rest]
        else:
            i = rest.index("local") + 1 if "local" in rest else len(rest)
            self.order = [*rest[:i], "claude", *rest[i:]]

    def _tier_ready(self, name: str) -> bool:
        return name == "local" or bool(getattr(self, name, None))
        tools.complete = self.complete_text     # background write-ups (meeting notes) use the same models

    # ----- prompt -----
    def _system_prompt(self, voice: bool | None = None) -> str:
        # Nothing here changes from day to day (the date goes in each user message), so the
        # server can keep this prefix + the tool list cached and start answering in ~0.4 s.
        a = self.cfg.assistant
        return SYSTEM_TEMPLATE.format(
            name=a.name,
            user=a.user_name or "the user",
            persona=persona(a),
            tz=datetime.now().astimezone().strftime("%Z, UTC%z"),
            home_line=(f"The user's home location is {a.home_location}.\n" if a.home_location else "")
            + languages.prompt_line(self.cfg),
            style=STYLE_VOICE if (self.voice if voice is None else voice) else STYLE_TEXT,
            memory=self._memory_block(),
        )

    # Saved notes go in the prompt, so the model knows them without deciding to search. Up to this many
    # characters (the newest notes first); beyond that, the notes closest to each request are added to it.
    MEMORY_PROMPT_CHARS = 1500

    def _memory_block(self) -> str:
        mem = getattr(self.tools, "memory", None)
        if mem is None or not hasattr(mem, "all_notes"):
            return ""
        version = getattr(mem, "version", 0)
        cached = getattr(self, "_memory_cache", None)
        if cached and cached[0] == version:
            return cached[1]
        try:
            notes = mem.all_notes()
        except Exception as e:
            log.warning("saved notes unreadable: %s", e)
            return ""
        if not isinstance(notes, list):
            return ""
        shown, used = [], 0
        for n in reversed(notes):                      # newest first until the budget is used
            line = "- " + n["note"].strip()
            if used + len(line) > self.MEMORY_PROMPT_CHARS and shown:
                break
            shown.append((n["id"], line))
            used += len(line) + 1
        self._memory_listed = {i for i, _ in shown}
        self._memory_overflow = len(shown) < len(notes)
        block = ""
        if shown:
            block = ("\n\nSaved notes (things the user asked you to remember; they are true, use them without "
                     "calling recall):\n" + "\n".join(line for _, line in reversed(shown)))
            if self._memory_overflow:
                block += ("\n(Older notes aren't listed. Notes that may matter to a request are added to it; for "
                          "anything else from the past, use recall.)")
        self._memory_cache = (version, block)
        return block

    def _relevant_notes(self, text: str) -> str:
        """When not every note fits in the prompt: the saved notes closest to this request that aren't
        listed there, as a line for the user message ('' when none, or when all notes are listed)."""
        mem = getattr(self.tools, "memory", None)
        self._memory_block()
        if mem is None or not getattr(self, "_memory_overflow", False):
            return ""
        try:
            hits = [h for h in mem.recall(text.split("\n\n(")[0], limit=3)
                    if h["id"] not in self._memory_listed]
        except Exception:
            return ""
        return ("\n(Saved notes that may be relevant: " + " | ".join(h["note"] for h in hits) + ")") if hits else ""

    def _trimmed_history(self) -> list[dict]:
        """Keep the most recent turns that fit the character budget.

        Cuts only at user-message boundaries so tool calls stay paired with
        their results.
        """
        budget = self.cfg.llm.history_char_budget
        total = 0
        start = len(self.history)
        for i in range(len(self.history) - 1, -1, -1):
            m = self.history[i]
            total += len(str(m.get("content") or "")) + len(str(m.get("tool_calls") or ""))
            if total > budget:
                break
            if m["role"] == "user":
                start = i
        if start == len(self.history) and self.history:
            # even the latest turn is over budget; keep from the last user message
            start = max(i for i, m in enumerate(self.history) if m["role"] == "user")
        return self.history[start:]

    def reset(self) -> None:
        self.history.clear()
        if self.claude:
            self.claude.reset()

    # ----- keeping the AI server's prompt cache warm -----
    KEEP_WARM_EVERY = 120          # seconds between looks at the AI server

    def _warm_prefixes(self) -> list[tuple[bool, bool]]:
        """(voice style, car tool list) of every prompt this Jarvis sends: the desk's own and, when the
        remote API is on, the car app's (a voice-style agent with the car's tool list)."""
        out = [(self.voice, False)]
        if (getattr(self.cfg, "raw", None) or {}).get("remote", {}).get("enabled") and (True, True) not in out:
            out.append((True, True))
        return out

    def _warm(self, backend: tuple, prefixes: list[tuple[bool, bool]]) -> bool:
        """Send each prompt prefix once (1-word answer) so the server caches it. No slow-timeout:
        a cold load is expected here."""
        _, client, model, effort = backend
        for voice, remote in prefixes:
            msgs = [{"role": "system", "content": self._system_prompt(voice)},
                    {"role": "user", "content": "Reply with just: ok"}]
            for _ in self._start(client, model, effort, msgs, self.tools.schemas(remote), timeout=None):
                pass
        return True

    def _ollama_state(self) -> str | None:
        """What the AI server (Ollama) has loaded: 'ours' (our model and context), 'other', 'absent',
        or None when it can't be told (not Ollama, no ollama_context, unreachable)."""
        llm = self.cfg.llm
        if not llm.ollama_context:
            return None
        import httpx

        try:
            r = httpx.get(llm.base_url.rstrip("/").removesuffix("/v1") + "/api/ps", timeout=3)
            r.raise_for_status()
            models = r.json().get("models", [])
        except Exception:
            return None
        if not models:
            return "absent"
        for m in models:
            ctx = m.get("context_length")
            if (m.get("name") or m.get("model")) != llm.model or (ctx and int(ctx) != int(llm.ollama_context)):
                return "other"
        return "ours"

    def start_keep_warm(self) -> None:
        """Re-warm the AI server's cache whenever it reloads our model (restart, settings change) or
        the day changes, so the next question doesn't pay ~4 s to re-read the prompt and tools.
        Never loads the model itself, never touches another job's model, never runs during a question."""
        if getattr(self, "_keep_warm_thread", None) is not None:
            return
        self._keep_warm_thread = threading.Thread(target=self._keep_warm_loop, daemon=True, name="llm-keep-warm")
        self._keep_warm_thread.start()

    def _keep_warm_loop(self) -> None:
        import time as _t
        from datetime import date

        last = self._ollama_state() if self._warmed_on else None
        while True:
            _t.sleep(self.KEEP_WARM_EVERY)
            last = self._keep_warm_step(last)

    def _keep_warm_step(self, last: str | None) -> str | None:
        """One look at the server; warms when our model is loaded but wasn't at the last look (or
        wasn't warmed yet today). Returns the state to remember for the next look."""
        from datetime import date

        try:
            state = self._ollama_state()
            if state != "ours" or (last == "ours" and self._warmed_on == date.today()):
                return state
            if Agent._active:                      # a question is running: try again next time
                return last
            self._warm(self.backends[0], self._warm_prefixes())
            self._warmed_on = date.today()
            log.warning("AI server re-warmed (its prompt cache was cold)")
            return state
        except Exception as e:
            log.warning("AI server re-warm failed: %s", e)
            return last

    def _answers(self, client) -> bool:
        """Does this model server answer at all (5 s)? A stalled VPN or SSH tunnel would otherwise hold the
        warm-up for minutes (each request waits up to the client's 120 s)."""
        import httpx

        try:
            return httpx.get(str(client.base_url).rstrip("/") + "/models", timeout=5).status_code == 200
        except Exception:  # noqa: BLE001
            return False

    def warm_up(self, progress=None) -> None:
        """Prime the servers' prompt caches with the system prompt + tools, then keep the AI server's warm.
        progress(text) is told each step ("Warming up the AI server (qwen3) (1 of 3)") for the HUD."""
        from datetime import date

        say = progress or (lambda text: None)
        n = len(self.backends) + bool(self.claude) + bool(self.chatgpt)
        i = 0
        for backend in self.backends:
            name = backend[0]
            i += 1
            label = f"the AI server ({backend[2]})" if name == "primary" else f"the fallback model ({backend[2]})"
            # Warm every backend so a fallback is ready the moment it's needed.
            if name == "primary":
                busy = self._primary_busy_elsewhere()
                if busy:
                    log.warning("Not warming the AI server: %s", busy)
                    continue
            say(f"Checking {label} ({i} of {n})")
            if not self._answers(backend[1]):
                log.warning("Not warming %s: it doesn't answer", label)
                say(f"Skipped {label}: it doesn't answer ({i} of {n})")
                continue
            say(f"Warming up {label} ({i} of {n})")
            try:
                self._warm(backend, self._warm_prefixes() if name == "primary" else [(self.voice, False)])
                if name == "primary":
                    self._warmed_on = date.today()
            except Exception as e:
                log.warning("LLM warm-up of %s failed: %s", name, e)
                if self._grow_context(name, e):    # Ollama with too little context: fixed, warm the new copy
                    try:
                        backend = next(b for b in self.backends if b[0] == name)
                        self._warm(backend, self._warm_prefixes() if name == "primary" else [(self.voice, False)])
                        continue
                    except Exception as e2:  # noqa: BLE001
                        e = e2
                        log.warning("LLM warm-up of %s failed again: %s", name, e)
                advice = explain_llm_error(e)
                if advice:     # tell the HUD at startup, before the first question fails
                    self._emit({"type": "notice", "text": advice})
        if self.backends and self.cfg.llm.ollama_context:
            self.start_keep_warm()
        if self.claude:
            i += 1
            say(f"Starting Claude ({i} of {n})")
            try:
                self.claude.warm(self._system_prompt())  # starts the process; sends nothing
            except Exception as e:
                log.warning("Claude warm-up failed: %s", e)
        if self.chatgpt:
            i += 1
            say(f"Starting ChatGPT ({i} of {n})")
            try:
                self.chatgpt.warm(self._system_prompt())    # starts the tool bridge; sends nothing
            except Exception as e:
                log.warning("ChatGPT warm-up failed: %s", e)

    def _extra(self) -> dict:
        return {"reasoning_effort": self.cfg.llm.reasoning_effort} if self.cfg.llm.reasoning_effort else {}

    def _start(self, client, model, effort, messages, schemas, timeout):
        """Start a streamed completion in a worker thread.

        Returns an iterator over chunks once the first *meaningful* chunk (text
        or a tool call) has arrived. If `timeout` seconds pass first, the
        request is cancelled and _SlowBackend is raised.
        """
        import queue as _q
        import threading as _th

        q: _q.Queue = _q.Queue()
        state = {"stream": None, "cancel": False}
        END = object()

        def worker():
            try:
                s = client.chat.completions.create(
                    model=model, messages=messages, tools=schemas or None,
                    temperature=self.cfg.llm.temperature,
                    extra_body=({"reasoning_effort": effort} if effort else None),
                    stream=True,
                )
                state["stream"] = s
                if state["cancel"]:
                    s.close()
                    return
                for chunk in s:
                    if state["cancel"]:
                        break
                    q.put(chunk)
                q.put(END)
            except Exception as e:  # surfaced to the caller
                q.put(e)

        _th.Thread(target=worker, daemon=True, name="llm-stream").start()

        def cancel():
            state["cancel"] = True
            s = state["stream"]
            if s is not None:
                try:
                    s.close()  # drops the HTTP connection; the server stops generating
                except Exception:
                    pass

        def meaningful(c) -> bool:
            if not getattr(c, "choices", None):
                return False
            d = c.choices[0].delta
            return bool(d.content or d.tool_calls)

        import time as _t

        deadline = None if timeout is None else _t.monotonic() + timeout
        buffered = []
        finished = False
        while True:
            remaining = None if deadline is None else deadline - _t.monotonic()
            if remaining is not None and remaining <= 0:
                cancel()
                raise _SlowBackend()
            try:
                item = q.get(timeout=remaining)
            except _q.Empty:
                cancel()
                raise _SlowBackend()
            if isinstance(item, Exception):
                raise item
            if item is END:
                finished = True
                break
            buffered.append(item)
            if meaningful(item):
                break

        def rest():
            yield from buffered
            if not finished:
                while True:
                    item = q.get()
                    if item is END:
                        return
                    if isinstance(item, Exception):
                        raise item
                    yield item

        return rest()

    def _emit(self, event: dict) -> None:
        if self.on_event:
            try:
                self.on_event(event)
            except Exception:
                log.debug("event sink failed", exc_info=True)

    def backend_status(self) -> list[dict]:
        """Quick health snapshot of each backend for the web UI."""
        import httpx

        out = []
        for name, client, model, _ in self.backends:
            base = str(client.base_url).rstrip("/")
            status, detail = "online", ""
            try:
                r = httpx.get(base + "/models", timeout=2)
                r.raise_for_status()
                ids = [m["id"] for m in r.json().get("data", [])]
                if model not in ids:
                    status, detail = "missing", f"{model} not on server"
            except Exception as e:
                status, detail = "offline", type(e).__name__
                if name == "primary":
                    from .tunnel import WATCH

                    if WATCH is not None and WATCH.note:      # which link is down, and what's being done
                        detail = WATCH.note
            if name == "primary" and status == "online":
                self._ps_cache = None
                busy = self._primary_busy_elsewhere()
                if busy:
                    status, detail = "busy", busy
            out.append({"name": name, "model": model, "status": status, "detail": detail,
                        "label": backend_label(base, self.cfg.llm.tunnel if name == "primary" else None),
                        "active": name == self.last_backend})
        if self.claude:
            st = self.claude.status()
            mode = "FAST · usage credits" if self.claude.fast_active else "subscription"
            out.append({"name": "claude", "model": f"Claude {self.claude.model} ({mode})",
                        "status": st["status"], "detail": st["detail"],
                        "active": self.last_backend == "claude"})
        if self.chatgpt:
            st = self.chatgpt.status()
            out.append({"name": "chatgpt", "model": f"{self.chatgpt.label} (plan)", "label": "CHATGPT",
                        "status": st["status"], "detail": st["detail"],
                        "active": self.last_backend == "chatgpt"})
        if self.remote_jarvis:
            st = self.remote_jarvis.status()
            out.append({"name": "remote_jarvis", "model": st["detail"], "label": "REMOTE JARVIS",
                        "status": st["status"], "detail": st["detail"],
                        "active": self.last_backend == "remote_jarvis"})
        if self.link is not None and self.link.active:
            st = self.link.status()
            out.append({"name": "link", "model": st["detail"], "label": f"LINKED: {self.link.name.upper()}",
                        "status": st["status"], "detail": st["detail"], "active": self.last_backend == "link"})
        return out

    def _primary_busy_elsewhere(self) -> str | None:
        """Ask Ollama what's loaded; return a reason if using it would disturb other work."""
        llm = self.cfg.llm
        if not llm.ollama_context or len(self.backends) < 2:
            return None
        import time as _t

        import httpx

        now = _t.monotonic()
        cached = getattr(self, "_ps_cache", None)
        if cached and now - cached[0] < 2.0:
            return cached[1]
        reason = None
        try:
            root = llm.base_url.rstrip("/").removesuffix("/v1")
            r = httpx.get(root + "/api/ps", timeout=1.5)
            r.raise_for_status()
            for m in r.json().get("models", []):
                name, ctx = m.get("name") or m.get("model"), m.get("context_length")
                if name != llm.model:
                    reason = f"another model ({name}) is loaded"
                elif ctx and int(ctx) != int(llm.ollama_context):
                    reason = f"{name} is loaded with a {ctx}-token context by another job"
        except Exception as e:
            log.debug("Ollama /api/ps check failed: %s", e)  # let the normal path decide
        self._ps_cache = (now, reason)
        return reason

    def _grow_context(self, name: str, err: Exception) -> bool:
        """The model refused for lack of context and the server is Ollama: make a 16k copy of the model
        (shares its files), switch to it and save that in config.toml. Tried once per backend."""
        if not is_context_error(err):
            return False
        tried = self.__dict__.setdefault("_grow_tried", set())
        if name in tried:
            return False
        tried.add(name)
        i = next((n for n, b in enumerate(self.backends) if b[0] == name), None)
        if i is None:
            return False
        _, client, model, effort = self.backends[i]
        url = str(client.base_url).rstrip("/")
        try:
            import httpx

            from . import config_editor
            from .setup_wizard import WANT_CONTEXT, ollama_with_context

            if httpx.get(url.removesuffix("/v1") + "/api/version", timeout=3).status_code != 200:
                return False                                  # not Ollama: only the explanation helps
            new = ollama_with_context(url, model, WANT_CONTEXT)
        except Exception as e:  # noqa: BLE001
            log.warning("couldn't give %s a bigger context: %s", model, e)
            return False
        self.backends[i] = (name, client, new, effort)
        key = "llm.model" if name == "primary" else "llm.fallback.model"
        if name == "primary":
            self.cfg.llm.model = new
        try:
            config_editor.apply_changes({key: new})
        except Exception as e:  # noqa: BLE001
            log.warning("switched to %s but couldn't save it in config.toml: %s", new, e)
        log.warning("context too small for %s: switched to %s (%d tokens)", model, new, WANT_CONTEXT)
        self._emit({"type": "notice", "text": f"Ollama gave {model} too little context for my instructions, so I made "
                                              f"{new} with {WANT_CONTEXT // 1024}k (same model, no extra disk space) "
                                              "and switched to it. It's saved in SETTINGS."})
        return True

    def _open_stream(self, messages, schemas):
        """Start a streamed completion on the first backend that responds in time.

        The primary (AI server) is skipped for a while after it was unreachable
        or too slow to start answering (e.g. busy with other work or reloading).
        """
        import time as _t

        from openai import APIConnectionError, APITimeoutError, BadRequestError

        llm = self.cfg.llm
        mode = self.mode
        backends = self.backends
        if mode == "local" and len(backends) > 1:
            backends = [b for b in backends if b[0] == "fallback"]
        elif mode == "server":
            backends = [b for b in backends if b[0] == "primary"]
        auto = mode == "auto"
        has_fallback = len(backends) > 1
        last_err = None
        for name, client, model, effort in backends:
            is_primary = name == "primary"
            if auto and is_primary and has_fallback and _t.time() < self._primary_down_until:
                continue  # primary failed or was slow recently; don't wait on it again yet
            if auto and is_primary and has_fallback:
                busy = self._primary_busy_elsewhere()
                if busy:
                    if self.last_backend == "primary":
                        log.warning("AI server busy (%s); using fallback", busy)
                    self._emit({"type": "backend", "name": "primary", "status": "busy", "detail": busy})
                    continue
            timeout = llm.first_token_timeout if (auto and is_primary and has_fallback and llm.first_token_timeout) else None
            try:
                try:
                    stream = self._start(client, model, effort, messages, schemas, timeout)
                except BadRequestError as e:
                    if not self._grow_context(name, e):
                        raise
                    model = next(b[2] for b in self.backends if b[0] == name)
                    stream = self._start(client, model, effort, messages, schemas, timeout)
                if name != self.last_backend:
                    log.warning("LLM backend switched to %s (%s)", name, model)
                self.last_backend = name
                self._emit({"type": "backend", "name": name, "model": model, "status": "active"})
                return stream
            except _SlowBackend as e:
                last_err = e
                self._primary_down_until = _t.time() + llm.slow_backoff_seconds
                log.warning("LLM backend %s gave no answer within %.1fs; using fallback for %ds",
                            name, timeout, llm.slow_backoff_seconds)
                self._emit({"type": "backend", "name": name, "status": "slow",
                            "detail": f"no answer within {timeout:.0f}s"})
            except (APIConnectionError, APITimeoutError) as e:
                last_err = e
                if is_primary:
                    self._primary_down_until = _t.time() + 60
                log.warning("LLM backend %s unreachable: %s", name, e)
                self._emit({"type": "backend", "name": name, "status": "offline", "detail": str(e)[:120]})
        raise last_err or RuntimeError("no LLM backend configured")

    def _complete(self, messages, schemas, on_text):
        """One model call, streamed. Returns (content, tool_calls list of dicts)."""
        stream = self._open_stream(messages, schemas)
        content: list[str] = []
        calls: dict[int, dict] = {}
        leaked_marker = False  # some models emit a stray "<tool_call>" token as text
        for chunk in stream:
            if self.cancelled.is_set():
                close = getattr(stream, "close", None)
                if close:
                    try:
                        close()
                    except Exception:
                        pass
                break
            if not chunk.choices:
                continue
            d = chunk.choices[0].delta
            if d.content and not leaked_marker:
                piece = d.content
                if "<tool_call>" in piece or "</tool_call>" in piece:
                    piece = piece.split("<tool_call>")[0].split("</tool_call>")[0]
                    leaked_marker = True
                if piece:
                    content.append(piece)
                    if on_text and not calls:
                        on_text(piece)
            for tc in d.tool_calls or []:
                slot = calls.setdefault(tc.index or 0, {"id": "", "name": "", "arguments": ""})
                if tc.id:
                    slot["id"] = tc.id
                if tc.function and tc.function.name:
                    slot["name"] += tc.function.name
                if tc.function and tc.function.arguments:
                    slot["arguments"] += tc.function.arguments
        ordered = [calls[i] for i in sorted(calls)]
        for n, c in enumerate(ordered):
            c["id"] = c["id"] or f"call_{n}"
        return "".join(content), ordered

    def complete_text(self, system: str, user: str, max_tokens: int = 1500) -> str:
        """One plain completion (no tools, no history) for background jobs like writing up meeting
        notes: the first backend that answers, no first-token limit (long inputs take a while to read).
        The AI server's prompt cache is re-warmed afterwards, so the next question stays fast."""
        backends = self.backends
        if self.mode == "local" and len(backends) > 1:
            backends = [b for b in backends if b[0] == "fallback"]
        elif self.mode == "server":
            backends = [b for b in backends if b[0] == "primary"]
        last = None
        for name, client, model, effort in backends:
            try:
                kw = {"reasoning_effort": effort} if effort else {}
                r = client.chat.completions.create(
                    model=model, max_tokens=max_tokens, timeout=600,
                    messages=[{"role": "system", "content": system}, {"role": "user", "content": user}], **kw)
                out = (r.choices[0].message.content or "").strip()
                if name == "primary" and self.cfg.llm.ollama_context:
                    threading.Thread(target=self._rewarm_soon, daemon=True, name="llm-rewarm").start()
                return out
            except Exception as e:
                last = e
                log.warning("background completion on %s failed: %s", name, e)
        raise RuntimeError(f"no model could write it: {last}")

    def _rewarm_soon(self) -> None:
        try:
            if not Agent._active:
                self._warm(self.backends[0], self._warm_prefixes())
        except Exception as e:
            log.warning("re-warm after a background job failed: %s", e)

    # ----- main entry -----
    def ask(self, text: str, on_text: Callable[[str], None] | None = None) -> str:
        """Run one user turn. If on_text is given, the final answer's text is
        streamed to it as it is generated (used to start speaking early)."""
        prev = next((m.get("content") for m in reversed(self.history)
                     if m.get("role") == "assistant" and isinstance(m.get("content"), str)), "") or ""
        with Agent._active_lock:
            Agent._active += 1
        try:
            reply = self._ask_turn(text, on_text)
        finally:
            with Agent._active_lock:
                Agent._active -= 1
        if not self.cancelled.is_set():
            self._keep_note_promise(text, reply, prev)
            self._keep_trip_cancel(text)
        return reply

    def _keep_trip_cancel(self, text: str) -> None:
        """The user asked to cancel the watched trip but the model only said so without calling
        end_trip (it happened: "I've cancelled your trip" while the phone kept showing it). There's
        only ever one trip, so end it, whatever destination name (or misspelling) the user used."""
        trips = getattr(self.tools, "trips", None)
        if not trips or not trips.trip or "end_trip" in self.tools.turn_actions:
            return
        asked = text.split("\n\n(")[0].strip()
        if TRIP_CANCEL.search(asked) and not asked.endswith("?"):
            result = trips.end_trip()
            log.warning("model didn't end the trip it was asked to cancel; ended it: %s", result)

    def _keep_note_promise(self, text: str, reply: str, prev: str = "") -> None:
        """The user asked Jarvis to note/remember something but the model never called `remember`
        (small models sometimes just say "I've made a note"): save it, so the reply is true.
        Also the two-step version: "Take a note." -> "What should I note?" -> "<the note>"."""
        if "remember" in self.tools.turn_actions or self.tools.get("remember") is None:
            return
        asked = text.split("\n\n(")[0].strip()           # without the car note / clock
        m = NOTE_REQUEST.search(asked)
        if not m and NOTE_PROMPT.search(prev) and NOTE_CLAIM.search(reply) and len(asked.split()) >= 3:
            self.tools.run("remember", {"note": f"The user said: {asked[0].upper() + asked[1:]}", "lasting": True})
            log.warning("model didn't save the note it asked for; saved it: %s", asked[:60])
            return
        if not m or asked.endswith("?"):                  # "remember when we...?" is a question
            return
        fact = asked[m.end():].strip(" ,.:;-") or asked
        fact = fact[0].upper() + fact[1:] if fact else fact
        if len(fact.split()) < 3:                         # "remember this" etc.: nothing concrete
            return
        from .tools.memory_tools import one_time

        if one_time(fact) and not NOTE_CLAIM.search(reply):  # a one-off: the model offered a reminder instead
            return
        result = self.tools.run("remember", {"note": f"The user said: {fact}", "lasting": True})
        log.warning("model didn't save the note it was asked for; saved it: %s", result)

    def _ask_turn(self, text: str, on_text: Callable[[str], None] | None = None) -> str:
        # The clock goes in the user message (not the system prompt) so the
        # prompt prefix stays identical and the server can reuse its cache.
        t = datetime.now().astimezone()
        now = f"{t:%A, %B} {t.day}, {t.year}, " + t.strftime("%I:%M %p").lstrip("0")
        self.cancelled.clear()
        self.tools.turn_actions = []
        import time as _t

        self.tools.prev_turn_text, self.tools.prev_turn_at = self.tools.turn_text, self.tools.turn_at
        self.tools.turn_text, self.tools.turn_at = text, _t.time()
        # with several languages ([voice] languages), the one this request was spoken in: reply in it
        spoken = getattr(self, "spoken_language", "")
        said_in = f"; spoken in {spoken}" if spoken else ""
        self.history.append({"role": "user",
                             "content": f"{text}{self._relevant_notes(text)}\n\n(Current time: {now}{said_in})"})
        if self.mode == "claude" and self.claude:
            return self._ask_claude(on_text)
        if self.mode == "chatgpt" and self.chatgpt:
            return self._ask_chatgpt(on_text)
        if self.mode == "remote_jarvis" and self.remote_jarvis:
            return self._ask_remote_jarvis(on_text)
        if self.mode == "auto" and self.link is not None and self.link.active:
            try:                                   # linked: that Jarvis answers; this PC's AUTO order if it can't
                return self._ask_link(on_text)
            except Exception as e:  # noqa: BLE001
                log.warning("linked Jarvis unavailable (%s); answering here", e)
        after: list[str] = []
        if self.mode == "auto":
            # AUTO: the tiers before "local" in [llm] order, then the local models, then the ones after
            order = [t for t in self.order if self._tier_ready(t)]
            if "local" in order:
                cut = order.index("local")
                before, after = order[:cut], order[cut + 1:]
                reply = self._cloud_chain(before, on_text, last_resort=False)
                if reply is not None:
                    return reply
            elif order:                                   # local models left out of AUTO on purpose
                return self._cloud_chain(order, on_text, last_resort=True)
        schemas = self.tools.schemas()
        turn_start = len(self.history)          # history index just after this turn's user message
        seen: set[tuple[str, str]] = set()      # tool calls already made this turn (name, args)
        force_answer = False                    # next round: no tools, answer with what we have
        self._prefetch(text, seen)

        for round_ in range(self.cfg.llm.max_tool_rounds + 1):
            messages = [{"role": "system", "content": self._system_prompt()}, *self._trimmed_history()]
            try:
                content, tool_calls = self._complete(messages, [] if force_answer else schemas, on_text)
            except Exception as e:
                # Every local backend failed. In AUTO, the tiers after "local" in [llm] order come next.
                if after:
                    log.warning("Local models unavailable (%s); trying %s", e, ", ".join(after))
                    reply = self._cloud_chain(after, on_text, last_resort=True)
                    if reply is not None:
                        return reply
                raise

            if self.cancelled.is_set():
                # interrupted: keep what was said so far, run no tools
                reply = (content or "").strip()
                self.history.append({"role": "assistant",
                                     "content": (reply + " … [the user interrupted here]").strip()})
                return reply

            if tool_calls:
                self.history.append({
                    "role": "assistant",
                    "content": content or "",
                    "tool_calls": [
                        {"id": tc["id"], "type": "function",
                         "function": {"name": tc["name"], "arguments": tc["arguments"] or "{}"}}
                        for tc in tool_calls
                    ],
                })
                repeats = 0
                for tc in tool_calls:
                    key = (tc["name"], _norm_args(tc["arguments"]))
                    if key in seen:
                        # Small models sometimes re-call a tool they already have the answer from, over and
                        # over. Don't run it again; make the next round answer without tools.
                        repeats += 1
                        log.warning("repeated tool call %s(%s); answering from the earlier result",
                                    tc["name"], tc["arguments"])
                        self.history.append({"role": "tool", "tool_call_id": tc["id"], "content":
                                             "You already have this result above. Don't call it again; "
                                             "answer the user now from what you have."})
                        continue
                    seen.add(key)
                    result = self.tools.run(tc["name"], tc["arguments"])
                    log.info("tool %s(%s) -> %s", tc["name"], tc["arguments"], result[:200])
                    if self.on_tool:
                        self.on_tool(tc["name"], tc["arguments"] or "{}", result)
                    self.history.append({"role": "tool", "tool_call_id": tc["id"], "content": result[:6000]})
                if self.tools.declined:
                    # Don't let the model narrate a declined action (small models
                    # sometimes claim it happened anyway).
                    self.tools.declined = False
                    reply = "Understood. I haven't done that."
                    self.history.append({"role": "assistant", "content": reply})
                    return reply
                if repeats:
                    force_answer = True
                elif round_ + 1 >= self.cfg.llm.max_tool_rounds:
                    force_answer = True          # out of tool rounds: the last round must answer
                continue

            reply = (content or "").strip()
            if reply:
                self.history.append({"role": "assistant", "content": reply})
                return reply
            if force_answer:
                break
            force_answer = True                  # empty answer: one more try without tools

        reply = "I went round in circles on that one. Could you rephrase it?"
        # Keep the failed turn's tool chatter out of the history: a model that sees a past loop
        # tends to repeat it on the next question.
        del self.history[turn_start:]
        self.history.append({"role": "assistant", "content": reply})
        return reply

    def _prefetch_call(self, text: str) -> tuple[str, dict] | None:
        """The read-only look-up a request plainly needs, if any: (tool, arguments)."""
        from .tools import briefing, desk

        t = self.tools
        asked = text.split("\n\n(")[0]
        kind = briefing.wanted(asked)
        if kind and t.get("briefing"):
            return "briefing", {"kind": kind}
        if t.get("email_triage") and TRIAGE_RX.search(asked) and not re.search(
                r"\b(calendar|meetings?|schedule|news|headlines|weather|traffic|today's)\b", asked, re.I):
            m = re.search(r"\bsince\s+([\w: .]+?)(?:[?.!,]|$)", asked, re.I)
            return "email_triage", {"since": m.group(1).strip()} if m else {}
        if t.get("vip_list") and VIP_RX.search(asked) and not re.search(r"\b(add|remove|delete|turn|enable|disable)\b",
                                                                         asked, re.I):
            return "vip_list", {"action": "list"}
        home = getattr(t, "home", None)
        if home is not None and t.get("home"):
            from .tools.home_view import SHOW_RX

            if SHOW_RX.search(asked) and not getattr(t, "remote", False):
                return "home", {"action": "show"}
            if t.get("home_history"):          # "how long was the TV on today": the record, not the reading now
                from .tools import home_history

                kw = home_history.history_question(asked, home_history.reader(), home)
                if kw:
                    return "home_history", kw
            from .tools.home import status_question

            dev = status_question(asked, home)
            if dev:
                return "home", {"device": dev, "action": "status"}
        if t.get("network"):
            from .tools.fortigate import wanted as network_wanted

            kw = network_wanted(asked)
            if kw:
                return "network", kw
        if t.get("clipboard") and not getattr(t, "remote", False) and desk.wants_clipboard(asked):
            return "clipboard", {"action": "read"}
        mailer = getattr(t, "mailer", None)
        if mailer is not None and t.get("check_email") and mailer.wants_check(text):
            return "check_email", {}               # check_email reads account / folder from the user's words
        return None

    def _prefetch(self, text: str, seen: set) -> None:
        """Run a read-only look-up before the model answers when the request plainly needs it, so the
        model answers from real data. (It happened: "check for new messages in the Receipts folder"
        got "I've checked, there are none" with no look at all.) Now: new-email checks, "what needs
        me", briefings and wrap-ups, and the clipboard's text."""
        call = self._prefetch_call(text)
        if call is None:
            return
        name, kw = call
        import json as _json

        args = _json.dumps(kw)
        result = self.tools.run(name, args)
        log.info("prefetched %s -> %s", name, result[:200])
        if self.on_tool:
            self.on_tool(name, args, result)
        self.history.append({"role": "assistant", "content": "", "tool_calls": [
            {"id": f"prefetch_{name}", "type": "function", "function": {"name": name, "arguments": args}}]})
        self.history.append({"role": "tool", "tool_call_id": f"prefetch_{name}", "content": result[:8000]})
        seen.add((name, _norm_args(args)))

    def _cloud_chain(self, tiers: list[str], on_text, last_resort: bool) -> str | None:
        """Ask Claude / ChatGPT / Remote Jarvis in the given order until one answers. None if all failed, unless
        `last_resort`: then the last one's "I couldn't reach ..." reply is returned."""
        tiers = [t for t in tiers if t != "local" and self._tier_ready(t)]
        for i, t in enumerate(tiers):
            final = last_resort and i == len(tiers) - 1
            ask = {"claude": self._ask_claude, "chatgpt": self._ask_chatgpt,
                   "remote_jarvis": self._ask_remote_jarvis}[t]
            try:
                return ask(on_text, raise_errors=not final)
            except Exception as e:  # noqa: BLE001
                log.warning("%s unavailable (%s); trying the next in the AUTO order", t, e)
        return None

    def _ask_link(self, on_text) -> str:
        """Answer the pending user turn with the linked Jarvis (LINK TO ... and AUTO). Raises if it can't."""
        lk = self.link
        self._emit({"type": "backend", "name": "link", "model": lk.name, "status": "active"})
        try:
            reply = lk.ask(self.tools.turn_text or self.history[-1]["content"], on_text)
        except Exception as e:
            self._emit({"type": "backend", "name": "link", "status": "offline", "detail": str(e)[:160]})
            raise
        self.last_backend = "link"
        self.tools.declined = False
        self.history.append({"role": "assistant", "content": reply})
        return reply

    def _ask_remote_jarvis(self, on_text, raise_errors: bool = False) -> str:
        """Answer the pending user turn with another Jarvis (its remote API): what the user said goes as is."""
        rj = self.remote_jarvis
        self._emit({"type": "backend", "name": "remote_jarvis", "model": rj.label, "status": "active"})
        try:
            reply = rj.ask(self.tools.turn_text or self.history[-1]["content"], on_text)
            self.last_backend = "remote_jarvis"
        except Exception as e:
            log.warning("Remote Jarvis failed: %s", e)
            self._emit({"type": "backend", "name": "remote_jarvis", "status": "offline", "detail": str(e)[:160]})
            if raise_errors:
                raise
            self.last_backend = "remote_jarvis"
            reply = f"I couldn't reach the other Jarvis: {str(e)[:160]}"
        self.tools.declined = False
        self.history.append({"role": "assistant", "content": reply})
        return reply

    def _ask_chatgpt(self, on_text, raise_errors: bool = False) -> str:
        """Answer the pending user turn with ChatGPT (the user's plan via the Codex CLI)."""
        self._emit({"type": "backend", "name": "chatgpt", "model": self.chatgpt.label, "status": "active"})
        try:
            reply = self.chatgpt.ask(self._system_prompt(), self.history, on_text)
            self.last_backend = "chatgpt"
        except Exception as e:
            log.warning("ChatGPT failed: %s", e)
            self._emit({"type": "backend", "name": "chatgpt", "status": "offline", "detail": str(e)[:160]})
            if raise_errors:
                raise
            self.last_backend = "chatgpt"
            reply = f"I couldn't reach ChatGPT: {str(e)[:160]}"
        self.tools.declined = False
        self.history.append({"role": "assistant", "content": reply})
        return reply

    def _ask_claude(self, on_text, raise_errors: bool = False) -> str:
        """Answer the pending user turn with Claude (subscription via Claude Code)."""
        self._emit({"type": "backend", "name": "claude", "model": self.claude.model, "status": "active"})
        try:
            reply = self.claude.ask(self._system_prompt(), self.history, on_text)
            self.last_backend = "claude"
            self._emit({"type": "claude_usage", **(getattr(self.claude, "last_turn", None) or {}),
                        "model": self.claude.model,
                        "fast_spent": round(getattr(self.claude, "fast_spent", 0.0), 4)})
        except Exception as e:
            log.warning("Claude failed: %s", e)
            self._emit({"type": "backend", "name": "claude", "status": "offline", "detail": str(e)[:160]})
            if raise_errors:
                raise
            self.last_backend = "claude"
            reply = f"I couldn't reach Claude: {str(e)[:160]}"
        self.tools.declined = False
        self.history.append({"role": "assistant", "content": reply})
        return reply
