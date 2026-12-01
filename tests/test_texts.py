"""Text messages via Phone Link, against a fake Phone Link folder (never the real one: see conftest)."""
import sqlite3
import time
from types import SimpleNamespace

from jarvis.tools import ToolRegistry, texts

NOW = time.time()


def _fake_phone_link(root, msgs=(), mms=()):
    db = root / "36ce7014" / "System" / "Database"
    db.mkdir(parents=True)
    c = sqlite3.connect(db / "contacts.db")
    c.executescript("create table contact (contact_id integer, display_name text);"
                    "create table phonenumber (phone_number_id integer, contact_id integer, phone_number text);"
                    "insert into contact values (1, 'Alex Doughty'), (2, 'Dave Smith');"
                    "insert into phonenumber values (1, 1, '(312) 555-0101'), (2, 2, '+1 312-555-0102');")
    c.commit()
    c.close()
    p = sqlite3.connect(db / "phone.db")
    p.executescript("create table message (message_id integer, thread_id integer, status integer, from_address text,"
                    " type integer, subject text, body text, timestamp integer, to_address text);"
                    "create table mms (message_id integer, thread_id integer, type integer, from_address text,"
                    " to_addresses text, timestamp integer);"
                    "create table mms_part (part_id integer, message_id integer, sequence_num integer,"
                    " content_type text, text text);"
                    "create table subscription (subscription_id integer, number text);"
                    "insert into subscription values (1, '+13125550100');")
    for i, (kind, frm, to, ago, body) in enumerate(msgs, 1):
        p.execute("insert into message values (?, 1, 2, ?, ?, '', ?, ?, ?)",
                  (i, frm, kind, body, texts.to_filetime(NOW - ago), to))
    for i, (kind, frm, to, ago, parts) in enumerate(mms, 100):
        p.execute("insert into mms values (?, 2, ?, ?, ?, ?)", (i, kind, frm, to, texts.to_filetime(NOW - ago)))
        for n, (ct, text) in enumerate(parts):
            p.execute("insert into mms_part values (?, ?, ?, ?, ?)", (i * 10 + n, i, n, ct, text))
    p.commit()
    p.close()
    return texts.PhoneLink(root=root)


MSGS = [(1, "+13125550101", "", 60, "Running late, be there at 6"),            # Alex, 1 min ago
        (2, "", "+13125550101", 120, "Correct"),                                  # you to Alex
        (1, "+18005550199", "", 3600, "Big sale today, 25% off"),      # an ad
        (1, "+13125550102", "", 30 * 3600, "Old one")]                           # Dave, 30 h ago


def test_times_round_trip_and_the_newest_database_wins(tmp_path):
    assert abs(texts.to_epoch(texts.to_filetime(NOW)) - NOW) < 0.001
    assert texts.to_epoch(134405314212180000) > 1.79e9                    # a real Phone Link stamp: Nov 2026
    assert texts.find_database(tmp_path) is None
    link = _fake_phone_link(tmp_path, MSGS)
    assert link.available() and link.folder.name == "Database"


def test_read_texts(tmp_path):
    link = _fake_phone_link(tmp_path, MSGS, mms=[
        (1, "+13125550102", "+13125550100,+13125550101", 300, [("application/smil", None), ("image/jpeg", None),
                                                              ("text/plain", "Look at this")])])
    out = link.read_texts()
    lines = out.splitlines()
    assert lines[0].startswith("Texts in the last 24 hours, newest first")
    assert "from Alex Doughty: Running late, be there at 6" in lines[1]
    assert "you to Alex Doughty: Correct" in lines[2]
    assert "from Dave Smith: Look at this [with a picture]" in lines[3]
    assert "from (800) 555-0199: Big sale" in lines[4]
    assert "Old one" not in out and "Don't read phone numbers out" in out
    alex = link.read_texts(who="Alex")
    assert "Running late" in alex and "Big sale" not in alex and "Look at this" not in alex
    assert "Old one" in link.read_texts(who="dave", hours=48)
    assert link.read_texts(who="Zelda") == "No texts with Zelda in the last 24 hours."
    hud = link.recent()
    assert [m["who"] for m in hud][:2] == ["Alex Doughty", "Alex Doughty"] and hud[1]["sent"]
    assert hud[-1]["known"] is False
    assert all("thread" in m for m in hud)                 # for BY CONVERSATION


