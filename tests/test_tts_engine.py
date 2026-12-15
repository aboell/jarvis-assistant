"""The voice engine: Kokoro by default; Piper (the optional GPL extra) only when installed."""

from jarvis.voice import tts


class FakeEngine:
    def __init__(self, voice, speed):
        self.voice, self.speed, self.sample_rate = voice, speed, 24000


def fakes(monkeypatch, piper_installed, phonon_installed=False):
    monkeypatch.setattr(tts, "_KokoroEngine", type("K", (FakeEngine,), {}))
    monkeypatch.setattr(tts, "_PiperEngine", type("P", (FakeEngine,), {}))
    monkeypatch.setattr(tts, "_PhononEngine", type("Ph", (FakeEngine,), {}))
    monkeypatch.setattr(tts, "piper_installed", lambda: piper_installed)
    monkeypatch.setattr(tts, "phonon_installed", lambda: phonon_installed)


def test_phonon_without_the_extra_falls_back_to_kokoro(monkeypatch):
    fakes(monkeypatch, piper_installed=True, phonon_installed=False)
    sp = tts.Speaker("Edwin", engine="phonon")
    assert type(sp.engine).__name__ == "K" and sp.engine.voice == tts.KOKORO_FALLBACK


def test_phonon_is_used_when_installed(monkeypatch):
    fakes(monkeypatch, piper_installed=False, phonon_installed=True)
    sp = tts.Speaker("Edwin", engine="Phonon")
    assert type(sp.engine).__name__ == "Ph" and sp.engine.voice == "Edwin"


def test_phonon_turns_a_kokoro_voice_name_into_its_default():
    e = tts._PhononEngine.__new__(tts._PhononEngine)
    e.voice, e.speed = "Edwin", 1.0
    sp = tts.Speaker.__new__(tts.Speaker)
    sp.engine = e
    sp.set_options(voice="bm_george", speed=1.2)
    assert e.voice == "Edwin" and e.speed == 1.2
    sp.set_options(voice="Hugh")
    assert e.voice == "Hugh"


def test_pace_changes_length_not_pitch():
    import numpy as np

    sr = 24000
    t = np.arange(sr * 2) / sr
    tone = (0.5 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    fast = tts._pace(tone, 1.25)
    assert abs(len(fast) - len(tone) / 1.25) < sr * 0.05
    spec = np.abs(np.fft.rfft(fast[sr // 4: sr // 4 + sr // 2]))
    assert abs(np.argmax(spec) * 2 - 220) <= 4          # still 220 Hz (bins are 2 Hz apart)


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
