import time
from types import SimpleNamespace

import pytest

from jarvis.tools import ToolRegistry, mail
from jarvis.web.remote import RemoteServer


@pytest.fixture
def mailer(monkeypatch):
    sent = []
    monkeypatch.setattr(mail, "load_password", lambda a: "pw")
    monkeypatch.setattr(mail.Account, "send", lambda self, to, subject, body, cc: sent.append(
        (self.label, to, subject, body, cc)))
    cfg = SimpleNamespace(assistant=SimpleNamespace(user_name="Sam"), raw={"email": {
        "accounts": [{"label": "Personal Gmail", "address": "me@gmail.com", "type": "gmail",
                      "names": ["personal", "gmail"]},
                     {"label": "TeamworkHub", "address": "me@teamworkhub.example", "type": "gmail"}],
        "contacts": {"Alex Doughty": "alex@example.com", "Bob": "bob@example.com"}}})
    answers = []
    reg = ToolRegistry(confirm=lambda q: answers.append(q) or confirm_answer[0])
    confirm_answer = [True]
    m = mail.Mailer(cfg, reg)
    return SimpleNamespace(m=m, reg=reg, sent=sent, asked=answers, answer=confirm_answer)


def test_asks_for_the_account_when_not_given(mailer):
    out = mailer.m.send_email("Bob", "Hi", "Hello")
    assert out.startswith("NOT SENT") and "Personal Gmail" in out and "TeamworkHub" in out
    assert mailer.sent == [] and mailer.asked == []


def test_account_names(mailer):
    m = mailer.m
    assert m.account("teamwork hub").label == "TeamworkHub"
    assert m.account("my personal").label == "Personal Gmail" or m.account("personal").label == "Personal Gmail"
    assert m.account("Gmail").label == "Personal Gmail"
    assert m.account("hotmail") is None


def test_account_names_never_match_inside_words():
    cfg = SimpleNamespace(assistant=SimpleNamespace(user_name="Sam"), raw={"email": {"accounts": [
        {"label": "Acme Corp", "address": "a@acme.example", "type": "gmail", "names": ["work", "acme"]},
        {"label": "TeamworkHub", "address": "a@teamworkhub.example", "type": "gmail",
         "names": ["teamwork hub"]}]}})
    m = mail.Mailer(cfg, ToolRegistry())
    for said in ["Teamwork Hub", "TeamworkHub", "teamwork hub account"]:
        assert m.account(said).label == "TeamworkHub", said          # "teamwork" contains "work"
    assert m.account("work").label == "Acme Corp"
    assert m.account("my work account").label == "Acme Corp"


def test_reads_back_then_sends_on_yes(mailer):
    out = mailer.m.send_email("Alex", "Dinner", "Home by six.", account="personal")
    assert out == "Sent from Personal Gmail to alex@example.com."
    q = mailer.asked[0]
    assert "from Personal Gmail" in q and "alex@example.com" in q and "Dinner" in q and "Home by six." in q
    assert mailer.sent == [("Personal Gmail", ["alex@example.com"], "Dinner", "Home by six.", [])]


def test_declined_is_not_sent(mailer):
    mailer.answer[0] = False
    out = mailer.m.send_email("bob@example.com", "Hi", "Hello", account="TeamworkHub")
    assert out.startswith("Not sent") and mailer.sent == [] and mailer.reg.declined


def test_unknown_recipient_asks_instead_of_guessing(mailer):
    out = mailer.m.send_email("Zelda", "Hi", "Hello", account="gmail")
    assert out.startswith("NOT SENT") and "spell" in out and mailer.sent == []


def test_spoken_addresses():
    assert mail._spoken_address("sam at example dot com") == "sam@example.com"
    assert mail._spoken_address("Bob@Example.com.") == "bob@example.com"
    assert mail._spoken_address("Alex") == "alex"


def test_from_the_car_the_next_reply_confirms(mailer):
    reg, agent = mailer.reg, SimpleNamespace(history=[])
    reg.remote = True
    out = mailer.m.send_email("Bob", "Running late", "Ten minutes late.", account="personal")
    reg.remote = False
    assert out.startswith("WAITING FOR CONFIRMATION") and mailer.sent == [] and mailer.asked == []
    # something unrelated: nothing sent, the pending email is dropped
    assert RemoteServer._confirm_pending(reg, agent, "Actually change the subject to delayed") is None
    assert RemoteServer._confirm_pending(reg, agent, "yes") is None and mailer.sent == []
    # read back again, then "no"
    reg.remote = True
    mailer.m.send_email("Bob", "Running late", "Ten minutes late.", account="personal")
    assert "won't send" in RemoteServer._confirm_pending(reg, agent, "No, cancel that")
    assert mailer.sent == []
    # and once more, then "yes, send it"
    mailer.m.send_email("Bob", "Running late", "Ten minutes late.", account="personal")
    reg.remote = False
    assert RemoteServer._confirm_pending(reg, agent, "Yes, send it.") == "Sent from Personal Gmail to bob@example.com."
    assert len(mailer.sent) == 1 and agent.history[-1]["content"].startswith("Sent from")


