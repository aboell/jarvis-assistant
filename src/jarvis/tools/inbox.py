"""Email that works for the user (Microsoft 365 accounts, on top of tools/mail.py):

* email_triage  "what needs me?" / "read me anything important since 8": unread mail sorted into
                needs-you, bills & receipts, and FYI, by simple rules (no AI guesswork).
* reply_email   "reply and say Thursday at 2 works": read back, sent only after a yes. From the car,
                the reply is saved and offered for a yes at the desk instead.
* follow_up     "remind me if Dave hasn't replied by Friday"; "who am I waiting on?" (sent mail with
                no answer after 3 days).
* deadlines     dates like "respond by Dec 5" in the Inbox and watched folders; each can go on a
                calendar (all day) with a reminder a week ahead, after a yes.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from ..config import PROJECT_ROOT
from . import ToolRegistry, confirm_action, params
from . import mail as M

log = logging.getLogger(__name__)
DATA = PROJECT_ROOT / "data"


def _load(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except Exception as e:
        log.warning("%s unreadable (%s); starting fresh", path.name, e)
        return default


def _save(path, data) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1, default=str), encoding="utf-8")
        tmp.replace(path)
    except OSError as e:
        log.warning("could not save %s: %s", path.name, e)


def _clock(t: datetime) -> str:
    return t.strftime("%I:%M %p").lstrip("0")


def _day(t: datetime) -> str:
    today = datetime.now().astimezone().date()
    if t.date() == today:
        return "today"
    if t.date() == today + timedelta(days=1):
        return "tomorrow"
    if t.date() == today - timedelta(days=1):
        return "yesterday"
    return f"{t:%A, %B} {t.day}" if abs((t.date() - today).days) > 6 else f"{t:%A}"


# ---------------------------------------------------------------- times the user says
def parse_when(text: str, future: bool = False, default_hour: int = 9) -> datetime | None:
    """'8', '8 am', 'this morning', 'yesterday', 'Friday', 'Dec 5', '2026-12-05T14:00' -> a local time.
    future=False: the most recent such time ("since 8"); future=True: the next one ("by Friday")."""
    s = (text or "").strip().lower().rstrip(".")
    if not s:
        return None
    now = datetime.now().astimezone()
    m = re.fullmatch(r"(?:at\s+)?(\d{1,2})(?::(\d\d))?\s*(a\.?m\.?|p\.?m\.?)?(?:\s+o'?clock)?", s)
    if m:                                              # a bare time: "8", "8:30", "2 pm"
        h, mi, ap = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "")[:1]
        if h > 23 or mi > 59:
            return None
        if ap == "p" and h < 12:
            h += 12
        elif ap == "a" and h == 12:
            h = 0
        t = now.replace(hour=h, minute=mi, second=0, microsecond=0)
        if not ap and h < 12 and not future and t > now and t.replace(hour=h + 12) <= now:
            t = t.replace(hour=h + 12)                 # "since 3" at 5 PM means 3 PM
        if future and t <= now:
            t += timedelta(days=1)
        elif not future and t > now:
            t -= timedelta(days=1)
        return t
    words = {"this morning": now.replace(hour=0, minute=0, second=0, microsecond=0),
             "today": now.replace(hour=0, minute=0, second=0, microsecond=0),
             "last night": (now - timedelta(days=1)).replace(hour=18, minute=0, second=0, microsecond=0)}
    if s in words:
        return words[s]
    try:
        t = datetime.fromisoformat(s.upper() if "t" in s else s)
        return t if t.tzinfo else t.replace(tzinfo=now.tzinfo)
    except ValueError:
        pass
    import dateparser

    t = dateparser.parse(s, settings={"PREFER_DATES_FROM": "future" if future else "past",
                                      "RETURN_AS_TIMEZONE_AWARE": True, "DATE_ORDER": "MDY"})
    if t is None:
        return None
    t = t.astimezone()
    if not re.search(r"\d\s*(:|am|pm|a\.m|p\.m)|noon|midnight|o'?clock", s):   # a day without a time
        t = t.replace(hour=17 if future else 0, minute=0, second=0, microsecond=0) if future \
            else t.replace(hour=0, minute=0, second=0, microsecond=0)
    return t


# ---------------------------------------------------------------- triage
BILL_RX = re.compile(r"\b(invoices?|receipts?|payments?|paid|statements?|bill(?:ing)?|orders?|renewal|subscriptions?|"
                     r"charged?|transactions?|deposits?|payouts?|refunds?|autopay|balance|past due|amount due|"
                     r"purchase|your .{0,20}account (?:summary|alert))\b", re.I)
BILL_FROM = re.compile(r"\b(square|paypal|stripe|intuit|quickbooks|bank|chase|amex|american express|visa|"
                       r"capital one|venmo|billing|accounts? (?:payable|receivable))\b", re.I)
FYI_FROM = re.compile(r"(^|[._-])(no-?reply|do-?not-?reply|donotreply|notifications?|notify|newsletters?|news|"
                      r"updates?|marketing|mailer|alerts?|digest|hello|info|team|events?|webinars?)[._-]?\d*@", re.I)
FYI_SUBJ = re.compile(r"\b(newsletter|digest|webinar|weekly|monthly|announcing|announcement|introducing|"
                      r"unsubscribe|\d+% off|sale|promo|tips|what's new|new features?|reminder: webinar|"
                      r"you're invited|register now|join us|last chance)\b", re.I)


def classify(m: dict, vips=None) -> str:
    """'needs' | 'bills' | 'fyi' for one message (rules, not AI)."""
    if vips is not None and vips.is_vip(m.get("from", ""), m.get("from_address", "")):
        return "needs"
    subj, who, addr = m.get("subject", ""), m.get("from", ""), m.get("from_address", "")
    if BILL_RX.search(subj) or BILL_FROM.search(who) or BILL_FROM.search(addr.split("@")[-1]):
        return "bills"
    if FYI_FROM.search(addr) or FYI_SUBJ.search(subj):
        return "fyi"
    return "needs"


def gather_unread(mailer, since: datetime) -> tuple[list[dict], list[str]]:
    """Unread mail since a time, in each readable account's Inbox and watched folders."""
    readers, notes = mailer._readers("")
    out: list[dict] = []

    def look(a):
        return M.MailWatcher._look(a, since)

    with ThreadPoolExecutor(max_workers=max(1, len(readers))) as pool:
        for a, fut in [(a, pool.submit(look, a)) for a in readers]:
            try:
                out += fut.result()
            except Exception as e:
                notes.append(f"{a.label}: couldn't check ({e})")
    out.sort(key=lambda m: m["received"], reverse=True)
    return out, notes


