"""Settings Jarvis may change about itself on request ("change your greeting to ...").

Changes are saved to data/user_settings.json, which is applied on top of
config.toml at every start, so config.toml itself is never rewritten. Only the
settings listed in SETTINGS can be changed this way. Listeners (the voice loop)
apply speech changes immediately.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from dataclasses import dataclass
from typing import Any, Callable

from .config import PROJECT_ROOT

log = logging.getLogger(__name__)
OVERRIDES = PROJECT_ROOT / "data" / "user_settings.json"
_lock = threading.Lock()
listeners: list[Callable[[str, Any], None]] = []

# Kokoro English voices by first name (b = British, a = American; m/f).
VOICES = {n.split("_", 1)[1]: n for n in (
    "bm_daniel", "bm_george", "bm_lewis", "bm_fable", "bf_emma", "bf_isabella", "bf_alice", "bf_lily",
    "am_michael", "am_adam", "am_eric", "am_liam", "am_onyx", "am_echo", "am_fenrir", "am_puck",
    "af_heart", "af_bella", "af_nicole", "af_sarah", "af_sky", "af_nova", "af_river", "af_jessica",
    "af_kore", "af_aoede", "af_alloy")}

# Phonon's English catalog voices (used when tts_engine = "phonon"), by lower-case name.
PHONON_BRITISH = ("Alfie", "Edwin", "Hugh", "Spencer", "Teddy", "Toby",
                  "Bryony", "Elodie-Rose", "Freya", "Imogen", "Lottie", "Maeve", "Pippa")
PHONON_VOICES = {n.lower(): n for n in PHONON_BRITISH + (
    "Easton", "Micah", "Miles", "Preston", "Russell", "Trevor",
    "Delia", "Everly", "Hadley", "Harper", "Juniper", "Zoey")}


def _engine(cfg) -> str:
    return str(getattr(getattr(cfg, "voice", None), "tts_engine", "kokoro") or "kokoro").lower()


def _voice_fits(engine: str, voice: str) -> bool:
    """A Kokoro voice for Kokoro, a Phonon voice for Phonon (Piper takes its own model names)."""
    if engine == "phonon":
        return str(voice).lower() in PHONON_VOICES
    if engine == "kokoro":
        return voice in VOICES.values()
    return True


@dataclass
class Setting:
    section: str           # attribute of Config ("assistant" / "voice")
    field: str
    kind: type
    help: str
    lo: float | None = None
    hi: float | None = None


SETTINGS: dict[str, Setting] = {
    "greeting": Setting("assistant", "greeting", str,
                        "What the assistant says when it starts. {user} = the user's name, {name} = the assistant's name. "
                        "Empty = the default greeting."),
    "user_name": Setting("assistant", "user_name", str, "What the assistant calls the user."),
    "humor": Setting("assistant", "humor", int,
                     "How much sarcasm and humor: 0 = strictly professional, 5 = dry wit, 10 = maximum sass.", 0, 10),
    "personality": Setting("assistant", "personality", str,
                           "Extra personality / style instructions in the user's words (e.g. 'call me sir', "
                           "'be more formal'). Empty = none."),
    "speech_speed": Setting("voice", "tts_speed", float, "Speaking pace: 1.0 normal, 1.2 brisk.", 0.7, 1.6),
    "comma_pause": Setting("voice", "comma_pause", float,
                           "Length of pauses at commas inside a sentence: 1.0 = the voice's natural pause, "
                           "0.5 = half, 0.25 = very short.", 0.1, 1.0),
    "voice": Setting("voice", "tts_voice", str,
                     "The assistant's voice. Kokoro engine: " + ", ".join(sorted(VOICES)) + " (British: daniel, "
                     "george, lewis, fable, emma, isabella, alice, lily). Phonon engine: " + ", ".join(sorted(
                         PHONON_VOICES.values())) + " (British: " + ", ".join(PHONON_BRITISH) + ")."),
    "follow_up_seconds": Setting("voice", "follow_up_seconds", float,
                                 "How long the assistant keeps listening for a follow-up after answering.", 0, 20),
    "end_of_speech_pause": Setting("voice", "silence_seconds", float,
                                   "How long a pause means the user has finished talking (shorter = faster "
                                   "replies, but may cut the user off).", 0.3, 3.0),
    "music_volume_while_speaking": Setting("voice", "duck_percent", int,
                                           "How loud other apps (music, videos) stay while the assistant talks, as a "
                                           "percent of their volume: 20 = quiet, 0 = silent, 100 = not lowered.",
                                           0, 100),
}


def _load() -> dict:
    try:
        return json.loads(OVERRIDES.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def apply_overrides(cfg) -> None:
    """Apply saved settings to a freshly loaded config."""
    for key, value in _load().items():
        s = SETTINGS.get(key)
        if s is not None:
            if key == "voice" and not _voice_fits(_engine(cfg), value):
                # saved for another engine (e.g. a Kokoro voice after switching to Phonon): config.toml wins
                log.info("saved voice %r isn't a %s voice; using config.toml's", value, _engine(cfg))
                continue
            try:
                setattr(getattr(cfg, s.section), s.field, s.kind(value))
            except (TypeError, ValueError, AttributeError):
                log.warning("ignoring saved setting %s=%r", key, value)


def _coerce(key: str, s: Setting, value: Any, engine: str = "kokoro") -> Any:
    if s.kind is str:
        v = str(value).strip()
        if key == "voice":
            name = re.sub(r"(?i)['’]s\b|\bvoice\b", "", v).strip().lower()
            if engine == "phonon":
                if name in PHONON_VOICES:
                    return PHONON_VOICES[name]
                raise ValueError("unknown voice; choose from " + ", ".join(sorted(PHONON_VOICES.values()))
                                 + " (British: " + ", ".join(PHONON_BRITISH) + ")")
            if name in VOICES:
                return VOICES[name]
            if name in VOICES.values():
                return name
            raise ValueError("unknown voice; choose from " + ", ".join(sorted(VOICES)))
        if v.lower() in ("default", "reset", "none", "nothing"):
            return ""
        return v[:400]
    words = {"normal": 1.0, "default": 1.0}
    try:
        v = s.kind(words.get(str(value).strip().lower(), value))
    except (TypeError, ValueError):
        raise ValueError(f"{key} needs a number")
    if s.lo is not None and not (s.lo <= v <= s.hi):
        raise ValueError(f"{key} must be between {s.lo:g} and {s.hi:g}")
    return v


def change(cfg, key: str, value: Any) -> str:
    key = key.strip().lower().replace(" ", "_")
    s = SETTINGS.get(key)
    if s is None:
        return f"I can't change '{key}'. Changeable settings: {', '.join(SETTINGS)}."
    try:
        v = _coerce(key, s, value, _engine(cfg))
    except ValueError as e:
        return f"Not changed: {e}."
    section = getattr(cfg, s.section)
    old = getattr(section, s.field)
    setattr(section, s.field, v)
    with _lock:
        data = _load()
        data[key] = v
        OVERRIDES.parent.mkdir(parents=True, exist_ok=True)
        OVERRIDES.write_text(json.dumps(data, indent=2), encoding="utf-8")
    for fn in list(listeners):
        try:
            fn(key, v)
        except Exception:
            log.exception("settings listener failed for %s", key)
    log.info("setting %s: %r -> %r", key, old, v)
    shown = v if v != "" else "(default)"
    return f"Saved: {key} is now {shown!r} (was {old!r})."


def describe(cfg) -> str:
    lines = []
    for key, s in SETTINGS.items():
        v = getattr(getattr(cfg, s.section), s.field)
        lines.append(f"- {key} = {v!r}: {s.help}")
    return "Current settings:\n" + "\n".join(lines)


def register(reg, cfg) -> None:
    from .tools import params

    reg.add(
        "change_setting",
        "ONLY when the user explicitly tells you to change how you behave or sound (e.g. 'change your "
        "greeting to ...', 'talk faster', 'less sarcasm', 'use George's voice', 'call me boss'). Never on "
        "your own initiative. humor is 0-10; speech_speed about 0.8-1.4 (current value from get_settings).",
        params({"setting": {"type": "string", "enum": list(SETTINGS)},
                "value": {"type": "string", "description": "New value ('default' resets text settings)"}},
               ["setting", "value"]),
        lambda setting, value: change(cfg, setting, value),
    )
    reg.add(
        "get_settings",
        "Your current adjustable settings with their values and allowed ranges (voices, etc.).",
        params({}),
        lambda: describe(cfg),
    )
