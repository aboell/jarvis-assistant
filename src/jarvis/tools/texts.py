"""Text messages from the phone, read-only: sent by the phone app, or through Microsoft Phone Link.

The phone app (text sync turned on there) sends its SMS/MMS to POST /v1/texts; they're kept KEEP_DAYS in
data/texts.db (PhoneStore). Phone Link kept the texts it synced in a SQLite database in its app folder, with
the phone's contacts beside it, opened read-only; since December 2026 Phone Link encrypts that store
("AesGcm1SQLite3"), and Jarvis says so rather than showing the old, unencrypted copy. Texts from the
phone app win while it keeps sending. Jarvis never sends a text and never logs a message's words.

    [texts]
    enabled = true          # default: on when Phone Link is set up on this PC
    announce = true         # say new texts (from contacts, with the words; others just "a text from ...")

Announcements follow the HUD's Speak switch, the [email] quiet_hours, and focus mode (only VIPs, by name).
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

from ..config import PROJECT_ROOT
from . import ToolRegistry, params

log = logging.getLogger(__name__)
PHONE_LINK_ROOT = Path(os.environ.get("LOCALAPPDATA", "")) / "Packages" / "Microsoft.YourPhone_8wekyb3d8bbwe" / \
    "LocalCache" / "Indexed"
PHONE_STORE = PROJECT_ROOT / "data" / "texts.db"      # texts the phone app sent
KEEP_DAYS = 30
PHONE_FRESH_S = 3 * 86400            # the phone app's texts are used while it sent something this recently
ENCRYPTED_NOTE = ("Phone Link now encrypts the texts it keeps, so this PC can't read them. Turn on text sync in "
                  "the phone app to send them here instead.")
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


class TextsUnavailable(FileNotFoundError):
    """No readable source of texts; str() says why (callers that catch FileNotFoundError still do)."""


def pretty_number(address: str) -> str:
    """A number as people say it ("(217) 555-0101"); a business chat agent by its name; else as given."""
    d = _digits(address)
    if "@rbm.goog" in (address or ""):          # business chat agents: "verizon_updates_..._agent@rbm.goog"
        return address.split("_")[0].capitalize()
    if len(d) == 10:
        return f"({d[:3]}) {d[3:6]}-{d[6:]}"
    return address or "unknown"


def _encrypted(db: Path) -> bool:
    try:
        with open(db, "rb") as f:
            return f.read(6) == b"AesGcm"
    except OSError:
        return False


def _publish(ev: dict) -> None:
    for fn in list(LISTENERS):
        try:
            fn(ev)
        except Exception:
            log.exception("texts listener failed")


def show_hours(value, default: float = 24) -> float:
    """[texts] show: how far back the HUD panel and read_texts look. "12h", "3d", "1d12h" or a bare number of
    hours; between 1 hour and KEEP_DAYS days. Anything unreadable gives the default (with a warning)."""
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        log.warning("[texts] show = %r isn't a time span; using %g hours", value, default)
        return default
    if isinstance(value, (int, float)):
        hours = float(value)
    else:
        s = str(value).strip().lower().replace(" ", "")
        parts = re.findall(r"(\d+(?:\.\d+)?)(d|h)", s)
        if re.fullmatch(r"\d+(?:\.\d+)?", s):
            hours = float(s)
        elif parts and "".join(n + u for n, u in parts) == s:
            hours = sum(float(n) * (24 if u == "d" else 1) for n, u in parts)
        else:
            log.warning("[texts] show = %r isn't a time span like \"24h\" or \"3d\"; using %g hours", value, default)
            return default
    return max(1.0, min(hours, KEEP_DAYS * 24.0))


def span_words(hours: float) -> str:
    """24 -> "24 hours", 72 -> "3 days", 1 -> "hour" (as in "the last ...")."""
    if hours >= 48 and hours % 24 == 0:
        return f"{int(hours // 24)} days"
    if hours < 2:
        return "hour"
    return f"{hours:g} hours"


def span_tag(hours: float) -> str:
    """The panel's tag: 24 -> "24H", 72 -> "3D"."""
    return f"{int(hours // 24)}D" if hours >= 48 and hours % 24 == 0 else f"{hours:g}H"


def when_text(t: float, now: float | None = None) -> str:
    d, n = datetime.fromtimestamp(t), datetime.fromtimestamp(now or time.time())
    clock = d.strftime("%I:%M %p").lstrip("0")
    if d.date() == n.date():
        return f"today {clock}"
    if (n.date() - d.date()).days == 1:
        return f"yesterday {clock}"
    return d.strftime("%a %b %d ").replace(" 0", " ") + clock


