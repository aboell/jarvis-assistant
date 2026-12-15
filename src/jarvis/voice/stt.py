"""Microphone capture, voice-activity endpointing, wake word, and Whisper STT."""

from __future__ import annotations

import logging
import queue
import threading
import time

import numpy as np
import sounddevice as sd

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
        from openwakeword.vad import VAD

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
        import openwakeword.model as oww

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


def pick_language(probs: dict[str, float], languages: list[str], min_other: float = 0.35) -> str:
    """The listed language Whisper thinks most likely. Another one than the main (first) language needs at
    least `min_other` probability: short or mumbled requests stay in the main language."""
    best = max(languages, key=lambda c: probs.get(c, 0.0))
    if best != languages[0] and probs.get(best, 0.0) < min_other:
        return languages[0]
    return best


class Transcriber:
    def __init__(self, model: str = "small.en", device: str = "cpu", compute_type: str = "int8",
                 vocabulary: list | None = None, corrections: dict | None = None,
                 languages: list[str] | None = None):
        from faster_whisper import WhisperModel

        # the languages to expect, the main one first; with more than one, each request's is detected
        self.languages = [str(c).lower() for c in (languages or ["en"])] or ["en"]
        self.last_language = self.languages[0]
        if self.languages != ["en"] and model.endswith(".en"):
            log.warning("Whisper %s is English only; using %s to hear %s", model, model[:-3], self.languages)
            model = model[:-3]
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
        self.model.transcribe(np.zeros(16000, np.float32), language=self.languages[0], beam_size=1)

    def transcribe(self, audio_int16: np.ndarray, sample_rate: int = SAMPLE_RATE, vad: bool = False,
                   language: str | None = None) -> str:
        """vad=True: let Whisper's own voice detector skip silence/noise (for clips not already
        trimmed by the Listener, e.g. recorded by the phone in a car). `language`: hear it in this language
        (the HUD's language switch) instead of detecting it."""
        audio = audio_int16.astype(np.float32) / 32768.0
        if sample_rate != SAMPLE_RATE:
            # simple linear resample (only used for tests with other rates)
            n = int(len(audio) * SAMPLE_RATE / sample_rate)
            audio = np.interp(np.linspace(0, len(audio), n, endpoint=False), np.arange(len(audio)), audio)
            audio = audio.astype(np.float32)
        # Desk clips: no vad_filter, the Listener already trimmed them with Silero VAD.
        langs = getattr(self, "languages", ["en"])
        opts = dict(beam_size=1, vad_filter=vad, condition_on_previous_text=False,
                    hotwords=getattr(self, "hotwords", None))
        with self._lock:
            if language or len(langs) == 1:
                lang = language or langs[0]
                segments, _info = self.model.transcribe(audio, language=lang, **opts)
            else:
                # detect: the transcript is only decoded (segments are lazy) in a listed language
                segments, info = self.model.transcribe(audio, language=None, **opts)
                lang = pick_language(dict(info.all_language_probs or []), langs)
                if lang != info.language:
                    segments, _info = self.model.transcribe(audio, language=lang, **opts)
            text = " ".join(s.text.strip() for s in segments).strip()
            self.last_language = lang
        return getattr(self, "correct", lambda t: t)(text)


# ---- Cohere Transcribe 2.0 Nano (optional: `stt_engine = "cohere"`) --------------------------------------
# 450M parameters, Apache-2.0, 14 languages. On a desktop CPU about as fast as Whisper base.en (~0.5 s a
# request) and more accurate, especially in other languages and with noise; uses ~1.8 GB of RAM and needs
# PyTorch + transformers (`uv sync --extra cohere`). The model (~900 MB) downloads into models/cohere the
# first time.
COHERE_REPO = "CohereLabs/cohere-transcribe-2.0-nano"


def cohere_installed() -> bool:
    import importlib.util

    return all(importlib.util.find_spec(m) for m in ("torch", "transformers"))


def cohere_ready() -> bool:
    """Installed (the model itself downloads on first use)."""
    return cohere_installed()


def cohere_model() -> str:
    """The local folder holding the Cohere model, downloading it the first time."""
    from .models import MODELS

    folder = MODELS / "cohere" / COHERE_REPO.split("/")[-1]
    if (folder / "config.json").exists():
        return str(folder)
    from huggingface_hub import snapshot_download

    log.warning("downloading the Cohere speech-to-text model (first run only, ~900 MB)")
    folder.mkdir(parents=True, exist_ok=True)
    return snapshot_download(COHERE_REPO, local_dir=str(folder))


