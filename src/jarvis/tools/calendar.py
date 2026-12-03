"""Calendars from several sources, merged (data only, no AI).

* Microsoft 365 accounts via Microsoft Graph (delegated Calendars.Read),
  one sign-in per account:   jarvis.exe --calendar-login
* Any iCalendar (.ics) feed, e.g. Google Calendar's "Secret address in iCal
  format" — read-only, no OAuth needed.

The Microsoft token cache is encrypted with Windows DPAPI, or kept in the macOS Keychain (msal-extensions).
"""

from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

import httpx
import msal

from ..config import PROJECT_ROOT
from . import ToolRegistry, params

log = logging.getLogger(__name__)

SCOPES = ["Calendars.Read"]
CACHE_PATH = PROJECT_ROOT / "data" / "graph_token_cache.bin"
GRAPH = "https://graph.microsoft.com/v1.0"

_cache_obj = None
_cache_lock = threading.Lock()


def _cache():
    global _cache_obj
    with _cache_lock:
        if _cache_obj is None:
            from msal_extensions import PersistedTokenCache

            from .. import platforms as osx

            CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
            # Windows: a DPAPI-encrypted file; macOS: the Keychain
            _cache_obj = PersistedTokenCache(osx.token_persistence(str(CACHE_PATH)))
        return _cache_obj


def _cli() -> str:
    from .. import platforms as osx

    return osx.CLI


# ---------------------------------------------------------------- Microsoft
class MicrosoftAccount:
    def __init__(self, client_id: str, label: str, account: str, tenant: str = "", scopes: list | None = None):
        self.scopes = list(scopes or SCOPES)   # e.g. email adds Mail.Send (one sign-in covers all)
        if not client_id:
            raise ValueError("calendar.client_id is not set in config.toml")
        self.label = label or account
        self.account = account.lower()
        tenant = tenant or account.split("@")[-1]
        self.app = msal.PublicClientApplication(
            client_id, authority=f"https://login.microsoftonline.com/{tenant}", token_cache=_cache()
        )

    def _match(self):
        return [a for a in self.app.get_accounts() if a.get("username", "").lower() == self.account]

    def signed_in(self, scopes: list | None = None) -> bool:
        acc = self._match()
        return bool(acc and self.app.acquire_token_silent(scopes or self.scopes, account=acc[0]))

    def login(self) -> str:
        before = {a.get("username", "").lower() for a in self.app.get_accounts()}
        flow = self.app.initiate_device_flow(scopes=self.scopes)
        if "user_code" not in flow:
            raise RuntimeError(f"Could not start device login: {flow.get('error_description', flow)}")
        print(f"\n[{self.label}] Sign in as {self.account}:\n  {flow['message']}\n"
              "  Tip: use a private/InPrivate browser window, or choose 'Use another account',\n"
              "  so the browser doesn't reuse a different signed-in account.", flush=True)
        result = self.app.acquire_token_by_device_flow(flow)
        if "access_token" not in result:
            raise RuntimeError(result.get("error_description", str(result)))
        who = result.get("id_token_claims", {}).get("preferred_username", "?")
        if who.lower() != self.account:
            # Wrong identity (e.g. the browser reused another account). Discard it only if it wasn't
            # already signed in here -- otherwise this would sign out one of the user's other accounts.
            if who.lower() not in before:
                for a in self.app.get_accounts():
                    if a.get("username", "").lower() == who.lower():
                        self.app.remove_account(a)
            raise RuntimeError(f"signed in as {who}, but this entry is for {self.account}. Try again in a "
                               "private/InPrivate window and pick 'Use another account'.")
        return who

    def token(self, scopes: list | None = None) -> str:
        acc = self._match()
        result = self.app.acquire_token_silent(scopes or self.scopes, account=acc[0]) if acc else None
        if not result or "access_token" not in result:
            raise RuntimeError(f"not signed in (run {_cli()} --calendar-login)")
        return result["access_token"]

    def events(self, start: datetime, end: datetime) -> list[dict]:
        headers = {"Authorization": f"Bearer {self.token()}", "Prefer": f'outlook.timezone="{_windows_tz()}"'}
        with httpx.Client(timeout=20, headers=headers) as c:
            cals = c.get(f"{GRAPH}/me/calendars", params={"$select": "id,name,canEdit,owner"}).raise_for_status().json()["value"]
            out = []
            for cal in cals:
                if cal["name"].lower() in ("birthdays", "united states holidays"):
                    continue
                # a calendar someone else shared (e.g. a colleague's): its events are theirs, not the user's
                owner = cal.get("owner") or {}
                other = (owner.get("address") or "").lower() not in ("", self.account.lower())
                url = f"{GRAPH}/me/calendars/{cal['id']}/calendarView"
                p = {"startDateTime": start.isoformat(), "endDateTime": end.isoformat(),
                     "$select": "id,subject,start,end,location,isAllDay,showAs,isCancelled,attendees,organizer,"
                              "isOnlineMeeting,onlineMeetingUrl", "$top": 100}
                while url:
                    data = c.get(url, params=p).raise_for_status().json()
                    for e in data.get("value", []):
                        if e.get("isCancelled"):
                            continue
                        out.append({
                            "calendar": self.label if len(cals) == 1 or cal["name"] == "Calendar" else f"{self.label} / {cal['name']}",
                            "subject": e.get("subject") or "(no subject)",
                            "start": datetime.fromisoformat(e["start"]["dateTime"][:19]).astimezone(),
                            "end": datetime.fromisoformat(e["end"]["dateTime"][:19]).astimezone(),
                            "all_day": bool(e.get("isAllDay")),
                            "location": (e.get("location") or {}).get("displayName") or None,
                            "id": e.get("id", ""),
                            # meeting prep: who's in it (name, address), and whether it's online
                            "attendees": [(((a.get("emailAddress") or {}).get("name") or ""),
                                           ((a.get("emailAddress") or {}).get("address") or "").lower())
                                          for a in (e.get("attendees") or [])],
                            "organizer": (((e.get("organizer") or {}).get("emailAddress") or {}).get("address")
                                          or "").lower(),
                            "online": bool(e.get("isOnlineMeeting") or e.get("onlineMeetingUrl")),
                            "owner": (owner.get("name") or cal["name"]) if other else None,
                        })
                    url, p = data.get("@odata.nextLink"), None
            return out


