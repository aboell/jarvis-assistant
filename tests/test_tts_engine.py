"""The voice engine: Kokoro by default; Piper (the optional GPL extra) only when installed."""

from jarvis.voice import tts


class FakeEngine:
    def __init__(self, voice, speed):
        self.voice, self.speed, self.sample_rate = voice, speed, 24000


def fakes(monkeypatch, piper_installed):
    monkeypatch.setattr(tts, "_KokoroEngine", type("K", (FakeEngine,), {}))
    monkeypatch.setattr(tts, "_PiperEngine", type("P", (FakeEngine,), {}))
    monkeypatch.setattr(tts, "piper_installed", lambda: piper_installed)


def test_kokoro_is_the_default(monkeypatch):
    fakes(monkeypatch, piper_installed=False)
    sp = tts.Speaker()
    assert type(sp.engine).__name__ == "K" and sp.engine.voice == "bm_george"


def test_piper_without_the_extra_falls_back_to_kokoro(monkeypatch):
    fakes(monkeypatch, piper_installed=False)
    sp = tts.Speaker("en_GB-alan-medium", engine="piper", speed=1.2)
    assert type(sp.engine).__name__ == "K"
    assert sp.engine.voice == tts.KOKORO_FALLBACK and sp.engine.speed == 1.2


def test_piper_is_used_when_installed(monkeypatch):
    fakes(monkeypatch, piper_installed=True)
    sp = tts.Speaker("en_GB-alan-medium", engine="piper")
    assert type(sp.engine).__name__ == "P" and sp.engine.voice == "en_GB-alan-medium"


def test_kokoro_voice_is_kept(monkeypatch):
    fakes(monkeypatch, piper_installed=False)
    assert tts.Speaker("bm_daniel", engine="kokoro").engine.voice == "bm_daniel"
