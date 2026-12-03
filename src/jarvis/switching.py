"""Spoken / typed commands that pick which AI answers ("switch to Claude").

These are handled in code before anything reaches a language model, so they
work instantly and still work when a backend is down. Only short, whole
commands match ("switch to this PC", "use Claude Opus", "back to auto");
a request that merely mentions a backend ("use this PC to open Spotify") is
left alone. A switch may be followed by a request: "switch to Claude and
tell me the weather".
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# --- targets (Whisper often hears "Claude" as "cloud", "clod" or "clyde")
_CLAUDE = r"(?:claude|claud|cloud|clod|clyde|clawed|anthropic)"
_CLAUDE_MODEL = r"opus|sonnet|sonet|haiku"
_TARGETS = {
    "claude": rf"(?:{_CLAUDE}(?:\s+(?P<cm1>{_CLAUDE_MODEL}))?|(?P<cm2>{_CLAUDE_MODEL})|(?:my\s+|the\s+)?(?:claude\s+)?subscription)",
    "local": r"(?:this|the|my)\s+(?:pc|p\.?\s?c\.?|computer|desktop|laptop|machine|mac|macbook)|local(?:ly)?|the\s+local\s+(?:model|ai|a\.?\s?i\.?)"
             r"|local\s+(?:model|ai|a\.?\s?i\.?)|gemma|lm\s+studio",
    "server": r"(?:the\s+|my\s+)?(?:ai|a\.?\s?i\.?|gpu|blackwell)\s+server|(?:the\s+|my\s+)?server|(?:the\s+)?blackwell|qwen|quen",
    "auto": r"auto(?:matic)?(?:\s+(?:mode|routing|selection))?|automatic(?:ally)?|(?:the\s+)?default",
}
_TARGET = "|".join(f"(?P<{k}>{v})" for k, v in _TARGETS.items())

_LEAD = r"(?:(?:hey\s+)?jarvis[,.!]?\s+)?(?:(?:please|ok(?:ay)?|now|can\s+you|could\s+you|would\s+you|i\s+want\s+(?:you\s+)?to|let'?s)[,]?\s+)*"
_VERB = (r"(?:switch(?:\s+(?:over|back))?\s+to|change(?:\s+over)?\s+to|go(?:\s+back)?\s+to|move\s+to|flip\s+to|"
         r"(?:start\s+)?us(?:e|ing)|back\s+to|talk\s+to|run\s+on|set\s+(?:the\s+)?(?:ai|a\.?\s?i\.?|model|brain|mode|routing)\s+to)")
_TAIL = r"(?:\s+(?:mode|model|ai|a\.?\s?i\.?|instead|please|now|for\s+now|from\s+now\s+on|again))*"
_SWITCH = re.compile(
    rf"^\s*{_LEAD}{_VERB}\s+(?:{_TARGET}){_TAIL}\s*(?:[.!?,;:]+\s*|\s+|$)(?:(?:and|then)\s+(?:then\s+)?(?P<rest>.+))?$",
    re.I,
)
_STATUS = re.compile(
    r"^\s*(?:(?:hey\s+)?jarvis[,.!]?\s+)?(?:which|what)\s+(?:ai|a\.?\s?i\.?|model|brain|backend)\s+"
    r"(?:are\s+(?:you|we)\s+(?:using|on|running(?:\s+on)?)|is\s+(?:answering|active|in\s+use|this))\s*\??\s*$",
    re.I,
)

LABELS = {"auto": "automatic routing", "server": "the AI server", "local": "this PC", "claude": "Claude"}
if __import__("sys").platform == "darwin":
    LABELS["local"] = "this Mac"


@dataclass
class Switch:
    mode: str | None = None          # auto | server | local | claude ; None = status question
    claude_model: str | None = None  # haiku | sonnet | opus
    rest: str = ""                   # request that followed the switch, if any


def parse(text: str) -> Switch | None:
    """Return the switch command in `text`, or None if it isn't one."""
    t = " ".join(text.strip().split())
    if _STATUS.match(t):
        return Switch()
    m = _SWITCH.match(t)
    if not m:
        return None
    mode = next(k for k in _TARGETS if m.group(k))
    cmodel = (m.group("cm1") or m.group("cm2") or "").lower().replace("sonet", "sonnet") or None
    return Switch(mode=mode, claude_model=cmodel, rest=(m.group("rest") or "").strip())


def describe(agent) -> str:
    """One spoken sentence saying which AI is selected."""
    mode = getattr(agent, "mode", "auto")
    if mode == "claude" and agent.claude:
        return f"I'm using Claude {agent.claude.model.capitalize()}."
    if mode == "chatgpt" and getattr(agent, "chatgpt", None):
        return "I'm using ChatGPT."
    if mode == "remote_jarvis" and getattr(agent, "remote_jarvis", None):
        return "I'm passing questions to Remote Jarvis."
    if mode == "auto":
        names = {"local": "your own models", "claude": "Claude", "chatgpt": "ChatGPT", "remote_jarvis": "Remote Jarvis"}
        order = [names[t] for t in getattr(agent, "order", ["local"])
                 if t in names and (t == "local" or getattr(agent, t, None))]
        if len(order) <= 1:
            return f"Automatic routing: the AI server first, {LABELS['local']} when it's busy."
        return "Automatic routing: " + ", then ".join(order) + "."
    return f"I'm using {LABELS.get(mode, mode)}."


def apply(sw: Switch, agent, ctl=None) -> str:
    """Apply a parsed switch; returns the sentence to say back."""
    if sw.mode is None:
        return describe(agent)
    if sw.mode == "claude" and not agent.claude:
        return "Claude isn't enabled. Turn it on under llm dot claude in the config file."
    change: dict = {"mode": sw.mode}
    if sw.claude_model:
        change["claude_model"] = sw.claude_model
    if ctl is not None:
        ctl.update(change)               # also updates the HUD
    else:
        agent.mode = sw.mode
        if sw.claude_model:
            agent.claude.set_options(model=sw.claude_model)
    if sw.mode == "claude":
        reply = f"Switching to Claude {agent.claude.model.capitalize()}."
        if agent.claude.fast_active:
            reply += " Fast mode is on, so this uses usage credits."
        return reply
    if sw.mode == "auto":
        return "Back to automatic routing."
    return f"Switching to {LABELS[sw.mode]}."
