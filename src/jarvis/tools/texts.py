"""Text messages from the phone, read-only, through Microsoft Phone Link.

Phone Link keeps the texts it syncs from the phone (recent SMS and MMS; not RCS chat messages) in a SQLite
database in its app folder, with the phone's contacts beside it. Jarvis opens both read-only: it never
writes them, never sends a text, and never logs a message's words.

    [texts]
    enabled = true          # default: on when Phone Link is set up on this PC
    announce = true         # say new texts (from contacts, with the words; others just "a text from ...")

Announcements follow the HUD's Speak switch, the [email] quiet_hours, and focus mode (only VIPs, by name).
"""

from __future__ import annotations

import logging
import os
import re
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

from . import ToolRegistry, params

log = logging.getLogger(__name__)
PHONE_LINK_ROOT = Path(os.environ.get("LOCALAPPDATA", "")) / "Packages" / "Microsoft.YourPhone_8wekyb3d8bbwe" / \
    "LocalCache" / "Indexed"
LISTENERS: list = []                 # fn(event) -> the HUD ({"type": "texts"} when new ones arrive)
FILETIME_EPOCH = 11644473600         # Phone Link stores times as Windows FILETIME (100 ns since 1601)
RECEIVED, SENT = 1, 2
CHECK_EVERY = 20


def _digits(number: str) -> str:
    return re.sub(r"\D", "", number or "")[-10:]


def to_epoch(filetime: int) -> float:
    return filetime / 1e7 - FILETIME_EPOCH


def to_filetime(epoch: float) -> int:
    return int((epoch + FILETIME_EPOCH) * 1e7)


def find_database(root: Path | None = None) -> Path | None:
    """The folder of the phone Phone Link is linked to now: the most recently updated phone.db."""
    root = root or PHONE_LINK_ROOT
    try:
        dbs = list(root.glob("*/System/Database/phone.db"))
    except OSError:
        return None

    def touched(db: Path) -> float:
        return max((p.stat().st_mtime for p in (db, db.with_name("phone.db-wal")) if p.exists()), default=0)

    return max(dbs, key=touched).parent if dbs else None


def _publish(ev: dict) -> None:
    for fn in list(LISTENERS):
        try:
            fn(ev)
        except Exception:
            log.exception("texts listener failed")


def when_text(t: float, now: float | None = None) -> str:
    d, n = datetime.fromtimestamp(t), datetime.fromtimestamp(now or time.time())
    clock = d.strftime("%I:%M %p").lstrip("0")
    if d.date() == n.date():
        return f"today {clock}"
    if (n.date() - d.date()).days == 1:
        return f"yesterday {clock}"
    return d.strftime("%a %b %d ").replace(" 0", " ") + clock