def triage(mailer, since: datetime, vips=None) -> dict:
    msgs, notes = gather_unread(mailer, since)
    groups = {"needs": [], "bills": [], "fyi": []}
    for m in msgs:
        m["vip"] = bool(vips and vips.is_vip(m.get("from", ""), m.get("from_address", "")))
        groups[classify(m, vips)].append(m)
    # VIPs first, then newest
    groups["needs"].sort(key=lambda m: (not m["vip"], -m["received"].timestamp()))
    return {"groups": groups, "notes": notes, "since": since}


def triage_text(t: dict, number_from: int = 1) -> tuple[str, list[dict]]:
    """Numbered lines grouped by business (account); returns (text, messages in number order)."""
    order: list[dict] = []
    lines: list[str] = []
    names = {"needs": "NEEDS YOU", "bills": "BILLS & RECEIPTS", "fyi": "FYI"}
    for key in ("needs", "bills", "fyi"):
        msgs = t["groups"][key]
        lines.append(f"{names[key]} ({len(msgs)}):")
        by_acct: dict[str, list[dict]] = {}
        for m in msgs:
            by_acct.setdefault(m["account"].label, []).append(m)
        for acct, ms in by_acct.items():
            lines.append(f"  {acct}:")
            for m in ms:
                order.append(m)
                n = number_from + len(order) - 1
                tag = (" [VIP]" if m.get("vip") else "") + (" [important]" if m.get("important") else "")
                where = f" [in {m['folder']}]" if m.get("folder") and m["folder"].lower() != "inbox" else ""
                prev = f" - {m['preview'][:110]}" if key == "needs" else ""
                lines.append(f"    {n}. {M._ago(m['received'])} from {m['from']}: {m['subject']}{tag}{where}{prev}")
    return "\n".join(lines), order


