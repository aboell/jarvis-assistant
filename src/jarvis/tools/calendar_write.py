"""Adding, moving and cancelling calendar events (Microsoft 365 and Google Calendar).

* Microsoft 365: Graph with delegated Calendars.ReadWrite (same Entra app and DPAPI token
  cache as reading). Sign in once more with:  jarvis.exe --calendar-login
* Google Calendar: the Calendar API with your own OAuth client (scope calendar.events only:
  events, not settings or sharing). Token stored DPAPI-encrypted in data/. Same command.
  Once signed in, that calendar is also *read* through the API (live) instead of its iCal link.

Every change is read back (calendar, title, day and time) and needs the user's yes first,
at the desk or from the car app (tools.confirm_action).
"""

from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime, timedelta

import httpx

from ..config import PROJECT_ROOT
from . import ToolRegistry, confirm_action, params
from .. import platforms as osx
from .calendar import GRAPH, MicrosoftAccount, _windows_tz, invalidate
from ..persona import name as _name

log = logging.getLogger(__name__)

MS_WRITE_SCOPES = ["Calendars.ReadWrite"]
GOOGLE_SCOPES = ["https://www.googleapis.com/auth/calendar.events"]
GOOGLE_SECRET = PROJECT_ROOT / "data" / "google_client_secret.json"
GOOGLE_TOKEN = PROJECT_ROOT / "data" / "google_calendar_token.bin"
GCAL = "https://www.googleapis.com/calendar/v3"
SEARCH_DAYS = 45            # how far ahead to look for an event to move/cancel when no date is given


