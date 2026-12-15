"""The languages Jarvis can listen and speak in: one module per language, all with the same shape.

To add a language, copy es.py to <code>.py (the Whisper / ISO 639-1 code: fr, de, it...), translate its
words and phrases, pick its voices, and add the code to `languages` under [voice] in config.toml. Nothing
else changes: speech recognition, the AI's instructions, the voice and the yes/no/stop words all come from
the Language objects listed there.

    [voice]
    languages = ["en", "es"]          # the first is the main one (startup, announcements, unclear speech)
    [voice.language_voices]
    es = "em_alex"                    # optional: a voice per language (else the module's default)
"""

from __future__ import annotations

import importlib
import json
import logging
import re
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Callable

log = logging.getLogger(__name__)


@dataclass
class Language:
    code: str                         # Whisper's language code, e.g. "es"
    name: str                         # in English, for the AI's instructions ("Spanish")
    native: str                       # in the language itself ("español")
    # Voices by engine: {"kokoro": "em_alex"}. An engine missing here can't speak this language; the first
    # engine listed is used instead of it.
    voices: dict[str, str]
    # Words, as regex alternatives (whole words, any case)
    yes: tuple[str, ...]
    no: tuple[str, ...]
    exit: tuple[str, ...]             # the start of a request that ends the session ("goodbye")
    hush: tuple[str, ...]             # a whole request meaning "stop talking" ("stop", "never mind")
    phrases: dict[str, str]           # Jarvis's own fixed lines, by key (see PHRASE_KEYS)
    digits: tuple[str, ...]           # zero..nine, for phone numbers read digit by digit
    degrees: tuple[str, str, str]     # how to say °F, °C and a bare °
    # More speech clean-up for this language, after the shared rules (e.g. English's "ETA")
    clean: Callable[[str], str] | None = None
    # Whisper "hears" these in silence or noise: treated as nothing said
    hallucinations: frozenset = field(default_factory=frozenset)
    # Every voice that speaks it, by engine, for the SETTINGS picker: {"kokoro": ("em_alex", ...)}
    voice_options: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def engine_of(self, voice: str) -> str | None:
        """The engine a voice name belongs to ("em_alex" -> "kokoro")."""
        for engine, names in {**{e: (v,) for e, v in self.voices.items()}, **self.voice_options}.items():
            if voice in names or voice.lower() in (n.lower() for n in names):
                return engine
        return None

    def regex(self, which: str) -> re.Pattern:
        words = getattr(self, which)
        return re.compile(r"(?<![\w'])(?:" + "|".join(words) + r")(?![\w'])", re.I)

    def say(self, key: str, **kw) -> str:
        return self.phrases.get(key, ENGLISH_PHRASES.get(key, key)).format(**kw)


# Keys every language's `phrases` should have (English is the fallback for a missing one)
ENGLISH_PHRASES = {
    "signing_off": "Very good. Signing off.",
    "yes_or_no": "Yes or no?",
    "no_answer": "I don't have an answer for that.",
    "no_model": "Sorry, I couldn't reach my language model.",
    "reminder": "Reminder: {text}",
    # played by the SETTINGS language picker's sample button
    "sample": "Good evening. It's 42 degrees and clear, and your next meeting is at three.",
}
PHRASE_KEYS = tuple(ENGLISH_PHRASES)

_cache: dict[str, Language] = {}


def get(code: str) -> Language:
    """The Language for a code ("es"); KeyError when there's no module for it."""
    code = str(code or "en").lower().split("-")[0].split("_")[0]
    if code not in _cache:
        try:
            mod = importlib.import_module(f"{__name__}.{code}")
        except ModuleNotFoundError:
            raise KeyError(f"no language module for {code!r} (add src/jarvis/languages/{code}.py)") from None
        _cache[code] = mod.LANGUAGE
    return _cache[code]


def enabled(cfg) -> list[Language]:
    """The languages listed in [voice] languages (English when none), the main one first; unknown codes are
    skipped with a warning."""
    codes = list(getattr(getattr(cfg, "voice", cfg), "languages", None) or ["en"])
    out = []
    for c in codes:
        try:
            lang = get(c)
        except KeyError as e:
            log.warning("%s; skipping it", e)
            continue
        if lang not in out:
            out.append(lang)
    return out or [get("en")]


def available() -> list[Language]:
    """Every language Jarvis has a module for (the SETTINGS picker's list), English first."""
    import pkgutil

    codes = sorted(m.name for m in pkgutil.iter_modules(__path__) if not m.name.startswith("_"))
    out = []
    for c in ["en"] + [c for c in codes if c != "en"]:
        try:
            out.append(get(c))
        except Exception as e:  # noqa: BLE001 - a broken module shouldn't break the list
            log.warning("language module %s: %s", c, e)
    return out


def voice_language(voice: str) -> str | None:
    """The language a known voice speaks ("bm_daniel" -> "en"); None for a voice no module lists."""
    for lang in available():
        if lang.engine_of(voice):
            return lang.code
    return None


