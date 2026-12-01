"""How Jarvis addresses the user in its own messages ("Sir, the dishwasher has finished").

Messages in the code are written with "sir" in them; before they're said or shown they are rewritten for
[assistant] user_name: "sir" stays "sir", a name replaces it ("Sam, the dishwasher has finished"), and with
no user_name the address is dropped ("The dishwasher has finished.").
"""

from __future__ import annotations

import re

ADDRESS = ""

_LEAD = re.compile(r"(^|(?<=[.!?]\s))Sir, (\S)")
_TAIL = re.compile(r", sir\b")


def set_address(name: str | None) -> None:
    global ADDRESS
    ADDRESS = (name or "").strip()


def sir(text):
    """'Sir, the X' / 'Okay, sir, I won't.' / 'at the door, sir.' for the configured address."""
    if not isinstance(text, str) or "sir" not in text.lower():
        return text
    a = ADDRESS
    if a.lower() == "sir":
        return text
    if a:
        cap = a[0].upper() + a[1:]
        text = _LEAD.sub(lambda m: f"{m.group(1)}{cap}, {m.group(2)}", text)
        return _TAIL.sub(f", {a}", text)
    text = _LEAD.sub(lambda m: m.group(1) + m.group(2).upper(), text)
    return _TAIL.sub("", text)


def attach(cfg) -> None:
    """Use [assistant] user_name now, and follow it when it's changed by voice."""
    set_address(getattr(cfg.assistant, "user_name", ""))
    from . import settings

    def follow(key, value):
        if key == "user_name":
            set_address(str(value))

    if follow not in settings.listeners:
        settings.listeners.append(follow)
