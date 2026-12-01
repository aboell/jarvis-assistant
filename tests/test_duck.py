"""Music ducking while Jarvis talks (voice/duck.py), with fake Windows audio sessions."""

import json

from jarvis.voice.duck import Ducker


class FakeVol:
    def __init__(self, v=1.0, mute=False):
        self.v, self.mute = v, mute

    def GetMasterVolume(self):
        return self.v

    def SetMasterVolume(self, v, _ctx):
        self.v = v

    def GetMute(self):
        return self.mute


def make(tmp_path, apps, **kw):
    """apps: {name: (FakeVol, active)}"""
    def sessions():
        return [(name, i + 100, name, vol, active) for i, (name, (vol, active)) in enumerate(apps.items())]
    d = Ducker(level=0.2, hold=0.05, state_path=tmp_path / "ducked.json",
               sessions=sessions, **kw)
    d.wait_idle()
    return d


def test_ducks_playing_apps_and_restores(tmp_path):
    music, idle, muted = FakeVol(0.8), FakeVol(1.0), FakeVol(0.5, mute=True)
    d = make(tmp_path, {"msedge.exe": (music, True), "teams.exe": (idle, False), "vlc.exe": (muted, True)})
    d.duck()
    d.wait_idle()
    assert round(music.v, 3) == 0.16          # 20% of its own 80%
    assert idle.v == 1.0 and muted.v == 0.5   # silent / muted apps left alone
    assert json.loads((tmp_path / "ducked.json").read_text())[0]["orig"] == 0.8
    d.release()
    d.wait_idle()
    import time
    time.sleep(0.15)
    d.wait_idle()
    assert round(music.v, 3) == 0.8
    assert not (tmp_path / "ducked.json").exists()


def test_stays_down_between_sentences_and_never_ducks_twice(tmp_path):
    music = FakeVol(1.0)
    d = make(tmp_path, {"spotify.exe": (music, True)})
    d.duck(); d.release(); d.duck()          # next sentence starts within the hold time
    d.wait_idle()
    import time
    time.sleep(0.15)
    d.wait_idle()
    assert round(music.v, 3) == 0.2          # still down, and not 20% of 20%
    d.release()
    time.sleep(0.15)
    d.wait_idle()
    assert round(music.v, 3) == 1.0


def test_user_change_while_ducked_is_kept(tmp_path):
    music = FakeVol(1.0)
    d = make(tmp_path, {"msedge.exe": (music, True)})
    d.duck(); d.wait_idle()
    music.v = 0.5                             # user turned it to 50% meanwhile
    d.release()
    import time
    time.sleep(0.15)
    d.wait_idle()
    assert music.v == 0.5


def test_disabled_does_nothing(tmp_path):
    music = FakeVol(1.0)
    d = make(tmp_path, {"msedge.exe": (music, True)}, enabled=False)
    d.duck(); d.wait_idle()
    assert music.v == 1.0


def test_crash_while_ducked_is_undone_at_start(tmp_path):
    music, moved = FakeVol(0.2), FakeVol(0.7)
    (tmp_path / "ducked.json").write_text(json.dumps([
        {"pid": 100, "app": "msedge.exe", "orig": 1.0, "set": 0.2},
        {"pid": 101, "app": "spotify.exe", "orig": 0.9, "set": 0.18}]))
    make(tmp_path, {"msedge.exe": (music, True), "spotify.exe": (moved, True)})
    assert music.v == 1.0                     # put back
    assert moved.v == 0.7                     # the user had changed it: left alone
    assert not (tmp_path / "ducked.json").exists()


def test_setting_is_a_percent():
    from jarvis import settings

    s = settings.SETTINGS["music_volume_while_speaking"]
    assert (s.section, s.field, s.lo, s.hi) == ("voice", "duck_percent", 0, 100)
