from types import SimpleNamespace

from jarvis.tools import home
from jarvis.tools.plex import Plex, describe_session

EPISODE = {"type": "episode", "title": "Anything Can Happen", "grandparentTitle": "Nobody Wants This",
           "parentIndex": 2, "index": 6, "duration": 1690368, "viewOffset": 982605,
           "Player": {"title": "Living Room TV", "address": "192.168.1.21", "state": "playing"}}


def test_describe_session_kinds():
    assert describe_session(EPISODE) == \
        "playing Nobody Wants This, season 2 episode 6 “Anything Can Happen” (16 of 28 min)"
    movie = {"type": "movie", "title": "Arrival", "year": 2016, "Player": {"state": "paused"}}
    assert describe_session(movie) == "paused on Arrival (2016)"
    track = {"type": "track", "title": "Song", "grandparentTitle": "Band", "Player": {}}
    assert describe_session(track) == "playing Song by Band"


def test_now_playing_matches_by_address_or_player_name(monkeypatch):
    p = Plex("http://plex", "t")
    monkeypatch.setattr(p, "_get", lambda path, **k: {"MediaContainer": {"Metadata": [EPISODE]}})
    assert p.now_playing(host="192.168.1.21").startswith("playing Nobody Wants This")
    assert p.now_playing(name="living room tv").startswith("playing Nobody Wants This")
    assert p.now_playing(name="Bedroom TV", host="192.168.1.9") == ""


def test_tv_status_names_the_plex_title_or_says_it_is_unknown():
    h = home.Home({"devices": [{"name": "Living Room TV", "kind": "androidtv", "host": "192.168.1.21"}]})
    tv = h.all()[0]
    h.plex = SimpleNamespace(now_playing=lambda name, host: "playing Nobody Wants This, season 2 episode 6 “x” (16 of 28 min)")
    assert h.what_is_playing(tv, "on, in Plex, volume 18/100") == \
        "on, in Plex, playing Nobody Wants This, season 2 episode 6 “x” (16 of 28 min), volume 18/100"
    assert h.what_is_playing(tv, "on, showing Plex - Free Movies & TV").endswith(", playing Nobody Wants This, season 2 episode 6 “x” (16 of 28 min)")
    h.plex = SimpleNamespace(now_playing=lambda name, host: "")
    assert h.what_is_playing(tv, "on, in Plex, volume 18/100").endswith("(Plex doesn't list anything playing on it)")
    assert h.what_is_playing(tv, "on, in YouTube, volume 9/100").endswith("(the TV doesn't say which title is on)")
    assert h.what_is_playing(tv, "on, on the home screen") == "on, on the home screen"
    assert h.what_is_playing(tv, "off") == "off"
    h.plex = SimpleNamespace(now_playing=lambda name, host: (_ for _ in ()).throw(OSError("down")))
    assert h.what_is_playing(tv, "on, in Plex").endswith("(Plex didn't answer, so the title isn't known)")