# ---------------------------------------------------------------- saved replies (from the car)
class SavedReplies:
    PATH = DATA / "car_replies.json"

    def __init__(self, path=None):
        self.path = path or self.PATH
        self.items: list[dict] = _load(self.path, [])

    def add(self, item: dict) -> None:
        self.items.append(item)
        _save(self.path, self.items)

    def take(self) -> list[dict]:
        items, self.items = self.items, []
        _save(self.path, self.items)
        return items


# ---------------------------------------------------------------- follow-ups
class FollowUps:
    PATH = DATA / "followups.json"

    def __init__(self, path=None):
        self.path = path or self.PATH
        self._lock = threading.Lock()
        self.items: list[dict] = _load(self.path, [])
        self._next = max((x.get("id", 0) for x in self.items), default=0) + 1

    def save(self) -> None:
        with self._lock:
            _save(self.path, self.items)

    def add(self, who: str, address: str, about: str, by: datetime) -> dict:
        with self._lock:
            item = {"id": self._next, "who": who, "address": address, "about": about,
                    "by": by.isoformat(timespec="minutes"), "since": datetime.now().astimezone().isoformat(timespec="minutes"),
                    "status": "open"}
            self._next += 1
            self.items.append(item)
        self.save()
        return item

    def open(self) -> list[dict]:
        return [x for x in self.items if x["status"] == "open"]


# ---------------------------------------------------------------- deadlines
_MON = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|"
        r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")
DATE_RX = re.compile(rf"\b(?:{_MON}\.?\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?|"
                     rf"\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{_MON}\.?(?:,?\s+\d{{4}})?|"
                     r"\d{1,2}/\d{1,2}/(?:\d{4}|\d{2})|\d{4}-\d{2}-\d{2})\b", re.I)
DUE_RX = re.compile(r"\b(due(?: date)?|deadline|respond by|response (?:is )?(?:due|required)|reply by|expir\w*|"
                    r"renew\w*|must be (?:filed|paid|received|submitted|completed)|file by|pay by|payable by|"
                    r"no later than|on or before|past due|submit by|submitted by|complete by|last day)\b", re.I)


def find_due_dates(text: str, today=None) -> list[tuple[datetime, str]]:
    """(date, the phrase around it) for every date in `text` that a deadline word comes just before."""
    import dateparser

    today = today or datetime.now().astimezone().date()
    out = []
    for m in DATE_RX.finditer(text):
        before = text[max(0, m.start() - 90):m.start()]
        before = re.split(r"[.!?\n]\s", before)[-1]                 # the same sentence only
        if not (DUE_RX.search(before) or re.search(r"\bby\s*$", before, re.I)):
            continue
        d = dateparser.parse(m.group(0), settings={"PREFER_DATES_FROM": "future", "DATE_ORDER": "MDY"})
        if d is None:
            continue
        if not (today <= d.date() <= today + timedelta(days=400)):
            continue
        phrase = (before.strip()[-70:] + " " + m.group(0)).strip()
        out.append((datetime.combine(d.date(), datetime.min.time()).astimezone(), " ".join(phrase.split())))
    return out


