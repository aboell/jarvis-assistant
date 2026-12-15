"""Text-to-speech, fully local: Kokoro (natural, the default), Phonon (an optional extra being tried) or
Piper (fast; an optional GPL extra).

Speech is synthesized sentence by sentence in a background thread while the
previous sentence plays, so long replies start quickly and flow without gaps.
"""

from __future__ import annotations

import logging
import queue
import re
import threading

import numpy as np
import sounddevice as sd

from .. import pronounce

log = logging.getLogger(__name__)


_STAGE = (r"chuckles?|laughs?|sighs?|smirks?|grins?|winks?|coughs?|shrugs?|pauses?|clears throat|"
          r"ahem|rolls eyes|raises an? eyebrow|dramatic pause|sarcastically|deadpan")


_DIGIT = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine")
# US phone numbers: (402) 555-1234, 402-555-1234, 402.555.1234, 402 555 1234, +1 / 1 in front, a bare
# 10-digit number, or a local 555-1234. Not part of a longer number, a decimal, a price or a time.
_PHONE = re.compile(
    r"(?<![\w$.,:/-])"
    r"(?:(?P<one>\+?1)[\s.-]?)?"
    r"(?:\((?P<a1>\d{3})\)\s?|(?P<a2>\d{3})[\s.-])(?P<p>\d{3})[\s.-](?P<l>\d{4})"
    r"(?![\w$/-]|[.,:]\d)"
    r"|(?<![\w$.,:/-])(?P<one2>\+?1)?(?P<bare>\d{10})(?![\w$/-]|[.,:]\d)"
    r"|(?<![\w$.,:/(+-])(?P<lp>\d{3})-(?P<ll>\d{4})(?![\w$/-]|[.,:]\d)")


def _digits(s: str, words=_DIGIT) -> str:
    return " ".join(words[int(c)] for c in s)


def speak_phone_numbers(text: str, digits=_DIGIT) -> str:
    """Phone numbers digit by digit, with a pause between the groups ("402" is "four zero two", not "four
    hundred two"): "(402) 555-1234" -> "four zero two, five five five, one two three four". `digits`: the
    words for zero..nine in the language being spoken."""
    def _digits(s: str) -> str:
        return " ".join(digits[int(c)] for c in s)

    def say(m: re.Match) -> str:
        if m.group("bare"):
            b = m.group("bare")
            groups = [b[:3], b[3:6], b[6:]]
            one = m.group("one2")
        elif m.group("lp"):
            groups, one = [m.group("lp"), m.group("ll")], None
        else:
            groups = [m.group("a1") or m.group("a2"), m.group("p"), m.group("l")]
            one = m.group("one")
        return (digits[1] + ", " if one else "") + ", ".join(_digits(g) for g in groups)
    return _PHONE.sub(say, text)


def clean_for_speech(text: str, lang=None) -> str:
    """Strip Markdown and other things that sound bad when read aloud. `lang`: the languages.Language being
    spoken (English when None), for its digits, degrees and its own extra rules."""
    if lang is None:
        from ..languages import get

        lang = get("en")
    t = re.sub(r"</?tool_call>.*", " ", text, flags=re.S)
    t = re.sub(r"```.*?```", " ", t, flags=re.S)
    t = re.sub(r"`([^`]*)`", r"\1", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)          # [label](url) -> label
    t = re.sub(r"https?://\S+", "", t)
    # stage directions like *chuckles* or (sighs) aren't meant to be read out
    t = re.sub(r"(?<!\*)\*(?:" + _STAGE + r")[^*\n]{0,30}\*(?!\*)", " ", t, flags=re.I)
    t = re.sub(r"\((?:" + _STAGE + r")[^)\n]{0,30}\)", " ", t, flags=re.I)
    t = re.sub(r"[*_#>|~]+", "", t)
    t = re.sub(r"^\s*[-•]\s+", "", t, flags=re.M)
    if lang.clean:
        t = lang.clean(t)                  # the language's own (English: "ETA" letter by letter)
    t = speak_phone_numbers(t, lang.digits)   # "402" in a phone number is "four zero two", not "four hundred two"
    t = pronounce.apply(t)                 # the user's own ("Siobhan is pronounced Shivawn"), from memory notes
    f, c, bare = lang.degrees
    t = t.replace("°F", f).replace("°C", c).replace("°", bare)
    t = re.sub(r"\s+", " ", t)
    return t.strip()


