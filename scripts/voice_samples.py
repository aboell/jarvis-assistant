"""Render the same lines with several local voices for comparison, and time them.

Run: .venv\\Scripts\\python.exe scripts\\voice_samples.py   -> voice-samples\\*.wav
Phonon and Piper are optional extras (uv sync --extra phonon / --extra piper); each is skipped when
it isn't installed. The text goes through the same clean-up Jarvis does before speaking.
"""

import time
import wave
from pathlib import Path

import numpy as np

from jarvis.voice.tts import clean_for_speech

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "voice-samples"
OUT.mkdir(exist_ok=True)
TEXT = clean_for_speech(
    "Good evening. It's 42°F and overcast in Springfield. "
    "Tomorrow you have a windshield appointment at 12:30 PM, then the CoSN project call at 1. "
    "The shop's number is (217) 555-0142, and the estimate was $1,284.50.")


def save(name: str, audio: np.ndarray, sr: int, secs: float, first: float | None = None):
    if audio.dtype != np.int16:
        audio = (np.clip(audio, -1, 1) * 32767).astype(np.int16)
    with wave.open(str(OUT / f"{name}.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(audio.tobytes())
    dur = len(audio) / sr
    extra = f", first sound after {first:.2f}s" if first is not None else ""
    print(f"{name:40s} {dur:5.1f}s audio, rendered in {secs:5.2f}s (x{dur / secs:4.1f} real time{extra})")


# --- Phonon (the optional extra: uv sync --extra phonon) ---
try:
    import ptts  # noqa: E402
except ImportError:
    print("Phonon isn't installed (uv sync --extra phonon); skipping it.")
else:
    t = time.perf_counter()
    tts = ptts.TTS(lang="en", quant="q8")                    # downloads the model the first time
    print(f"Phonon loaded in {time.perf_counter() - t:.1f}s ({tts.quant}, {tts.device})")
    # the British men in the catalog, and Easton (the American voice in Phonon's own example)
    for voice in ["Edwin", "Hugh", "Alfie", "Spencer", "Toby", "Teddy", "Easton"]:
        tts.synth("Warming up.", voice=voice)                # loads the voice, so the timing is the speech
        t = time.perf_counter()
        first, chunks = None, []
        with tts.stream(TEXT, voice=voice) as s:
            for pcm in s:
                if first is None:
                    first = time.perf_counter() - t
                chunks.append(np.asarray(pcm, np.float32))
        save(f"phonon_{voice}", np.concatenate(chunks), tts.sample_rate, time.perf_counter() - t, first)

# --- Piper (the optional extra: uv sync --extra piper) ---
try:
    from piper import PiperVoice, SynthesisConfig  # noqa: E402
except ImportError:
    print("Piper isn't installed (uv sync --extra piper); skipping it.")
else:
    from jarvis.voice.models import piper_voice  # noqa: E402

    for voice, scale in [("en_GB-alan-medium", 1.0), ("en_GB-alan-medium", 0.85),
                         ("en_GB-northern_english_male-medium", 0.9), ("en_US-ryan-high", 0.9)]:
        v = PiperVoice.load(piper_voice(voice))
        t = time.perf_counter()
        audio = np.concatenate([c.audio_int16_array
                                for c in v.synthesize(TEXT, SynthesisConfig(length_scale=scale))])
        save(f"piper_{voice}_speed{scale}", audio, v.config.sample_rate, time.perf_counter() - t)

# --- Kokoro (the default) ---
from kokoro_onnx import Kokoro  # noqa: E402

from jarvis.voice.models import kokoro_files  # noqa: E402

model, voices = kokoro_files()
k = Kokoro(str(model), str(voices))
k.create("Warming up.", voice="bm_george", lang="en-gb")
for voice, lang in [("bm_george", "en-gb"), ("bm_lewis", "en-gb"), ("bm_daniel", "en-gb"),
                    ("bm_fable", "en-gb"), ("am_michael", "en-us"), ("am_adam", "en-us")]:
    t = time.perf_counter()
    audio, sr = k.create(TEXT, voice=voice, speed=1.05, lang=lang)
    save(f"kokoro_{voice}", audio, sr, time.perf_counter() - t)
print("Text:", TEXT)
print("Samples in", OUT)