def test_car_confirmation_expires(mailer):
    reg = mailer.reg
    reg.remote = True
    mailer.m.send_email("Bob", "Hi", "Hello", account="personal")
    reg.remote = False
    reg.pending_remote["expires"] = time.time() - 1
    assert RemoteServer._confirm_pending(reg, SimpleNamespace(history=[]), "yes") is None and mailer.sent == []


def test_gmail_in_edge_opens_compose_without_sending(monkeypatch):
    opened = []
    from jarvis.tools import music

    monkeypatch.setattr(music, "open_music", lambda url, profile="": opened.append((url, profile)))
    cfg = SimpleNamespace(assistant=SimpleNamespace(user_name="Sam"), raw={
        "music": {"edge_profile": "me@hotmail.com"},
        "email": {"accounts": [{"label": "Personal Gmail", "type": "gmail_web", "names": ["gmail", "personal"]},
                               {"label": "Work", "address": "a@work.com", "type": "gmail"}]}})
    asked = []
    reg = ToolRegistry(confirm=lambda q: asked.append(q) or True)
    m = mail.Mailer(cfg, reg)
    out = m.send_email("bob@example.com", "Late", "Ten minutes late & sorry.", account="personal")
    assert "NOT SENT YET" in out and "click Send" in out and asked == []           # the window is the review
    url, profile = opened[0]
    assert url.startswith("https://mail.google.com/mail/?view=cm") and "to=bob%40example.com" in url
    assert "su=Late" in url and "Ten+minutes+late+%26+sorry." in url and profile == "me@hotmail.com"
    reg.remote = True                                                                 # from the car: desk only
    out = m.send_email("bob@example.com", "Late", "x", account="gmail")
    assert out.startswith("NOT SENT") and "Work" in out and len(opened) == 1


# ---------- reading (Microsoft 365) and new-mail alerts ----------
from datetime import datetime, timedelta, timezone


def _msg(acct, minutes_ago, who, subject, unread=True):
    return {"account": acct, "id": f"id-{subject}", "subject": subject, "from": who, "from_address": f"{who}@x.com",
            "received": datetime.now().astimezone() - timedelta(minutes=minutes_ago), "preview": "Hello there",
            "unread": unread, "important": False, "attachments": False}


@pytest.fixture
def reader(monkeypatch):
    cfg = SimpleNamespace(assistant=SimpleNamespace(user_name="Sam"), raw={"email": {"accounts": [
        {"label": "Work", "address": "a@work.com", "type": "gmail", "names": ["work"]},
        {"label": "Personal Gmail", "type": "gmail_web", "address": "me@gmail.com", "names": ["gmail"]}]}})
    m = mail.Mailer(cfg, ToolRegistry())
    work = m.accounts[0]
    work.ms = object()                                    # pretend it's a signed-in Microsoft account
    box = [_msg(work, 5, "Bob", "Invoice"), _msg(work, 90, "Sue", "Lunch?")]
    monkeypatch.setattr(work, "can_read", lambda: True)
    monkeypatch.setattr(work, "unread_count", lambda: 2)
    monkeypatch.setattr(work, "folders", lambda fresh=False: [])
    monkeypatch.setattr(work, "messages", lambda unread_only=True, sender="", limit=8, since=None, folder="inbox":
                        [x for x in box if (not since or x["received"] > since) and (not sender or sender in x["from"])])
    monkeypatch.setattr(work, "body", lambda mid: "Please pay the invoice.\n\n\n\nThanks, Bob")
    return SimpleNamespace(m=m, work=work, box=box)


def test_check_and_read_email(reader):
    out = reader.m.check_email()
    assert "Work: 2 unread:" in out and "1. 5 min ago from Bob: Invoice" in out and "Sue" in out
    assert "Personal Gmail isn't included" in out and "open_gmail" not in out     # not asked about: no offer
    assert "Please pay the invoice." in reader.m.read_email(1) and "From Bob <Bob@x.com>" in reader.m.read_email(1)
    assert "isn't in the last" in reader.m.read_email(9)
    only_bob = reader.m.check_email(sender="Bob")
    assert "Invoice" in only_bob and "Lunch" not in only_bob
    assert "open_gmail" in reader.m.check_email(account="gmail")                  # asked: offer the browser