class Deadlines:
    PATH = DATA / "deadlines.json"
    CACHE = 1800

    def __init__(self, mailer, path=None):
        self.mailer = mailer
        self.path = path or self.PATH
        self.state: dict[str, dict] = _load(self.path, {})     # key -> {"status": new|added|dismissed, ...}
        self._found: list[dict] = []
        self._at = 0.0
        self._lock = threading.Lock()

    @staticmethod
    def key(d: dict) -> str:
        return f"{_plainish(d['subject'])}|{d['date']:%Y-%m-%d}"

    def scan(self, days: int = 14, fresh: bool = False) -> list[dict]:
        """Deadlines in mail from the last `days` days (Inbox + watched folders), soonest first."""
        with self._lock:
            if not fresh and self._found and time.monotonic() - self._at < self.CACHE:
                return self._found
        since = datetime.now().astimezone() - timedelta(days=days)
        readers, _ = self.mailer._readers("")
        boxes = []
        for a in readers:
            boxes.append((a, "inbox"))
            for w in a.watch:
                try:
                    boxes += [(a, f["id"]) for f in a.find_folder(w)]
                except Exception:
                    pass

        def msgs(box):
            a, fid = box
            try:
                return a.messages(unread_only=False, limit=30, since=since, folder=fid)
            except Exception as e:
                log.warning("deadline scan of %s failed: %s", a.label, e)
                return []

        seen, cands = set(), []
        with ThreadPoolExecutor(max_workers=8) as pool:
            for got in pool.map(msgs, boxes):
                for m in got:
                    if m["msgid"] in seen:
                        continue
                    seen.add(m["msgid"])
                    blob = f"{m['subject']} {m['preview']}"
                    if DUE_RX.search(blob) or DATE_RX.search(blob):
                        cands.append(m)
        cands = sorted(cands, key=lambda m: m["received"], reverse=True)[:30]

        def body(m):
            try:
                return m, m["account"].body(m["id"])
            except Exception:
                return m, m["preview"]

        found, keys = [], set()
        with ThreadPoolExecutor(max_workers=8) as pool:
            for m, text in pool.map(body, cands):
                for when, phrase in find_due_dates(f"{m['subject']}.\n{text}"):
                    d = {"subject": m["subject"], "from": m["from"], "account": m["account"].label,
                         "folder": m.get("folder") or "Inbox", "date": when, "phrase": phrase}
                    k = self.key(d)
                    if k not in keys:
                        keys.add(k)
                        found.append(d)
        found.sort(key=lambda d: d["date"])
        with self._lock:
            for d in found:
                d["status"] = self.state.get(self.key(d), {}).get("status", "new")
            self._found, self._at = found, time.monotonic()
        return found

    def mark(self, d: dict, status: str) -> None:
        d["status"] = status
        self.state[self.key(d)] = {"status": status, "subject": d["subject"], "date": d["date"].date().isoformat()}
        # forget entries long past
        cut = (datetime.now().astimezone() - timedelta(days=60)).date().isoformat()
        self.state = {k: v for k, v in self.state.items() if v.get("date", "9999") >= cut}
        _save(self.path, self.state)


def _plainish(s: str) -> str:
    return " ".join(re.sub(r"^(re|fw|fwd):\s*", "", s.lower()).split())[:80]