class PhoneLink:
    def __init__(self, folder: Path | None = None, root: Path | None = None):
        self.root = root
        self._folder = folder
        self._names: dict[str, str] = {}
        self._names_at = 0.0
        self._own: set[str] = set()

    # ---- the database
    @property
    def folder(self) -> Path | None:
        if self._folder is None or not (self._folder / "phone.db").exists():
            self._folder = find_database(self.root)
        return self._folder

    def available(self) -> bool:
        return self.folder is not None

    def _db(self, name: str) -> sqlite3.Connection:
        folder = self.folder
        if folder is None:
            raise FileNotFoundError("Phone Link isn't set up on this PC")
        return sqlite3.connect((folder / name).as_uri() + "?mode=ro", uri=True, timeout=5)

    def _load_names(self) -> None:
        if time.time() - self._names_at < 600:
            return
        names: dict[str, str] = {}
        try:
            with self._db("contacts.db") as c:
                for num, name in c.execute("select p.phone_number, c.display_name from phonenumber p "
                                           "join contact c using (contact_id)"):
                    if _digits(num) and name:
                        names.setdefault(_digits(num), name)
        except (sqlite3.Error, FileNotFoundError) as e:
            log.warning("Phone Link contacts unreadable: %s", e)
        own = set()
        try:
            with self._db("phone.db") as c:
                own = {_digits(n) for (n,) in c.execute("select number from subscription") if _digits(n)}
        except sqlite3.Error:
            pass
        self._names, self._own, self._names_at = names, own, time.time()

    def who(self, address: str) -> str:
        """A contact's name, or the number / sender as Phone Link has it ('unknown' callers stay numbers)."""
        self._load_names()
        d = _digits(address)
        if d and d in self._names:
            return self._names[d]
        if "@rbm.goog" in (address or ""):          # business chat agents: "verizon_updates_..._agent@rbm.goog"
            return address.split("_")[0].capitalize()
        if len(d) == 10:
            return f"({d[:3]}) {d[3:6]}-{d[6:]}"
        return address or "unknown"

    def known(self, address: str) -> bool:
        self._load_names()
        return _digits(address) in self._names

    # ---- messages
    def messages(self, since: float, limit: int = 200) -> list[dict]:
        """Texts since `since` (epoch seconds), newest first:
        {id, thread, sent, number, who, known, at, text, picture}."""
        self._load_names()
        ft = to_filetime(since)
        out = []
        with self._db("phone.db") as c:
            for mid, thread, kind, frm, to, ts, body in c.execute(
                    "select message_id, thread_id, type, from_address, to_address, timestamp, body from message "
                    "where timestamp >= ? order by timestamp desc limit ?", (ft, limit)):
                out.append(self._item(f"s{mid}", thread, kind, frm, to, ts, body or "", False))
            for mid, thread, kind, frm, to, ts in c.execute(
                    "select message_id, thread_id, type, from_address, to_addresses, timestamp from mms "
                    "where timestamp >= ? order by timestamp desc limit ?", (ft, limit)):
                parts = c.execute("select content_type, text from mms_part where message_id = ? "
                                  "order by sequence_num", (mid,)).fetchall()
                text = " ".join((t or "").strip() for ct, t in parts if ct == "text/plain" and (t or "").strip())
                picture = any((ct or "").startswith(("image/", "video/")) for ct, _ in parts)
                out.append(self._item(f"m{mid}", thread, kind, frm, to, ts, text, picture))
        out.sort(key=lambda m: m["at"], reverse=True)
        return out[:limit]

    def _item(self, mid, thread, kind, frm, to, ts, text, picture) -> dict:
        sent = kind == SENT
        if sent:
            nums = [a.strip() for a in (to or "").split(",") if a.strip() and _digits(a) not in self._own]
            number = ", ".join(nums)
            who = ", ".join(self.who(a) for a in nums) or "unknown"
            known = all(self.known(a) for a in nums) if nums else False
        else:
            number, who, known = frm or "", self.who(frm), self.known(frm)
        return {"id": mid, "thread": thread, "sent": sent, "number": number, "who": who, "known": known,
                "at": to_epoch(ts), "text": text.strip(), "picture": picture}

    # ---- the tool
    def read_texts(self, who: str = "", hours: float = 24, count: int = 10, **_) -> str:
        if not self.available():
            return ("NOT AVAILABLE: Phone Link isn't set up on this PC, so texts can't be read. The user can link "
                    "their phone in the Phone Link app.")
        try:
            hours = max(0.5, min(float(hours or 24), 24 * 30))
            count = max(1, min(int(count or 10), 30))
        except (TypeError, ValueError):
            hours, count = 24, 10
        try:
            msgs = self.messages(time.time() - hours * 3600, limit=500)
        except sqlite3.Error as e:
            log.warning("Phone Link unreadable: %s", e)
            return "Error: Phone Link's message store couldn't be read right now. Try again in a moment."
        w = " ".join(re.sub(r"[^\w\s]", " ", (who or "").lower()).split())
        if w:
            digits = _digits(w)
            words = set(w.split())
            msgs = [m for m in msgs if (digits and len(digits) >= 4 and digits in re.sub(r"\D", "", m["number"]))
                    or words <= set(re.sub(r"[^\w\s]", " ", m["who"].lower()).split())]
        span = f"the last {round(hours)} hours" if hours >= 2 else "the last hour"
        if not msgs:
            return f"No texts {'with ' + who.strip() + ' ' if w else ''}in {span}."
        lines = []
        for m in msgs[:count]:
            body = " ".join(m["text"].split())[:400] or ("[a picture]" if m["picture"] else "[no text]")
            if m["text"] and m["picture"]:
                body += " [with a picture]"
            head = f"you to {m['who']}" if m["sent"] else f"from {m['who']}"
            lines.append(f"- {when_text(m['at'])}, {head}: {body}")
        more = f" (and {len(msgs) - count} more)" if len(msgs) > count else ""
        return (f"Texts in {span}{' with ' + who.strip() if w else ''}, newest first{more}:\n" + "\n".join(lines) +
                "\nSay who each is from by name. Don't read phone numbers out unless asked; for ads and automated "
                "alerts just say what they're about in a few words.")

    # ---- the HUD list
    def recent(self, hours: float = 24, limit: int = 60) -> list[dict]:
        try:
            msgs = self.messages(time.time() - hours * 3600, limit=limit)
        except (sqlite3.Error, FileNotFoundError):
            return []
        # the whole text: the panel clips it, and a click opens it in full
        return [{"id": m["id"], "thread": m["thread"], "who": m["who"], "sent": m["sent"], "known": m["known"],
                 "at": datetime.fromtimestamp(m["at"]).astimezone().isoformat(timespec="seconds"),
                 "text": m["text"][:5000], "picture": m["picture"]} for m in msgs]