def test_the_hud_gets_whole_texts_with_their_line_breaks(tmp_path):
    long = "Line one\n\n" + "word " * 300
    link = _fake_phone_link(tmp_path, [(1, "+13125550101", "", 60, long)])
    (m,) = link.recent()
    assert m["text"] == long.strip() and len(m["text"]) > 1500
    spoken = link.read_texts()                             # the model gets one line, capped
    assert "Line one word word" in spoken and "\n\n" not in spoken.split(":", 1)[1].split("\nSay")[0]


def test_not_set_up(tmp_path):
    link = texts.PhoneLink(root=tmp_path)
    assert link.read_texts().startswith("NOT AVAILABLE") and link.recent() == []
    reg = ToolRegistry()
    texts.register(reg, SimpleNamespace(raw={"texts": {"enabled": True}}))   # conftest: an empty folder
    assert "read_texts" not in reg.names()


def test_off_unless_turned_on(tmp_path, monkeypatch):
    _fake_phone_link(tmp_path)
    monkeypatch.setattr(texts, "PHONE_LINK_ROOT", tmp_path)
    for raw in ({}, {"texts": {}}, {"texts": {"enabled": False}}):
        reg = ToolRegistry()
        texts.register(reg, SimpleNamespace(raw=raw))
        assert "read_texts" not in reg.names() and getattr(reg, "text_watcher", None) is None
    assert texts.TextWatcher(None, {}, quiet_hours="").conf.get("announce", False) is False


def test_new_texts_are_announced_by_the_desk_rules(tmp_path, monkeypatch):
    link = _fake_phone_link(tmp_path)
    w = texts.TextWatcher(link, {"announce": True}, quiet_hours="")
    said, events = [], []
    monkeypatch.setattr(texts, "LISTENERS", [events.append])
    assert w.check(said.append) == [] and said == []

    def arrive(n, kind, frm, body):
        p = sqlite3.connect(link.folder / "phone.db")
        p.execute("insert into message values (?, 1, 2, ?, ?, '', ?, ?, '')",
                  (n, frm, kind, body, texts.to_filetime(time.time())))
        p.commit()
        p.close()

    arrive(1, 1, "+13125550101", "Dinner?")
    assert [m["who"] for m in w.check(said.append)] == ["Alex Doughty"]
    assert said == ["Text from Alex Doughty: Dinner?"] and events == [{"type": "texts"}]
    assert w.check(said.append) == []                     # once
    arrive(2, 1, "+18005550199", "Sale!")
    w.check(said.append)
    assert said[-1] == "A text from a number not in your contacts."          # an unknown sender's words aren't read
    arrive(3, 2, "", "On my way")                          # one you sent: shown, not announced
    w.check(said.append)
    assert len(said) == 2 and len(events) == 3
    # focus mode: only VIPs (by name) are said; quiet hours: nothing
    w.focus = SimpleNamespace(active=True)
    w.vips = SimpleNamespace(is_vip=lambda name, address="": name == "Dave Smith")
    arrive(4, 1, "+13125550101", "Call me")
    arrive(5, 1, "+13125550102", "Meeting moved")
    w.check(said.append)
    assert said[-1] == "Text from Dave Smith: Meeting moved"
    w.focus, w.quiet_hours = None, "00:00-23:59"
    arrive(6, 1, "+13125550101", "Hello?")
    w.check(said.append)
    assert len(said) == 3
    w.quiet_hours = ""
    w.conf = {"announce": False}
    arrive(7, 1, "+13125550101", "Hello again")
    w.check(said.append)
    assert len(said) == 3
