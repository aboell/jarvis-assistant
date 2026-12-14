"""Render the same sentence with several local voices for comparison.

Run: .venv\\Scripts\\python.exe scripts\\voice_samples.py   -> voice-samples\\*.wav
"""

import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "voice-samples"
OUT.mkdir(exist_ok=True)
TEXT = ("Good evening. It's forty-two degrees and overcast in Springfield. "
        "Tomorrow you have a windshield appointment at noon, then the CoSN project call at one.")


def save(name: str, audio: np.ndarray, sr: int, secs: float):
    if audio.dtype != np.int16:
        audio = (np.clip(audio, -1, 1) * 32767).astype(np.int16)
    with wave.open(str(OUT / f"{name}.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(audio.tobytes())
    print(f"{name:40s} {len(audio)/sr:5.1f}s audio, rendered in {secs:.2f}s")


# --- Piper (the optional extra: uv sync --extra piper) ---
try:
    from piper import PiperVoice, SynthesisConfig  # noqa: E402
except ImportError:
    print("Piper isn't installed (uv sync --extra piper); Kokoro voices only.")
else:
    from jarvis.voice.models import piper_voice  # noqa: E402

    for voice, scale in [("en_GB-alan-medium", 1.0), ("en_GB-alan-medium", 0.85),
                         ("en_GB-northern_english_male-medium", 0.9), ("en_US-ryan-high", 0.9)]:
        v = PiperVoice.load(piper_voice(voice))
        t = time.perf_counter()
        audio = np.concatenate([c.audio_int16_array
                                for c in v.synthesize(TEXT, SynthesisConfig(length_scale=scale))])
        save(f"piper_{voice}_speed{scale}", audio, v.config.sample_rate, time.perf_counter() - t)

# --- Kokoro ---
from kokoro_onnx import Kokoro  # noqa: E402

k = Kokoro(str(ROOT / "models" / "kokoro" / "kokoro-v1.0.onnx"), str(ROOT / "models" / "kokoro" / "voices-v1.0.bin"))
for voice, lang in [("bm_george", "en-gb"), ("bm_lewis", "en-gb"), ("bm_daniel", "en-gb"),
                    ("bm_fable", "en-gb"), ("am_michael", "en-us"), ("am_adam", "en-us")]:
    t = time.perf_counter()
    audio, sr = k.create(TEXT, voice=voice, speed=1.05, lang=lang)
    save(f"kokoro_{voice}", audio, sr, time.perf_counter() - t)
print("Samples in", OUT)
