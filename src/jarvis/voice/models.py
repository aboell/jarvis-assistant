"""Voice models: downloaded into models/ the first time they're needed, then used offline.

* Speech-to-text (faster-whisper): models/whisper/<model>/, from Hugging Face.
* Piper voices: models/piper/<voice>.onnx (+ .onnx.json), from Hugging Face.
* Kokoro: models/kokoro/kokoro-v1.0.onnx and voices-v1.0.bin, from the kokoro-onnx releases on GitHub.
* The wake word (openWakeWord) downloads its own small models (voice/stt.py).

Once a model is on disk it is loaded from there with no network check, so Jarvis starts offline.
"""

from __future__ import annotations

import logging
import os
import urllib.request
from pathlib import Path

from ..config import PROJECT_ROOT

log = logging.getLogger(__name__)

MODELS = PROJECT_ROOT / "models"
WHISPER_DIR = MODELS / "whisper"
PIPER_DIR = MODELS / "piper"
KOKORO_DIR = MODELS / "kokoro"
KOKORO_URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
KOKORO_FILES = ("kokoro-v1.0.onnx", "voices-v1.0.bin")


def whisper_model(name: str) -> str:
    """A local folder holding the faster-whisper model `name`, downloading it the first time.
    A path (a folder you downloaded yourself) is used as it is."""
    if os.path.isdir(name):
        return name
    folder = WHISPER_DIR / name.replace("/", "--")
    if (folder / "model.bin").exists():
        return str(folder)
    from faster_whisper.utils import download_model

    log.warning("downloading the speech-to-text model %r (first run only)", name)
    folder.mkdir(parents=True, exist_ok=True)
    return download_model(name, output_dir=str(folder))


def piper_voice(voice: str) -> Path:
    """models/piper/<voice>.onnx, downloading the voice the first time."""
    model = PIPER_DIR / f"{voice}.onnx"
    if model.exists() and model.with_suffix(".onnx.json").exists():
        return model
    from piper.download_voices import download_voice

    log.warning("downloading the Piper voice %r (first run only)", voice)
    PIPER_DIR.mkdir(parents=True, exist_ok=True)
    try:
        download_voice(voice, PIPER_DIR)
    except ValueError as e:
        raise FileNotFoundError(f"Piper voice {voice!r} isn't a voice name ({e}). Voices: "
                                "https://huggingface.co/rhasspy/piper-voices") from e
    return model


def kokoro_files() -> tuple[Path, Path]:
    """models/kokoro/(kokoro-v1.0.onnx, voices-v1.0.bin), downloading them the first time."""
    KOKORO_DIR.mkdir(parents=True, exist_ok=True)
    for name in KOKORO_FILES:
        path = KOKORO_DIR / name
        if not path.exists():
            log.warning("downloading the Kokoro voice file %s (first run only)", name)
            _fetch(KOKORO_URL + name, path)
    return KOKORO_DIR / KOKORO_FILES[0], KOKORO_DIR / KOKORO_FILES[1]


def _fetch(url: str, path: Path) -> None:
    part = path.with_suffix(path.suffix + ".part")
    with urllib.request.urlopen(url, timeout=60) as r, open(part, "wb") as f:
        while chunk := r.read(1 << 20):
            f.write(chunk)
    part.replace(path)
