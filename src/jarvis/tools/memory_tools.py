"""Tools exposing long-term memory and reminders to the model."""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from . import ToolRegistry, params


def _parse_due(when: str = "", in_minutes: float | None = None) -> datetime:
    now = datetime.now().astimezone()
    if in_minutes is not None:
        return now + timedelta(minutes=float(in_minutes))
    if not when:
        raise ValueError("Give either 'when' (ISO date/time) or 'in_minutes'.")
    due = datetime.fromisoformat(when.strip().replace("Z", "+00:00"))
    if due.tzinfo is None:
        due = due.replace(tzinfo=now.tzinfo)
    return due


def _friendly(dt: datetime) -> str:
    now = datetime.now().astimezone()
    day = "today" if dt.date() == now.date() else (
        "tomorrow" if dt.date() == (now + timedelta(days=1)).date() else dt.strftime("%A, %B %d").replace(" 0", " ")
    )
    return f"{day} at {dt.strftime('%I:%M %p').lstrip('0')}"


# Something happening once, at a time ("the kids are to be picked up at 4 o'clock", "call Dave tomorrow"):
# that's a reminder, not a lasting fact. Weekdays and dates aren't here: "trash goes out on Tuesdays" and
# "Mom's birthday is March 3" are lasting.
ONE_TIME = re.compile(
    r"\b(?:today|tonight|tomorrow|this (?:morning|afternoon|evening|week|weekend)|next week|later today|"
    r"in (?:an? |\d+ )(?:minutes?|hours?|days?)|"
    r"at \d{1,2}(?::\d{2})?\s*(?:o'?clock|[ap]\.?\s?m\.?)|at (?:noon|midnight))\b", re.I)


def one_time(note: str) -> str:
    """The words that make a note sound like a one-off ('at 4 o'clock'), or ''."""
    m = ONE_TIME.search(note or "")
    return m.group(0) if m else ""


def register(reg: ToolRegistry, cfg, memory) -> None:
    def remember(note: str, lasting: bool = False) -> str:
        note = (note or "").strip()
        when = one_time(note)
        if when and not lasting:
            return (f"NOT SAVED: this sounds like a one-time thing ('{when}'), not a lasting fact. Ask the user "
                    "whether they want a reminder (set_reminder) instead. If they want it kept as a note anyway, "
                    "call remember again with lasting=true.")
        nid, new = memory.remember_once(note)
        return f"Saved to memory (note {nid})." if new else f"Already in memory (note {nid}); not saved again."

    def recall(query: str) -> list[dict] | str:
        hits = memory.recall(query)
        return hits or "Nothing relevant found in memory."

    def list_notes() -> list[dict] | str:
        return memory.list_notes() or "Memory is empty."

    def forget(about: str) -> str:
        hits = memory.recall(about, limit=1)
        if not hits:
            return f"No saved note matches {about!r}."
        note = hits[0]
        memory.forget(note["id"])
        return f"Deleted the note: {note['note']}"

    def forget_prompt(args: dict) -> str:
        hits = memory.recall(str(args.get("about", "")), limit=1)
        return f"Delete memory note: \"{hits[0]['note']}\"?" if hits else "Delete (no matching note found)?"

    def set_reminder(text: str, when: str = "", in_minutes: float | None = None) -> str:
        due = _parse_due(when, in_minutes)
        if due < datetime.now().astimezone() - timedelta(minutes=1):
            return f"That time ({due.isoformat()}) is in the past. Ask the user to clarify."
        rid = memory.add_reminder(text.strip(), due)
        return f"Reminder {rid} set for {_friendly(due)}: {text.strip()}"

    def list_reminders() -> list[dict] | str:
        items = memory.pending_reminders()
        if not items:
            return "No upcoming reminders."
        return [{"id": r["id"], "text": r["text"], "due": _friendly(datetime.fromisoformat(r["due"]))} for r in items]

    def cancel_reminder(reminder_id: int) -> str:
        return "Cancelled." if memory.cancel_reminder(int(reminder_id)) else f"No pending reminder {reminder_id}."

    def recall_or_list(query: str = "") -> list[dict] | str:
        return recall(query) if query.strip() else list_notes()

    def reminders(cancel_id: int | None = None) -> list[dict] | str:
        if cancel_id is not None:
            return cancel_reminder(cancel_id)
        return list_reminders()

    reg.add(
        "remember",
        "Save a lasting fact about the user to long-term memory (preferences, people, spellings of "
        "names...). Call it whenever the user asks you to remember or note something; never say you "
        "noted something without calling it. Not for one-off requests or tasks (e.g. 'send an email'), "
        "and not for something happening once at a time (use set_reminder). Pronunciations are spoken from "
        "then on when written as 'X is pronounced Y'.",
        params({"note": {"type": "string", "description": "Self-contained statement"},
                "lasting": {"type": "boolean", "description": "true only when the user confirmed a one-time "
                            "item should be kept as a note"}}, ["note"]),
        remember,
    )
    reg.add(
        "recall",
        "Search long-term memory for things the user told you before. Empty query lists recent notes.",
        params({"query": {"type": "string"}}),
        recall_or_list,
    )
    reg.add(
        "forget",
        "Delete the saved note best matching a short description (user confirms).",
        params({"about": {"type": "string"}}, ["about"]),
        forget,
        confirm=True,
        confirm_prompt=forget_prompt,
    )
    reg.add(
        "set_reminder",
        "Set a spoken reminder. Use in_minutes for relative times, else 'when' as local "
        "ISO date-time like 2026-11-22T15:00.",
        params({
            "text": {"type": "string"},
            "when": {"type": "string"},
            "in_minutes": {"type": "number"},
        }, ["text"]),
        set_reminder,
    )
    reg.add(
        "reminders",
        "List upcoming reminders, or cancel one by passing its cancel_id.",
        params({"cancel_id": {"type": "integer"}}),
        reminders,
    )
