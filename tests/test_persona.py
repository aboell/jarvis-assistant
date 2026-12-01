"""How Jarvis addresses the user: "sir", a name, or neither ([assistant] user_name)."""

import pytest

from jarvis import persona


@pytest.fixture(autouse=True)
def _reset():
    yield
    persona.set_address("")


@pytest.mark.parametrize("address,lead,tail", [
    ("sir", "Sir, the dishwasher has finished.", "Okay, sir, I won't."),
    ("Sam", "Sam, the dishwasher has finished.", "Okay, Sam, I won't."),
    ("ma'am", "Ma'am, the dishwasher has finished.", "Okay, ma'am, I won't."),
    ("", "The dishwasher has finished.", "Okay, I won't."),
])
def test_messages_follow_the_address(address, lead, tail):
    persona.set_address(address)
    assert persona.sir("Sir, the dishwasher has finished.") == lead
    assert persona.sir("Okay, sir, I won't.") == tail


def test_end_of_sentence_and_untouched_text():
    persona.set_address("")
    assert persona.sir("Someone's at the door, sir.") == "Someone's at the door."
    assert persona.sir("Motion at the porch camera, sir. Sir, it's raining.") == "Motion at the porch camera. It's raining."
    assert persona.sir("Visit Sirius XM, sire") == "Visit Sirius XM, sire"
    assert persona.sir(None) is None


def test_tool_results_are_rewritten():
    from jarvis.tools import ToolRegistry, params

    reg = ToolRegistry()
    reg.add("ping", "test", params({}), lambda: "Okay, sir, done.")
    persona.set_address("Sam")
    assert reg.run("ping", "{}") == "Okay, Sam, done."


def test_follows_a_spoken_name_change():
    from types import SimpleNamespace

    from jarvis import settings

    before = list(settings.listeners)
    try:
        persona.attach(SimpleNamespace(assistant=SimpleNamespace(user_name="sir")))
        assert persona.ADDRESS == "sir"
        for fn in settings.listeners:
            fn("user_name", "Alex")
        assert persona.ADDRESS == "Alex"
    finally:
        settings.listeners[:] = before
