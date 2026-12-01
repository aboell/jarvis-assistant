"""Microphone and voice off during Zoom / Teams calls; whatever was on comes back afterwards."""

import threading

from jarvis import meetings


class Ctl:
    def __init__(self, mic=True, speak=True):
        self.mic_enabled = threading.Event()
        if mic:
            self.mic_enabled.set()
        self.speak_replies = speak
        self.updates = []

    def update(self, d):
        self.updates.append(d)
        if "mic" in d:
            (self.mic_enabled.set if d["mic"] else self.mic_enabled.clear)()
        if "speak" in d:
            self.speak_replies = d["speak"]


class Hub:
    def __init__(self):
        self.notes = []

    def publish(self, e):
        self.notes.append(e["text"])


def watcher(tmp_path, ctl, now):
    return meetings.MeetingMute(ctl, Hub(), detect=lambda: now[0], state=tmp_path / "meeting_mute.json")


def test_detects_only_running_meeting_apps():
    users = ["python.exe", "MSTeams_8wekyb3d8bbwe"]
    assert meetings.in_meeting(users=users, running=lambda w: True) == "Teams"
    assert meetings.in_meeting(users=users, running=lambda w: False) is None     # stale entry after a crash
    assert meetings.in_meeting(users=["Zoom.exe"], running=lambda w: True) == "Zoom"
    assert meetings.in_meeting(users=["python.exe"], running=lambda w: True) is None
    assert meetings.in_meeting(apps=["webex"], users=["CiscoCollabHost.exe"], running=lambda w: True) is None


def test_mutes_for_the_call_and_restores(tmp_path):
    ctl, now = Ctl(), [None]
    w = watcher(tmp_path, ctl, now)
    w.check()
    assert ctl.updates == []
    now[0] = "Zoom"
    w.check(); w.check()
    assert not ctl.mic_enabled.is_set() and ctl.speak_replies is False and len(ctl.updates) == 1
    assert "Zoom meeting" in w.hub.notes[0]
    now[0] = None
    w.check()
    assert ctl.mic_enabled.is_set() and ctl.speak_replies is True
    assert "over" in w.hub.notes[-1] and not (tmp_path / "meeting_mute.json").exists()


def test_only_switches_back_on_what_was_on(tmp_path):
    ctl, now = Ctl(mic=True, speak=False), ["Teams"]
    w = watcher(tmp_path, ctl, now)
    w.check()
    now[0] = None
    w.check()
    assert ctl.updates[-1] == {"mic": True} and ctl.speak_replies is False


def test_survives_a_restart_during_the_call(tmp_path):
    ctl, now = Ctl(), ["Teams"]
    watcher(tmp_path, ctl, now).check()
    ctl2 = Ctl(mic=False, speak=False)              # Jarvis restarted mid-call: both off now
    w2 = watcher(tmp_path, ctl2, now)
    w2.check()                                       # still in the call: nothing changes
    assert ctl2.updates == []
    now[0] = None
    w2.check()
    assert ctl2.mic_enabled.is_set() and ctl2.speak_replies is True


def test_reads_the_windows_list():
    assert isinstance(meetings.mic_users(), list)
