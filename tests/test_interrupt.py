import threading
import time

import numpy as np

from jarvis.voice import tts
from jarvis.voice.loop import HUSH


class FakeEngine:
    sample_rate = 24000

    def synth(self, text):
        # 1 s of (non-silent) audio per sentence
        return (np.sin(np.arange(self.sample_rate) * 0.2) * 8000).astype(np.int16)


class FakeOut:
    def __init__(self, samplerate, **kw):
        self.sr = samplerate

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def write(self, chunk):
        time.sleep(len(chunk) / self.sr)                # plays in real time


def test_stop_cuts_speech_off_quickly(monkeypatch):
    monkeypatch.setattr(tts.sd, "OutputStream", FakeOut)
    sp = tts.Speaker.__new__(tts.Speaker)
    sp.engine, sp.output_device, sp.level = FakeEngine(), None, 0.0
    sp._lock, sp._stop = threading.Lock(), threading.Event()
    s = sp.stream()
    s.feed("Sentence one is here. " * 10)               # ~10 s of speech
    threading.Timer(0.5, sp.stop).start()
    t = time.perf_counter()
    s.finish()
    assert time.perf_counter() - t < 1.0                 # stopped within a block, not after 10 s
    # the next reply speaks normally again
    s2 = sp.stream()
    s2.feed("Short reply.")
    t = time.perf_counter()
    s2.finish()
    assert 0.9 < time.perf_counter() - t < 3.0         # ~1 s of speech (shared CI machines run slow)


def test_hush_phrases():
    for t in ["stop", "Stop talking.", "never mind", "OK, that's enough", "Jarvis, stop please", "be quiet"]:
        assert HUSH.match(t), t
    for t in ["stop the music", "pause", "stop the timer", "tell me more"]:
        assert not HUSH.match(t), t


def test_each_piece_is_announced_as_it_starts_playing(monkeypatch):
    monkeypatch.setattr(tts.sd, "OutputStream", FakeOut)
    sp = tts.Speaker.__new__(tts.Speaker)
    sp.engine, sp.output_device, sp.level = FakeEngine(), None, 0.0
    sp._lock, sp._stop = threading.Lock(), threading.Event()
    heard = []
    sp.on_piece = lambda text, secs: heard.append((text, round(secs, 1), time.perf_counter()))
    t0 = time.perf_counter()
    s = sp.stream()
    s.feed("First sentence here. Second one now.")
    s.finish()
    assert [h[0] for h in heard] == ["First sentence here.", "Second one now."]
    assert all(0.5 < h[1] <= 1.0 for h in heard)                  # each clip's length in seconds
    assert heard[1][2] - heard[0][2] > 0.5                          # the 2nd is announced when it starts