# ---------------------------------------------------------------- the tools
class Inbox:
    def __init__(self, reg: ToolRegistry, cfg, mailer):
        self.reg, self.cfg, self.mailer = reg, cfg, mailer
        p = cfg.raw.get("productivity", {})
        self.waiting_days = int(p.get("waiting_on_days", 3))
        self.deadline_calendar = str(p.get("deadline_calendar", ""))
        self.saved = SavedReplies()
        self.follow = FollowUps()
        self.deadlines = Deadlines(mailer)
        self._deadline_list: list[dict] = []

    @property
    def vips(self):
        return getattr(self.reg, "vips", None)

    # ---- triage
    def email_triage(self, since: str = "", **_) -> str:
        start = parse_when(since) if since else None
        if since and start is None:
            return f"Couldn't understand the time {since!r}; ask the user (e.g. 'since 8 am')."
        start = start or datetime.now().astimezone() - timedelta(days=3)
        t = triage(self.mailer, start, self.vips)
        text, order = triage_text(t)
        M._last_read[:] = order
        notes = "".join(f"\n(Note: {n}.)" for n in t["notes"])
        n = len(t["groups"]["needs"])
        when = f"since {_clock(start)} {_day(start)}" if since else "in the last 3 days"
        return (f"Unread mail {when}, sorted by rules (Inbox and watched folders):\n{text}{notes}\n\n"
                + ("Tell the user how many need them and read ONLY the NEEDS YOU group: who, what, one line "
                   "each, VIPs first, grouped by account. Just count the bills and FYI ones. Offer to read "
                   "one in full (read_email with its number) or to reply." if n else
                   "Nothing needs the user; say so and give the counts of the other groups."))

    # ---- replies
    def _target(self, number: int) -> dict | None:
        if number and 1 <= int(number) <= len(M._last_read):
            return M._last_read[int(number) - 1]
        if M._last_opened is not None:
            return M._last_opened
        return M._last_read[0] if len(M._last_read) == 1 else None

    def reply_email(self, body: str = "", number: int = 0, reply_all: bool = False, review_saved: bool = False,
                    **_) -> str:
        if review_saved:
            return self.review_saved()
        m = self._target(number)
        if m is None:
            return ("NOT SENT: which email? Check email first (or read one), then reply to it by its number. "
                    "Ask the user.")
        body = (body or "").strip()
        if not body:
            return "NOT SENT: what should the reply say? Ask the user."
        acct = m["account"]
        if acct.signature and acct.signature not in body:
            body = f"{body}\n\n{acct.signature}"
        who, subj = m["from"], m["subject"]
        if getattr(self.reg, "remote", False):
            self.saved.add({"account": acct.address, "label": acct.label, "id": m["id"], "to": who,
                            "subject": subj, "body": body, "reply_all": bool(reply_all),
                            "saved": datetime.now().astimezone().isoformat(timespec="minutes")})
            return (f"SAVED, NOT SENT: the reply to {who} about '{subj}' will be read back for a yes when the "
                    "user is back at the desk. Tell the user that.")
        question = (f"Reply{' to everyone' if reply_all else ''} to {who} about '{subj}' from {acct.label}? "
                    f"It says: {body}")

        def send() -> str:
            try:
                acct.reply(m["id"], body, bool(reply_all))
            except Exception as e:
                log.warning("reply from %s failed: %s", acct.address, e)
                return f"The reply could not be sent: {e}"
            log.warning("reply sent from %s to %s (%d chars)", acct.address, who, len(body))
            return f"Replied to {who} from {acct.label}."
        out = confirm_action(self.reg, question, send, no_reply="Okay, sir, I won't send it.")
        return "Not sent: the user declined." if out.startswith("Not done") else out

    def review_saved(self) -> str:
        """At the desk: offer each reply dictated in the car for a yes, one by one."""
        items = self.saved.take()
        if not items:
            return "No replies from the car are waiting."
        done, kept = [], []
        accts = {a.address.lower(): a for a in self.mailer.accounts}
        for it in items:
            a = accts.get(it["account"].lower())
            if a is None:
                continue
            q = (f"From the car: reply{' to everyone' if it.get('reply_all') else ''} to {it['to']} about "
                 f"'{it['subject']}' from {a.label}? It says: {it['body']}")
            if not self.reg.confirm(q):
                done.append(f"not sent to {it['to']}")
                continue
            try:
                a.reply(it["id"], it["body"], bool(it.get("reply_all")))
                done.append(f"sent to {it['to']}")
            except Exception as e:
                kept.append(it)
                done.append(f"couldn't send to {it['to']} ({e})")
        for it in kept:
            self.saved.add(it)
        self.reg.declined = False
        return "Car replies: " + "; ".join(done) + "."

    # ---- follow-ups
    def waiting_on(self, days: int | None = None) -> list[dict]:
        days = int(days or self.waiting_days)
        now = datetime.now().astimezone()
        readers, _ = self.mailer._readers("")
        out = []
        for a in readers:
            try:
                sent = a.sent(now - timedelta(days=14), now - timedelta(days=days))
            except Exception as e:
                log.warning("sent items of %s unreadable: %s", a.label, e)
                continue
            me = a.address.lower()
            latest: dict[str, dict] = {}
            for s in sent:
                real = [t for t in s["to"] if t[1] and t[1].lower() != me and not M.FYI_ADDR.search(t[1])]
                if real and s["conversation"] and s["conversation"] not in latest:
                    s["to"] = real
                    latest[s["conversation"]] = s

            def check(s, a=a):
                try:
                    return s, a.answered(s["conversation"], s["sent"])
                except Exception:
                    return s, True
            with ThreadPoolExecutor(max_workers=6) as pool:
                for s, ok in pool.map(check, list(latest.values())[:25]):
                    if not ok:
                        out.append({"account": a.label, "to": s["to"], "subject": s["subject"], "sent": s["sent"]})
        out.sort(key=lambda s: s["sent"])
        return out

    def follow_up(self, action: str = "watch", person: str = "", by: str = "", about: str = "", number: int = 0,
                  **_) -> str:
        a = (action or "watch").lower()
        if a in ("waiting_on", "waiting", "unanswered"):
            items = self.waiting_on()
            if not items:
                return f"Nothing you sent in the last two weeks has gone {self.waiting_days}+ days without a reply."
            rows = [f"{i}. To {', '.join(n or ad for n, ad in s['to'][:2])}: '{s['subject']}' "
                    f"({s['account']}, sent {_day(s['sent'])})" for i, s in enumerate(items, 1)]
            return (f"Sent mail with no reply after {self.waiting_days} days:\n" + "\n".join(rows)
                    + "\nSay who they're waiting on, briefly. Offer to watch any of them for a reply.")
        if a == "list":
            items = self.follow.open()
            if not items:
                return "No replies are being watched for."
            return "Watching for replies:\n" + "\n".join(
                f"{x['id']}. {x['who']}" + (f" about {x['about']}" if x["about"] else "")
                + f", by {_day(datetime.fromisoformat(x['by']))}" for x in items)
        if a in ("cancel", "stop", "remove"):
            hits = [x for x in self.follow.open() if (number and x["id"] == int(number))
                    or (person and M._plain(person) in M._plain(x["who"]))]
            if len(hits) != 1:
                return "Which one? " + self.follow_up("list")
            hits[0]["status"] = "cancelled"
            self.follow.save()
            return f"Stopped watching for {hits[0]['who']}'s reply."
        if not person.strip():
            return "NOT DONE: whose reply should I watch for? Ask the user."
        due = parse_when(by or "", future=True) if by else datetime.now().astimezone() + timedelta(days=3)
        if due is None:
            return f"Couldn't understand {by!r}; ask the user for a day or date."
        address = ""
        if self.mailer.accounts:
            found, _problem = self.mailer.recipients(person, self.mailer.accounts[0])
            address = found[0] if found else ""
        item = self.follow.add(person.strip(), address, about.strip(), due)
        return (f"Watching for a reply from {item['who']}" + (f" <{address}>" if address else "")
                + (f" about {item['about']}" if item["about"] else "")
                + f". If nothing arrives by {_day(due)} at {_clock(due)}, I'll tell you; if it does, I'll stay quiet.")

    def check_follow_ups(self, announce=None, notice=None) -> None:
        """Called every few minutes: a reply arrived -> quiet note; due with no reply -> say so."""
        now = datetime.now().astimezone()
        changed = False
        readers, _ = self.mailer._readers("")
        for x in self.follow.open():
            since = datetime.fromisoformat(x["since"])
            got = None
            for a in readers:
                try:
                    hits = a.messages(unread_only=False, sender=x["address"] or x["who"], limit=5, folder=None)
                except Exception:
                    continue
                got = next((m for m in hits if m["received"] > since), None)
                if got:
                    break
            if got:
                x["status"] = "replied"
                changed = True
                if notice:
                    notice(f"{x['who']} replied ({got['subject']}); you'd asked me to watch for it.")
            elif now >= datetime.fromisoformat(x["by"]):
                x["status"] = "overdue"
                changed = True
                if announce:
                    announce(f"{x['who']} hasn't replied" + (f" about {x['about']}" if x["about"] else "")
                             + " yet. You asked me to tell you.")
        if changed:
            self.follow.save()

    # ---- deadlines
    def deadline_list(self, fresh: bool = False) -> list[dict]:
        self._deadline_list = [d for d in self.deadlines.scan(fresh=fresh) if d["status"] != "dismissed"]
        return self._deadline_list

    def deadlines_tool(self, action: str = "find", number: int = 0, calendar: str = "", title: str = "", **_) -> str:
        a = (action or "find").lower()
        if a in ("find", "list", "scan", "check"):
            items = self.deadline_list(fresh=True)
            if not items:
                return "No upcoming deadlines found in the last two weeks of mail (Inbox and watched folders)."
            rows = [f"{i}. {d['date']:%a %b} {d['date'].day}: '{d['subject']}' from {d['from']} ({d['account']}"
                    f"{', ' + d['folder'] if d['folder'] != 'Inbox' else ''}) - \"{d['phrase']}\""
                    + (" [already on the calendar]" if d["status"] == "added" else "")
                    for i, d in enumerate(items, 1)]
            return ("Deadlines found in mail:\n" + "\n".join(rows) + "\nTell the user the new ones, soonest first. "
                    "Offer to put each on the calendar with a reminder a week ahead (action=add, number=N).")
        if not self._deadline_list:
            self.deadline_list()
        if not number or not 1 <= int(number) <= len(self._deadline_list):
            return "NOT DONE: which deadline (its number from the list)? List them first (action=find)."
        d = self._deadline_list[int(number) - 1]
        if a in ("dismiss", "ignore", "skip"):
            self.deadlines.mark(d, "dismissed")
            return f"Okay, I'll stop mentioning '{d['subject']}'."
        writer = getattr(self.reg, "calendar_writer", None)
        if writer is None:
            return "No calendar can be changed, so it can't be added."
        cal = calendar or self.deadline_calendar or d["account"]
        if writer.pick(cal) is None:
            cal = calendar or ""
        name = (title or f"Due: {re.sub(r'^(re|fw|fwd):\s*', '', d['subject'], flags=re.I)}").strip()[:120]
        result = writer.calendar_add(cal, name, d["date"].date().isoformat(), all_day=True)
        if result.startswith("Added") or result.startswith("Opened"):
            self.deadlines.mark(d, "added")
            mem = getattr(self.reg, "memory", None)
            if mem is not None:
                when = d["date"].replace(hour=9) - timedelta(days=7)
                now = datetime.now().astimezone()
                if when <= now:
                    when = (now + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
                if when < d["date"]:
                    mem.add_reminder(f"Coming up {d['date']:%A, %B} {d['date'].day}: {name}", when)
                    result += f" Reminder set for {_day(when)} at 9 AM."
        return result


def register(reg: ToolRegistry, cfg) -> None:
    mailer = getattr(reg, "mailer", None)
    if mailer is None or not any(a.ms is not None for a in mailer.accounts):
        return
    ib = Inbox(reg, cfg, mailer)
    reg.inbox = ib
    reg.add("email_triage",
            "What needs the user in their unread email (Inbox and watched folders), sorted into needs-you, "
            "bills & receipts and FYI. Use for 'what needs me?', 'anything important?', 'read me anything "
            "important since 8'. since = a time the user said ('8', '8 am', 'yesterday'), else empty (3 days).",
            params({"since": {"type": "string"}}), ib.email_triage)
    reg.add("reply_email",
            "Reply to an email from the last list (number) or the one just read (number 0): body = what the "
            "user wants to say, written as the user (first person). The user hears a read-back and must say yes. "
            "review_saved=true: go through replies dictated in the car.",
            params({"body": {"type": "string"}, "number": {"type": "integer"}, "reply_all": {"type": "boolean"},
                    "review_saved": {"type": "boolean"}}), ib.reply_email)
    reg.add("follow_up",
            "Track replies. action=watch: tell the user if `person` hasn't replied by `by` ('Friday', "
            "'Dec 5 5pm'), about = the topic; action=list; action=cancel (person or number); "
            "action=waiting_on: sent mail nobody has answered for 3+ days ('who am I waiting on?').",
            params({"action": {"type": "string"}, "person": {"type": "string"}, "by": {"type": "string"},
                    "about": {"type": "string"}, "number": {"type": "integer"}}), ib.follow_up)
    reg.add("deadlines",
            "Deadlines found in email ('respond by', 'due', 'renewal'), in the Inbox and watched folders. "
            "action=find lists them; action=add, number=N puts one on a calendar (all day) with a reminder a "
            "week ahead, after the user's yes (calendar = which, else the default); action=dismiss, number=N.",
            params({"action": {"type": "string"}, "number": {"type": "integer"}, "calendar": {"type": "string"},
                    "title": {"type": "string"}}), ib.deadlines_tool)