def test_new_mail_watcher(reader, tmp_path):
    got = []
    log_path = tmp_path / "announced.json"
    on_new = lambda a, msgs: got.append((a.label, [m["subject"] for m in msgs]))
    w = mail.MailWatcher(reader.m, on_new, announced=mail.AnnouncedLog(log_path))
    w.check()                                             # first look: existing mail isn't "new"
    w.check()                                             # ...not even the 5-min-old one in the overlap
    assert got == []
    reader.box.insert(0, _msg(reader.work, 0, "Ann", "Contract"))
    w.check()
    assert got == [("Work", ["Contract"])]
    w.check()
    w.check()                                             # still unread, but announced only once
    assert len(got) == 1
    # a restart reads the log: nothing is repeated
    w2 = mail.MailWatcher(reader.m, on_new, announced=mail.AnnouncedLog(log_path))
    w2.check()
    assert len(got) == 1
    # mail that shows up late with an older timestamp (inside the overlap) is still announced, once
    reader.box.append(_msg(reader.work, 3, "Tom", "Late one"))
    w2.check()
    w2.check()
    assert got[1:] == [("Work", ["Late one"])]
    assert "a@work.com|" in log_path.read_text()


def test_announced_log_prunes_old_entries(tmp_path):
    lg = mail.AnnouncedLog(tmp_path / "a.json", keep_days=30)
    now = datetime.now().astimezone()
    lg.add("x@y.com", [{"id": "1", "msgid": "<old>"}], now - timedelta(days=31))
    lg.add("x@y.com", [{"id": "2", "msgid": "<new>"}], now)
    lg.save(now)
    again = mail.AnnouncedLog(tmp_path / "a.json")
    assert not again.has("x@y.com", {"id": "1", "msgid": "<old>"}) and again.has("X@Y.com", {"id": "2", "msgid": "<new>"})


def test_quiet_hours():
    at = lambda h, m=0: datetime(2026, 1, 1, h, m)
    assert mail.in_quiet_hours("22:00-07:00", at(23)) and mail.in_quiet_hours("22:00-07:00", at(6, 59))
    assert not mail.in_quiet_hours("22:00-07:00", at(12)) and not mail.in_quiet_hours("", at(23))
    assert mail.in_quiet_hours("12:00-13:00", at(12, 30)) and not mail.in_quiet_hours("12:00-13:00", at(13))


# ---------- folders and subfolders (a fake Microsoft Graph) ----------
FOLDERS = {
    "/me/mailFolders": [("inbox-id", "Inbox", 2, 1), ("arch-id", "Archive", 0, 0), ("del-id", "Deleted Items", 9, 1),
                        ("sent-id", "Sent Items", 0, 0)],
    "/me/mailFolders/inbox-id/childFolders": [("cl-id", "Clients", 3, 1), ("inv-id", "Invoices", 1, 0)],
    "/me/mailFolders/cl-id/childFolders": [("acme-id", "Acme Corp", 1, 0)],
    "/me/mailFolders/del-id/childFolders": [("olddel-id", "Clients", 4, 0)],
}
WELL_KNOWN = {"deleteditems": "del-id", "sentitems": "sent-id", "inbox": "inbox-id"}


def _gmsg(i, folder, who, subject, minutes=5, read=False):
    t = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"id": i, "internetMessageId": f"<{i}>", "subject": subject, "parentFolderId": folder,
            "from": {"emailAddress": {"name": who, "address": f"{who.lower()}@x.com"}}, "receivedDateTime": t,
            "bodyPreview": "hi", "isRead": read, "importance": "normal", "hasAttachments": False}


MAIL = [_gmsg("m1", "inbox-id", "Sue", "Lunch?"), _gmsg("m2", "cl-id", "Bob", "Contract", 3),
        _gmsg("m3", "acme-id", "Ann", "Acme order", 2), _gmsg("m4", "del-id", "Spam", "Junk thing", 1),
        _gmsg("m5", "inv-id", "Bob", "Invoice 12", 8)]


