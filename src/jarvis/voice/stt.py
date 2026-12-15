"""Microphone capture, voice-activity endpointing, wake word, and Whisper STT."""

from __future__ import annotations

import logging
import queue
import threading
import time

import numpy as np
import sounddevice as sd

from ..platforms.common import Unsupported

log = logging.getLogger(__name__)

SAMPLE_RATE = 16000
BLOCK = 1280  # 80 ms; the frame size openWakeWord expects


def find_device(name_part: str | None, kind: str) -> int | None:
    """Pick an audio device by (partial) name; None = Windows default."""
    if not name_part:
        return None
    for idx, dev in enumerate(sd.query_devices()):
        channels = dev["max_input_channels"] if kind == "input" else dev["max_output_channels"]
        if channels > 0 and name_part.lower() in dev["name"].lower():
            return idx
    log.warning("No %s device matching %r; using the default.", kind, name_part)
    return None


class Microphone:
    """Continuous 16 kHz mono capture into a queue of 80 ms int16 frames."""

    def __init__(self, device: int | None = None):
        self.q: queue.Queue[np.ndarray] = queue.Queue()
        self.stream = sd.InputStream(
            samplerate=SAMPLE_RATE, channels=1, dtype="int16", blocksize=BLOCK,
            device=device, callback=self._cb,
        )
        self.paused = False
        self.level = 0.0  # smoothed RMS (0..1) for visualizers
        self.taps: list = []   # fn(frame): every frame, even while paused (meeting notes)

    def _cb(self, indata, frames, t, status):
        if status:
            log.debug("mic status: %s", status)
        x = indata[:, 0]
        rms = float(np.sqrt(np.mean((x.astype(np.float32) / 32768.0) ** 2)))
        self.level = max(rms, self.level * 0.7)
        for tap in list(self.taps):
            try:
                tap(x)
            except Exception:
                log.exception("mic tap failed")
        if not self.paused:
            self.q.put(x.copy())

    def start(self):
        self.stream.start()

    def close(self):
        self.stream.stop()
        self.stream.close()

    def flush(self):
        while not self.q.empty():
            try:
                self.q.get_nowait()
            except queue.Empty:
                break

    def read(self, timeout: float = 1.0) -> np.ndarray | None:
        try:
            return self.q.get(timeout=timeout)
        except queue.Empty:
            return None


class Listener:
    """Records one utterance, ending when the speaker goes quiet (Silero VAD)."""

    def __init__(self, mic: Microphone, silence_seconds: float = 0.8,
                 max_seconds: float = 20.0, start_timeout: float = 6.0, vad_threshold: float = 0.5):
        try:
            from openwakeword.vad import VAD
        except ImportError as e:
            raise Unsupported("the voice loop needs openwakeword (uv sync --extra wake); on Linux "
                              "Python >= 3.12 its tflite-runtime has no wheels") from e

        from .models import wakeword_models

        wakeword_models()                    # Silero VAD ships separately: downloaded the first time
        self.mic = mic
        self.vad = VAD()
        self.silence_frames = int(silence_seconds * SAMPLE_RATE / BLOCK)
        self.max_frames = int(max_seconds * SAMPLE_RATE / BLOCK)
        self.start_frames = int(start_timeout * SAMPLE_RATE / BLOCK)
        self.threshold = vad_threshold
        self.cancel = threading.Event()     # set by "stop": give up on the utterance being recorded

    def record(self, preroll: list[np.ndarray] | None = None) -> np.ndarray | None:
        """Return int16 audio of one utterance, or None if nobody spoke."""
        self.vad.reset_states()
        self.cancel.clear()
        frames: list[np.ndarray] = list(preroll or [])
        ring: list[np.ndarray] = []  # audio just before speech starts
        started = False
        quiet = 0
        waited = 0
        while True:
            f = self.mic.read(timeout=2.0)
            if f is None or self.cancel.is_set():
                return None
            speech = self.vad.predict(f, frame_size=640) >= self.threshold
            if not started:
                ring = (ring + [f])[-4:]
                waited += 1
                if speech:
                    started = True
                    frames.extend(ring)
                elif waited >= self.start_frames:
                    return None
                continue
            frames.append(f)
            quiet = 0 if speech else quiet + 1
            if quiet >= self.silence_frames or len(frames) >= self.max_frames:
                break
        return np.concatenate(frames)


