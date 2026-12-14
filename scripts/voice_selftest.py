"""Offline voice pipeline test (no mic/speakers): the voice -> wake word -> Whisper -> agent.

Run: uv run python scripts/voice_selftest.py
"""

import time

import numpy as np

from jarvis.config import load_config
from jarvis.voice.stt import Transcriber, WakeWord
from jarvis.voice.tts import Speaker, clean_for_speech


def to16k(audio: np.ndarray, sr: int) -> np.ndarray:
    n = int(len(audio) * 16000 / sr)
    return np.interp(np.linspace(0, len(audio), n, endpoint=False), np.arange(len(audio)), audio).astype(np.int16)


cfg = load_config()
t = time.perf_counter()
spk = Speaker(cfg.voice.tts_voice, engine=cfg.voice.tts_engine)
print(f"Voice loaded {time.perf_counter() - t:.1f}s (sample rate {spk.sample_rate})")

t = time.perf_counter()
stt = Transcriber(cfg.voice.stt_model, cfg.voice.stt_device, cfg.voice.stt_compute_type)
print(f"Whisper loaded {time.perf_counter() - t:.1f}s")

# --- wake word on synthetic speech ---
ww = WakeWord(cfg.voice.wake_word, cfg.voice.wake_threshold)
for phrase in ["Hey Jarvis", "Hey there, how are you"]:
    audio = to16k(spk.synthesize(phrase), spk.sample_rate)
    audio = np.concatenate([np.zeros(16000, np.int16), audio, np.zeros(16000, np.int16)])
    best = 0.0
    ww.model.reset()
    for i in range(0, len(audio) - 1280, 1280):
        best = max(best, max(ww.model.predict(audio[i:i + 1280]).values()))
    print(f"wake score for {phrase!r}: {best:.2f}")

# --- TTS -> STT round trip ---
for phrase in ["What's the weather like in Chicago tomorrow?",
               "Remind me in twenty minutes to check the oven."]:
    t = time.perf_counter()
    raw = spk.synthesize(phrase)
    tts_s = time.perf_counter() - t
    t = time.perf_counter()
    text = stt.transcribe(raw, spk.sample_rate)
    stt_s = time.perf_counter() - t
    print(f"TTS {tts_s:.2f}s for {len(raw)/spk.sample_rate:.1f}s audio | STT {stt_s:.2f}s -> {text!r}")

print("clean_for_speech:", clean_for_speech("**Today:** 44°F, see [link](https://x.y) - `ok`"))