class TextWatcher:
    """Looks for newly arrived texts every CHECK_EVERY seconds: tells the HUD, and says them out loud by the
    desk's rules (announce on, not quiet hours, not focus unless the sender is a VIP)."""

    def __init__(self, link: PhoneLink, conf: dict, quiet_hours: str = "22:00-07:00", focus=None, vips=None):
        self.link, self.conf, self.quiet_hours, self.focus, self.vips = link, conf, quiet_hours, focus, vips
        self.seen_at = time.time()
        self.seen: set[str] = set()

    def check(self, announce=None) -> list[dict]:
        try:
            msgs = self.link.messages(self.seen_at - 120, limit=50)      # a little overlap: sync can lag
        except (sqlite3.Error, FileNotFoundError):
            return []
        new = [m for m in msgs if m["id"] not in self.seen and m["at"] > self.seen_at - 120]
        self.seen |= {m["id"] for m in msgs}
        if not new:
            return []
        self.seen_at = max(self.seen_at, max(m["at"] for m in new))
        _publish({"type": "texts"})
        got = [m for m in new if not m["sent"]]
        if got and announce and self.conf.get("announce", False):
            text = self.sentence(got)
            if text:
                announce(text)
        return got

    def sentence(self, got: list[dict]) -> str:
        from .mail import in_quiet_hours

        if in_quiet_hours(self.quiet_hours):
            return ""
        if self.focus is not None and self.focus.active:
            got = [m for m in got if self.vips is not None and m["known"] and self.vips.is_vip(m["who"])]
        if not got:
            return ""
        got = sorted(got, key=lambda m: m["at"])
        if len(got) == 1:
            m = got[0]
            if not m["known"]:
                return "A text from a number not in your contacts."
            body = " ".join(m["text"].split())[:200] or ("a picture" if m["picture"] else "")
            return f"Text from {m['who']}: {body}" if body else f"Text from {m['who']}."
        people = list(dict.fromkeys(m["who"] if m["known"] else "an unknown number" for m in got))
        names = people[0] if len(people) == 1 else ", ".join(people[:-1]) + " and " + people[-1]
        return f"{len(got)} new texts, from {names}."

    def run(self, announce) -> None:
        stop = threading.Event()
        while not stop.wait(CHECK_EVERY):
            try:
                self.check(announce)
            except Exception:
                log.exception("text check failed")


def register(reg: ToolRegistry, cfg) -> None:
    conf = (getattr(cfg, "raw", {}) or {}).get("texts", {}) or {}
    if conf.get("enabled", False) is not True:      # private: only when the user turned it on
        return
    link = PhoneLink()
    if not link.available():
        return
    reg.texts = link
    reg.text_watcher = TextWatcher(link, conf, quiet_hours=str((cfg.raw.get("email") or {}).get(
        "quiet_hours", "22:00-07:00")), focus=getattr(reg, "focus", None), vips=getattr(reg, "vips", None))
    reg.add("read_texts",
            "The user's text messages (SMS/MMS from their phone, via Phone Link; read-only, Jarvis can't send "
            "texts): 'any new texts?', 'what did Alex text me?', 'read my last text from Mom'. who: a contact "
            "name or number, empty for everyone. hours: how far back (default 24). count: how many (default 10).",
            params({"who": {"type": "string"}, "hours": {"type": "number"}, "count": {"type": "integer"}}),
            link.read_texts)