def tighten(audio: np.ndarray, sr: int, pause_ratio: float = 0.5,
            lead_ms: float = 15, trail_ms: float = 40, min_pause_ms: float = 35) -> np.ndarray:
    """Shorten silences in synthesized speech.

    * leading / trailing silence is cut to lead_ms / trail_ms (the stream adds its
      own short gap between sentences), so a sentence split into pieces joins
      like one sentence instead of pausing ~280 ms at the split;
    * pauses inside the clip (commas) of min_pause_ms or more are scaled by
      pause_ratio (0.5 = half as long), cutting from their middle.
    """
    if len(audio) == 0:
        return audio
    x = np.abs(audio.astype(np.float32) / 32768.0)
    win = max(1, int(sr * 0.01))
    env = np.convolve(x, np.ones(win, np.float32) / win, mode="same")
    quiet = env < 0.01
    # boundaries of quiet runs
    edges = np.flatnonzero(np.diff(np.concatenate(([0], quiet.view(np.int8), [0]))))
    runs = list(zip(edges[0::2], edges[1::2]))
    keep, pos, n = [], 0, len(audio)
    for a, b in runs:
        length = b - a
        if a == 0:
            target = int(sr * lead_ms / 1000)
        elif b == n:
            target = int(sr * trail_ms / 1000)
        elif length >= sr * min_pause_ms / 1000:
            target = int(length * pause_ratio)
        else:
            continue
        if target >= length:
            continue
        if a == 0:                     # leading: keep the last `target` samples before speech
            cut_from, cut_to = 0, length - target
        elif b == n:                   # trailing: keep the first `target` samples after speech
            cut_from, cut_to = a + target, n
        else:                          # inside: remove the middle, keep both soft edges
            cut_from = a + target // 2
            cut_to = cut_from + (length - target)
        keep.append(audio[pos:cut_from])
        pos = cut_to
    keep.append(audio[pos:])
    return np.concatenate(keep)


