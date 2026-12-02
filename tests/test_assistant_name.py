"""A renamed assistant: its own messages and the HUD use the name; the wake phrase is what really works."""

import types

import pytest

from jarvis import persona


@pytest.fixture(autouse=True)
def reset():
    yield
    persona.set_name("Jarvis", "hey_jarvis")


def test_name_and_wake_phrase():
    persona.set_name("Friday", "hey_jarvis")
    assert persona.name() == "Friday" and persona.WAKE == "Hey Jarvis"          # renaming doesn't change it
    assert persona.named("Restart Jarvis to use it.") == "Restart Friday to use it."
    assert persona.named("Jarvis's voice; run Start-Jarvis.cmd, see jarvis.log. Ask Jarvis.") == \
        "Friday's voice; run Start-Jarvis.cmd, see jarvis.log. Ask Friday."
    assert persona.wake_phrase("models/wakeword/hey_friday_v0.1.onnx") == "Hey Friday"
    assert persona.wake_phrase("alexa") == "Alexa"
    assert persona.wake_phrase("x.onnx", "Okay Friday") == "Okay Friday"
    persona.set_name("", None)
    assert persona.name() == "Jarvis" and persona.WAKE == "Hey Jarvis"


def test_messages_use_the_name():
    from jarvis import llm_info
    from jarvis.claude_code import transcript_lines

    persona.set_name("Friday", "hey_jarvis")
    assert transcript_lines([{"role": "assistant", "content": "Hi"}]) == ["Friday: Hi"]
    d = {"model": "m", "found": True, "tools": False, "advice": []}
    llm_info._advise(d)
    assert "which Friday needs" in d["advice"][0]


def test_hud_page_uses_name_and_wake_phrase_safely(monkeypatch):
    import asyncio

    from jarvis.web import server as srv

    persona.set_name('Fri"day <b>', "models/wakeword/hey_friday.onnx")
    s = object.__new__(srv.WebServer)
    s.token, s.launch = "tok", "abc"
    s.cfg = types.SimpleNamespace(assistant=types.SimpleNamespace(name='Fri"day <b>'))
    html = asyncio.run(srv.WebServer.index(s, None)).text
    assert "Jarvis" not in html.split("<body>", 1)[1].replace("Start-Jarvis", "").replace("REMOTE JARVIS", "").replace("Remote Jarvis", "")   # visible text follows the name
    assert 'name: "Fri\\"day <b>", wake: "Hey Friday"' in html                     # a valid JS string
    assert "QUIT FRI&quot;DAY &lt;B&gt;" in html and "Hey Friday" in html             # escaped in the page
    body = html.split("<body>", 1)[1]
    assert 'Fri"day <b>' not in body and 'FRI"DAY <B>' not in body                 # never unescaped


def test_custom_wake_word_file(tmp_path, monkeypatch):
    from jarvis.voice import models, stt

    monkeypatch.setattr(models, "MODELS", tmp_path / "models")
    monkeypatch.setattr(models, "wakeword_models", lambda name=None: None)
    loaded = {}

    class FakeModel:
        def __init__(self, wakeword_models, inference_framework):
            loaded["path"] = wakeword_models[0]

    import openwakeword.model as oww
    monkeypatch.setattr(oww, "Model", FakeModel)
    with pytest.raises(FileNotFoundError, match="wake-word.md"):
        stt.WakeWord("models/wakeword/hey_friday.onnx")
    f = tmp_path / "models" / "wakeword" / "hey_friday.onnx"
    f.parent.mkdir(parents=True)
    f.write_bytes(b"x")
    stt.WakeWord("models/wakeword/hey_friday.onnx")
    assert loaded["path"] == str(f)
