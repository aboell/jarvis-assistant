from jarvis.tools import music


def test_norm_strips_filler():
    assert music._norm("Cake Radio!") == "cake"
    assert music._norm("Fall Out Boy radio station") == "fall out boy"


def test_presets_use_playlist_ids_without_lookup(monkeypatch):
    opened = []
    monkeypatch.setattr(music.webbrowser, "open", opened.append)
    monkeypatch.setattr(music, "_sessions", lambda action=None: [])
    monkeypatch.setattr(music, "resolve", lambda *a: (_ for _ in ()).throw(AssertionError("no lookup")))
    play = music.make_play_music({"Road Trip": "PLabcdefghijklmnop"})
    assert play("road trip radio") == "Playing road trip radio on YouTube Music."
    assert opened == ["https://music.youtube.com/watch?list=PLabcdefghijklmnop"]


def test_artist_lookup_pauses_other_players(monkeypatch):
    calls = []
    monkeypatch.setattr(music.webbrowser, "open", lambda u: calls.append(("open", u)))
    monkeypatch.setattr(music, "_sessions", lambda action=None: calls.append(("sessions", action)) or [])
    monkeypatch.setattr(music, "resolve", lambda q, s: (f"https://music.youtube.com/watch?list=RDEM{q}", f"{q} {s}"))
    play = music.make_play_music({"the boss": "Bruce Springsteen"})
    assert play("the boss") == "Playing Bruce Springsteen radio on YouTube Music."
    assert calls == [("sessions", "pause"), ("open", "https://music.youtube.com/watch?list=RDEMBruce Springsteen")]


def test_edge_profile_lookup(tmp_path):
    import json

    from jarvis.tools.music import edge_profile_dir
    (tmp_path / "Local State").write_text(json.dumps({"profile": {"info_cache": {
        "Default": {"name": "Profile 2", "user_name": "Me@Example.com"},
        "Profile 7": {"name": "Work", "user_name": "me@work.com"}}}}))
    assert edge_profile_dir("me@example.com", str(tmp_path)) == "Default"      # by account, any case
    assert edge_profile_dir("Work", str(tmp_path)) == "Profile 7"              # by display name
    assert edge_profile_dir("nobody@x.com", str(tmp_path)) is None