@pytest.fixture
def graph(monkeypatch):
    calls = []

    def fake_get(self, path, params=None, text_body=False):
        calls.append(path)
        params = params or {}
        if path in FOLDERS:
            return {"value": [{"id": i, "displayName": n, "unreadItemCount": u, "totalItemCount": 5,
                               "childFolderCount": c} for i, n, u, c in FOLDERS[path]]}
        wk = path.removeprefix("/me/mailFolders/")
        if wk in WELL_KNOWN:
            return {"id": WELL_KNOWN[wk], "unreadItemCount": 2}
        if "/" not in wk and path != "/me/messages":
            raise RuntimeError("404")                     # a well-known folder this mailbox lacks
        if path == "/me/messages":
            box = MAIL
        else:
            fid = path.split("/")[3]
            box = [m for m in MAIL if m["parentFolderId"] == WELL_KNOWN.get(fid, fid)]
        flt, srch = params.get("$filter", ""), params.get("$search", "").strip('"')
        box = [m for m in box if ("isRead eq false" not in flt or not m["isRead"])
               and (not srch or srch.split(":")[1].lower() in m["from"]["emailAddress"]["name"].lower())]
        return {"value": box[: int(params.get("$top", 50))]}

    cfg = SimpleNamespace(assistant=SimpleNamespace(user_name="Sam"), raw={"email": {"accounts": [
        {"label": "Work", "address": "a@work.com", "type": "gmail", "names": ["work"],
         "watch_folders": ["clients"]}]}})
    m = mail.Mailer(cfg, ToolRegistry())
    work = m.accounts[0]
    work.ms = object()
    monkeypatch.setattr(work, "can_read", lambda: True)
    monkeypatch.setattr(mail.Account, "_get", fake_get)
    return SimpleNamespace(m=m, work=work, calls=calls)


def test_folders_walk_subfolders_and_mark_skipped(graph):
    fs = {f["path"]: f for f in graph.work.folders()}
    assert {"Inbox", "Inbox/Clients", "Inbox/Clients/Acme Corp", "Inbox/Invoices", "Archive"} <= set(fs)
    assert fs["Deleted Items"]["skip"] and fs["Deleted Items/Clients"]["skip"] and fs["Sent Items"]["skip"]
    assert not fs["Inbox/Clients/Acme Corp"]["skip"]
    n = len(graph.calls)
    graph.work.folders()                                  # cached
    assert len(graph.calls) == n


def test_find_folder_by_spoken_name(graph):
    find = lambda s: [f["path"] for f in graph.work.find_folder(s)]
    assert find("clients") == ["Inbox/Clients"]           # not the one in Deleted Items
    assert find("the Invoices folder") == ["Inbox/Invoices"]
    assert find("invoice") == ["Inbox/Invoices"]
    assert find("acme") == ["Inbox/Clients/Acme Corp"]
    assert find("Inbox/Clients") == ["Inbox/Clients"]
    assert find("receipts") == []


def test_check_a_subfolder(graph):
    out = graph.m.check_email(folder="Clients")
    assert "Work > Inbox/Clients: 3 unread:" in out and "Contract" in out and "Lunch" not in out
    assert "Acme order" in graph.m.check_email(folder="acme corp")
    nope = graph.m.check_email(folder="receipts")
    assert "No folder called 'receipts'" in nope and "Inbox/Invoices" in nope and "Deleted" not in nope


def test_check_all_folders_and_sender_everywhere(graph):
    out = graph.m.check_email(folder="all folders")
    assert "Work, all folders: 7 unread:" in out                 # 2+3+1+1, not Deleted Items
    assert "Acme order" in out and "[in Inbox/Clients/Acme Corp]" in out and "Junk thing" not in out
    bob = graph.m.check_email(sender="Bob")                      # a sender searches every folder
    assert "Contract" in bob and "Invoice 12" in bob and "Lunch" not in bob
    inbox = graph.m.check_email()
    assert "Work: 2 unread:" in inbox and "Lunch" in inbox and "Contract" not in inbox
    listing = graph.m.list_mail_folders()
    assert "Inbox/Clients (3 unread)" in listing and "Deleted" not in listing


def test_watcher_announces_watched_folders(graph, tmp_path):
    got = []
    w = mail.MailWatcher(graph.m, lambda a, msgs: got.append([(m["subject"], m["folder"]) for m in msgs]),
                         announced=mail.AnnouncedLog(tmp_path / "a.json"))
    w.check()
    assert got == []
    MAIL.append(_gmsg("m6", "cl-id", "Kim", "New deal", 0))
    MAIL.append(_gmsg("m7", "inv-id", "Lee", "Not watched", 0))
    try:
        w.check()
    finally:
        del MAIL[-2:]
    assert got == [[("New deal", "Inbox/Clients")]]


# ---------- the user's words win over the model's arguments (the Receipts conversation) ----------
def _say(m, text, prev="", ago=10):
    import time as _t
    m.reg.prev_turn_text, m.reg.prev_turn_at = prev, _t.time() - ago
    m.reg.turn_text, m.reg.turn_at = text + "\n\n(Current time: Tuesday, 12:15 PM)", _t.time()