def _plain(s: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", str(s).lower()).split())


def _when(start: datetime, end: datetime, all_day: bool) -> str:
    day = start.strftime("%A, %B %d").replace(" 0", " ")
    if all_day:
        days = (end.date() - start.date()).days
        return f"{day}, all day" + (f" ({days} days)" if days > 1 else "")
    clock = lambda d: d.strftime("%I:%M %p").lstrip("0").replace(":00 ", " ")
    return f"{day} from {clock(start)} to {clock(end)}"


def _parse(value: str) -> datetime:
    dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.astimezone()


# ---------------------------------------------------------------- Microsoft 365
class MsCalendar:
    def __init__(self, client_id: str, spec: dict):
        self.label = spec.get("label") or spec["account"]
        self.account = MicrosoftAccount(client_id, self.label, spec["account"], spec.get("tenant", ""),
                                        scopes=MS_WRITE_SCOPES)
        self.names = {_plain(self.label), _plain(spec["account"]), _plain(spec["account"].split("@")[1].split(".")[0])}
        self.names |= {_plain(n) for n in spec.get("names", [])}

    def ready(self) -> str | None:
        return None if self.account.signed_in() else \
            f"{self.label} isn't signed in for calendar changes yet (run {osx.CLI} --calendar-login)"

    def _h(self):
        return {"Authorization": f"Bearer {self.account.token()}", "Prefer": f'outlook.timezone="{_windows_tz()}"'}

    def find(self, start: datetime, end: datetime) -> list[dict]:
        r = httpx.get(f"{GRAPH}/me/calendar/calendarView", headers=self._h(), timeout=20, params={
            "startDateTime": start.isoformat(), "endDateTime": end.isoformat(), "$top": "200",
            "$select": "id,subject,start,end,isAllDay,location,attendees,isOrganizer"})
        r.raise_for_status()
        out = []
        for e in r.json().get("value", []):
            out.append({"id": e["id"], "title": e.get("subject") or "(no title)",
                        "start": datetime.fromisoformat(e["start"]["dateTime"][:19]).astimezone(),
                        "end": datetime.fromisoformat(e["end"]["dateTime"][:19]).astimezone(),
                        "all_day": bool(e.get("isAllDay")),
                        "guests": len(e.get("attendees") or []) if e.get("isOrganizer") else 0})
        return out

    @staticmethod
    def _body(title, start, end, all_day, location) -> dict:
        tz = _windows_tz()
        fmt = (lambda d: d.strftime("%Y-%m-%dT00:00:00")) if all_day else (lambda d: d.strftime("%Y-%m-%dT%H:%M:%S"))
        b = {"start": {"dateTime": fmt(start), "timeZone": tz}, "end": {"dateTime": fmt(end), "timeZone": tz},
             "isAllDay": bool(all_day)}
        if title is not None:
            b["subject"] = title
        if location:
            b["location"] = {"displayName": location}
        return b

    def add(self, title, start, end, all_day, location) -> None:
        httpx.post(f"{GRAPH}/me/calendar/events", headers=self._h(), timeout=20,
                   json=self._body(title, start, end, all_day, location)).raise_for_status()

    def update(self, ev, title, start, end, all_day, location) -> None:
        httpx.patch(f"{GRAPH}/me/events/{ev['id']}", headers=self._h(), timeout=20,
                    json=self._body(title, start, end, all_day, location)).raise_for_status()

    def delete(self, ev) -> None:
        httpx.delete(f"{GRAPH}/me/events/{ev['id']}", headers=self._h(), timeout=20).raise_for_status()


# ---------------------------------------------------------------- Google
def _dpapi_save(path, text: str) -> None:
    """Keep a secret for this user only: Windows DPAPI, or the macOS Keychain."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(osx.protect(text, f"Jarvis Google {path.stem}"))


def _dpapi_load(path) -> str | None:
    if not path.exists():
        return None
    return osx.unprotect(path.read_bytes(), f"Jarvis Google {path.stem}")


class GoogleCalendar:
    def __init__(self, spec: dict):
        self.label = spec.get("label") or "Google"
        self.calendar_id = spec.get("calendar_id") or "primary"
        self.names = {_plain(self.label), "google"} | {_plain(n) for n in spec.get("names", [])}
        self._creds = None

    # -- auth
    def creds(self):
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials

        if self._creds is None:
            raw = _dpapi_load(GOOGLE_TOKEN)
            if not raw:
                return None
            self._creds = Credentials.from_authorized_user_info(json.loads(raw), GOOGLE_SCOPES)
        if not self._creds.valid and self._creds.refresh_token:
            self._creds.refresh(Request())
            _dpapi_save(GOOGLE_TOKEN, self._creds.to_json())
        return self._creds if self._creds.valid else None

    def ready(self) -> str | None:
        try:
            return None if self.creds() else f"Google Calendar isn't signed in (run {osx.CLI} --calendar-login)"
        except Exception as e:
            return f"Google Calendar sign-in failed ({e}); run {osx.CLI} --calendar-login"

    def login(self) -> None:
        from google_auth_oauthlib.flow import InstalledAppFlow

        if not GOOGLE_SECRET.exists():
            raise RuntimeError(f"save your Google OAuth client file as {GOOGLE_SECRET} first (see README)")
        flow = InstalledAppFlow.from_client_secrets_file(str(GOOGLE_SECRET), GOOGLE_SCOPES)
        creds = flow.run_local_server(port=0, prompt="consent", access_type="offline",
                                      authorization_prompt_message="Opening Google sign-in in your browser…")
        _dpapi_save(GOOGLE_TOKEN, creds.to_json())
        self._creds = creds

    def _h(self):
        c = self.creds()
        if not c:
            raise RuntimeError("Google Calendar isn't signed in")
        return {"Authorization": f"Bearer {c.token}"}

    # -- events
    def _url(self, *parts):
        from urllib.parse import quote

        return "/".join([GCAL, "calendars", quote(self.calendar_id, safe=""), "events",
                         *(quote(p, safe="") for p in parts)])

    def find(self, start: datetime, end: datetime) -> list[dict]:
        r = httpx.get(self._url(), headers=self._h(), timeout=20, params={
            "timeMin": start.isoformat(), "timeMax": end.isoformat(), "singleEvents": "true",
            "orderBy": "startTime", "maxResults": "250"})
        r.raise_for_status()
        out = []
        for e in r.json().get("items", []):
            if e.get("status") == "cancelled":
                continue
            s, en = e.get("start", {}), e.get("end", {})
            all_day = "date" in s
            if all_day:
                st = datetime.combine(date.fromisoformat(s["date"]), datetime.min.time()).astimezone()
                et = datetime.combine(date.fromisoformat(en["date"]), datetime.min.time()).astimezone()
            else:
                st, et = _parse(s["dateTime"]).astimezone(), _parse(en["dateTime"]).astimezone()
            out.append({"id": e["id"], "title": e.get("summary") or "(no title)", "start": st, "end": et,
                        "all_day": all_day, "location": e.get("location"),
                        "guests": len(e.get("attendees") or []) if (e.get("organizer") or {}).get("self") else 0})
        return out

    def events(self, start: datetime, end: datetime) -> list[dict]:
        """For the calendar reader: same shape as the other sources."""
        return [{"calendar": self.label, "subject": e["title"], "start": e["start"], "end": e["end"],
                 "all_day": e["all_day"], "location": e.get("location")} for e in self.find(start, end)]

    @staticmethod
    def _body(title, start, end, all_day, location) -> dict:
        if all_day:
            b = {"start": {"date": start.date().isoformat()}, "end": {"date": end.date().isoformat()}}
        else:
            b = {"start": {"dateTime": start.isoformat()}, "end": {"dateTime": end.isoformat()}}
        if title is not None:
            b["summary"] = title
        if location:
            b["location"] = location
        return b

    def add(self, title, start, end, all_day, location) -> None:
        httpx.post(self._url(), headers=self._h(), timeout=20,
                   json=self._body(title, start, end, all_day, location)).raise_for_status()

    def update(self, ev, title, start, end, all_day, location) -> None:
        httpx.patch(self._url(ev["id"]), headers=self._h(), timeout=20, params={"sendUpdates": "all"},
                    json=self._body(title, start, end, all_day, location)).raise_for_status()

    def delete(self, ev) -> None:
        httpx.delete(self._url(ev["id"]), headers=self._h(), timeout=20,
                     params={"sendUpdates": "all"}).raise_for_status()


class GoogleWebCalendar:
    """Google Calendar in the browser, for accounts where no app may connect (e.g. Google Advanced
    Protection). Adding: Google Calendar's own new-event page opens in Edge with everything filled
    in, and the user clicks Save. Moving/cancelling: the event is found in the calendar's iCal copy
    and its day opens in Google Calendar for the user to change. Desk only."""

    compose_only = True

    def __init__(self, spec: dict, cfg):
        self.label = spec.get("label") or "Google"
        self.names = {_plain(self.label), "google"} | {_plain(n) for n in spec.get("names", [])}
        self.account = str(spec.get("account", "")).strip()
        self.edge_profile = str(spec.get("edge_profile") or cfg.raw.get("music", {}).get("edge_profile", ""))
        self.feed = None
        for f in cfg.calendar.ics:                      # its iCal link, to find existing events
            if f.get("url") and f.get("label", "").lower() == str(spec.get("ics", self.label)).lower():
                from .calendar import IcsFeed

                self.feed = IcsFeed(self.label, f["url"])

    def ready(self) -> str | None:
        return None

    def _open(self, url: str) -> None:
        from .music import open_music

        open_music(url, self.edge_profile)

    def _user(self) -> dict:
        return {"authuser": self.account} if self.account else {}

    def open_new(self, title, start: datetime, end: datetime, all_day: bool, location: str) -> None:
        from datetime import timezone
        from urllib.parse import urlencode

        if all_day:
            dates = f"{start:%Y%m%d}/{end:%Y%m%d}"
        else:   # UTC with Z: unambiguous whatever Google thinks the time zone is
            utc = lambda d: d.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            dates = f"{utc(start)}/{utc(end)}"
        q = {"action": "TEMPLATE", "text": title, "dates": dates, **self._user()}
        if location:
            q["location"] = location
        self._open("https://calendar.google.com/calendar/render?" + urlencode(q))

    def open_day(self, day: datetime) -> None:
        from urllib.parse import urlencode

        extra = ("?" + urlencode(self._user())) if self.account else ""
        self._open(f"https://calendar.google.com/calendar/r/day/{day:%Y/%m/%d}{extra}")

    def find(self, start: datetime, end: datetime) -> list[dict]:
        if self.feed is None:
            return []
        return [{"id": None, "title": e["subject"], "start": e["start"], "end": e["end"], "all_day": e["all_day"],
                 "guests": 0} for e in self.feed.events(start, end)]


# ---------------------------------------------------------------- the tools
class CalendarWriter:
    def __init__(self, cfg, reg: ToolRegistry):
        self.reg = reg
        c = cfg.calendar
        self.calendars: list = []
        for m in c.microsoft:
            try:
                self.calendars.append(MsCalendar(c.client_id, m))
            except Exception as e:
                log.warning("calendar writing: skipping %s: %s", m.get("label"), e)
        g = cfg.raw.get("calendar", {}).get("google")
        if g:
            web = str(g.get("mode", "api")).lower() == "web"
            self.calendars.append(GoogleWebCalendar(g, cfg) if web else GoogleCalendar(g))

    def pick(self, name: str):
        n = _plain(name)
        if not n:
            return None
        squash = lambda x: x.replace(" ", "")
        for c in self.calendars:
            if any(squash(n) == squash(x) for x in c.names):
                return c
        said = set(n.split())
        hits = [c for c in self.calendars if any(x.split() and set(x.split()) <= said for x in c.names)]
        return hits[0] if len(hits) == 1 else None

    def _which(self, calendar: str):
        cal = self.pick(calendar)
        if cal is None:
            names = ", ".join(c.label for c in self.calendars)
            return None, (f"NOT DONE: ask the user which calendar ({names})."
                          + (f" '{calendar}' isn't one of them." if calendar else "") + " Don't guess.")
        problem = cal.ready()
        return (None, f"NOT DONE: {problem}.") if problem else (cal, None)

    @staticmethod
    def _times(start: str, end: str, duration_minutes, all_day: bool):
        s = _parse(start)
        if all_day:
            s = s.replace(hour=0, minute=0, second=0, microsecond=0)
            e = _parse(end).replace(hour=0, minute=0) + timedelta(days=1) if end else s + timedelta(days=1)
        else:
            e = _parse(end) if end else s + timedelta(minutes=int(duration_minutes or 60))
        if e <= s:
            raise ValueError("the end is before the start")
        return s, e

    def _desk_only(self, cal) -> str:
        others = ", ".join(c.label for c in self.calendars if not getattr(c, "compose_only", False))
        return (f"NOT DONE: {cal.label} can only be changed from the desk (in Google Calendar on the PC). "
                f"Offer to use {others or 'another calendar'} instead, or to do it later at the desk.")

    def _show_day(self, cal, event: str, date: str, verb: str) -> str:
        """Browser-only calendar: open the event's day for the user to change it there."""
        if getattr(self.reg, "remote", False):
            return self._desk_only(cal)
        ev, problem = self._find(cal, event, date)
        if ev is None and not date:
            return problem
        day = ev["start"] if ev else _parse(date)
        try:
            cal.open_day(day)
        except Exception as err:
            return f"Couldn't open Google Calendar: {err}"
        what = f"'{ev['title']}' is {_when(ev['start'], ev['end'], ev['all_day'])}" if ev else \
            f"I couldn't spot '{event}' in its calendar feed (it may be very new)"
        return (f"Opened {day:%A, %B %d} in {cal.label} in the browser; {what}. NOT {verb.upper()}D YET: tell the "
                f"user to click the event there to {verb} it.")

    def _done(self, msg: str):
        def run():
            invalidate()
            return msg
        return run

    def calendar_add(self, calendar: str, title: str, start: str, end: str = "", duration_minutes: int = 60,
                     all_day: bool = False, location: str = "") -> str:
        if not self.calendars:
            return "No calendars are set up for changes."
        cal, problem = self._which(calendar)
        if problem:
            return problem
        try:
            s, e = self._times(start, end, duration_minutes, all_day)
        except ValueError as err:
            return f"NOT DONE: bad time ({err}). Use local ISO date-times like 2026-11-26T14:00."
        title = (title or "").strip() or "Event"
        where = f", at {location}" if location else ""
        if getattr(cal, "compose_only", False):
            if getattr(self.reg, "remote", False):
                return self._desk_only(cal)
            try:
                cal.open_new(title, s, e, all_day, location)
            except Exception as err:
                return f"Couldn't open Google Calendar: {err}"
            log.warning("calendar: opened a new-event page on %s", cal.label)
            return (f"Opened a new {cal.label} event in the browser: '{title}', {_when(s, e, all_day)}{where}. "
                    "NOT SAVED YET: tell the user to check it and click Save.")
        question = f"Add '{title}' to your {cal.label} calendar, {_when(s, e, all_day)}{where}?"

        def run():
            try:
                cal.add(title, s, e, all_day, location)
            except Exception as err:
                log.warning("calendar add on %s failed: %s", cal.label, err)
                return f"Couldn't add it: {err}"
            log.warning("calendar: added %r to %s at %s", title, cal.label, s.isoformat())
            return self._done(f"Added '{title}' to the {cal.label} calendar, {_when(s, e, all_day)}.")()
        return confirm_action(self.reg, question, run, "Okay, sir, I'll leave your calendar as it is.")

    def _find(self, cal, event: str, on_date: str):
        if on_date:
            d = _parse(on_date).replace(hour=0, minute=0, second=0, microsecond=0)
            start, end = d, d + timedelta(days=1)
        else:
            start = datetime.now().astimezone() - timedelta(hours=2)
            end = start + timedelta(days=SEARCH_DAYS)
        words = [w for w in _plain(event).split() if len(w) > 2 or w.isdigit()] or _plain(event).split()
        hits = [ev for ev in cal.find(start, end) if all(w in _plain(ev["title"]) for w in words)]
        if not hits:
            return None, (f"NOT DONE: no event matching '{event}' on the {cal.label} calendar"
                          + (f" on {start.strftime('%A, %B %d')}" if on_date else " in the next weeks")
                          + ". Ask the user for the exact title or date.")
        if len(hits) > 1:
            opts = "; ".join(f"'{h['title']}' {_when(h['start'], h['end'], h['all_day'])}" for h in hits[:6])
            return None, f"NOT DONE: several matches: {opts}. Ask the user which one (a date narrows it)."
        return hits[0], None

    def calendar_change(self, calendar: str, event: str, date: str = "", new_start: str = "", new_end: str = "",
                        new_title: str = "", new_location: str = "") -> str:
        cal, problem = self._which(calendar)
        if problem:
            return problem
        if getattr(cal, "compose_only", False):
            return self._show_day(cal, event, date, "change")
        ev, problem = self._find(cal, event, date)
        if problem:
            return problem
        s, e = ev["start"], ev["end"]
        if new_start:
            ns = _parse(new_start)
            e = _parse(new_end) if new_end else ns + (e - s)
            s = ns
        elif new_end:
            e = _parse(new_end)
        if e <= s:
            return "NOT DONE: the new end is before the start."
        title = new_title.strip() or None
        changes = []
        if (s, e) != (ev["start"], ev["end"]):
            changes.append(f"from {_when(ev['start'], ev['end'], ev['all_day'])} to {_when(s, e, ev['all_day'])}")
        if title:
            changes.append(f"rename it to '{title}'")
        if new_location:
            changes.append(f"set the location to {new_location}")
        if not changes:
            return "NOT DONE: nothing to change. Ask the user what to change."
        guests = f" Its {ev['guests']} guests will be notified." if ev.get("guests") else ""
        question = f"On your {cal.label} calendar, change '{ev['title']}': {'; '.join(changes)}?{guests}"

        def run():
            try:
                cal.update(ev, title, s, e, ev["all_day"], new_location)
            except Exception as err:
                log.warning("calendar change on %s failed: %s", cal.label, err)
                return f"Couldn't change it: {err}"
            log.warning("calendar: changed %r on %s", ev["title"], cal.label)
            return self._done(f"Done: '{title or ev['title']}' is now {_when(s, e, ev['all_day'])}.")()
        return confirm_action(self.reg, question, run, "Okay, sir, I'll leave it as it is.")

    def calendar_cancel(self, calendar: str, event: str, date: str = "") -> str:
        cal, problem = self._which(calendar)
        if problem:
            return problem
        if getattr(cal, "compose_only", False):
            return self._show_day(cal, event, date, "delete")
        ev, problem = self._find(cal, event, date)
        if problem:
            return problem
        guests = f" Its {ev['guests']} guests will get a cancellation." if ev.get("guests") else ""
        question = (f"Delete '{ev['title']}', {_when(ev['start'], ev['end'], ev['all_day'])}, "
                    f"from your {cal.label} calendar?{guests}")

        def run():
            try:
                cal.delete(ev)
            except Exception as err:
                log.warning("calendar delete on %s failed: %s", cal.label, err)
                return f"Couldn't delete it: {err}"
            log.warning("calendar: deleted %r from %s", ev["title"], cal.label)
            return self._done(f"Deleted '{ev['title']}' from the {cal.label} calendar.")()
        return confirm_action(self.reg, question, run, "Okay, sir, I'll keep it.")


def register(reg: ToolRegistry, cfg) -> None:
    w = CalendarWriter(cfg, reg)
    if not w.calendars:
        return
    reg.calendar_writer = w        # deadlines from mail go on a calendar through it
    names = ", ".join(f"'{c.label}'" for c in w.calendars)
    common = (f"calendar = which one ({names}); if the user didn't say, call with it empty and ask. Times are "
              "local ISO date-times like 2026-11-26T14:00. The user hears a read-back and must say yes first.")
    reg.add("calendar_add", "Add an event to one of the user's calendars. " + common,
            params({"calendar": {"type": "string"}, "title": {"type": "string"}, "start": {"type": "string"},
                    "end": {"type": "string"}, "duration_minutes": {"type": "integer"},
                    "all_day": {"type": "boolean"}, "location": {"type": "string"}}, ["title", "start"]),
            w.calendar_add)
    reg.add("calendar_change", "Move, rename or relocate an existing event (found by words from its title, "
            "plus its date if known). " + common,
            params({"calendar": {"type": "string"}, "event": {"type": "string"}, "date": {"type": "string"},
                    "new_start": {"type": "string"}, "new_end": {"type": "string"},
                    "new_title": {"type": "string"}, "new_location": {"type": "string"}}, ["event"]),
            w.calendar_change)
    reg.add("calendar_cancel", "Delete an event from one of the user's calendars (found by words from its "
            "title, plus its date if known). " + common,
            params({"calendar": {"type": "string"}, "event": {"type": "string"}, "date": {"type": "string"}},
                   ["event"]),
            w.calendar_cancel)


def login_all(cfg, only: str = "") -> None:
    """--calendar-login: Microsoft accounts with permission to change events, then Google."""
    w = CalendarWriter(cfg, ToolRegistry())
    for c in w.calendars:
        if only and _plain(only) not in c.names:
            continue
        if isinstance(c, MsCalendar):
            if c.account.signed_in():
                print(f"[{c.label}] already signed in (can read and change events).")
                continue
            try:
                c.account.login()
                print(f"[{c.label}] signed in; {_name()} can now add, move and cancel events.")
            except Exception as e:
                print(f"[{c.label}] sign-in failed: {e}")
        elif getattr(c, "compose_only", False):
            print(f"[{c.label}] Google Calendar in the browser: nothing to sign in (you click Save in Google).")
        else:
            if c.ready() is None:
                print(f"[{c.label}] Google Calendar already signed in.")
                continue
            try:
                c.login()
                print(f"[{c.label}] Google Calendar signed in.")
            except Exception as e:
                print(f"[{c.label}] Google sign-in failed: {e}")