class TextSource:
    """read_texts (the tool) and recent (the HUD) over messages(since, limit)."""

    show_hours: float = 24.0          # [texts] show: the HUD panel's span and read_texts' default

    def available(self) -> bool:
        raise NotImplementedError

    def messages(self, since: float, limit: int = 200) -> list[dict]:
        raise NotImplementedError

    def note(self) -> str:
        """Why texts can't be shown, when available() is False."""
        return ("Phone Link isn't set up on this PC and the phone app hasn't sent any texts. Turn on text sync in "
                "the phone app, or link the phone in Phone Link.")

    # ---- the tool
    def read_texts(self, who: str = "", hours: float | None = None, count: int = 10, **_) -> str:
        if not self.available():
            return "NOT AVAILABLE: " + self.note()
        try:
            hours = max(0.5, min(float(hours or self.show_hours), 24 * KEEP_DAYS))
            count = max(1, min(int(count or 10), 30))
        except (TypeError, ValueError):
            hours, count = self.show_hours, 10
        try:
            msgs = self.messages(time.time() - hours * 3600, limit=500)
        except TextsUnavailable as e:
            return f"NOT AVAILABLE: {e}"
        except sqlite3.Error as e:
            log.warning("text store unreadable: %s", e)
            return "Error: the text message store couldn't be read right now. Try again in a moment."
        w = " ".join(re.sub(r"[^\w\s]", " ", (who or "").lower()).split())
        if w:
            digits = _digits(w)
            words = set(w.split())
            msgs = [m for m in msgs if (digits and len(digits) >= 4 and digits in re.sub(r"\D", "", m["number"]))
                    or words <= set(re.sub(r"[^\w\s]", " ", m["who"].lower()).split())]
        span = "the last " + span_words(round(hours) if hours >= 2 else hours)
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
    def recent(self, hours: float | None = None, limit: int | None = None) -> list[dict]:
        hours = hours or self.show_hours
        limit = limit or (60 if hours <= 24 else 200)      # a few days of texts: room for more
        try:
            msgs = self.messages(time.time() - hours * 3600, limit=limit)
        except (sqlite3.Error, FileNotFoundError):
            return []
        # the whole text: the panel clips it, and a click opens it in full
        return [{"id": m["id"], "thread": m["thread"], "who": m["who"], "sent": m["sent"], "known": m["known"],
                 "at": datetime.fromtimestamp(m["at"]).astimezone().isoformat(timespec="seconds"),
                 "text": m["text"][:5000], "picture": m["picture"]} for m in msgs]


class PhoneLink(TextSource):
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

    def encrypted(self) -> bool:
        """Phone Link has moved to its encrypted store (December 2026): the plain phone.db no longer changes."""
        folder = self.folder
        return folder is not None and (_encrypted(folder / ".encrypted" / "phone.db")
                                       or _encrypted(folder / "phone.db"))

    def note(self) -> str:
        return ENCRYPTED_NOTE if self.encrypted() else super().note()

    def _db(self, name: str) -> sqlite3.Connection:
        folder = self.folder
        if folder is None:
            raise FileNotFoundError("Phone Link isn't set up on this PC")
        return sqlite3.connect((folder / name).as_uri() + "?mode=ro", uri=True, timeout=5)

    def _load_names(self) -> None:
        if time.time() - self._names_at < 600:
            return
        names: dict[str, str] = {}
        if self.encrypted():                    # nothing readable; don't warn every 10 minutes
            self._names, self._own, self._names_at = {}, set(), time.time()
            return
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
        return pretty_number(address)

    def known(self, address: str) -> bool:
        self._load_names()
        return _digits(address) in self._names

    # ---- messages
    def messages(self, since: float, limit: int = 200) -> list[dict]:
        """Texts since `since` (epoch seconds), newest first:
        {id, thread, sent, number, who, known, at, text, picture}."""
        if self.encrypted():
            raise TextsUnavailable(ENCRYPTED_NOTE)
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



