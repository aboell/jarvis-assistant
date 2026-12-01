import numpy as np

from jarvis.voice.tts import SpeechStream


class _FakeEngine:
    sample_rate = 16000

    def __init__(self):
        self.said = []

    def synth(self, text):
        self.said.append(text)
        return np.zeros(10, np.int16)


class _FakeSpeaker:
    def __init__(self):
        import threading

        self.engine = _FakeEngine()
        self.sample_rate = 16000
        self.output_device = None
        self._lock = threading.Lock()
        self._stop = threading.Event()


def _chunks(text_pieces, monkeypatch):
    # don't touch the real audio device
    class _Out:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def write(self, a): pass

    monkeypatch.setattr("jarvis.voice.tts.sd.OutputStream", _Out)
    sp = _FakeSpeaker()
    s = SpeechStream(sp)
    for p in text_pieces:
        s.feed(p)
    s.finish()
    return sp.engine.said


def test_sentences_streamed_in_order(monkeypatch):
    said = _chunks(["It's 42 degrees. ", "Cloudy", " tomorrow! Bring a coat."], monkeypatch)
    assert said == ["It's 42 degrees.", "Cloudy tomorrow!", "Bring a coat."]


def test_long_first_sentence_starts_with_short_piece(monkeypatch):
    long = ("Tomorrow in Springfield it will be overcast with a high of forty-four degrees, "
            "and there is only a small chance of rain in the evening. Have a good one.")
    said = _chunks([long[i:i + 7] for i in range(0, len(long), 7)], monkeypatch)
    assert len(said[0]) <= SpeechStream.FIRST_PIECE_MAX         # first sound comes quickly
    assert " ".join(said[:-1]) == long[: -len(" Have a good one.")]   # nothing lost or reordered
    assert said[-1] == "Have a good one."


def test_first_piece_prefers_a_comma(monkeypatch):
    text = "Well, that particular request, Sam, is one I have been dreading for the better part of a decade. Fine."
    said = _chunks([text[i:i + 5] for i in range(0, len(text), 5)], monkeypatch)
    assert said[0] == "Well, that particular request,"
    assert said[-1] == "Fine."


def test_short_first_sentence_spoken_whole(monkeypatch):
    said = _chunks(["Right away, sir. ", "Opening it now."], monkeypatch)
    assert said == ["Right away, sir.", "Opening it now."]


def test_stage_directions_not_spoken():
    from jarvis.voice.tts import clean_for_speech
    assert clean_for_speech("Four. *chuckles* But no, it's four.") == "Four. But no, it's four."
    assert clean_for_speech("(sighs) Fine, Sam.") == "Fine, Sam."
    assert clean_for_speech("**Bold** claim") == "Bold claim"


def test_tighten_halves_inner_pauses_and_trims_edges():
    from jarvis.voice.tts import tighten
    sr = 10000
    tone = (np.sin(np.arange(sr // 5) * 0.3) * 8000).astype(np.int16)        # 200 ms of "speech"
    silence = lambda ms: np.zeros(int(sr * ms / 1000), np.int16)
    a = np.concatenate([silence(100), tone, silence(80), tone, silence(300)])
    out = tighten(a, sr, pause_ratio=0.5, lead_ms=15, trail_ms=40)
    # 15 lead + 200 + ~40 (half of 80) + 200 + 40 trail, give or take the 10 ms smoothing window
    assert abs(len(out) / sr * 1000 - 495) < 25
    assert len(tighten(a, sr, pause_ratio=1.0)) > len(out)                  # 1.0 keeps comma pauses