def _windows_tz() -> str:
    """This computer's time zone for Microsoft Graph (a Windows name, or an IANA name on a Mac)."""
    from .. import platforms as osx

    return osx.local_timezone()


# ---------------------------------------------------------------- iCal feeds
class IcsFeed:
    TTL = 600  # seconds to cache a downloaded feed

    def __init__(self, label: str, url: str):
        self.label = label
        self.url = url.replace("webcal://", "https://", 1)
        self._cal = None
        self._fetched = 0.0

    def _calendar(self):
        import icalendar

        if self._cal is None or time.time() - self._fetched > self.TTL:
            r = httpx.get(self.url, timeout=20, follow_redirects=True)
            r.raise_for_status()
            self._cal = icalendar.Calendar.from_ical(r.content)
            self._fetched = time.time()
        return self._cal

    def events(self, start: datetime, end: datetime) -> list[dict]:
        import recurring_ical_events

        out = []
        for e in recurring_ical_events.of(self._calendar()).between(start, end):
            if str(e.get("STATUS", "")).upper() == "CANCELLED":
                continue
            s, en = e.decoded("DTSTART"), e.decoded("DTEND") if e.get("DTEND") else None
            all_day = isinstance(s, date) and not isinstance(s, datetime)
            if all_day:
                s_dt = datetime.combine(s, datetime.min.time()).astimezone()
                e_dt = datetime.combine(en or s + timedelta(days=1), datetime.min.time()).astimezone()
            else:
                s_dt = (s if s.tzinfo else s.astimezone()).astimezone()
                e_dt = (en if en and en.tzinfo else (en or s).astimezone()).astimezone()
            out.append({
                "calendar": self.label,
                "subject": str(e.get("SUMMARY", "(no subject)")),
                "start": s_dt, "end": e_dt, "all_day": all_day,
                "location": str(e.get("LOCATION")) if e.get("LOCATION") else None,
            })
        return out


# ---------------------------------------------------------------- merged tool
def _clock(dt: datetime) -> str:
    return dt.strftime("%I:%M %p").lstrip("0").replace(":00 ", " ")


def build_sources(cfg) -> list:
    c = cfg.calendar
    sources: list = []
    for m in c.microsoft:
        try:
            sources.append(MicrosoftAccount(c.client_id, m.get("label", ""), m["account"], m.get("tenant", "")))
        except Exception as e:
            log.warning("Skipping Microsoft calendar %s: %s", m, e)
    # Google Calendar through its API once signed in (live, and the same calendar Jarvis can change);
    # it replaces that calendar's iCal link, which Google refreshes only every few hours
    replaced = ""
    g = cfg.raw.get("calendar", {}).get("google")
    if g and str(g.get("mode", "api")).lower() != "web":     # web mode keeps reading the iCal link
        try:
            from .calendar_write import GoogleCalendar

            gc = GoogleCalendar(g)
            if gc.ready() is None:
                sources.append(gc)
                replaced = str(g.get("replaces_ics", "")).lower()
        except Exception as e:
            log.warning("Google Calendar API unavailable: %s", e)
    for f in c.ics:
        if f.get("url") and f.get("label", "").lower() != replaced:
            sources.append(IcsFeed(f.get("label", "Calendar"), f["url"]))
    return sources


CACHE_SECONDS = 120
_caches: list[dict] = []      # every event cache, so a calendar change can clear them
_feeds: list = []             # every iCal feed (re-downloaded after a change)


