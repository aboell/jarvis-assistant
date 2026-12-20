"""Focus mode / VIPs, inbox helpers, briefings, meetings and desk helpers -- all with fakes
(no real mail, calendars, clipboard or audio)."""

from datetime import datetime, timedelta

import pytest

from jarvis.tools import ToolRegistry
from jarvis.tools import briefing as B
from jarvis.tools import desk as D
from jarvis.tools import focus as F
from jarvis.tools import inbox as I
from jarvis.tools import mail as M
from jarvis.tools import meeting as MT


def now():
    return datetime.now().astimezone()


# ---------------------------------------------------------------- VIPs and focus
@pytest.fixture
def vips(tmp_path):
    return F.VipList(tmp_path / "vips.json")


def test_vip_matching_by_address_domain_and_name(vips):
    vips.add("Dave Smith", "")
    vips.add("", "ann@acme.com")
    vips.add("", "@bank.com")
    assert vips.is_vip("Dave Smith (Acme)", "dsmith@other.com")
    assert vips.is_vip("Someone", "ANN@acme.com")
    assert vips.is_vip("Alerts", "alerts@bank.com")
    assert not vips.is_vip("Dave Jones", "dj@x.com")


def test_vip_toggle_all_and_persistence(vips, tmp_path):
    x = vips.add("Dave Smith", "dave@acme.com")
    vips.update(x["id"], enabled=False)
    assert not vips.is_vip("Dave Smith", "dave@acme.com")
    vips.set_all(True)
    assert vips.is_vip("Dave Smith", "")
    again = F.VipList(tmp_path / "vips.json")
    assert again.snapshot()[0]["email"] == "dave@acme.com"
    assert vips.add("dave smith")["id"] == x["id"]          # adding again doesn't duplicate


def test_vip_tool_by_voice(tmp_path, monkeypatch):
    monkeypatch.setattr(F, "VIP_PATH", tmp_path / "v.json")
    reg = ToolRegistry()
    F.register(reg, None)
    reg.vips.path = tmp_path / "v.json"
    assert "empty" in reg.run("vip_list", {"action": "list"})
    assert "Added" in reg.run("vip_list", {"action": "add", "name": "Dave Smith", "email": "dave at acme dot com"})
    assert reg.vips.snapshot()[0]["email"] == "dave@acme.com"
    assert "now off" in reg.run("vip_list", {"action": "disable", "name": "Dave"})
    assert "All 1 VIPs are now on" in reg.run("vip_list", {"action": "enable_all"})
    assert "Removed" in reg.run("vip_list", {"action": "remove", "name": "dave smith"})


def test_focus_holds_all_but_vips_and_summarizes(vips):
    vips.add("", "boss@acme.com")
    f = F.Focus(vips)
    msgs = [{"from": "Boss", "from_address": "boss@acme.com", "subject": "Now"},
            {"from": "Newsletter", "from_address": "news@x.com", "subject": "Weekly"}]
    assert f.hold("Work", msgs) == msgs                      # focus off: everything announced
    f.start(30)
    try:
        assert [m["from"] for m in f.hold("Work", msgs)] == ["Boss"]
        assert f.state()["held"] == 1
    finally:
        summary = f.stop()
    assert "1 email came in on Work, from Newsletter" in summary
    assert f.stop() == ""


# ---------------------------------------------------------------- times
def test_parse_when():
    t = I.parse_when("8 am")
    assert (t.hour, t.minute) == (8, 0) and t <= now()
    t = I.parse_when("Friday", future=True)
    assert t.strftime("%A") == "Friday" and t > now() and t.hour == 17
    assert I.parse_when("2026-12-05T14:00").hour == 14
    assert I.parse_when("gibberish words") is None


# ---------------------------------------------------------------- triage
def test_classify():
    assert I.classify({"from": "Square", "from_address": "noreply@squareup.com", "subject": "Payment received"}) == "bills"
    assert I.classify({"from": "Acme", "from_address": "newsletter@acme.com", "subject": "November news"}) == "fyi"
    assert I.classify({"from": "Dave Smith", "from_address": "dave@acme.com", "subject": "Quick question"}) == "needs"


class FakeAcct:
    def __init__(self, label, msgs, address="me@work.com"):
        self.label, self.address, self.msgs, self.watch, self.ms, self.signature = label, address, msgs, [], object(), ""
        self.replied = []

    def can_read(self):
        return True

    def messages(self, **kw):
        return [dict(m, account=self) for m in self.msgs]

    def reply(self, mid, body, reply_all=False):
        self.replied.append((mid, body, reply_all))


