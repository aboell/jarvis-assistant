"""Focus mode and the VIP list.

Focus mode ("focus for 90 minutes"): new-email announcements are held, except mail from an enabled
VIP; when the time is up Jarvis says in one sentence what arrived. Meeting notes turn it on too,
for as long as they run.

The VIP list (data/vips.json) is edited by voice ("update VIP list", "add Dave Smith", "turn off
all VIPs") or in the HUD's FOCUS · VIP panel. An entry has a name, an email address, or both:
  - email "dave@acme.com" matches that address; "@acme.com" matches anyone at that domain
  - name "Dave Smith" matches a sender whose display name holds those words
Disabled entries are kept but don't break through.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from datetime import datetime, timedelta

from ..config import PROJECT_ROOT
from . import ToolRegistry, params

log = logging.getLogger(__name__)
VIP_PATH = PROJECT_ROOT / "data" / "vips.json"
LISTENERS: list = []          # fn(event dict) -> the HUD ({"type": "vips", ...} / {"type": "focus", ...})


def _plain(s: str) -> str:
    return " ".join(re.sub(r"[^\w\s@.]", " ", str(s or "").lower()).split())


def _publish(ev: dict) -> None:
    for fn in list(LISTENERS):
        try:
            fn(ev)
        except Exception:
            log.exception("focus listener failed")


class VipList:
    def __init__(self, path=None):
        self.path = path or VIP_PATH
        self._lock = threading.Lock()
        self.items: list[dict] = []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.items = [self._clean(x) for x in data if isinstance(x, dict)]
        except FileNotFoundError:
            pass
        except Exception as e:
            log.warning("VIP list unreadable (%s); starting empty", e)
        self._next = max((x["id"] for x in self.items), default=0) + 1

    @staticmethod
    def _clean(x: dict) -> dict:
        return {"id": int(x.get("id") or 0), "name": str(x.get("name") or "").strip(),
                "email": str(x.get("email") or "").strip().lower(), "enabled": bool(x.get("enabled", True))}

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.items, indent=1), encoding="utf-8")
            tmp.replace(self.path)
        except OSError as e:
            log.warning("could not save the VIP list: %s", e)
        _publish({"type": "vips", "items": self.snapshot()})

    def snapshot(self) -> list[dict]:
        with self._lock:
            return [dict(x) for x in self.items]

    # ---- matching
    @staticmethod
    def _hits(entry: dict, name: str, address: str) -> bool:
        e, a = entry["email"], (address or "").lower().strip()
        if e and a and (a == e or (e.startswith("@") and a.endswith(e))):
            return True
        n = _plain(entry["name"]).split()
        return bool(n) and set(n) <= set(_plain(name).split())

    def is_vip(self, name: str, address: str = "") -> bool:
        with self._lock:
            return any(x["enabled"] and self._hits(x, name, address) for x in self.items)

    def find(self, who: str) -> list[dict]:
        """Entries matching what the user said: a name (any of its words), an address, or a number."""
        w = _plain(who)
        if not w:
            return []
        with self._lock:
            if w.isdigit():
                return [x for x in self.items if x["id"] == int(w)]
            exact = [x for x in self.items if w in (_plain(x["name"]), x["email"])]
            if exact:
                return exact
            words = set(w.split())
            return [x for x in self.items if words <= set(_plain(x["name"]).split())
                    or (x["email"] and x["email"] in w.split())
                    or (x["email"] and w in x["email"])]

    # ---- changes
    def add(self, name: str = "", email: str = "") -> dict:
        name, email = (name or "").strip(), (email or "").strip().lower()
        if not name and not email:
            raise ValueError("give a name, an email address, or both")
        with self._lock:
            for x in self.items:                      # already there: just switch it on (and fill gaps)
                if (email and x["email"] == email) or (name and _plain(x["name"]) == _plain(name)):
                    x["enabled"] = True
                    x["name"] = x["name"] or name
                    x["email"] = x["email"] or email
                    item = dict(x)
                    break
            else:
                item = {"id": self._next, "name": name, "email": email, "enabled": True}
                self._next += 1
                self.items.append(item)
                item = dict(item)
        self._save()
        return item

    def update(self, vid: int, **changes) -> dict | None:
        with self._lock:
            x = next((i for i in self.items if i["id"] == int(vid)), None)
            if x is None:
                return None
            if "name" in changes:
                x["name"] = str(changes["name"] or "").strip()
            if "email" in changes:
                x["email"] = str(changes["email"] or "").strip().lower()
            if "enabled" in changes:
                x["enabled"] = bool(changes["enabled"])
            out = dict(x)
        self._save()
        return out

    def remove(self, vid: int) -> bool:
        with self._lock:
            before = len(self.items)
            self.items = [x for x in self.items if x["id"] != int(vid)]
            gone = len(self.items) < before
        if gone:
            self._save()
        return gone

    def set_all(self, enabled: bool) -> int:
        with self._lock:
            for x in self.items:
                x["enabled"] = enabled
            n = len(self.items)
        self._save()
        return n


def _label(x: dict) -> str:
    if x["name"] and x["email"]:
        return f"{x['name']} <{x['email']}>"
    return x["name"] or x["email"]


class Focus:
    """Holds announcements until a set time. on_end(summary) is called when it ends by itself or is
    ended by the user (the voice loop speaks it)."""

    def __init__(self, vips: VipList):
        self.vips = vips
        self.until: datetime | None = None
        self.reason = ""                    # "focus" or "meeting notes"
        self.held: list[dict] = []          # {"account", "from", "subject"}
        self.on_end = None                  # fn(summary: str)
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None

    @property
    def active(self) -> bool:
        return self.until is not None and datetime.now().astimezone() < self.until

    def state(self) -> dict:
        return {"type": "focus", "active": self.active, "reason": self.reason,
                "until": self.until.isoformat() if self.active else None, "held": len(self.held)}

    def start(self, minutes: float, reason: str = "focus") -> datetime:
        minutes = max(1.0, min(float(minutes or 60), 12 * 60))
        with self._lock:
            if not self.active:
                self.held = []
            self.until = datetime.now().astimezone() + timedelta(minutes=minutes)
            self.reason = reason
            if self._timer:
                self._timer.cancel()
            self._timer = threading.Timer(minutes * 60, self._expired)
            self._timer.daemon = True
            self._timer.start()
            until = self.until
        _publish(self.state())
        return until

    def _expired(self) -> None:
        summary = self.stop()
        if summary and self.on_end:
            try:
                self.on_end(summary)
            except Exception:
                log.exception("focus end announcement failed")

    def stop(self) -> str:
        """End focus now. Returns what to tell the user (what arrived meanwhile); '' if it wasn't on."""
        with self._lock:
            was = self.until is not None
            held, reason = self.held, self.reason or "focus"
            self.until, self.held, self.reason = None, [], ""
            if self._timer:
                self._timer.cancel()
                self._timer = None
        if not was:
            return ""
        _publish(self.state())
        what = "Focus time's over." if reason == "focus" else "Meeting notes are off, so announcements are back on."
        return f"{what} {summarize_held(held)}"

    def hold(self, account: str, msgs: list[dict]) -> list[dict]:
        """While focused: keep non-VIP mail quiet. Returns the messages to announce now (VIPs)."""
        if not self.active:
            return msgs
        now, later = [], []
        for m in msgs:
            (now if self.vips.is_vip(m.get("from", ""), m.get("from_address", "")) else later).append(m)
        with self._lock:
            self.held += [{"account": account, "from": m.get("from", ""), "subject": m.get("subject", "")}
                          for m in later]
        if later:
            _publish(self.state())
        return now


