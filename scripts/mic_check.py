"""Record a few seconds from each candidate mic and report levels + speech detection.

Run: uv run python scripts/mic_check.py [seconds] [device-name-part ...]
"""

import sys

import numpy as np
import sounddevice as sd
from openwakeword.vad import VAD

from jarvis.voice.stt import find_device

secs = float(sys.argv[1]) if len(sys.argv) > 1 else 3
names = sys.argv[2:] or ["USB Condenser", "BRIO"]
vad = VAD()
for name in names:
    idx = find_device(name, "input")
    d = sd.query_devices(idx)
    host = sd.query_hostapis(d["hostapi"])["name"]
    try:
        a = sd.rec(int(secs * 16000), samplerate=16000, channels=1, dtype="int16", device=idx)
        sd.wait()
    except Exception as e:
        print(f"{name}: ERROR {e}")
        continue
    a = a[:, 0]
    vad.reset_states()
    probs = [vad.predict(a[i:i + 1280], frame_size=640) for i in range(0, len(a) - 1280, 1280)]
    f = a.astype(np.float32)
    print(f"{name}: device {idx} [{d['name']}] ({host}) rms={np.sqrt((f**2).mean()):.0f} "
          f"peak={np.abs(f).max():.0f} speech_frames={sum(p > 0.5 for p in probs)}/{len(probs)} "
          f"max_speech_prob={max(probs):.2f}")
