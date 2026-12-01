"""Desk helpers: clipboard actions and the to-do list.

clipboard  "make this more professional" / "summarize what I copied": Jarvis reads the clipboard,
           the model rewrites it, and the result goes back on the clipboard ready to paste.
todo       quick capture: "add to my list: call the insurance agent", "what's on my list?",
           "mark 2 done". Kept in data/todo.json (separate from memory notes, which are facts).
"""

from __future__ import annotations

import json
import logging
import re
import threading
from datetime import datetime

from ..config import PROJECT_ROOT
from . import ToolRegistry, params

log = logging.getLogger(__name__)
TODO_PATH = PROJECT_ROOT / "data" / "todo.json"
MAX_CLIP = 12000


# ---------------------------------------------------------------- clipboard
def read_clipboard() -> str:
    import win32clipboard as cb

    cb.OpenClipboard()
    try:
        if cb.IsClipboardFormatAvailable(cb.CF_UNICODETEXT):
            return cb.GetClipboardData(cb.CF_UNICODETEXT) or ""
        return ""
    finally:
        cb.CloseClipboard()


def write_clipboard(text: str) -> None:
    import win32clipboard as cb

    cb.OpenClipboard()
    try:
        cb.EmptyClipboard()
        cb.SetClipboardData(cb.CF_UNICODETEXT, text)
    finally:
        cb.CloseClipboard()


CLIP_RX = re.compile(r"\b(clipboard|what i (?:just )?copied|the (?:text|thing) i (?:just )?copied|copied text)\b|"
                     r"^\W*(?:(?:hey )?jarvis\W+)?(?:please |can you |could you )?"
                     r"(?:make|turn|rewrite|rephrase|reword|summari[sz]e|shorten|tighten|proofread|fix|translate|"
                     r"clean up|polish|format)\s+(?:this|that|it)\b", re.I)


def wants_clipboard(text: str) -> bool:
    """A request about the clipboard's text ("make this more professional", "summarize what I copied")."""
    t = text.split("\n\n(")[0]
    if re.search(r"\b(remind|reminder|calendar|send|reply|check|read me|note that|remember|to-?do|my list)\b", t, re.I):
        return False
    return bool(CLIP_RX.search(t))


def clipboard(action: str = "read", text: str = "", **_) -> str:
    a = (action or "read").lower()
    if a == "write":
        if not text.strip():
            return "NOT DONE: nothing to put on the clipboard."
        try:
            write_clipboard(text)
        except Exception as e:
            return f"Couldn't write the clipboard: {e}"
        return ("DONE: the result is on the clipboard. Tell the user in one short sentence that it's ready to "
                "paste; don't read it out unless they asked.")
    try:
        got = read_clipboard()
    except Exception as e:
        return f"Couldn't read the clipboard: {e}"
    if not got.strip():
        return "The clipboard has no text. Tell the user to copy the text first."
    cut = got[:MAX_CLIP] + ("\n…(cut off)" if len(got) > MAX_CLIP else "")
    return (f"Clipboard text ({len(got)} characters):\n<<<\n{cut}\n>>>\n\nDo what the user asked with this text "
            "(rewrite, summarize, turn into bullets...). Then call clipboard with action=write and the finished "
            "text, and just say it's on the clipboard (a summary may also be said aloud if they asked for one).")


# ---------------------------------------------------------------- to-do list
class TodoList:
    def __init__(self, path=TODO_PATH):
        self.path = path
        self._lock = threading.Lock()
        try:
            self.items: list[dict] = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.items = []

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.items, indent=1), encoding="utf-8")
            tmp.replace(self.path)
        except OSError as e:
            log.warning("could not save the to-do list: %s", e)

    def open(self) -> list[dict]:
        return [x for x in self.items if not x.get("done")]

    def add(self, text: str) -> dict:
        with self._lock:
            item = {"text": text.strip(), "added": datetime.now().astimezone().isoformat(timespec="minutes"),
                    "done": False}
            self.items.append(item)
            self._save()
        return item

    def finish(self, number: int = 0, text: str = "", remove: bool = False) -> dict | None:
        with self._lock:
            open_ = self.open()
            hit = None
            if number and 1 <= int(number) <= len(open_):
                hit = open_[int(number) - 1]
            elif text.strip():
                words = set(re.findall(r"\w+", text.lower())) - {"the", "a", "to", "my", "on", "list"}
                scored = [(len(words & set(re.findall(r"\w+", x["text"].lower()))), x) for x in open_]
                best = max(scored, key=lambda s: s[0], default=(0, None))
                hit = best[1] if best[0] else None
            if hit is None:
                return None
            if remove:
                self.items.remove(hit)
            else:
                hit["done"] = True
                hit["finished"] = datetime.now().astimezone().isoformat(timespec="minutes")
            # keep finished items a week, for "what did I get done"
            self.items = [x for x in self.items if not x.get("done") or
                          (datetime.now().astimezone() - datetime.fromisoformat(x["finished"])).days < 7]
            self._save()
        return hit


def register(reg: ToolRegistry, cfg) -> None:
    todo = TodoList()
    reg.todo = todo

    def todo_tool(action: str = "list", text: str = "", number: int = 0, **_) -> str:
        a = (action or "list").lower()
        if a == "add":
            if not text.strip():
                return "NOT DONE: what should go on the list? Ask the user."
            todo.add(text)
            return f"Added to the to-do list ({len(todo.open())} open): {text.strip()}"
        if a in ("done", "complete", "finish", "remove", "delete"):
            hit = todo.finish(number, text, remove=a in ("remove", "delete"))
            if hit is None:
                return "Which item? " + todo_tool("list")
            return f"{'Removed' if a in ('remove', 'delete') else 'Done'}: {hit['text']}"
        items = todo.open()
        if not items:
            return "The to-do list is empty."
        return "To-do list:\n" + "\n".join(f"{i}. {x['text']}" for i, x in enumerate(items, 1))

    if __import__("sys").platform == "win32":
        reg.add("clipboard",
                "The Windows clipboard: action=read gets the text the user copied (for 'make this more "
                "professional', 'summarize what I copied', 'turn this into bullets'); action=write puts the "
                "finished text back, ready to paste.",
                params({"action": {"type": "string"}, "text": {"type": "string"}}), clipboard)
    reg.add("todo",
            "The user's to-do list (quick capture, not memory): action=add with text ('add to my list: call "
            "the insurance agent', 'to-do: ...'); action=list ('what's on my list?'); action=done or remove "
            "with number or text.",
            params({"action": {"type": "string"}, "text": {"type": "string"}, "number": {"type": "integer"}}),
            todo_tool)
