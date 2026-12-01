"""The morning briefing ("brief me this morning") and the end-of-day wrap-up ("wrap up my day").

Both gather everything in parallel, straight from the tools (no AI guesswork), and hand the model a
ready-made script to read out. The HUD shows a reminder of each command (7-10 AM, 3-6 PM) until it
has been asked for that day; data/briefing_state.json remembers when.
"""

from __future__ import annotations

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

from ..config import PROJECT_ROOT
from . import ToolRegistry, params

log = logging.getLogger(__name__)
STATE_PATH = PROJECT_ROOT / "data" / "briefing_state.json"
LISTENERS: list = []           # fn({"type": "hints", ...}) -> the HUD

# "brief me this morning", "brief me", "morning briefing", "give me my daily rundown" -- not "brief me on X"
MORNING_RX = re.compile(r"\b(brief me (?:this morning|for (?:the|my) day|on (?:my|the) day|for today)|"
                        r"(?:morning|daily) (?:brief(?:ing)?|rundown|report|summary)|"
                        r"give me (?:my|the|a) (?:morning |daily )?(?:brief(?:ing)?|rundown))\b|"
                        r"^\W*(?:(?:hey )?jarvis\W+)?(?:please )?brief me(?: please)?\W*$", re.I)
# "wrap up my day", "end of day wrap-up", "close out the day" -- not "wrap up this email"
WRAP_RX = re.compile(r"\b(wrap(?:ping)? up (?:my|the|for the) day|wrap up for today|day wrap|"
                     r"end[- ]of[- ](?:the[- ])?day (?:wrap[- ]?up|summary|briefing|rundown|report)|"
                     r"close (?:out )?(?:my|the) day|evening (?:brief(?:ing)?|rundown|summary))\b|"
                     r"^\W*(?:(?:hey )?jarvis\W+)?(?:let's |please )?(?:wrap(?: it)? up|wrap-up)(?: please)?\W*$", re.I)


def wanted(text: str) -> str | None:
    """'morning' / 'wrapup' when the user asks for one of them."""
    t = text.split("\n\n(")[0]
    if WRAP_RX.search(t):
        return "wrapup"
    if MORNING_RX.search(t):
        return "morning"
    return None


class BriefingState:
    def __init__(self, path=STATE_PATH):
        self.path = path
        try:
            self.data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.data = {}

    def hints(self) -> dict:
        return {"type": "hints", "brief_done": self.data.get("morning"), "wrap_done": self.data.get("wrapup")}

    def done(self, kind: str) -> None:
        self.data[kind] = date.today().isoformat()
        self.data[f"{kind}_at"] = datetime.now().astimezone().isoformat(timespec="minutes")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.data), encoding="utf-8")
        except OSError as e:
            log.warning("could not save the briefing state: %s", e)
        for fn in list(LISTENERS):
            try:
                fn(self.hints())
            except Exception:
                log.exception("hints listener failed")

    def last(self, kind: str) -> datetime | None:
        t = self.data.get(f"{kind}_at")
        try:
            return datetime.fromisoformat(t) if t else None
        except ValueError:
            return None


def _clock(t: datetime) -> str:
    return t.strftime("%I:%M %p").lstrip("0").replace(":00 ", " ")


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


