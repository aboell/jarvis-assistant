"""Pronunciations the user taught Jarvis ("remember Siobhan is pronounced Shivawn", "MPH is read as miles per hour").

They're saved as ordinary memory notes; this module reads the ones that say how to pronounce something and
applies them to everything Jarvis speaks (the desk voice and the car app), whatever words the model chose.
"""

from __future__ import annotations

import re
import threading

_lock = threading.Lock()
_rules: list[tuple[re.Pattern, str]] = []

_SAID = re.compile(r"^\s*(?:the user said:\s*)?(?:remember\s+(?:that\s+)?)?", re.I)
_FORMS = [
    # "Siobhan is pronounced Shivawn", "MPH should be read as miles per hour", "Nguyen is said like win"
    re.compile(r"^(?P<k>.+?)\s+(?:is|are|should be|must be|gets|get)\s+(?:pronounced|said|read|spoken)"
               r"(?:\s+(?:out\s+)?(?:as|like))?\s+(?P<v>.+)$", re.I),
    # "pronounce Siobhan as Shivawn", "say MPH as miles per hour"
    re.compile(r"^(?:pronounce|say|read)\s+(?P<k>.+?)\s+(?:as|like)\s+(?P<v>.+)$", re.I),
]


def _clean(s: str) -> str:
    return s.strip().strip("\"'“”‘’.,;:!").strip()


def _word(key: str) -> str:
    """'Si-O-B-H-A-N' (spelled out) -> 'SiOBHAN'; anything else unchanged."""
    parts = key.split("-")
    if len(parts) > 2 and all(1 <= len(p) <= 2 for p in parts):
        return "".join(parts)
    return key


def parse(note: str) -> tuple[str, str] | None:
    """(written, spoken) if the note says how to pronounce something, else None."""
    text = _clean(_SAID.sub("", note or ""))
    for form in _FORMS:
        m = form.match(text)
        if m:
            k, v = _word(_clean(m.group("k"))), _clean(m.group("v"))
            if k and v and len(k) <= 40 and len(v) <= 60 and k.lower() != v.lower() and len(k.split()) <= 4:
                return k, v
    return None


def set_from_notes(notes: list[str]) -> dict[str, str]:
    """Replace the rules with the pronunciation notes among `notes` (a later note wins). Returns them."""
    found: dict[str, str] = {}
    for n in notes:
        p = parse(n)
        if p:
            found[p[0].lower()] = p[1]
    rules = [(re.compile(rf"(?<![\w-]){re.escape(k)}(?![\w-])", re.I), v)
             for k, v in sorted(found.items(), key=lambda kv: -len(kv[0]))]
    with _lock:
        _rules[:] = rules
    return found


def apply(text: str) -> str:
    with _lock:
        rules = list(_rules)
    for rx, spoken in rules:
        text = rx.sub(spoken.replace("\\", r"\\"), text)
    return text


def watch(memory) -> None:
    """Load the pronunciations from memory now and again whenever a note is saved or deleted."""
    def load():
        set_from_notes([n["note"] for n in memory.all_notes()])

    load()
    memory.listeners.append(load)