class FakeMailer:
    def __init__(self, accts):
        self.accounts = accts

    def _readers(self, account):
        return list(self.accounts), []

    def recipients(self, spoken, acct):
        return (["dave@acme.com"], None) if "dave" in spoken.lower() else ([], "no")


def _msg(i, frm, addr, subj, mins=10):
    return {"id": f"id{i}", "msgid": f"m{i}", "subject": subj, "from": frm, "from_address": addr,
            "received": now() - timedelta(minutes=mins), "preview": "Can you look at this?", "unread": True,
            "important": False, "attachments": False, "folder": "Inbox"}


@pytest.fixture
def inbox(monkeypatch, tmp_path):
    work = FakeAcct("Work", [_msg(1, "Dave Smith", "dave@acme.com", "Contract question"),
                             _msg(2, "Square", "noreply@squareup.com", "Payment received"),
                             _msg(3, "Acme", "newsletter@acme.com", "November news")])
    reg = ToolRegistry(confirm=lambda q: True)
    reg.vips = F.VipList(tmp_path / "v.json")
    cfg = type("C", (), {"raw": {}})()
    ib = I.Inbox(reg, cfg, FakeMailer([work]))
    ib.saved = I.SavedReplies(tmp_path / "car.json")
    ib.follow = I.FollowUps(tmp_path / "f.json")
    reg.inbox = ib
    monkeypatch.setattr(M.MailWatcher, "_look", staticmethod(lambda a, since: a.messages()))
    monkeypatch.setattr(M, "_last_opened", None)
    return reg, ib, work


def test_email_triage_groups_and_numbers(inbox):
    reg, ib, work = inbox
    out = ib.email_triage("8 am")
    assert "NEEDS YOU (1)" in out and "BILLS & RECEIPTS (1)" in out and "FYI (1)" in out
    assert "1. " in out and "Dave Smith: Contract question" in out
    assert M._last_read[0]["from"] == "Dave Smith"            # "read number 1" is the needs-you one


def test_reply_needs_a_yes_and_car_replies_wait_for_the_desk(inbox):
    reg, ib, work = inbox
    ib.email_triage()
    assert ib.reply_email("Thursday at 2 works.", number=1).startswith("Replied to Dave Smith")
    assert work.replied[-1][:2] == ("id1", "Thursday at 2 works.")
    reg.remote = True
    out = ib.reply_email("Sounds good.", number=1)
    assert out.startswith("SAVED, NOT SENT") and len(work.replied) == 1
    reg.remote = False
    assert "sent to Dave Smith" in ib.review_saved()
    assert work.replied[-1][1] == "Sounds good." and not ib.saved.items


def test_reply_declined_sends_nothing(inbox):
    reg, ib, work = inbox
    reg.confirm = lambda q: False
    ib.email_triage()
    assert "declined" in ib.reply_email("No.", number=1)
    assert work.replied == []


def test_follow_up_reply_arrives_or_is_overdue(inbox):
    reg, ib, work = inbox
    out = ib.follow_up("watch", person="Dave", by="Friday", about="the contract")
    assert "Watching for a reply from Dave <dave@acme.com>" in out
    said, noted = [], []
    x = ib.follow.open()[0]
    x["since"] = (now() - timedelta(hours=1)).isoformat()      # Dave's mail (10 min ago) is newer
    ib.check_follow_ups(said.append, noted.append)
    assert noted and not said and x["status"] == "replied"
    ib.follow_up("watch", person="Ann", by="2020-01-01T09:00")
    work.msgs = []
    ib.check_follow_ups(said.append, noted.append)
    assert said and "Ann hasn't replied" in said[0]


# ---------------------------------------------------------------- deadlines
def test_find_due_dates():
    today = datetime(2026, 11, 24).date()
    text = ("Your response is due by December 5, 2026. The meeting was on November 2. "
            "Renewal deadline: 1/15/2027. We met on Dec 1.")
    got = I.find_due_dates(text, today=today)
    assert [d.date().isoformat() for d, _ in got] == ["2026-12-05", "2027-01-15"]


# ---------------------------------------------------------------- briefing phrases
@pytest.mark.parametrize("text,kind", [
    ("Brief me this morning", "morning"), ("brief me", "morning"), ("give me my morning briefing", "morning"),
    ("brief me on the meeting with Dave", None), ("Wrap up my day", "wrapup"), ("wrap up", "wrapup"),
    ("can you wrap up this email for me", None), ("end of day summary", "wrapup")])
