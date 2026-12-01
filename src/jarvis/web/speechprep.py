"""Faster spoken replies for the phone app.

* speech_pieces(): how a reply is split for speaking. A long first sentence is cut
  at a comma (or a word) so the first audio is short and quick to generate.
* SpeechPrep: while the model is still writing the reply, each finished piece is
  synthesized in the background and cached, so /v1/speak for it is usually instant.
* encode(): the reply audio as WAV or Ogg/Opus (about 10x smaller, for weak signal).
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import threading
import time
from collections import OrderedDict
from concurrent.futures import Future

import numpy as np

from ..voice.tts import clean_for_speech, split_sentences

log = logging.getLogger(__name__)

FIRST_MIN, FIRST_MAX = 12, 60      # characters: a first sentence longer than FIRST_MAX is cut


def speech_pieces(text: str) -> list[str]:
    """The reply as the pieces to speak, in order (cleaned for speech)."""
    # strip markup first, so "**Bold** sentence" still starts a new sentence
    pieces = [clean_for_speech(s) for s in split_sentences(clean_for_speech(text))]
    pieces = [p for p in pieces if p]
    if pieces and len(pieces[0]) > FIRST_MAX:
        first = pieces[0]
        comma = first.find(", ", FIRST_MIN)
        if 0 < comma <= FIRST_MAX:
            cut, rest = comma + 1, comma + 2
        else:
            space = first.rfind(" ", FIRST_MIN, 45)
            cut, rest = (space, space + 1) if space > 0 else (0, 0)
        if cut:
            pieces[:1] = [first[:cut].strip(), first[rest:].strip()]
    return pieces


def key(text: str) -> str:
    """Cache key: the spoken words only (case, punctuation and spacing don't matter)."""
    import re

    return " ".join(re.sub(r"[^\w\s]", " ", clean_for_speech(text).lower()).split())


class SpeechPrep:
    """Background synthesis of reply pieces, one at a time in reply order, cached by text."""

    def __init__(self, synth, max_items: int = 60, ttl: float = 600):
        self.synth = synth                     # text -> int16 numpy array (no lead-in)
        self.cache: OrderedDict[str, tuple[float, Future]] = OrderedDict()
        self.max_items, self.ttl = max_items, ttl
        self._lock = threading.Lock()
        self._queue: list[tuple[str, str, Future]] = []
        self._wake = threading.Event()
        threading.Thread(target=self._run, daemon=True, name="speech-prep").start()

    def prepare(self, text: str) -> None:
        k = key(text)
        if not k:
            return
        with self._lock:
            self._expire()
            if k in self.cache:
                return
            fut: Future = Future()
            self.cache[k] = (time.time(), fut)
            self._queue.append((k, text, fut))
        self._wake.set()

    def has(self, text: str) -> bool:
        """Prepared or being prepared (as one piece or as consecutive pieces)."""
        return bool(self._futures(key(text)))

    def get(self, text: str, timeout: float = 30) -> np.ndarray | None:
        """Audio for this text if it was prepared (waiting for it if still in progress).
        Text that spans several consecutive prepared pieces (a client that joined short
        sentences) is assembled from them, with a short pause between sentences."""
        futs = self._futures(key(text))
        if not futs:
            return None
        try:
            parts = [f.result(timeout=timeout) for f in futs]
        except Exception:
            return None
        if len(parts) == 1:
            return parts[0]
        gap = np.zeros(int(24000 * 0.12), np.int16)          # ~ the pause between sentences
        out = []
        for i, p in enumerate(parts):
            out += [p, gap] if i < len(parts) - 1 else [p]
        return np.concatenate(out)

    def _futures(self, k: str) -> list[Future]:
        if not k:
            return []
        with self._lock:
            hit = self.cache.get(k)
            if hit is not None:
                return [hit[1]]
            items = list(self.cache.items())
        # consecutive pieces whose words, joined, are exactly the requested text
        for i, (k0, _) in enumerate(items):
            if not k.startswith(k0):
                continue
            acc, futs = "", []
            for kj, (_, fj) in items[i:]:
                acc = f"{acc} {kj}".strip()
                futs.append(fj)
                if acc == k:
                    return futs
                if not k.startswith(acc):
                    break
        return []

    def _expire(self) -> None:
        now = time.time()
        for k in [k for k, (t, f) in self.cache.items() if now - t > self.ttl and f.done()]:
            del self.cache[k]
        while len(self.cache) > self.max_items:
            k, (t, f) = next(iter(self.cache.items()))
            if not f.done():
                break
            del self.cache[k]

    def _run(self) -> None:
        while True:
            self._wake.wait()
            with self._lock:
                job = self._queue.pop(0) if self._queue else None
                if not self._queue:
                    self._wake.clear()
            if job is None:
                continue
            k, text, fut = job
            try:
                fut.set_result(self.synth(text))
            except Exception as e:
                log.warning("speech prep failed for %r: %s", text[:40], e)
                fut.set_exception(e)


class PieceFeeder:
    """Fed the reply as it streams from the model; hands each finished piece to SpeechPrep."""

    def __init__(self, prep: SpeechPrep):
        self.prep, self.buf, self.sent = prep, "", 0

    def feed(self, delta: str) -> None:
        self.buf += delta
        pieces = speech_pieces(self.buf)
        if self.sent == 0 and len(pieces) == 2 and len(clean_for_speech(self.buf)) > FIRST_MAX + 5 \
                and not split_sentences(clean_for_speech(self.buf))[1:]:
            # the first sentence is still being written but is already long enough to be cut:
            # its opening piece is final, so start its voice now
            self.prep.prepare(pieces[0])
            self.sent = 1
            return
        # all but the last piece are complete (the last may still be growing)
        for p in pieces[self.sent:-1]:
            self.prep.prepare(p)
        self.sent = max(self.sent, len(pieces) - 1)

    def finish(self, reply: str) -> list[str]:
        pieces = speech_pieces(reply)
        for p in pieces:
            self.prep.prepare(p)
        return pieces


# ---------------------------------------------------------------- encoding
FFMPEG = shutil.which("ffmpeg")


def wants_opus(accept: str, fmt: str = "") -> bool:
    """Ogg/Opus if the body asks for it ("format": "opus"/"ogg") or Accept prefers it over WAV."""
    if not FFMPEG:
        return False
    fmt = (fmt or "").lower()
    if fmt:
        return fmt in ("opus", "ogg", "audio/ogg")

    def q(kind: str) -> float:
        best = -1.0
        for part in (accept or "").lower().split(","):
            bits = [b.strip() for b in part.split(";")]
            if not bits or not bits[0]:
                continue
            mime = bits[0]
            match = (mime.startswith("audio/ogg") or mime == "audio/opus") if kind == "opus" else \
                mime in ("audio/wav", "audio/x-wav", "audio/wave", "audio/vnd.wave")
            if match:
                qv = 1.0
                for b in bits[1:]:
                    if b.startswith("q="):
                        try:
                            qv = float(b[2:])
                        except ValueError:
                            pass
                best = max(best, qv)
        return best

    return q("opus") > 0 and q("opus") >= q("wav")


def encode(audio: np.ndarray, sr: int, opus: bool) -> tuple[bytes, str]:
    """(bytes, content type): Ogg/Opus (speech-tuned, ~32 kbps) or 16-bit WAV."""
    if opus and FFMPEG:
        r = subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-f", "s16le", "-ar", str(sr),
                            "-ac", "1", "-i", "pipe:0", "-c:a", "libopus", "-b:a", "32k", "-application", "voip",
                            "-f", "ogg", "pipe:1"], input=audio.astype(np.int16).tobytes(), capture_output=True,
                           timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if r.returncode == 0 and r.stdout:
            return r.stdout, "audio/ogg; codecs=opus"
        log.warning("opus encoding failed, sending WAV: %s", r.stderr[-200:])
    import io
    import wave

    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(sr)
        w.writeframes(audio.astype(np.int16).tobytes())
    return buf.getvalue(), "audio/wav"
