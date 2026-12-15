"""English: the main language out of the box."""

import re

from . import ENGLISH_PHRASES, Language


def _clean(t: str) -> str:
    # read letter by letter: Kokoro says "ETA" as "eeter"; "Eigh" is its "ay"
    return re.sub(r"\bETA(s?)\b", lambda m: "E-T-Eigh" + ("s" if m.group(1) else ""), t)


LANGUAGE = Language(
    code="en",
    name="English",
    native="English",
    # the configured engine and voice ([voice] tts_engine / tts_voice) are used for the main language
    voices={"kokoro": "bm_george", "phonon": "Edwin", "piper": "en_GB-alan-medium"},
    yes=("yes", "yeah", "yep", "yup", "sure", "confirm", "confirmed", "do it", "go ahead", "affirmative",
         "please do", "ok", "okay"),
    no=("no", "nope", "don't", "do not", "cancel", "stop", "negative"),
    exit=("goodbye", "good bye", "shut down", "stop listening", "go to sleep", "that's all"),
    hush=(r"stop(?:\s+(?:it|talking|reading|that))?", r"never\s*mind", r"cancel(?:\s+that)?",
          r"(?:that's|that\s+is)\s+enough", "enough", "quiet", r"be\s+quiet", "shush", "hush", r"shut\s+up",
          r"skip\s+it"),
    phrases=dict(ENGLISH_PHRASES),
    digits=("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"),
    degrees=(" degrees", " degrees Celsius", " degrees"),
    clean=_clean,
    voice_options={
        "kokoro": ("bm_daniel", "bm_george", "bm_lewis", "bm_fable", "bf_emma", "bf_isabella", "bf_alice",
                   "bf_lily", "am_michael", "am_adam", "am_eric", "am_liam", "am_onyx", "am_echo", "am_fenrir",
                   "am_puck", "af_heart", "af_bella", "af_nicole", "af_sarah", "af_sky", "af_nova", "af_river",
                   "af_jessica", "af_kore", "af_aoede", "af_alloy"),
        "phonon": ("Edwin", "Hugh", "Alfie", "Spencer", "Toby", "Teddy", "Bryony", "Elodie-Rose", "Freya", "Imogen",
                   "Lottie", "Maeve", "Pippa", "Easton", "Micah", "Miles", "Preston", "Russell", "Trevor", "Delia",
                   "Everly", "Hadley", "Harper", "Juniper", "Zoey"),
        "piper": ("en_GB-alan-medium", "en_GB-northern_english_male-medium", "en_US-ryan-high"),
    },
    hallucinations=frozenset({"", "you", "thank you", "thanks for watching", "bye", "okay", "so", "uh", "um"}),
)