def summarize_held(held: list[dict]) -> str:
    if not held:
        return "Nothing came in while you were focused."
    senders = list(dict.fromkeys(h["from"] for h in held))
    accounts = list(dict.fromkeys(h["account"] for h in held))
    who = ", ".join(senders[:3]) + (f" and {len(senders) - 3} others" if len(senders) > 3 else "")
    where = f" on {accounts[0]}" if len(accounts) == 1 else ""
    n = len(held)
    return f"While you were focused, {n} email{'s' if n != 1 else ''} came in{where}, from {who}."


def register(reg: ToolRegistry, cfg) -> None:
    vips = VipList()
    focus = Focus(vips)
    reg.vips, reg.focus = vips, focus

    def vip_list(action: str = "list", name: str = "", email: str = "", **_) -> str:
        a = (action or "list").lower().strip().replace(" ", "_")
        if a in ("list", "show", "update", "view"):
            items = vips.snapshot()
            if not items:
                return ("The VIP list is empty. VIPs are the people whose email still comes through in focus "
                        "mode. Ask the user who to add (a name, an email address, or both).")
            rows = [f"{x['id']}. {_label(x)} ({'on' if x['enabled'] else 'off'})" for x in items]
            return ("VIP list (their email comes through in focus mode):\n" + "\n".join(rows)
                    + "\nAsk the user what to change: add or remove someone, or turn one or all on or off.")
        if a in ("enable_all", "all_on", "disable_all", "all_off"):
            on = a in ("enable_all", "all_on")
            n = vips.set_all(on)
            return f"All {n} VIPs are now {'on' if on else 'off'}."
        if a == "add":
            if email and "@" not in email:
                email = re.sub(r"\s+at\s+", "@", email.lower()).replace(" dot ", ".").replace(" ", "")
            try:
                x = vips.add(name, email)
            except ValueError as e:
                return f"NOT DONE: {e}. Ask the user."
            return f"Added to the VIP list: {_label(x)} (on)."
        who = name or email
        hits = vips.find(who)
        if not hits:
            return f"No VIP matches {who!r}. " + vip_list("list")
        if len(hits) > 1:
            return "Several VIPs match: " + "; ".join(f"{x['id']}. {_label(x)}" for x in hits) + ". Ask which one."
        x = hits[0]
        if a in ("remove", "delete"):
            vips.remove(x["id"])
            return f"Removed {_label(x)} from the VIP list."
        if a in ("enable", "on", "disable", "off"):
            vips.update(x["id"], enabled=a in ("enable", "on"))
            return f"{_label(x)} is now {'on' if a in ('enable', 'on') else 'off'}."
        return "NOT DONE: action must be list, add, remove, enable, disable, enable_all or disable_all."

    def focus_mode(action: str = "start", minutes: float = 60, **_) -> str:
        a = (action or "start").lower()
        if a in ("stop", "end", "off", "cancel"):
            summary = focus.stop()
            return summary or "Focus mode wasn't on."
        if a == "status":
            if not focus.active:
                return "Focus mode is off."
            left = int((focus.until - datetime.now().astimezone()).total_seconds() // 60) + 1
            return f"Focus mode is on for another {left} minutes; {len(focus.held)} email(s) held so far."
        until = focus.start(minutes or 60)
        on = [x for x in vips.snapshot() if x["enabled"]]
        who = (", ".join(_label(x) for x in on[:4]) + ("…" if len(on) > 4 else "")) if on else "nobody (the VIP list is empty)"
        return (f"Focus mode on until {until.strftime('%I:%M %p').lstrip('0')}: email announcements are held "
                f"except from VIPs ({who}). I'll say what came in when it ends.")

    reg.add("vip_list",
            "The VIP list: people whose email still comes through in focus mode. Use for 'update VIP list', "
            "'add Dave to my VIPs', 'remove ...', 'turn off Dave', 'turn all VIPs off'. action = list | add | "
            "remove | enable | disable | enable_all | disable_all. name and/or email identify the person "
            "(email may be '@company.com' for a whole domain).",
            params({"action": {"type": "string"}, "name": {"type": "string"}, "email": {"type": "string"}}),
            vip_list)
    reg.add("focus_mode",
            "Focus mode: hold email announcements for a while except from VIPs, then say what came in. "
            "'focus for 90 minutes' -> action=start, minutes=90; 'end focus' -> action=stop; action=status.",
            params({"action": {"type": "string"}, "minutes": {"type": "number"}}),
            focus_mode)