def test_folder_named_by_the_user_beats_the_models_account(graph):
    m = graph.m
    _say(m, "Do you have any new emails in Receipts folder?")
    FOLDERS["/me/mailFolders/inbox-id/childFolders"].append(("sq-id", "Receipts", 1, 0))
    MAIL.append(_gmsg("m9", "sq-id", "Square", "Payment received", 4))
    m.accounts[0].folders(fresh=True)
    try:
        out = m.check_email(account="Personal Gmail", folder="Receipts")     # the model's wrong account
        assert "Work > Inbox/Receipts: 1 unread:" in out and "Payment received" in out
        # follow-up names only the account; the model drops the folder -> the folder carries over
        _say(m, "Yes, this is going to be in my work email account.",
             prev="Do you have any new emails in Receipts folder?")
        out = m.check_email(account="Work", folder="Inbox")
        assert "Receipts: 1 unread" in out and "Work: 2 unread" in out
        # asking about the inbox itself doesn't carry the folder over
        _say(m, "And what about my work inbox?", prev="Do you have any new emails in Receipts folder?")
        assert "Receipts" not in m.check_email(account="Work", folder="Inbox")
        # a request without a folder or account: as the model gave it
        _say(m, "any new email?")
        assert "Work: 2 unread:" in m.check_email()
    finally:
        FOLDERS["/me/mailFolders/inbox-id/childFolders"].pop()
        MAIL.pop()
        m.accounts[0]._folders = None


def test_wants_check():
    m = mail.Mailer(SimpleNamespace(assistant=SimpleNamespace(user_name=""), raw={"email": {"accounts": []}}),
                    ToolRegistry())
    yes = ["and the Acme Corp Email account check for new messages in the Receipts folder.",
           "Do you have any new emails in Receipts folder?", "any new email?", "check my inbox",
           "Do I have any unread messages on TeamworkHub?", "Got any mail?"]
    no = ["send an email to Bob saying hi", "read me number two", "what folders do I have?",
          "reply to Sue", "open Gmail", "what's the weather?", "remind me to check the mail at 5"]
    assert [t for t in yes if not m.wants_check(t)] == []
    assert [t for t in no if m.wants_check(t)] == ["remind me to check the mail at 5"]


def test_gmail_only_opens_when_asked(reader, monkeypatch):
    from jarvis.tools import music
    opened = []
    monkeypatch.setattr(music, "open_music", lambda url, profile: opened.append(url))
    _say(reader.m, "Do you have any new emails in Receipts folder?")
    assert reader.m.open_gmail().startswith("NOT DONE") and opened == []
    _say(reader.m, "open my Gmail")
    assert reader.m.open_gmail().startswith("Opened") and len(opened) == 1


def test_new_mail_goes_to_the_app_by_the_desks_rules(tmp_path):
    from jarvis.tools.focus import Focus, VipList

    mail.take_alerts()
    noon, night = datetime(2026, 11, 25, 12, 0), datetime(2026, 11, 25, 23, 30)
    msgs = [{"from": "Alex", "subject": "dinner plans"}, {"from": "Newsletter", "subject": "Sale"}]
    events, said = [], []
    kw = dict(publish=events.append, speak=said.append, now=noon)

    # spoken at the desk and queued for the app: the same sentence, once
    assert mail.announce_new_mail("Work", msgs[:1], **kw) == "New email on Work from Alex: dinner plans"
    assert said == ["New email on Work from Alex: dinner plans"]
    assert [a["text"] for a in mail.take_alerts()] == said and mail.take_alerts() == []

    # quiet hours and notify = hud: shown on the HUD, not spoken, nothing for the app
    assert mail.announce_new_mail("Work", msgs[:1], **dict(kw, now=night)) is None
    assert mail.announce_new_mail("Work", msgs[:1], notify="hud", **kw) is None
    assert mail.take_alerts() == [] and len(said) == 1 and len(events) == 3

    # focus mode: non-VIP mail held; a VIP still comes through, alone
    vips = VipList(tmp_path / "vips.json")
    vips.add("Alex")
    focus = Focus(vips)
    focus.start(30)
    assert mail.announce_new_mail("Work", msgs, focus=focus, **kw) == "New email on Work from Alex: dinner plans"
    sent = mail.take_alerts()
    assert len(sent) == 1 and sent[0]["messages"] == [{"from": "Alex", "subject": "dinner plans"}]
    assert [e["held"] for e in events[-2:]] == [False, True]
    assert mail.announce_new_mail("Work", msgs[1:], focus=focus, **kw) is None and mail.take_alerts() == []