class PhoneStore(TextSource):
    """Texts the phone app sent (POST /v1/texts), kept KEEP_DAYS in data/texts.db. Each comes with the
    contact's name as the phone has it, so a text with a name is from a contact."""

    MAX_TEXT = 5000

    def __init__(self, path: Path | None = None):
        self.path = path or PHONE_STORE
        self._lock = threading.Lock()

    def _conn(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(self.path, timeout=5)
        c.execute("create table if not exists message (id text primary key, thread text, sent integer, "
                  "number text, name text, at real, text text, picture integer)")
        c.execute("create index if not exists message_at on message (at)")
        c.execute("create table if not exists meta (k text primary key, v text)")
        return c

    @contextlib.contextmanager
    def _db(self):
        c = self._conn()
        try:
            with c:                             # commits
                yield c
        finally:
            c.close()                           # and closes: forget() can then delete the file

    def last_push(self) -> float:
        if not self.path.exists():
            return 0.0
        try:
            with self._lock, self._db() as c:
                row = c.execute("select v from meta where k = 'pushed'").fetchone()
            return float(row[0]) if row else 0.0
        except (sqlite3.Error, ValueError):
            return 0.0

    def available(self) -> bool:
        return self.last_push() > 0

    def fresh(self) -> bool:
        return time.time() - self.last_push() < PHONE_FRESH_S

    @staticmethod
    def clean(item) -> tuple | None:
        """One message from the phone app as a row, or None if it isn't usable."""
        if not isinstance(item, dict):
            return None
        mid, at = item.get("id"), item.get("at_ms")
        if not isinstance(mid, (str, int)) or isinstance(at, bool) or not isinstance(at, (int, float)):
            return None
        at = at / 1000.0
        if not 946684800 < at < time.time() + 86400:          # 2000 .. tomorrow (a phone clock a bit ahead)
            return None

        def s(k, n):
            v = item.get(k)
            return str(v)[:n] if isinstance(v, (str, int)) and not isinstance(v, bool) else ""
        return (str(mid)[:100], s("thread", 100), 1 if item.get("sent") is True else 0, s("number", 300),
                s("name", 300), at, s("text", PhoneStore.MAX_TEXT), 1 if item.get("picture") is True else 0)

    def add(self, items: list) -> dict:
        rows = [r for r in (self.clean(i) for i in items) if r is not None]
        now = time.time()
        with self._lock, self._db() as c:
            before = c.total_changes
            c.executemany("insert or replace into message values (?, ?, ?, ?, ?, ?, ?, ?)", rows)
            stored = c.total_changes - before
            c.execute("delete from message where at < ?", (now - KEEP_DAYS * 86400,))
            c.execute("insert or replace into meta values ('pushed', ?)", (str(now),))
            latest = c.execute("select max(at) from message").fetchone()[0]
            count = c.execute("select count(*) from message").fetchone()[0]
        return {"stored": stored, "skipped": len(items) - len(rows), "count": count,
                "latest_ms": int(latest * 1000) if latest else None}

    def state(self) -> dict:
        if not self.path.exists():
            return {"count": 0, "latest_ms": None, "last_push": None}
        with self._lock, self._db() as c:
            latest, count = c.execute("select max(at), count(*) from message").fetchone()
        last = self.last_push()
        return {"count": count, "latest_ms": int(latest * 1000) if latest else None,
                "last_push": int(last) if last else None}

    def forget(self) -> None:
        """Everything the phone app sent, gone (text sync turned off there)."""
        with self._lock:
            for p in (self.path, self.path.with_name(self.path.name + "-journal")):
                if p.exists():
                    p.unlink()

    def messages(self, since: float, limit: int = 200) -> list[dict]:
        if not self.path.exists():
            raise TextsUnavailable(self.note())
        with self._lock, self._db() as c:
            rows = c.execute("select id, thread, sent, number, name, at, text, picture from message where at >= ? "
                             "order by at desc limit ?", (since, limit)).fetchall()
        return [{"id": f"p{mid}", "thread": thread, "sent": bool(sent), "number": number or "",
                 "who": name or ", ".join(pretty_number(n.strip()) for n in (number or "").split(",") if n.strip())
                 or "unknown", "known": bool(name), "at": at, "text": (text or "").strip(), "picture": bool(pic)}
                for mid, thread, sent, number, name, at, text, pic in rows]


class Texts(TextSource):
    """The texts Jarvis shows: the phone app's while it keeps sending them, else Phone Link's (unless Phone
    Link has encrypted its store), else the phone app's older ones."""

    def __init__(self, link: PhoneLink | None, phone: PhoneStore):
        self.link, self.phone = link, phone

    def source(self) -> TextSource | None:
        if self.phone.available() and self.phone.fresh():
            return self.phone
        if self.link is not None and self.link.available() and not self.link.encrypted():
            return self.link
        if self.phone.available():
            return self.phone
        return None

    def available(self) -> bool:
        return self.source() is not None

    def note(self) -> str:
        if self.link is not None and self.link.available() and self.link.encrypted():
            return ENCRYPTED_NOTE
        return super().note()

    def name(self) -> str:
        s = self.source()
        return "phone" if s is self.phone else "phone_link" if s is not None else ""

    def messages(self, since: float, limit: int = 200) -> list[dict]:
        s = self.source()
        if s is None:
            raise TextsUnavailable(self.note())
        return s.messages(since, limit)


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
    phone = PhoneStore()
    remote = bool(((getattr(cfg, "raw", {}) or {}).get("remote") or {}).get("enabled"))
    if not (link.available() or phone.available() or remote):     # remote: the phone app can send them
        return
    texts = Texts(link, phone)
    texts.show_hours = show_hours(conf.get("show"))
    reg.texts = texts
    reg.text_watcher = TextWatcher(texts, conf, quiet_hours=str((cfg.raw.get("email") or {}).get(
        "quiet_hours", "22:00-07:00")), focus=getattr(reg, "focus", None), vips=getattr(reg, "vips", None))
    reg.add("read_texts",
            "The user's text messages (SMS/MMS from their phone, sent by the phone app or via Phone Link; "
            "read-only, you can't send texts): 'any new texts?', 'what did Alex text me?', 'read my last text "
            f"from Mom'. who: a contact name or number, empty for everyone. hours: how far back (default "
            f"{texts.show_hours:g}). "
            "count: how many (default 10).",
            params({"who": {"type": "string"}, "hours": {"type": "number"}, "count": {"type": "integer"}}),
            texts.read_texts)
