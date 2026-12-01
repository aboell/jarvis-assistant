from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from jarvis.tools import ToolRegistry, calendar_write as cw
from jarvis.web.remote import RemoteServer


class FakeCal:
    def __init__(self, label, names, events=()):
        self.label, self.names = label, {cw._plain(label)} | {cw._plain(n) for n in names}
        self.events, self.log = list(events), []

    def ready(self):
        return None

    def find(self, start, end):
        return [e for e in self.events if start <= e["start"] < end]

    def add(self, title, s, e, all_day, location):
        self.log.append(("add", title, s, e, all_day, location))

    def update(self, ev, title, s, e, all_day, location):
        self.log.append(("update", ev["title"], title, s, e))

    def delete(self, ev):
        self.log.append(("delete", ev["title"]))


def _at(days, hour):
    d = datetime.now().astimezone().replace(hour=hour, minute=0, second=0, microsecond=0) + timedelta(days=days)
    return d


@pytest.fixture
def w(monkeypatch):
    invalidated = []
    monkeypatch.setattr(cw, "invalidate", lambda: invalidated.append(1))
    cfg = SimpleNamespace(calendar=SimpleNamespace(microsoft=[], client_id=""), raw={"calendar": {}})
    asked, answer = [], [True]
    reg = ToolRegistry(confirm=lambda q: asked.append(q) or answer[0])
    writer = cw.CalendarWriter(cfg, reg)
    dentist = {"id": "1", "title": "Dentist appointment", "start": _at(2, 15), "end": _at(2, 16), "all_day": False,
               "guests": 0}
    standup = [{"id": f"s{i}", "title": "Team standup", "start": _at(i, 9), "end": _at(i, 9) + timedelta(minutes=15),
                "all_day": False, "guests": 4} for i in (1, 2)]
    mw = FakeCal("Acme Corp", ["work", "acme"], [dentist] + standup)
    fm = FakeCal("Teamwork Hub", [])
    g = FakeCal("Sam (Google)", ["google", "personal"])
    writer.calendars = [mw, fm, g]
    return SimpleNamespace(w=writer, reg=reg, asked=asked, answer=answer, mw=mw, fm=fm, g=g, inv=invalidated)


def test_asks_which_calendar(w):
    out = w.w.calendar_add("", "Lunch", _at(3, 12).strftime("%Y-%m-%dT%H:%M"))
    assert out.startswith("NOT DONE") and "Acme Corp" in out and "Sam (Google)" in out and w.asked == []


def test_add_reads_back_then_adds(w):
    start = _at(3, 14)
    out = w.w.calendar_add("teamwork hub", "Meeting with Bob", start.strftime("%Y-%m-%dT%H:%M"),
                           location="Office")
    q = w.asked[0]
    assert "Meeting with Bob" in q and "Teamwork Hub" in q and "2 PM to 3 PM" in q and "Office" in q
    assert w.fm.log[0][:2] == ("add", "Meeting with Bob") and w.fm.log[0][3] - w.fm.log[0][2] == timedelta(hours=1)
    assert out.startswith("Added") and w.inv                                  # caches refreshed after a change


def test_declined_changes_nothing(w):
    w.answer[0] = False
    out = w.w.calendar_cancel("work", "dentist")
    assert out.startswith("Not done") and w.mw.log == [] and not w.inv


def test_move_keeps_the_length(w):
    new = _at(2, 16)
    w.w.calendar_change("acme", "dentist", new_start=new.strftime("%Y-%m-%dT%H:%M"))
    op, old_title, title, s, e = w.mw.log[0]
    assert (op, old_title, title) == ("update", "Dentist appointment", None)
    assert s == new and e - s == timedelta(hours=1)
    assert "from" in w.asked[0] and "4 PM to 5 PM" in w.asked[0]


def test_ambiguous_event_is_asked_about(w):
    out = w.w.calendar_cancel("work", "standup")
    assert out.startswith("NOT DONE: several matches") and w.mw.log == []
    out = w.w.calendar_cancel("work", "standup", date=_at(1, 0).strftime("%Y-%m-%d"))
    assert w.mw.log == [("delete", "Team standup")] and "4 guests" in w.asked[-1]