def voice_for(cfg, lang: Language, engine: str, voice: str) -> tuple[str, str]:
    """(engine, voice) to speak `lang` with.

    The main language uses the configured engine and voice ([voice] tts_engine / tts_voice) when that engine
    can speak it. Otherwise (another language, or a main language the engine can't speak, like Spanish with
    Phonon) it's [voice.language_voices] or the module's voice, on the engine that voice belongs to."""
    langs = enabled(cfg)
    chosen = (getattr(getattr(cfg, "voice", cfg), "language_voices", None) or {}).get(lang.code)
    if lang is langs[0] and engine in lang.voices and voice_language(voice) in (None, lang.code):
        return engine, voice
    if chosen:
        return (lang.engine_of(chosen) or (engine if engine in lang.voices else next(iter(lang.voices)))), chosen
    eng = engine if engine in lang.voices else next(iter(lang.voices))
    return eng, lang.voices[eng]


def _engine_installed(engine: str) -> bool:
    """Piper and Phonon are optional extras: offer their voices only when they're installed."""
    from ..voice import tts

    check = {"piper": "piper_installed", "phonon": "phonon_installed"}.get(engine)
    return getattr(tts, check)() if check and hasattr(tts, check) else True


def catalog(cfg) -> dict:
    """What the SETTINGS language picker shows: every language with its voices, and what's chosen now."""
    v = getattr(cfg, "voice", cfg)
    on = [l.code for l in enabled(cfg)]
    out = []
    for lang in available():
        engine, voice = voice_for(cfg, lang, v.tts_engine, v.tts_voice) if lang.code in on else \
            voice_for(SimpleNamespace(voice=SimpleNamespace(languages=["en", lang.code],
                                                            language_voices=getattr(v, "language_voices", {}))),
                      lang, v.tts_engine, v.tts_voice)
        opts = {e: list(names) for e, names in lang.voice_options.items() if _engine_installed(e)}
        out.append({"code": lang.code, "name": lang.name, "native": lang.native, "on": lang.code in on,
                    "engine": engine, "voice": voice, "voices": opts,
                    "main_engine_speaks": v.tts_engine in lang.voices})
    return {"languages": out, "main": on[0], "tts_engine": v.tts_engine, "tts_voice": v.tts_voice,
            "tts_voice_language": voice_language(v.tts_voice)}


def setup_speaker(cfg, speaker) -> None:
    """Give a voice.tts.Speaker a voice for each listed language after the main one."""
    v = getattr(cfg, "voice", cfg)
    langs = enabled(cfg)
    speaker.main_language = langs[0]
    for lang in langs:
        engine, voice = voice_for(cfg, lang, v.tts_engine, v.tts_voice)
        if lang is langs[0] and (engine, voice) == (v.tts_engine, v.tts_voice):
            continue                         # the Speaker's own engine already speaks it
        try:
            speaker.add_language(lang, engine, voice)
            log.info("%s: spoken by %s with %s", lang.name, engine, voice)
        except Exception as e:
            log.warning("%s can't be spoken (%s %s: %s); the main voice reads it", lang.name, engine, voice, e)


UI_DIR = __import__("pathlib").Path(__file__).with_name("ui")
_ui_cache: dict[str, dict] = {}


def ui_text(code: str) -> dict:
    """The HUD's on-screen text in a language: {"lang", "text", "templates"} from ui/<code>.json, read once
    (at the first page load after a start). English, or a language without the file: nothing to translate."""
    code = str(code or "en").lower()
    if code not in _ui_cache:
        data: dict = {}
        path = UI_DIR / f"{code}.json"
        if code != "en" and path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as e:
                log.warning("on-screen text for %s unreadable (%s): the HUD stays in English", code, e)
        _ui_cache[code] = {"lang": code, "text": data.get("text", {}), "templates": data.get("templates", {})}
    return _ui_cache[code]


def prompt_line(cfg) -> str:
    """The AI's instruction about languages ("" with only one)."""
    langs = enabled(cfg)
    if len(langs) < 2:
        return ""
    names = ", ".join(l.name for l in langs[:-1]) + " or " + langs[-1].name
    return (f"The user may speak {names}. Always reply in the language of the user's latest message "
            f"(it is named at the end of each message), even when tool results are in another language.\n")


def _alts(langs: list[Language], which: str) -> str:
    return "|".join(w for l in langs for w in getattr(l, which))


def words(langs: list[Language], which: str) -> re.Pattern:
    """One regex for a kind of word ("yes", "no") anywhere in a reply, in any of `langs`."""
    return re.compile(r"(?<![\w'])(?:" + _alts(langs, which) + r")(?![\w'])", re.I)


def exit_regex(langs: list[Language]) -> re.Pattern:
    """A request starting with "goodbye" / "adiós"...: end the session."""
    return re.compile(r"^\s*(?:" + _alts(langs, "exit") + r")(?![\w'])", re.I)


def hush_regex(langs: list[Language]) -> re.Pattern:
    """A whole request meaning "stop talking" ("stop", "never mind", "basta"), with a polite word or the
    assistant's name around it."""
    return re.compile(
        r"^\s*(?:(?:ok(?:ay)?|jarvis|please|por\s+favor)[,.]?\s+)*(?:" + _alts(langs, "hush") + r")"
        r"\s*(?:please|now|thanks?(?:\s+you)?|por\s+favor|ya|gracias)?\s*[.!¡]*\s*$", re.I)


def hallucinations(langs: list[Language]) -> frozenset:
    return frozenset().union(*(l.hallucinations for l in langs))
