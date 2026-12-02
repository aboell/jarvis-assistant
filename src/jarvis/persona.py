"""The assistant's persona: its name, its wake phrase, and how it addresses the user.

* name(): [assistant] name ("Jarvis" by default). Messages the user sees or hears use it, so a renamed
  assistant ("Friday") doesn't say "Jarvis" anywhere. Internal names (the project, files, settings keys,
  Start-Jarvis.cmd) stay "Jarvis".
* wake_phrase(): what to say to wake it, from [voice] wake_word. The built-in wake words are "Hey Jarvis",
  "Alexa" and "Hey Mycroft"; any other phrase needs a custom wake-word model (docs/wake-word.md), so
  renaming the assistant does not change the wake phrase by itself.
* sir(): messages in the code are written with "sir" in them; before they're said or shown they are
  rewritten for [assistant] user_name: "sir" stays "sir", a name replaces it ("Sam, the dishwasher has
  finished"), and with no user_name the address is dropped ("The dishwasher has finished.").
"""

from __future__ import annotations

import re
from pathlib import Path

ADDRESS = ""
NAME = "Jarvis"
WAKE = "Hey Jarvis"
BUILTIN_WAKE = {"hey_jarvis": "Hey Jarvis", "alexa": "Alexa", "hey_mycroft": "Hey Mycroft"}
# the word "Jarvis", but not inside names of files or programs (Start-Jarvis.cmd, X-Jarvis-Token, Jarvis.exe)
_NAME_RX = re.compile(r"(?<![-/\\\w])Jarvis(?![-\w]|\.\w)")


def name() -> str:
    return NAME


def named(text):
    """Replace "Jarvis" in one of Jarvis's own messages with the configured name. Only for text written
    in the code, never for the user's content (an email or file about "Jarvis" stays as it is)."""
    if not isinstance(text, str) or NAME == "Jarvis" or "Jarvis" not in text:
        return text
    return _NAME_RX.sub(NAME, text)


def wake_phrase(wake_word: str | None, phrase: str | None = None) -> str:
    """The phrase to say: [voice] wake_phrase if set, a built-in model's phrase, or one made from a custom
    model's file name ("hey_friday_v0.1.onnx" -> "Hey Friday")."""
    if phrase and phrase.strip():
        return phrase.strip()
    w = (wake_word or "hey_jarvis").strip()
    if w in BUILTIN_WAKE:
        return BUILTIN_WAKE[w]
    stem = re.sub(r"_v\d+(\.\d+)*$", "", Path(w).stem)
    return " ".join(p.capitalize() for p in stem.replace("-", "_").split("_") if p) or "Hey Jarvis"


def set_name(assistant_name: str | None, wake_word: str | None = None, phrase: str | None = None) -> None:
    global NAME, WAKE
    NAME = (assistant_name or "").strip() or "Jarvis"
    WAKE = wake_phrase(wake_word, phrase)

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
    """Use [assistant] name and user_name and [voice] wake_word now; follow user_name when it's changed by voice."""
    set_address(getattr(cfg.assistant, "user_name", ""))
    voice = getattr(cfg, "voice", None)
    set_name(getattr(cfg.assistant, "name", ""), getattr(voice, "wake_word", None),
             getattr(voice, "wake_phrase", None))
    from . import settings

    def follow(key, value):
        if key == "user_name":
            set_address(str(value))

    if follow not in settings.listeners:
        settings.listeners.append(follow)