class WakeWord:
    def __init__(self, model_name: str = "hey_jarvis", threshold: float = 0.5):
        try:
            import openwakeword.model as oww
        except ImportError as e:
            raise Unsupported("the wake word needs openwakeword (uv sync --extra wake); on Linux "
                              "Python >= 3.12 its tflite-runtime has no wheels") from e

        from .models import MODELS, wakeword_models

        wakeword_models(model_name)          # downloaded the first time (custom models: only the shared ones)
        if model_name.lower().endswith((".onnx", ".tflite")):   # a custom wake word (docs/wake-word.md)
            from pathlib import Path

            path = Path(model_name)
            if not path.is_absolute():
                path = MODELS.parent / path                    # relative to the Jarvis folder
            path = path.with_suffix(".onnx")
            if not path.exists():
                raise FileNotFoundError(f"Custom wake-word model not found: {path} (see docs/wake-word.md)")
            model_name = str(path)
        self.model = oww.Model(wakeword_models=[model_name], inference_framework="onnx")
        self.name = model_name
        self.threshold = threshold

    def wait(self, mic: Microphone, should_stop=lambda: False) -> bool:
        """Block until the wake word is heard. Returns False if stopped."""
        self.model.reset()
        while not should_stop():
            f = mic.read(timeout=0.5)
            if f is None:
                continue
            scores = self.model.predict(f)
            if max(scores.values()) >= self.threshold:
                self.model.reset()
                return True
        return False


# What Whisper "hears" in silence or noise: treated as nothing said.
HALLUCINATIONS = {
    "", "you", "thank you", "thanks for watching", "bye", "okay", "so", "uh", "um",
}


def is_hallucination(text: str) -> bool:
    return text.lower().strip(" .!?,") in HALLUCINATIONS


def make_corrector(corrections: dict | None):
    """A function applying {"heard": "meant"} fix-ups to a transcript (whole words, any case)."""
    import re

    pairs = [(re.compile(r"(?<![\w'])" + re.escape(str(k)) + r"(?![\w'])", re.I), str(v))
             for k, v in sorted((corrections or {}).items(), key=lambda kv: -len(str(kv[0]))) if str(k).strip()]

    def fix(text: str) -> str:
        for rx, repl in pairs:
            text = rx.sub(repl, text)
        return text
    return fix


class Transcriber:
    def __init__(self, model: str = "small.en", device: str = "cpu", compute_type: str = "int8",
                 vocabulary: list | None = None, corrections: dict | None = None):
        from faster_whisper import WhisperModel

        self._lock = threading.Lock()       # the desk and the phone (remote API) share one model
        # names Whisper should expect, given to it as "hotwords" (a hint, not a forced output)
        words = [str(w).strip() for w in (vocabulary or []) if str(w).strip()]
        self.hotwords = ", ".join(words) or None
        self.correct = make_corrector(corrections)
        from .models import whisper_model

        path = whisper_model(model)         # downloaded into models/whisper the first time
        t = time.perf_counter()
        self.model = WhisperModel(path, device=device, compute_type=compute_type, cpu_threads=8)
        log.info("Whisper %s loaded on %s in %.1fs", model, device, time.perf_counter() - t)
        # warm-up so the first real request isn't slow
        self.model.transcribe(np.zeros(16000, np.float32), language="en", beam_size=1)

    def transcribe(self, audio_int16: np.ndarray, sample_rate: int = SAMPLE_RATE, vad: bool = False) -> str:
        """vad=True: let Whisper's own voice detector skip silence/noise (for clips not already
        trimmed by the Listener, e.g. recorded by the phone in a car)."""
        audio = audio_int16.astype(np.float32) / 32768.0
        if sample_rate != SAMPLE_RATE:
            # simple linear resample (only used for tests with other rates)
            n = int(len(audio) * SAMPLE_RATE / sample_rate)
            audio = np.interp(np.linspace(0, len(audio), n, endpoint=False), np.arange(len(audio)), audio)
            audio = audio.astype(np.float32)
        # Desk clips: no vad_filter, the Listener already trimmed them with Silero VAD.
        with self._lock:
            segments, _info = self.model.transcribe(
                audio, language="en", beam_size=1, vad_filter=vad, condition_on_previous_text=False,
                hotwords=getattr(self, "hotwords", None),
            )
            text = " ".join(s.text.strip() for s in segments).strip()
        return getattr(self, "correct", lambda t: t)(text)