def invalidate() -> None:
    """Forget cached events (after Jarvis adds, moves or deletes one)."""
    for c in _caches:
        c.clear()
    for f in _feeds:
        f._fetched = 0.0


def _whose(names: list[str]) -> str:
    return " and ".join(f"{n}'s" for n in names)


def merge_events(events: list[dict]) -> list[dict]:
    """One entry per meeting (same title, same start) however many calendars it's on. The user's own
    copy is kept; `also` = other people whose shared calendars have it too (e.g. ['DJ Sayles']);
    `only` = whose it is when it's on nobody's calendar but theirs."""
    groups: dict[tuple, list[dict]] = {}
    for e in events:
        groups.setdefault((" ".join(e["subject"].lower().split()), e["start"].replace(second=0, microsecond=0)),
                          []).append(e)
    out = []
    for evs in groups.values():
        mine = [e for e in evs if not e.get("owner")]
        others = list(dict.fromkeys(e["owner"] for e in evs if e.get("owner")))
        base = dict(mine[0] if mine else evs[0])
        base["attendees"] = list(dict.fromkeys(a for e in evs for a in (e.get("attendees") or [])))
        base["online"] = any(e.get("online") for e in evs)
        base["location"] = base.get("location") or next((e["location"] for e in evs if e.get("location")), None)
        base["also"] = others if mine else []
        base["only"] = " and ".join(others) if not mine else None
        out.append(base)
    return out


def calendar_tag(e: dict) -> str:
    """The [calendar] part of an agenda line: '[Work]', '[Work; also on DJ Sayles's calendar]',
    '[only on DJ Sayles's calendar]'."""
    if e.get("only"):
        return f"[only on {e['only']}'s calendar]"
    if e.get("also"):
        return f"[{e['calendar']}; also on {_whose(e['also'])} calendar]"
    return f"[{e['calendar']}]"


def make_calendar_events(sources: list):
    cache: dict = {}  # (source, start, end) -> (fetched_at, events)
    _caches.append(cache)
    _feeds.extend(s for s in sources if isinstance(s, IcsFeed))

    def calendar_events(day_offset: int = 0, days: int = 1) -> str:
        days = max(1, min(int(days), 14))
        start = (datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
                 + timedelta(days=int(day_offset)))
        end = start + timedelta(days=days)

        events, problems = [], []
        now = time.time()
        todo = []
        for s in sources:
            hit = cache.get((id(s), start, end))
            if hit and now - hit[0] < CACHE_SECONDS:
                events.extend(hit[1])
            else:
                todo.append(s)
        if todo:
            with ThreadPoolExecutor(max_workers=len(todo)) as pool:
                futures = {pool.submit(s.events, start, end): s for s in todo}
                for fut, src in futures.items():
                    try:
                        got = fut.result()
                        cache[(id(src), start, end)] = (now, got)
                        events.extend(got)
                    except Exception as e:
                        log.warning("Calendar %s failed: %s", src.label, e)
                        problems.append(f"{src.label}: {e}"[:200])

        # chronological by day; all-day items first within each day
        def sort_key(x):
            return (x["start"].date(), not x["all_day"], x["start"])

        # one line per meeting, however many calendars it's on (marked when a colleague has it too)
        lines, current_day = [], None
        for e in sorted(merge_events(events), key=sort_key):
            day = e["start"].strftime("%A, %B %d").replace(" 0", " ")
            if day != current_day:
                lines.append(f"{day}:")
                current_day = day
            if e["all_day"]:
                when = "ALL DAY"
            elif e["end"] <= e["start"]:
                when = _clock(e["start"])
            else:
                when = f"{_clock(e['start'])} to {_clock(e['end'])}"
            loc = f" (at {e['location']})" if e["location"] else ""
            lines.append(f"  - {when}: {e['subject']}{loc} {calendar_tag(e)}")

        end_day = (end - timedelta(days=1)).strftime("%A %B %d").replace(" 0", " ")
        header = f"Schedule from {start.strftime('%A %B %d').replace(' 0', ' ')} through {end_day}"
        body = "\n".join(lines) if lines else "No events."
        note = ("\nCould not read: " + "; ".join(problems)) if problems else ""
        return (f"{header} (times are exact; only items marked ALL DAY are all-day):\n"
                f"{body}{note}")

    return calendar_events


def login_all(cfg, only: str = "") -> None:
    """Sign in with permission to read *and* change events (see calendar_write)."""
    from .calendar_write import login_all as login_write

    login_write(cfg, only)


def register(reg: ToolRegistry, cfg) -> None:
    sources = build_sources(cfg)
    if not sources:
        return
    names = ", ".join(s.label for s in sources)
    reg.calendar_sources = sources      # briefing and meeting prep read the events themselves
    reg.add(
        "calendar_events",
        "Events from all the user's calendars. day_offset: 0 today, 1 tomorrow; days: 1-14.",
        params({"day_offset": {"type": "integer"}, "days": {"type": "integer"}}),
        make_calendar_events(sources),
    )
