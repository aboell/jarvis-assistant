import json
from types import SimpleNamespace

from jarvis import settings
from jarvis.agent import persona


def make_cfg():
    return SimpleNamespace(
        assistant=SimpleNamespace(name="Jarvis", user_name="Sam", greeting="", humor=6, personality=""),
        voice=SimpleNamespace(tts_speed=1.1, tts_voice="bm_daniel", follow_up_seconds=5.0, silence_seconds=0.6))


def test_change_persists_and_notifies(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "OVERRIDES", tmp_path / "s.json")
    seen = []
    monkeypatch.setattr(settings, "listeners", [lambda k, v: seen.append((k, v))])
    cfg = make_cfg()
    assert "Saved" in settings.change(cfg, "greeting", "At your service, {user}.")
    assert "Saved" in settings.change(cfg, "voice", "George's voice")
    assert "Saved" in settings.change(cfg, "speech_speed", "1.25")
    assert cfg.assistant.greeting == "At your service, {user}." and cfg.voice.tts_voice == "bm_george"
    assert ("speech_speed", 1.25) in seen
    assert json.loads((tmp_path / "s.json").read_text())["voice"] == "bm_george"
    fresh = make_cfg()
    settings.apply_overrides(fresh)                      # kept after a restart
    assert fresh.voice.tts_speed == 1.25 and fresh.assistant.greeting.startswith("At your service")


def test_change_rejects_bad_values(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "OVERRIDES", tmp_path / "s.json")
    cfg = make_cfg()
    assert settings.change(cfg, "speech_speed", "5").startswith("Not changed")
    assert settings.change(cfg, "voice", "Morgan Freeman").startswith("Not changed")
    assert settings.change(cfg, "llm_base_url", "http://evil").startswith("I can't change")
    assert settings.change(cfg, "greeting", "default").startswith("Saved") and cfg.assistant.greeting == ""


def test_saved_voice_only_applies_to_its_engine(tmp_path, monkeypatch):
    """A Kokoro voice saved earlier mustn't replace config.toml's Phonon voice (Teddy turning into Hugh)."""
    monkeypatch.setattr(settings, "OVERRIDES", tmp_path / "s.json")
    (tmp_path / "s.json").write_text(json.dumps({"voice": "bm_daniel", "speech_speed": 1.2}))
    cfg = make_cfg()
    cfg.voice.tts_engine, cfg.voice.tts_voice = "phonon", "Teddy"
    settings.apply_overrides(cfg)
    assert cfg.voice.tts_voice == "Teddy" and cfg.voice.tts_speed == 1.2     # other settings still apply
    kokoro = make_cfg()
    kokoro.voice.tts_engine = "kokoro"
    settings.apply_overrides(kokoro)
    assert kokoro.voice.tts_voice == "bm_daniel"


def test_voice_names_follow_the_engine(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "OVERRIDES", tmp_path / "s.json")
    cfg = make_cfg()
    cfg.voice.tts_engine = "phonon"
    assert "Saved" in settings.change(cfg, "voice", "teddy's voice") and cfg.voice.tts_voice == "Teddy"
    assert settings.change(cfg, "voice", "George").startswith("Not changed")    # a Kokoro name
    cfg.voice.tts_engine = "kokoro"
    assert "Saved" in settings.change(cfg, "voice", "George") and cfg.voice.tts_voice == "bm_george"


def test_persona_levels():
    a = make_cfg().assistant
    a.humor = 0
    assert "No jokes" in persona(a)
    a.humor = 6
    assert "sarcasm" in persona(a) and "serious or sensitive" in persona(a)
    a.humor, a.personality = 10, "call me sir"
    assert "roasts of the user" in persona(a) and "call me sir" in persona(a)
