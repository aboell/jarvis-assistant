"""Languages: one module each (src/jarvis/languages/<code>.py), all used the same way."""

from types import SimpleNamespace

import pytest

from jarvis import languages
from jarvis.languages import PHRASE_KEYS
from jarvis.voice.stt import pick_language
from jarvis.voice.tts import clean_for_speech, kokoro_lang


def cfg(langs=("en", "es"), voices=None, engine="phonon", voice="Teddy"):
    return SimpleNamespace(voice=SimpleNamespace(languages=list(langs), language_voices=voices or {},
                                                 tts_engine=engine, tts_voice=voice))


@pytest.mark.parametrize("code", ["en", "es"])
def test_every_language_module_is_complete(code):
    lang = languages.get(code)
    assert lang.code == code and len(lang.digits) == 10 and len(lang.degrees) == 3 and lang.voices
    assert set(PHRASE_KEYS) <= set(lang.phrases), "every fixed phrase is translated"
    for which in ("yes", "no", "exit", "hush"):
        lang.regex(which)                        # every word list compiles


def test_unknown_language_is_skipped():
    assert [l.code for l in languages.enabled(cfg(("en", "xx", "es")))] == ["en", "es"]
    assert [l.code for l in languages.enabled(SimpleNamespace(voice=SimpleNamespace()))] == ["en"]


def test_voices_main_keeps_its_engine_others_use_one_that_speaks_them():
    c = cfg()
    en, es = languages.get("en"), languages.get("es")
    assert languages.voice_for(c, en, "phonon", "Teddy") == ("phonon", "Teddy")
    assert languages.voice_for(c, es, "phonon", "Teddy") == ("kokoro", "em_alex")      # Phonon 31M: English only
    assert languages.voice_for(cfg(voices={"es": "ef_dora"}), es, "kokoro", "bm_daniel") == ("kokoro", "ef_dora")


def test_prompt_line_only_with_several_languages():
    assert languages.prompt_line(cfg(("en",))) == ""
    assert "English or Spanish" in languages.prompt_line(cfg())


def test_yes_no_exit_hush_in_both():
    L = languages.enabled(cfg())
    yes, no = languages.words(L, "yes"), languages.words(L, "no")
    assert yes.search("Sí, hazlo") and not no.search("Sí, hazlo")
    assert yes.search("yes please") and no.search("no, cancélalo")
    assert not no.search("sí, para la cocina")          # "para" is "for" too: not a no
    ex, hush = languages.exit_regex(L), languages.hush_regex(L)
    assert ex.search("Adiós, Jarvis") and ex.search("goodbye") and not ex.search("dime adiós en francés")
    for t in ("basta", "Jarvis, para.", "olvídalo por favor", "stop", "never mind"):
        assert hush.match(t), t
    assert not hush.match("para mañana, ¿qué tiempo hará?")


def test_speech_cleanup_per_language():
    es = languages.get("es")
    assert clean_for_speech("Hace 42°F. Llama al (217) 555-0142.", es) == \
        "Hace 42 grados. Llama al dos uno siete, cinco cinco cinco, cero uno cuatro dos."
    assert clean_for_speech("Your ETA is 4:40") == "Your E-T-Eigh is 4:40"           # English's own rule
    assert clean_for_speech("Tu ETA", es) == "Tu ETA"


def test_pick_language_stays_in_the_main_one_when_unsure():
    assert pick_language({"es": 0.9, "en": 0.05}, ["en", "es"]) == "es"
    assert pick_language({"es": 0.3, "en": 0.2, "pt": 0.4}, ["en", "es"]) == "en"     # not sure enough
    assert pick_language({"pt": 0.6, "es": 0.38}, ["en", "es"]) == "es"               # Portuguese-ish: es


def test_kokoro_language_from_voice_name():
    assert kokoro_lang("em_alex") == "es" and kokoro_lang("bm_daniel") == "en-gb" and kokoro_lang("am_adam") == "en-us"


def test_available_lists_every_module_english_first():
    codes = [l.code for l in languages.available()]
    assert codes[0] == "en" and "es" in codes


@pytest.mark.parametrize("code", ["en", "es"])
def test_every_default_voice_is_in_its_options(code):
    lang = languages.get(code)
    for engine, voice in lang.voices.items():
        assert voice in lang.voice_options.get(engine, ()), (engine, voice)
        assert lang.engine_of(voice) == engine


def test_main_language_the_engine_cant_speak_gets_its_own_voice():
    es_main = cfg(("es", "en"), voices={"es": "ef_dora"})
    assert languages.voice_for(es_main, languages.get("es"), "phonon", "Teddy") == ("kokoro", "ef_dora")
    assert languages.voice_for(es_main, languages.get("en"), "phonon", "Teddy") == ("phonon", "Edwin")
    assert languages.voice_for(cfg(("es",)), languages.get("es"), "kokoro", "bm_daniel") == ("kokoro", "em_alex")


def test_catalog_for_the_picker():
    cat = languages.catalog(cfg())
    by = {l["code"]: l for l in cat["languages"]}
    assert cat["main"] == "en" and by["en"]["voice"] == "Teddy" and by["en"]["on"]
    assert by["es"]["engine"] == "kokoro" and by["es"]["voice"] == "em_alex" and "ef_dora" in by["es"]["voices"]["kokoro"]
    assert not by["es"]["main_engine_speaks"]


def test_hud_language_switch(tmp_path, monkeypatch):
    from jarvis.web import hub as hubmod

    monkeypatch.setattr(hubmod, "CONTROLS_PATH", tmp_path / "controls.json")
    ctl = hubmod.Controller(SimpleNamespace(publish=lambda ev: None), voice_enabled=True)
    ctl.set_languages(languages.enabled(cfg()))
    assert ctl.forced_language() is None and [c["code"] for c in ctl.settings()["languages"]] == ["en", "es"]
    ctl.update({"language": "es"})
    assert ctl.forced_language() == "es"
    ctl.update({"language": "fr"})                     # not listed: ignored
    assert ctl.language == "es"
    again = hubmod.Controller(SimpleNamespace(publish=lambda ev: None), voice_enabled=True)
    assert again.language == "es"                      # kept across restarts
    again.set_languages(languages.enabled(cfg(("en",))))
    assert again.forced_language() is None and again.language == "auto"


def test_speaker_routes_each_language_to_its_engine(monkeypatch):
    from jarvis.voice import tts

    made = []

    class Fake:
        def __init__(self, voice, speed):
            self.voice, self.speed, self.sample_rate = voice, speed, 24000
            made.append(self)

        def synth(self, text):
            import numpy as np
            self.said = text
            return np.zeros(10, np.int16)

    monkeypatch.setattr(tts, "_PhononEngine", Fake)
    monkeypatch.setattr(tts, "_KokoroEngine", Fake)
    sp = tts.Speaker("Teddy", engine="phonon", speed=1.1)
    languages.setup_speaker(cfg(), sp)
    assert sp.engine_for("es").voice == "em_alex" and sp.engine_for("en") is sp.engine
    assert sp.language("es").code == "es" and sp.language(None).code == "en"
    sp.set_options(speed=1.3)
    assert sp.engine_for("es").speed == 1.3