class Briefing:
    def __init__(self, reg: ToolRegistry, cfg):
        self.reg, self.cfg = reg, cfg
        p = cfg.raw.get("productivity", {})
        self.topics = [str(t) for t in p.get("briefing_news", ["top"])] or ["top"]
        self.headlines = int(p.get("briefing_headlines", 3))
        self.state = BriefingState()

    # ---- pieces (each returns a list of script lines; failures become a short note)
    def _events(self, day: int) -> list[dict]:
        from .meeting import events_between

        start = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=day)
        return events_between(getattr(self.reg, "calendar_sources", None), start, start + timedelta(days=1))

    def _drive_minutes(self, place: str) -> int | None:
        tool = self.reg.get("get_eta")
        r = getattr(getattr(tool, "func", None), "__self__", None)
        if r is None:
            return None
        try:
            origin = r.router.geocode(r.places["home"]) if "home" in r.places else None
            dest = r.router.geocode(r._place(place), near=(origin["lat"], origin["lon"]) if origin else None)
            if not origin or not dest:
                return None
            return round(r.router.route((origin["lat"], origin["lon"]), (dest["lat"], dest["lon"]))["seconds"] / 60)
        except Exception as e:
            log.warning("briefing: drive time to %s failed: %s", place, e)
            return None

    def schedule_today(self) -> list[str]:
        from .meeting import in_person

        now = datetime.now().astimezone()
        evs = self._events(0)
        all_day = [e for e in evs if e["all_day"]]
        timed = [e for e in evs if not e["all_day"] and e["end"] > now]
        if not evs:
            return ["Calendar: nothing scheduled today."]
        out = []
        if timed:
            first = timed[0]
            out.append(f"Calendar: {_plural(len(timed), 'meeting')} left today. First: {first['subject']} at "
                       f"{_clock(first['start'])}" + (f", at {first['location']}" if first.get("location") else "") + ".")
            rest = [f"{e['subject']} at {_clock(e['start'])}" for e in timed[1:5]]
            if rest:
                out.append("Then: " + "; ".join(rest) + ("; and more." if len(timed) > 5 else "."))
            trip = next((e for e in timed if in_person(e)), None)
            if trip:
                mins = self._drive_minutes(trip["location"])
                if mins:
                    leave = trip["start"] - timedelta(minutes=mins + 10)
                    out.append(f"For {trip['subject']} in person: about {mins} minutes' drive, so leave by "
                               f"{_clock(leave)}" + (" (that's now)." if leave <= now else "."))
        else:
            out.append("Calendar: no more meetings today.")
        if all_day:
            out.append("All day: " + "; ".join(e["subject"] for e in all_day[:4]) + ".")
        return out

    def tomorrow_first(self) -> list[str]:
        evs = self._events(1)
        timed = [e for e in evs if not e["all_day"]]
        all_day = [e for e in evs if e["all_day"]]
        out = []
        if timed:
            e = timed[0]
            out.append(f"Tomorrow starts with {e['subject']} at {_clock(e['start'])}"
                       + (f", at {e['location']}" if e.get("location") else "")
                       + (f"; {_plural(len(timed), 'meeting')} in all." if len(timed) > 1 else "."))
        else:
            out.append("Tomorrow: no meetings on the calendar.")
        if all_day:
            out.append("All day tomorrow: " + "; ".join(e["subject"] for e in all_day[:3]) + ".")
        return out

    def mail(self, since: datetime, wrap: bool = False) -> list[str]:
        from . import mail as M
        from .inbox import triage, triage_text

        mailer = getattr(self.reg, "mailer", None)
        if mailer is None:
            return []
        t = triage(mailer, since, getattr(self.reg, "vips", None))
        needs = t["groups"]["needs"]
        _, order = triage_text(t)
        M._last_read[:] = order                      # "read number 2" works after the briefing
        if not needs:
            line = "Email: nothing needs you" + (" from today." if wrap else " right now.")
        else:
            by: dict[str, list] = {}
            for i, m in enumerate(needs, 1):
                by.setdefault(m["account"].label, []).append(f"#{i} {m['from']}" + (" (VIP)" if m.get("vip") else "")
                                                         + f" about {m['subject']}")
            parts = [f"{acct}: " + "; ".join(xs[:4]) + (f"; plus {len(xs) - 4} more" if len(xs) > 4 else "")
                     for acct, xs in by.items()]
            line = (f"Email {'still open' if wrap else 'that needs you'}: {_plural(len(needs), 'message')}. "
                    + " | ".join(parts) + ".")
        other = len(t["groups"]["bills"]), len(t["groups"]["fyi"])
        extra = f" Also {other[0]} bills or receipts and {other[1]} FYI." if any(other) else ""
        return [line + extra] + [f"(Note: {n}.)" for n in t["notes"]]

    def reminders(self, day: int) -> list[str]:
        mem = getattr(self.reg, "memory", None)
        if mem is None:
            return []
        d = date.today() + timedelta(days=day)
        rs = [r for r in mem.pending_reminders() if datetime.fromisoformat(r["due"]).date() == d]
        if not rs:
            return []
        when = "today" if day == 0 else "tomorrow"
        return [f"Reminders {when}: " + "; ".join(
            f"{r['text']} at {_clock(datetime.fromisoformat(r['due']))}" for r in rs[:5]) + "."]

    def deadlines(self, days: int = 7) -> list[str]:
        ib = getattr(self.reg, "inbox", None)
        if ib is None:
            return []
        items = ib.deadline_list()
        soon = [d for d in items if d["date"].date() <= date.today() + timedelta(days=days)]
        new = [d for d in items if d["status"] == "new"]
        out = []
        if soon:
            out.append("Deadlines this week: " + "; ".join(
                f"{d['subject']} on {d['date']:%A}" for d in soon[:4]) + ".")
        if new:
            out.append(f"{_plural(len(new), 'new deadline')} found in your mail; I can put "
                       f"{'it' if len(new) == 1 else 'them'} on your calendar with a reminder a week ahead.")
        return out

    def weather(self) -> list[str]:
        tool = self.reg.get("get_weather")
        if tool is None:
            return []
        w = tool.func()
        if not isinstance(w, dict):
            return []
        now, today = w["now"], (w.get("forecast") or [{}])[0]
        return [f"Weather: {now['temperature']} and {now['conditions'].lower()} now; high {today.get('high')}, "
                f"low {today.get('low')}, {today.get('precipitation_chance', '0%')} chance of rain."]

    def news(self) -> list[str]:
        tool = self.reg.get("news_headlines")
        if tool is None:
            return []
        heads = []
        for topic in self.topics:
            text = tool.func(topic=topic if topic != "top" else "", count=self.headlines)
            for ln in str(text).splitlines():
                m = re.match(r"\s*\d+\.\s*(.+?)(?:\s+\(([^)]+)\))?\s*$", ln)
                if m and len(heads) < self.headlines:
                    heads.append(m.group(1).strip())
        return ["Headlines: " + " | ".join(heads) + "."] if heads else []

    def follow_ups(self, wrap: bool) -> list[str]:
        ib = getattr(self.reg, "inbox", None)
        if ib is None:
            return []
        out = []
        today = date.today()
        due = [x for x in ib.follow.open() if datetime.fromisoformat(x["by"]).date() <= today + timedelta(days=1 if wrap else 0)]
        if due:
            out.append("Replies you're watching for, due " + ("by tomorrow: " if wrap else "today: ")
                       + "; ".join(x["who"] + (f" about {x['about']}" if x["about"] else "") for x in due) + ".")
        if wrap:
            try:
                waiting = ib.waiting_on()
            except Exception as e:
                log.warning("briefing: waiting-on failed: %s", e)
                waiting = []
            if waiting:
                out.append(f"Waiting on {_plural(len(waiting), 'reply')} for {ib.waiting_days}+ days: " + "; ".join(
                    f"{(w['to'][0][0] or w['to'][0][1])} about {w['subject']}" for w in waiting[:4]) + ".")
        saved = len(ib.saved.items)
        if saved:
            out.append(f"{_plural(saved, 'reply')} you dictated in the car {'is' if saved == 1 else 'are'} waiting "
                       "for your yes.")
        return out

    def watched_unread(self) -> list[str]:
        mailer = getattr(self.reg, "mailer", None)
        if mailer is None:
            return []
        readers, _ = mailer._readers("")
        parts = []
        for a in readers:
            if not a.watch:
                continue
            try:
                fs = a.folders(fresh=True)
            except Exception:
                continue
            for w in a.watch:
                for f in a.find_folder(w)[:1]:
                    if f["unread"]:
                        parts.append(f"{f['name']} ({f['unread']})")
        return ["Unread in your watched folders: " + ", ".join(parts) + "."] if parts else []

    def todo(self) -> list[str]:
        t = getattr(self.reg, "todo", None)
        items = t.open() if t else []
        if not items:
            return []
        return [f"To-do list, {len(items)} open: " + "; ".join(x["text"] for x in items[:5])
                + ("; and more." if len(items) > 5 else ".")]

    # ---- the two briefings
    def _run(self, parts: list) -> list[str]:
        lines: list[str] = []
        with ThreadPoolExecutor(max_workers=len(parts)) as pool:
            futures = [pool.submit(fn, *args) for fn, *args in parts]
            for (fn, *_), fut in zip(parts, futures):
                try:
                    lines += fut.result(timeout=40)
                except Exception as e:
                    log.warning("briefing part %s failed: %s", fn.__name__, e)
                    lines.append(f"(Couldn't get the {fn.__name__.replace('_', ' ')}: {str(e)[:80]}.)")
        return lines

    def briefing(self, kind: str = "morning", **_) -> str:
        kind = "wrapup" if str(kind).lower().startswith(("wrap", "end", "even")) else "morning"
        now = datetime.now().astimezone()
        name = getattr(self.cfg.assistant, "user_name", "") or ""
        if kind == "morning":
            since = self.state.last("wrapup")
            if since is None or now - since > timedelta(hours=20):
                since = (now - timedelta(days=1)).replace(hour=17, minute=0, second=0, microsecond=0)
            lines = self._run([(self.schedule_today,), (self.mail, since), (self.reminders, 0), (self.deadlines,),
                               (self.follow_ups, False), (self.weather,), (self.news,)])
            hello = f"Good morning{', ' + name if name else ''}. Here's your day."
            close = "That's the briefing."
        else:
            start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            lines = self._run([(self.mail, start, True), (self.follow_ups, True), (self.tomorrow_first,),
                               (self.watched_unread,), (self.todo,), (self.reminders, 1), (self.deadlines,)])
            hello = f"Here's your wrap-up{', ' + name if name else ''}."
            close = "That's everything for today."
        self.state.done(kind)
        script = "\n".join([hello, *lines, close])
        return (f"{'MORNING BRIEFING' if kind == 'morning' else 'END-OF-DAY WRAP-UP'} (gathered just now):\n{script}\n\n"
                "Read this to the user now, in order, as natural speech: it is meant to be longer than usual "
                "(up to about two minutes), so the short-reply rule doesn't apply. Don't add anything that isn't "
                "here; skip the '#' numbers when speaking; leave out notes in parentheses unless they matter. "
                "The user can stop you or ask about any item ('read number 2').")


def register(reg: ToolRegistry, cfg) -> None:
    b = Briefing(reg, cfg)
    reg.briefing = b
    reg.add("briefing",
            "The user's morning briefing (kind=morning: 'brief me this morning', 'morning briefing') or "
            "end-of-day wrap-up (kind=wrapup: 'wrap up my day', 'end of day'): calendar, mail that needs them, "
            "reminders, deadlines, follow-ups, weather and headlines / open items and tomorrow's first commitment.",
            params({"kind": {"type": "string"}}), b.briefing)