def test_unknown_event(w):
    out = w.w.calendar_cancel("google", "haircut")
    assert out.startswith("NOT DONE: no event matching") and w.g.log == []


def test_from_the_car_the_next_reply_confirms(w):
    w.reg.remote = True
    out = w.w.calendar_add("google", "Oil change", _at(4, 8).strftime("%Y-%m-%dT%H:%M"))
    w.reg.remote = False
    assert out.startswith("WAITING FOR CONFIRMATION") and w.g.log == [] and w.asked == []
    assert RemoteServer._confirm_pending(w.reg, SimpleNamespace(history=[]), "yes").startswith("Added")
    assert w.g.log[0][1] == "Oil change"


def test_all_day_and_bad_times(w):
    w.w.calendar_add("google", "Vacation", _at(5, 0).strftime("%Y-%m-%d"), all_day=True)
    _, _, s, e, all_day, _ = w.g.log[0]
    assert all_day and e - s == timedelta(days=1) and "all day" in w.asked[0]
    out = w.w.calendar_add("google", "Oops", _at(5, 14).strftime("%Y-%m-%dT%H:%M"),
                           end=_at(5, 13).strftime("%Y-%m-%dT%H:%M"))
    assert out.startswith("NOT DONE: bad time")


def test_calendar_names(w):
    assert w.w.pick("teamwork hub").label == "Teamwork Hub"
    assert w.w.pick("my google calendar") is None or w.w.pick("my google calendar").label == "Sam (Google)"
    assert w.w.pick("google").label == "Sam (Google)"
    assert w.w.pick("work").label == "Acme Corp"


def test_google_in_the_browser(monkeypatch, w):
    from jarvis.tools import music

    opened = []
    monkeypatch.setattr(music, "open_music", lambda url, profile="": opened.append((url, profile)))
    cfg = SimpleNamespace(calendar=SimpleNamespace(ics=[]), raw={"music": {"edge_profile": "me@hotmail.com"}})
    g = cw.GoogleWebCalendar({"label": "Sam (Google)", "account": "me@gmail.com", "names": ["google"]}, cfg)
    haircut = {"id": None, "title": "Haircut", "start": _at(2, 10), "end": _at(2, 11), "all_day": False, "guests": 0}
    g.find = lambda s, e: [x for x in [haircut] if s <= x["start"] < e]
    w.w.calendars[2] = g
    # add: a filled-in new-event page, no read-back (clicking Save in Google is the confirmation)
    start = _at(3, 14)
    out = w.w.calendar_add("google", "Lunch & Bob", start.strftime("%Y-%m-%dT%H:%M"), location="Cafe")
    url, profile = opened[-1]
    assert "NOT SAVED YET" in out and w.asked == [] and profile == "me@hotmail.com"
    assert url.startswith("https://calendar.google.com/calendar/render?action=TEMPLATE")
    assert "text=Lunch+%26+Bob" in url and "location=Cafe" in url and "authuser=me%40gmail.com" in url
    from datetime import timezone
    assert start.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ") in url.replace("%2F", "/")
    # move/cancel: the event's day opens, with where it is
    out = w.w.calendar_cancel("google", "haircut")
    assert opened[-1][0].startswith(f"https://calendar.google.com/calendar/r/day/{_at(2, 0):%Y/%m/%d}")
    assert "NOT DELETED YET" in out and "Haircut" in out
    out = w.w.calendar_change("google", "haircut", new_start=_at(2, 12).strftime("%Y-%m-%dT%H:%M"))
    assert "NOT CHANGED YET" in out
    # from the car: desk only, offers the Microsoft calendars
    w.reg.remote = True
    n = len(opened)
    out = w.w.calendar_add("google", "x", start.strftime("%Y-%m-%dT%H:%M"))
    assert out.startswith("NOT DONE") and "Acme Corp" in out and len(opened) == n
