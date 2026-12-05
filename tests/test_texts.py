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


# ---- Phone Link's encrypted store (December 2026) and texts the phone app sends

def _encrypt_phone_link(link):
    enc = link.folder / ".encrypted"
    enc.mkdir()
    (enc / "phone.db").write_bytes(b"AesGcm1SQLite3\x00" + b"\x00" * 4096)
    (link.folder / "contacts.db").write_bytes(b"AesGcm1SQLite3\x00" + b"\x00" * 4096)


def test_encrypted_phone_link_says_so_instead_of_old_texts(tmp_path, caplog):
    link = _fake_phone_link(tmp_path / "pl", MSGS)
    assert not link.encrypted() and link.messages(NOW - 3600)
    _encrypt_phone_link(link)
    assert link.encrypted()
    t = texts.Texts(link, texts.PhoneStore(tmp_path / "store" / "texts.db"))
    assert not t.available() and t.recent() == []
    out = t.read_texts()
    assert out.startswith("NOT AVAILABLE") and "encrypts" in out and "Running late" not in out
    assert "encrypts" in t.note()
    w = texts.TextWatcher(t, {})
    assert w.check() == []                                   # quietly nothing, no stale texts
    assert "contacts unreadable" not in caplog.text


def _sent(n=0, **kw):
    m = {"id": f"sms:{n}", "at_ms": int((NOW - 60 * (n + 1)) * 1000), "sent": False, "number": "+12175550101",
         "name": "Alex Doughty", "text": f"Message {n}", "thread": "7", "picture": False}
    m.update(kw)
    return m


def test_phone_store_keeps_what_the_phone_sends(tmp_path):
    store = texts.PhoneStore(tmp_path / "data" / "texts.db")
    assert not store.available() and store.state() == {"count": 0, "latest_ms": None, "last_push": None}
    res = store.add([_sent(0), _sent(1, sent=True, name="", number="+12175550199"),
                     _sent(2, name="", number="+12175550188", text="", picture=True),
                     {"id": "x"}, "junk", _sent(3, at_ms=True), _sent(4, at_ms=int((NOW + 3 * 86400) * 1000)),
                     _sent(5, at_ms=int((NOW - 40 * 86400) * 1000))])
    assert res["stored"] == 4 and res["skipped"] == 4 and res["count"] == 3       # 40 days old: pruned
    assert res["latest_ms"] == _sent(0)["at_ms"]
    assert store.available() and store.fresh()
    msgs = store.messages(NOW - 3600)
    assert [m["id"] for m in msgs] == ["psms:0", "psms:1", "psms:2"]
    assert msgs[0]["who"] == "Alex Doughty" and msgs[0]["known"] and not msgs[0]["sent"]
    assert msgs[1]["sent"] and msgs[1]["who"] == "(217) 555-0199" and not msgs[1]["known"]
    assert msgs[2]["picture"] and msgs[2]["text"] == ""
    assert store.add([_sent(0, text="Message 0, edited")])["count"] == 3       # same id: replaced
    assert store.messages(NOW - 3600)[0]["text"] == "Message 0, edited"
    out = store.read_texts(who="Alex")
    assert "from Alex Doughty: Message 0, edited" in out
    store.forget()
    assert not store.path.exists() and not store.available()


def test_the_phone_app_wins_while_it_keeps_sending(tmp_path, monkeypatch):
    link = _fake_phone_link(tmp_path / "pl", MSGS)
    store = texts.PhoneStore(tmp_path / "store" / "texts.db")
    t = texts.Texts(link, store)
    assert t.name() == "phone_link"
    store.add([_sent(0)])
    assert t.name() == "phone" and [m["id"] for m in t.messages(NOW - 3600)] == ["psms:0"]
    monkeypatch.setattr(texts, "PHONE_FRESH_S", 0)               # the app went quiet: Phone Link again
    assert t.name() == "phone_link"
    _encrypt_phone_link(link)                                     # ... unless Phone Link can't be read
    assert t.name() == "phone" and t.available()


def test_registered_for_the_phone_app_without_phone_link(tmp_path):
    reg = ToolRegistry()
    cfg = SimpleNamespace(raw={"texts": {"enabled": True}, "remote": {"enabled": True}})
    texts.register(reg, cfg)
    assert isinstance(reg.texts, texts.Texts) and "read_texts" in reg.names()
    assert reg.texts.read_texts().startswith("NOT AVAILABLE")


def test_show_setting_sets_how_far_back(tmp_path):
    assert texts.show_hours(None) == 24 and texts.show_hours("") == 24
    assert texts.show_hours("12h") == 12 and texts.show_hours("3d") == 72 and texts.show_hours("1d12h") == 36
    assert texts.show_hours("2 D") == 48 and texts.show_hours(6) == 6 and texts.show_hours("8") == 8
    assert texts.show_hours("90d") == 30 * 24 and texts.show_hours("0h") == 1          # clamped
    assert texts.show_hours("a week") == 24 and texts.show_hours(True) == 24           # unreadable: default
    assert texts.span_words(24) == "24 hours" and texts.span_words(72) == "3 days" and texts.span_words(1) == "hour"
    assert texts.span_tag(24) == "24H" and texts.span_tag(72) == "3D" and texts.span_tag(36) == "36H"
    store = texts.PhoneStore(tmp_path / "texts.db")
    store.add([_sent(0), _sent(1, at_ms=int((NOW - 2 * 86400) * 1000))])
    t = texts.Texts(None, store)
    assert [m["id"] for m in t.recent()] == ["psms:0"]                 # 24 hours by default
    assert "the last 24 hours" in t.read_texts()
    t.show_hours = 72
    assert [m["id"] for m in t.recent()] == ["psms:0", "psms:1"]
    out = t.read_texts()
    assert "the last 3 days" in out and "Message 1" in out
    assert "Message 1" not in t.read_texts(hours=24)                  # asking for a span still wins
    reg = ToolRegistry()
    texts.register(reg, SimpleNamespace(raw={"texts": {"enabled": True, "show": "2d"}, "remote": {"enabled": True}}))
    assert reg.texts.show_hours == 48