class CohereTranscriber:
    """The same interface as Transcriber (transcribe, last_language, languages, correct, _lock), on Cohere.

    The language: the model's prompt has a language slot; with none given it hears whatever is spoken but
    doesn't say which. The decoder's prediction for that slot (one extra decoder step, on the same encoder
    pass) gives each language's probability, so pick_language works as with Whisper, and the transcript is
    then decoded in the chosen language. Meeting notes need Whisper's timestamps: `model` loads Whisper
    on first use."""

    def __init__(self, whisper_model: str = "base.en", device: str = "cpu", compute_type: str = "int8",
                 vocabulary: list | None = None, corrections: dict | None = None,
                 languages: list[str] | None = None):
        import torch
        from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor
        from transformers.utils import logging as hf_logging

        hf_logging.disable_progress_bar()          # no "Loading weights" bar in the console
        self.languages = [str(c).lower() for c in (languages or ["en"])] or ["en"]
        self.last_language = self.languages[0]
        self._lock = threading.Lock()
        self.hotwords = None             # Cohere takes no vocabulary hints; corrections still apply
        self.correct = make_corrector(corrections)
        self._whisper_args = (whisper_model, device, compute_type, vocabulary, corrections)
        self._whisper = None
        self._torch = torch
        torch.set_num_threads(8)
        t = time.perf_counter()
        path = cohere_model()                   # downloaded into models/cohere the first time
        self.processor = AutoProcessor.from_pretrained(path)
        net = AutoModelForSpeechSeq2Seq.from_pretrained(path, dtype=torch.float32)
        self.device = "cuda" if device == "cuda" and torch.cuda.is_available() else "cpu"
        self.net = net.to(self.device).eval()
        tok = self.processor.tokenizer
        self._lang_ids = {}
        for code in ("en", "fr", "de", "it", "es", "pt", "el", "nl", "pl", "zh", "ja", "ko", "vi", "ar"):
            i = tok.convert_tokens_to_ids(f"<|{code}|>")
            if isinstance(i, int) and i != tok.unk_token_id:
                self._lang_ids[code] = i
        log.info("Cohere Transcribe loaded on %s in %.1fs", self.device, time.perf_counter() - t)
        self._run(np.zeros(SAMPLE_RATE, np.float32), self.languages[0])        # warm-up

    @property
    def model(self):
        """A Whisper model, for meeting notes (they need segment timestamps). Loaded on first use."""
        if self._whisper is None:
            m, device, ct, _voc, _cor = self._whisper_args
            from faster_whisper import WhisperModel

            from .models import whisper_model

            self._whisper = WhisperModel(whisper_model(m), device=device, compute_type=ct, cpu_threads=8)
        return self._whisper

    def language_probs(self, inputs, enc) -> dict[str, float]:
        """Each language's probability for the prompt's language slot."""
        torch = self._torch
        ids = list(self._lang_ids.values())
        out = self.net(encoder_outputs=enc, attention_mask=inputs.get("attention_mask"),
                       decoder_input_ids=inputs["decoder_input_ids"][:, :-1])
        p = torch.softmax(out.logits[:, -1, ids], -1).mean(0)
        return dict(zip(self._lang_ids, (float(x) for x in p)))

    def _run(self, audio: np.ndarray, language: str | None) -> tuple[str, str]:
        torch = self._torch
        inputs = self.processor.apply_transcription_request(audio, language=None)
        inputs = inputs.to(self.device, dtype=self.net.dtype)
        with torch.inference_mode():
            enc = self.net.get_encoder()(input_features=inputs["input_features"],
                                         attention_mask=inputs.get("attention_mask"))
            lang = language
            if not lang:
                langs = [c for c in self.languages if c in self._lang_ids] or [self.languages[0]]
                lang = langs[0] if len(langs) == 1 else pick_language(self.language_probs(inputs, enc), langs)
            dec = inputs["decoder_input_ids"].clone()
            if lang in self._lang_ids:
                dec[:, -1] = self._lang_ids[lang]          # decode in that language
            out = self.net.generate(input_features=inputs["input_features"],
                                    attention_mask=inputs.get("attention_mask"),
                                    decoder_input_ids=dec, encoder_outputs=enc)
        text = self.processor.decode(out, skip_special_tokens=True,
                                     audio_chunk_index=inputs.get("audio_chunk_index"))
        if isinstance(text, list):
            text = " ".join(t.strip() for t in text)
        return text.strip(), lang

    def transcribe(self, audio_int16: np.ndarray, sample_rate: int = SAMPLE_RATE, vad: bool = False,
                   language: str | None = None) -> str:
        audio = audio_int16.astype(np.float32) / 32768.0
        if sample_rate != SAMPLE_RATE:
            n = int(len(audio) * SAMPLE_RATE / sample_rate)
            audio = np.interp(np.linspace(0, len(audio), n, endpoint=False), np.arange(len(audio)),
                              audio).astype(np.float32)
        if vad:
            # phone/car clips aren't trimmed by the Listener: keep only the speech (Silero, as Whisper does)
            from faster_whisper.vad import collect_chunks, get_speech_timestamps

            ts = get_speech_timestamps(audio)
            if not ts:
                self.last_language = language or self.languages[0]
                return ""
            chunks = collect_chunks(audio, ts)
            if isinstance(chunks, tuple):          # faster-whisper >= 1.1: (audio pieces, their metadata)
                chunks = chunks[0]
            audio = np.concatenate(chunks) if isinstance(chunks, list) else chunks
        with self._lock:
            text, lang = self._run(audio, language or (self.languages[0] if len(self.languages) == 1 else None))
            self.last_language = lang
        return self.correct(text)


def make_transcriber(v, languages: list[str] | None = None):
    """The speech recognizer the [voice] settings ask for: Cohere (stt_engine = "cohere") when it's
    installed and downloaded, otherwise Whisper."""
    args = (v.stt_model, v.stt_device, v.stt_compute_type, v.vocabulary, v.corrections)
    if str(getattr(v, "stt_engine", "whisper") or "whisper").lower() == "cohere":
        if not cohere_installed():
            log.warning("stt_engine is cohere, but PyTorch/transformers aren't installed "
                        "(uv sync --extra cohere); using Whisper")
        else:
            try:
                return CohereTranscriber(*args, languages=languages)
            except Exception:
                log.exception("Cohere Transcribe failed to load; using Whisper")
    return Transcriber(*args, languages=languages)
