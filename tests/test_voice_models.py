"""Voice models download into models/ the first time and are used from disk after that (no network)."""

import sys
import types

import pytest

from jarvis.voice import models


@pytest.fixture()
def dirs(tmp_path, monkeypatch):
    monkeypatch.setattr(models, "WHISPER_DIR", tmp_path / "whisper")
    monkeypatch.setattr(models, "PIPER_DIR", tmp_path / "piper")
    monkeypatch.setattr(models, "KOKORO_DIR", tmp_path / "kokoro")
    return tmp_path


def fake_module(monkeypatch, name, **attrs):
    mod = types.ModuleType(name)
    mod.__dict__.update(attrs)
    monkeypatch.setitem(sys.modules, name, mod)


def test_whisper_downloads_once(dirs, monkeypatch):
    calls = []

    def download_model(name, output_dir):
        calls.append(name)
        (models.WHISPER_DIR / name / "model.bin").write_bytes(b"x")
        return output_dir

    fake_module(monkeypatch, "faster_whisper.utils", download_model=download_model)
    first = models.whisper_model("base.en")
    assert models.whisper_model("base.en") == first == str(dirs / "whisper" / "base.en")
    assert calls == ["base.en"]                     # the second start is offline
    assert models.whisper_model(str(dirs)) == str(dirs)     # a folder is used as it is


def test_piper_downloads_once(dirs, monkeypatch):
    calls = []

    def download_voice(voice, folder):
        calls.append(voice)
        (folder / f"{voice}.onnx").write_bytes(b"x")
        (folder / f"{voice}.onnx.json").write_text("{}")

    fake_module(monkeypatch, "piper.download_voices", download_voice=download_voice)
    path = models.piper_voice("en_GB-alan-medium")
    assert path.exists() and models.piper_voice("en_GB-alan-medium") == path
    assert calls == ["en_GB-alan-medium"]


def test_wakeword_models_fetch_vad_before_first_use(tmp_path, monkeypatch):
    calls = []
    p = lambda n: str(tmp_path / n)  # noqa: E731
    fake_module(monkeypatch, "openwakeword",
                FEATURE_MODELS={"mel": {"model_path": p("mel.tflite")}},
                VAD_MODELS={"silero_vad": {"model_path": p("silero_vad.onnx")}},
                MODELS={"hey_jarvis": {"model_path": p("hey_jarvis_v0.1.tflite")}})

    def download_models(names):
        calls.append(names)
        for n in ("mel.onnx", "silero_vad.onnx", "hey_jarvis_v0.1.onnx"):
            (tmp_path / n).write_bytes(b"x")

    fake_module(monkeypatch, "openwakeword.utils", download_models=download_models)
    models.wakeword_models()                       # the listener: shared models only, never "all models"
    assert calls == [["-shared-only-"]]
    models.wakeword_models("hey_jarvis")           # all present now: no download
    assert calls == [["-shared-only-"]]


def test_kokoro_downloads_missing_files_only(dirs, monkeypatch):
    got = []

    def fetch(url, path):
        got.append(url.rsplit("/", 1)[1])
        path.write_bytes(b"x")

    monkeypatch.setattr(models, "_fetch", fetch)
    (dirs / "kokoro").mkdir()
    (dirs / "kokoro" / "voices-v1.0.bin").write_bytes(b"x")
    model, voices = models.kokoro_files()
    assert model.exists() and voices.exists() and got == ["kokoro-v1.0.onnx"]
    models.kokoro_files()
    assert got == ["kokoro-v1.0.onnx"]