def test_briefing_phrases(text, kind):
    assert B.wanted(text) == kind


def test_briefing_script_and_hint_state(tmp_path):
    reg = ToolRegistry()
    cfg = type("C", (), {"raw": {}, "assistant": type("A", (), {"user_name": "Sam"})()})()
    b = B.Briefing(reg, cfg)
    b.state = B.BriefingState(tmp_path / "s.json")
    b.schedule_today = lambda: ["Calendar: 2 meetings left today."]
    b.mail = lambda since, wrap=False: ["Email that needs you: 1 message."]
    for name in ("deadlines", "weather", "news"):
        setattr(b, name, lambda: [])
    b.reminders = lambda day: []
    b.follow_ups = lambda wrap: []
    events = []
    B.LISTENERS.append(events.append)
    try:
        out = b.briefing("morning")
    finally:
        B.LISTENERS.remove(events.append)
    assert "Good morning, Sam" in out and "2 meetings left" in out and "1 message" in out
    assert events[-1]["brief_done"] == datetime.now().date().isoformat()


# ---------------------------------------------------------------- meetings
def test_parse_summary_json_and_fallback():
    s = MT.parse_summary('<think>x</think>{"summary": "We agreed.", "decisions": ["Go"], '
                         '"action_items": [{"task": "Send the proposal", "owner": "you", "due": "2026-11-27"}]}')
    assert s["summary"] == "We agreed." and s["action_items"][0]["due"] == "2026-11-27"
    assert MT.parse_summary("not json")["summary"] == "not json"


def test_notes_index_last_time(tmp_path):
    idx = MT.NotesIndex(tmp_path / "i.json")
    idx.add({"title": "Weekly sync", "attendees": ["dave@acme.com"], "summary": "a"})
    idx.add({"title": "Other", "attendees": ["ann@x.com"], "summary": "b"})
    assert idx.last_with("weekly sync")["summary"] == "a"
    assert idx.last_with("", ["DAVE@acme.com"])["summary"] == "a"


def test_recorder_labels_and_merges_speakers():
    import numpy as np

    class Seg:
        def __init__(self, start, text):
            self.start, self.text = start, text

    class Model:
        def transcribe(self, x, **kw):
            return [Seg(1.0, "hello there")], None

    stt = type("S", (), {"model": Model()})()
    r = MT.Recorder(stt, None)
    r.parts["You"] = [np.full(16000 * 2, 3000, np.int16)]
    r.parts["Others"] = [np.full(16000 * 2, 3000, np.int16)]
    r._flush()
    assert "You: hello there" in r.transcript() and "Others: hello there" in r.transcript()


def test_in_person():
    assert MT.in_person({"location": "123 Main St, Springfield", "online": False})
    assert not MT.in_person({"location": "Microsoft Teams Meeting", "online": False})
    assert not MT.in_person({"location": "Room 4", "online": True})


# ---------------------------------------------------------------- desk helpers
def test_todo_list(tmp_path):
    t = D.TodoList(tmp_path / "t.json")
    t.add("Call the insurance agent about the renewal")
    t.add("Send the invoice")
    assert t.finish(text="insurance")["text"].startswith("Call")
    assert [x["text"] for x in t.open()] == ["Send the invoice"]
    assert t.finish(number=1, remove=True)["text"] == "Send the invoice" and t.open() == []


def test_clipboard_tool(monkeypatch):
    box = {"text": "hi there"}
    monkeypatch.setattr(D, "read_clipboard", lambda: box["text"])
    monkeypatch.setattr(D, "write_clipboard", lambda s: box.update(text=s))
    assert "hi there" in D.clipboard("read")
    assert D.clipboard("write", "Hello.").startswith("DONE") and box["text"] == "Hello."


@pytest.mark.parametrize("text,call", [
    ("Update VIP list", ("vip_list", {"action": "list"})),
    ("add Dave to my VIP list", None),
    ("Brief me this morning", ("briefing", {"kind": "morning"})),
    ("Read me anything important since 8", ("email_triage", {"since": "8"})),
    ("anything important on my calendar today?", None),
    ("make this more professional", ("clipboard", {"action": "read"})),
])
def test_prefetch_routing(text, call):
    from jarvis.agent import Agent

    reg = ToolRegistry()
    for name in ("vip_list", "briefing", "email_triage", "clipboard"):
        reg.add(name, "", {}, lambda **k: "")
    a = Agent.__new__(Agent)
    a.tools = reg
    assert a._prefetch_call(text) == call