def split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?;:])\s+(?=[A-Z0-9\"'(])", text)
    return [p.strip() for p in parts if p.strip()]


KOKORO_FALLBACK = "bm_george"   # used when the config asks for an engine that isn't installed
PHONON_DEFAULT = "Edwin"        # a British male voice from Phonon's catalog


def piper_installed() -> bool:
    """Piper is an optional extra (GPL-3.0): uv sync --extra piper."""
    import importlib.util

    return importlib.util.find_spec("piper") is not None


def phonon_installed() -> bool:
    """Phonon is an optional extra (Apache-2.0, being tried alongside Kokoro): uv sync --extra phonon."""
    import importlib.util

    return importlib.util.find_spec("ptts") is not None


class _PhononEngine:
    """Gradium's Phonon (31M, Apache-2.0) through the ptts runtime, on the CPU. The model and the voice
    catalog download from Hugging Face the first time. Voices are catalog names (British men: Alfie, Edwin,
    Hugh, Spencer, Teddy, Toby). It has no speed setting, so speed is applied by resampling the pace."""

    _shared = None                   # one loaded model for every Phonon voice
    _shared_lock = threading.Lock()

    def __init__(self, voice: str, speed: float):
        import ptts

        with _PhononEngine._shared_lock:
            if _PhononEngine._shared is None:
                _PhononEngine._shared = ptts.TTS(lang="en", quant="q8")
        self.t = _PhononEngine._shared
        self.voice = voice if voice and not voice[:3].endswith("_") else PHONON_DEFAULT
        self.speed = speed
        self.sample_rate = self.t.sample_rate

    def synth(self, text: str) -> np.ndarray:
        audio = np.asarray(self.t.synth(text, voice=self.voice), np.float32)
        if self.speed and abs(self.speed - 1.0) > 0.01 and len(audio):
            audio = _pace(audio, self.speed)
        return (np.clip(audio, -1, 1) * 32767).astype(np.int16)


def _pace(audio: np.ndarray, speed: float) -> np.ndarray:
    """Faster or slower speech for an engine without a speed setting: a time-stretch by overlap-add
    (WSOLA-lite), which keeps the pitch."""
    win, hop_out = 960, 480                                    # 40 ms windows at 24 kHz, 50% overlap
    hop_in = int(round(hop_out * speed))
    if len(audio) < win * 2:
        return audio
    w = np.hanning(win).astype(np.float32)
    n = (len(audio) - win) // hop_in + 1
    out = np.zeros(n * hop_out + win, np.float32)
    norm = np.zeros_like(out)
    prev = audio[:win]
    for i in range(n):
        a = i * hop_in
        # line the next frame up with the tail of the last one so the joins don't warble
        lo, hi = max(0, a - 120), min(len(audio) - win, a + 120)
        if i and hi > lo:
            ref = prev[hop_out:hop_out + 240]
            seg = audio[lo:hi + 240]
            corr = np.correlate(seg, ref, mode="valid")
            a = lo + int(np.argmax(corr)) if len(corr) else a
        frame = audio[a:a + win]
        if len(frame) < win:
            break
        out[i * hop_out:i * hop_out + win] += frame * w
        norm[i * hop_out:i * hop_out + win] += w
        prev = frame
    norm[norm < 1e-3] = 1.0
    return (out / norm)[:int(len(audio) / speed)]


class _PiperEngine:
    def __init__(self, voice: str, speed: float):
        from piper import PiperVoice, SynthesisConfig

        from .models import piper_voice

        self.v = PiperVoice.load(piper_voice(voice))     # downloaded into models/piper the first time
        self.sample_rate = self.v.config.sample_rate
        # Piper's length_scale is duration: smaller = faster.
        self.syn = SynthesisConfig(length_scale=1.0 / max(speed, 0.1))

    def synth(self, text: str) -> np.ndarray:
        chunks = [c.audio_int16_array for c in self.v.synthesize(text, self.syn)]
        return np.concatenate(chunks) if chunks else np.zeros(0, np.int16)


# Kokoro's voice names start with their language: af_/am_ American, bf_/bm_ British, ef_/em_ Spanish...
KOKORO_LANG = {"a": "en-us", "b": "en-gb", "e": "es", "f": "fr-fr", "h": "hi", "i": "it", "j": "ja",
               "p": "pt-br", "z": "cmn"}
_kokoro_model = None
_kokoro_lock = threading.Lock()


def kokoro_lang(voice: str) -> str:
    return KOKORO_LANG.get(voice[:1], "en-us")


def _kokoro():
    """One Kokoro model for every voice and language (it's ~300 MB)."""
    global _kokoro_model
    with _kokoro_lock:
        if _kokoro_model is None:
            from kokoro_onnx import Kokoro

            from .models import kokoro_files

            model, voices = kokoro_files()                # downloaded into models/kokoro the first time
            _kokoro_model = Kokoro(str(model), str(voices))
        return _kokoro_model


class _KokoroEngine:
    def __init__(self, voice: str, speed: float):
        self.k = _kokoro()
        self.voice = voice
        self.speed = speed
        self.lang = kokoro_lang(voice)
        self.sample_rate = 24000

    def synth(self, text: str) -> np.ndarray:
        audio, sr = self.k.create(text, voice=self.voice, speed=self.speed, lang=self.lang)
        self.sample_rate = sr
        return (np.clip(audio, -1, 1) * 32767).astype(np.int16)


def _make_engine(engine: str, voice: str, speed: float):
    engine = (engine or "kokoro").lower()
    # Piper and Phonon are optional extras; a config asking for one that isn't installed gets Kokoro
    if engine == "phonon" and not phonon_installed():
        log.warning("the Phonon voice isn't installed (uv sync --extra phonon); using Kokoro's %s instead",
                    KOKORO_FALLBACK)
        engine, voice = "kokoro", KOKORO_FALLBACK
    elif engine not in ("kokoro", "phonon") and not piper_installed():
        log.warning("the Piper voice isn't installed (uv sync --extra piper); using Kokoro's %s instead",
                    KOKORO_FALLBACK)
        engine, voice = "kokoro", KOKORO_FALLBACK
    if engine == "kokoro":
        return _KokoroEngine(voice, speed)
    if engine == "phonon":
        return _PhononEngine(voice, speed)
    return _PiperEngine(voice, speed)


class Speaker:
    def __init__(self, voice: str = "bm_george", output_device=None,
                 speed: float = 1.0, engine: str = "kokoro", comma_pause: float = 0.5):
        self.comma_pause = comma_pause   # pauses inside a sentence, as a fraction of the voice's own
        self.engine = _make_engine(engine, voice, speed)   # the main language's
        self.speed = speed
        # other languages' engines, by code ("es"): add_language(); and the languages.Language objects
        self.engines: dict = {}
        self.languages: dict = {}
        self.main_language = None      # the Language spoken by self.engine (English when None)
        self.output_device = output_device
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.level = 0.0  # RMS of audio currently playing (0..1), for visualizers
        # called as each piece of speech starts playing: on_piece(text, seconds) (HUD captions)
        self.on_piece = None
        self.ducker = None   # voice/duck.Ducker: lowers other apps' volume while this speaks

    def add_language(self, lang, engine: str, voice: str) -> None:
        """Speak `lang` (a languages.Language) with its own engine and voice, e.g. Spanish with Kokoro's
        em_alex. Kokoro's model is shared, so an extra Kokoro language costs no more memory."""
        self.languages[lang.code] = lang
        self.engines[lang.code] = _make_engine(engine, voice, self.speed)

    def engine_for(self, code: str | None):
        main = getattr(self, "main_language", None)
        code = code or (main.code if main else None)
        return getattr(self, "engines", {}).get(code, self.engine) if code else self.engine

    def preview(self, engine: str, voice: str, text: str, lang: str | None = None) -> None:
        """Say `text` with any voice (the SETTINGS language picker's sample button), loading it the first
        time; the voices Jarvis speaks with don't change."""
        cache = self.__dict__.setdefault("_previews", {})
        e = cache.get((engine, voice))
        if e is None:
            e = cache[(engine, voice)] = _make_engine(engine, voice, getattr(self, "speed", 1.0))
        self._stop.clear()
        s = SpeechStream(self, lang, engine=e)
        s.feed(text)
        s.finish()

    def language(self, code: str | None):
        """The languages.Language for `code` (None: the main one, English unless set)."""
        from ..languages import get

        known = getattr(self, "languages", {})
        if code in known:
            return known[code]
        return getattr(self, "main_language", None) if code is None and getattr(self, "main_language", None) \
            else get(code or "en")

    @property
    def sample_rate(self) -> int:
        return self.engine.sample_rate

    def synthesize(self, text: str, lang: str | None = None) -> np.ndarray:
        e = self.engine_for(lang)
        return tighten(e.synth(text), e.sample_rate, self.comma_pause)

    def say(self, text: str, lang: str | None = None) -> None:
        s = self.stream(lang)
        s.feed(text)
        s.finish()

    def stream(self, lang: str | None = None) -> "SpeechStream":
        """Start a stream: feed() text as it arrives, finish() to wait until spoken. `lang`: the language
        code it's in (None: the main language)."""
        self._stop.clear()
        return SpeechStream(self, lang)

    def stop(self) -> None:
        self._stop.set()

    def set_options(self, speed: float | None = None, voice: str | None = None) -> None:
        """Change speaking pace / voice for the next things said (voice command, HUD)."""
        if speed:
            self.speed = speed
            for other in getattr(self, "engines", {}).values():   # other languages keep pace with the main one
                if hasattr(other, "speed"):
                    other.speed = speed
        e = self.engine
        if isinstance(e, _KokoroEngine):
            if speed:
                e.speed = speed
            if voice:
                e.voice = voice
                e.lang = kokoro_lang(voice)
        elif isinstance(e, _PhononEngine):
            if speed:
                e.speed = speed
            if voice and not voice[:3].endswith("_"):     # a Kokoro name like bm_george isn't a Phonon voice
                e.voice = voice
        elif speed:
            from piper import SynthesisConfig

            e.syn = SynthesisConfig(length_scale=1.0 / max(speed, 0.1))


# Sentence end followed by whitespace, not inside numbers like "4.5" or "a.m."
_SENT_END = re.compile(r"(?<=[.!?;:])\s+")


class SpeechStream:
    """Speaks text that arrives in pieces (e.g. streamed from the LLM).

    Complete sentences are synthesized in one thread while earlier ones play
    in another, so speech starts as soon as the first sentence is known.
    """

    def __init__(self, speaker: Speaker, lang: str | None = None, engine=None):
        self.sp = speaker
        # the language this is spoken in: its engine and voice, and its speech clean-up rules
        self.engine = engine or (speaker.engine_for(lang) if hasattr(speaker, "engine_for") else speaker.engine)
        self.lang = speaker.language(lang) if hasattr(speaker, "language") else None
        self.buf = ""
        self.spoke_anything = False
        self.sentences: queue.Queue = queue.Queue()
        self.audio: queue.Queue = queue.Queue(maxsize=3)
        # other apps get quieter from the start: it lands while the first words are synthesized
        self._ducker = getattr(speaker, "ducker", None)
        if self._ducker:
            self._ducker.duck()
        self._synth_t = threading.Thread(target=self._synth_loop, daemon=True)
        self._play_t = threading.Thread(target=self._play_loop, daemon=True)
        self._synth_t.start()
        self._play_t.start()

    # Synthesis takes ~20 ms per character on the CPU, so the first sound waits on the
    # length of the first piece. Speak the opening few words on their own (no pause
    # after them) while the rest of the sentence is synthesized behind them.
    FIRST_PIECE_MIN = 12      # characters: don't split off a tiny fragment
    FIRST_PIECE_MAX = 42      # characters: split here (at a word) if no comma came earlier

    def feed(self, text: str) -> None:
        self.buf += text
        if not self.spoke_anything:
            self._maybe_first_piece()
        parts = _SENT_END.split(self.buf)
        # everything but the last piece is a finished sentence
        for p in parts[:-1]:
            self._push(p)
        self.buf = parts[-1]

    def _maybe_first_piece(self) -> None:
        b = self.buf
        end = _SENT_END.search(b)
        if end and end.start() <= self.FIRST_PIECE_MAX + 25:
            return                                   # a short first sentence: speak it whole
        comma = b.find(", ", self.FIRST_PIECE_MIN)
        if 0 < comma <= self.FIRST_PIECE_MAX + 15:
            cut, rest = comma + 1, comma + 2
        elif len(b) > self.FIRST_PIECE_MAX + 10:
            space = b.rfind(" ", self.FIRST_PIECE_MIN, self.FIRST_PIECE_MAX)
            if space < 0:
                return
            cut, rest = space, space + 1
        else:
            return
        self._push(b[:cut], pause=False)
        self.buf = b[rest:]

    def _push(self, sentence: str, pause: bool = True) -> None:
        s = clean_for_speech(sentence, self.lang)
        if s:
            self.spoke_anything = True
            self.sentences.put((s, pause))

    def finish(self) -> None:
        self._push(self.buf)
        self.buf = ""
        self.sentences.put(None)
        self._play_t.join()

    def _synth_loop(self):
        while True:
            item = self.sentences.get()
            if item is None or self.sp._stop.is_set():
                self.audio.put(None)
                return
            s, pause = item
            try:
                a = self.engine.synth(s)
                a = tighten(a, self.engine.sample_rate, getattr(self.sp, "comma_pause", 0.5))
                self.audio.put((a, pause, s))
            except Exception:
                pass

    def _play_loop(self):
        try:
            self._play()
        finally:
            if self._ducker:
                self._ducker.release()

    def _play(self):
        # Only take the audio device once there is something to say, so an
        # idle stream never blocks other speech (e.g. a confirmation prompt).
        item = self.audio.get()
        if item is None or self.sp._stop.is_set():
            return
        sr = self.engine.sample_rate
        gap = np.zeros(int(sr * 0.08), np.int16)  # natural pause between sentences
        block = 1024
        with self.sp._lock, sd.OutputStream(samplerate=sr, channels=1, dtype="int16",
                                            device=self.sp.output_device) as out:
            try:
                while item is not None and not self.sp._stop.is_set():
                    a, pause, text = item
                    buf = np.concatenate([a, gap]) if pause else a
                    cb = getattr(self.sp, "on_piece", None)
                    if cb:
                        try:
                            cb(text, len(a) / sr)
                        except Exception:
                            pass
                    # write in small blocks so the HUD can show the speaking level
                    for i in range(0, len(buf), block):
                        chunk = buf[i:i + block]
                        self.sp.level = float(np.sqrt(np.mean((chunk.astype(np.float32) / 32768.0) ** 2)))
                        out.write(chunk.reshape(-1, 1))
                        if self.sp._stop.is_set():
                            break
                    item = self.audio.get()
            finally:
                self.sp.level = 0.0
