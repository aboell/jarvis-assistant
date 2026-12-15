"""Choosing the speech recognizer ([voice] stt_engine): Cohere when asked for and available, else Whisper.
(Loads no models: the recognizer classes are replaced with stand-ins.)"""

from types import SimpleNamespace

import pytest

from jarvis.config import VoiceConfig
from jarvis.voice import stt


class Fake:
    def __init__(self, *args, languages=None):
        self.args, self.languages = args, languages


@pytest.fixture
def fakes(monkeypatch):
    monkeypatch.setattr(stt, "Transcriber", type("Whisper", (Fake,), {}))
    monkeypatch.setattr(stt, "CohereTranscriber", type("Cohere", (Fake,), {}))
    return monkeypatch


def voice(engine):
    return SimpleNamespace(stt_engine=engine, stt_model="base.en", stt_device="cpu", stt_compute_type="int8",
                           vocabulary=["Siobhan"], corrections={})


def test_default_is_whisper():
    assert VoiceConfig().stt_engine == "whisper"


def test_whisper_unless_asked(fakes):
    fakes.setattr(stt, "cohere_installed", lambda: True)
    fakes.setattr(stt, "cohere_ready", lambda: True)
    s = stt.make_transcriber(voice("whisper"), languages=["en", "es"])
    assert type(s).__name__ == "Whisper" and s.languages == ["en", "es"]
    assert s.args == ("base.en", "cpu", "int8", ["Siobhan"], {})


def test_cohere_when_ready(fakes):
    fakes.setattr(stt, "cohere_installed", lambda: True)
    fakes.setattr(stt, "cohere_ready", lambda: True)
    s = stt.make_transcriber(voice("Cohere"), languages=["en", "es"])
    assert type(s).__name__ == "Cohere" and s.languages == ["en", "es"]


@pytest.mark.parametrize("installed,ready", [(False, False)])
def test_falls_back_to_whisper(fakes, installed, ready):
    fakes.setattr(stt, "cohere_installed", lambda: installed)
    fakes.setattr(stt, "cohere_ready", lambda: ready)
    assert type(stt.make_transcriber(voice("cohere"))).__name__ == "Whisper"


def test_falls_back_when_cohere_fails_to_load(fakes):
    fakes.setattr(stt, "cohere_installed", lambda: True)
    fakes.setattr(stt, "cohere_ready", lambda: True)

    def boom(*a, **k):
        raise RuntimeError("bad weights")
    fakes.setattr(stt, "CohereTranscriber", boom)
    assert type(stt.make_transcriber(voice("cohere"))).__name__ == "Whisper"


def test_old_voice_config_without_engine(fakes):
    v = voice("x")
    del v.stt_engine
    assert type(stt.make_transcriber(v)).__name__ == "Whisper"