@pytest.mark.parametrize("text,yes", [("make this more professional", True), ("summarize what I copied", True),
                                      ("remind me to fix this tomorrow", False), ("send this to Dave", False)])
def test_wants_clipboard(text, yes):
    assert D.wants_clipboard(text) is yes


# ---------------------------------------------------------------- calendars shared by a colleague
def test_merge_events_marks_a_colleagues_copies():
    from jarvis.tools.calendar import calendar_tag, merge_events

    t = now().replace(hour=13, minute=0, second=0, microsecond=0)
    ev = lambda subj, cal, owner=None, start=t: {"subject": subj, "calendar": cal, "start": start,
                                                "end": start + timedelta(hours=1), "all_day": False,
                                                "location": None, "owner": owner}
    merged = merge_events([
        ev("Weekly sync", "Work"), ev("Weekly sync", "Work"),                      # duplicate of mine
        ev("Weekly  Sync", "Work / DJ Sayles", "DJ Sayles"),                       # DJ has it too
        ev("Vendor call", "Work / DJ Sayles", "DJ Sayles", t + timedelta(hours=2)),  # only DJ's
        ev("Dentist", "Personal", None, t + timedelta(hours=4))])
    by = {e["subject"]: e for e in merged}
    assert len(merged) == 3
    assert calendar_tag(by["Weekly sync"]) == "[Work; also on DJ Sayles's calendar]"
    assert calendar_tag(by["Vendor call"]) == "[only on DJ Sayles's calendar]"
    assert calendar_tag(by["Dentist"]) == "[Personal]"


def test_briefings_and_prep_skip_a_colleagues_only_events():
    t = now() + timedelta(hours=1)

    class Src:
        label = "Work"

        def events(self, s, e):
            return [{"subject": "Mine", "calendar": "Work", "start": t, "end": t + timedelta(hours=1), "all_day": False,
                     "location": None, "owner": None},
                    {"subject": "Theirs", "calendar": "Work / DJ", "start": t, "end": t + timedelta(hours=1),
                     "all_day": False, "location": None, "owner": "DJ Sayles"}]
    assert [e["subject"] for e in MT.events_between([Src()], now(), now() + timedelta(days=1))] == ["Mine"]


def test_deep_maps_keep_fewer_items_further_down():
    from jarvis.web.fs import top_at

    assert [top_at(d, 16) for d in range(9)] == [16, 16, 16, 16, 4, 2, 2, 2, 2]


# ---------------------------------------------------------------- mini window and stop
def test_mini_window_shows_when_the_hud_is_not_in_front():
    from jarvis.web.minihud import should_show

    assert should_show(focused=False, clients=1, snoozed=False)
    assert should_show(focused=True, clients=0, snoozed=False)      # page closed: nothing in front
    assert not should_show(focused=True, clients=1, snoozed=False)
    assert not should_show(focused=False, clients=1, snoozed=True)  # hidden by the user


def test_mini_window_drag_without_its_press(monkeypatch, tmp_path):
    from types import SimpleNamespace as NS

    from jarvis.web import minihud
    from jarvis.web.hub import Hub

    monkeypatch.setattr(minihud, "POS_PATH", tmp_path / "minihud.json")
    moved = []
    m = minihud.MiniHud(None, Hub())
    m.root = NS(winfo_x=lambda: 100, winfo_y=lambda: 50, geometry=moved.append)
    m._drag(NS(x_root=300, y_root=300))           # motion with no press first: used to raise AttributeError
    m._drag_end(NS(x_root=300, y_root=300))
    assert not moved and not (tmp_path / "minihud.json").exists()

    m._drag_start(NS(x_root=110, y_root=60))      # a real drag moves the window and remembers where
    m._drag(NS(x_root=210, y_root=160))
    m._drag_end(NS(x_root=210, y_root=160))
    assert moved == ["+200+150"] and (tmp_path / "minihud.json").exists()


def test_stop_answers_a_waiting_question_no_and_calls_the_session():
    import threading

    from jarvis.web.hub import Controller, Hub

    ctl = Controller(Hub(), voice_enabled=True)
    stopped = []
    ctl.on_stop = stopped.append
    got = {}
    t = threading.Thread(target=lambda: got.update(a=ctl.ask_confirm("Send it?", timeout=10)))
    t.start()
    while not ctl._confirms:
        pass
    assert ctl.request_stop("mini window")
    t.join(5)
    assert got["a"] is False and stopped == ["mini window"]
