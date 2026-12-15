"""The HUD's on-screen text in other languages (src/jarvis/languages/ui/<code>.json, applied by i18n.js)."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from jarvis import languages

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "src" / "jarvis" / "languages" / "ui"


@pytest.mark.parametrize("path", sorted(UI.glob("*.json")), ids=lambda p: p.stem)
def test_ui_file_is_valid(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    assert path.stem in [l.code for l in languages.available()], "a ui file needs its language module"
    for en, tr in {**data["text"], **data["templates"]}.items():
        assert isinstance(tr, str) and tr.strip(), en
    for en, tr in data["templates"].items():
        n = en.count("{}")
        assert n, f"a template needs a {{}}: {en}"
        for i in [int(x) for x in __import__("re").findall(r"\{(\d+)\}", tr)]:
            assert 1 <= i <= n, f"{tr} uses part {i} of {n}"


def test_ui_text_is_served_per_language():
    assert languages.ui_text("en")["text"] == {}
    es = languages.ui_text("es")
    assert es["lang"] == "es" and es["text"]["Microphone"] == "Micrófono"
    assert languages.ui_text("xx")["text"] == {}


def test_extractor_reads_past_apostrophes_and_regexes():
    """An apostrophe or a quote inside a /regex/ or a comment mustn't put the scanner out of step."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("ui_text", ROOT / "scripts" / "ui_text.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    code = ("// it's a comment\nconst r = /[\"'`]/g, a = x / 2;\n"
            "const C = [[\"What's on my list?\", `Read it; ${n} done`], ['DAILY', \"a\"]];")
    got = [s for s, _ in mod.js_strings(code) if s is not None]
    assert got == ["What's on my list?", "Read it; ${} done", "DAILY", "a"]
    exact, _templ = mod.scan()
    assert {"Wrap up my day", "END OF DAY", "MORNING BRIEFING"} <= exact
    assert "1.0 = normal; higher = faster" in exact          # SETTINGS help, from config.example.toml


def test_settings_help_is_translated():
    """Every help note in config.example.toml has a Spanish translation (an edited note needs a new one)."""
    from jarvis.config_editor import example_schema

    es = languages.ui_text("es")["text"]
    missing = []
    for sec in example_schema(ROOT / "config.example.toml")["sections"]:
        fields = sec["fields"].values() if isinstance(sec["fields"], dict) else sec["fields"]
        for h in [sec.get("help")] + [f.get("help") for f in fields]:
            if h and h not in es and not h.startswith(("Ollama: http", "e.g. ")):
                missing.append(h)
    assert not missing, f"{len(missing)} help notes without Spanish, e.g. {missing[0]!r}"


@pytest.mark.skipif(not shutil.which("node"), reason="node isn't installed")
def test_translate_in_the_page():
    cases = [
        ["Microphone", "Micrófono"],
        ["SETTINGS", "AJUSTES"],
        ["5 MIN AGO", "HACE 5 MIN"],
        ["2 H 10 MIN AGO", "HACE 2 H 10 MIN"],
        ["ADD 3 DEVICES", "AÑADIR 3 DISPOSITIVOS"],
        ["Added 1 column.", "1 columna añadida."],
        ["Added 4 columns.", "4 columnas añadidas."],
        ["ES: hears and answers in Spanish", "ES: escucha y responde en Spanish"],
        ["Some device name", "Some device name"],
        ["LIVING ROOM · HISTORY", "LIVING ROOM · HISTORIAL"],
        ["END OF DAY", "FIN DEL DÍA"],
        ["“Wrap up my day”", "“Cierra mi día”"],             # a quoted command: translated inside the quotes
        ["“Some device name”", "“Some device name”"],
        ["What's on my list?", "¿Qué hay en mi lista?"],
        ["Start Friday", "Iniciar Friday"],                 # the assistant's name filled in
        ["SAY “HEY FRIDAY”, THEN… · CLICK ONE TO TYPE IT", "DI “HEY FRIDAY”, LUEGO… · HAZ CLIC EN UNO PARA ESCRIBIRLO"],
    ]
    r = subprocess.run(["node", str(ROOT / "tests" / "i18n_check.js"), "es", json.dumps(cases)],
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stdout + r.stderr
