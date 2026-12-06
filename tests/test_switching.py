from types import SimpleNamespace

import pytest

from jarvis import switching
from jarvis.web.hub import Controller, Hub


@pytest.mark.parametrize("text, mode, model, rest", [
    ("Switch to Claude.", "claude", None, ""),
    ("Switch to cloud.", "claude", None, ""),            # Whisper mishearing
    ("Use Claude Opus", "claude", "opus", ""),
    ("Let's use Haiku", "claude", "haiku", ""),
    ("Jarvis, switch to this PC.", "local", None, ""),
    ("Use the local model", "local", None, ""),
    ("Switch over to the AI server.", "server", None, ""),
    ("use the A.I. server", "server", None, ""),
    ("Go back to auto.", "auto", None, ""),
    ("Switch to Claude and tell me the weather.", "claude", None, "tell me the weather."),
    ("switch to the server, then what time is it", "server", None, "what time is it"),
])
def test_parse_switch(text, mode, model, rest):
    sw = switching.parse(text)
    assert sw is not None and (sw.mode, sw.claude_model, sw.rest) == (mode, model, rest)


@pytest.mark.parametrize("text", [
    "use this PC to open Spotify",
    "What's the weather on the server?",
    "open the cloud console",
    "tell me about Claude Shannon",
])
def test_not_a_switch(text):
    assert switching.parse(text) is None


def test_status_question():
    assert switching.parse("Which AI are you using?").mode is None


class FakeClaude:
    def __init__(self):
        self.model, self.fast, self.fast_spent = "sonnet", False, 0.0

    fast_active = property(lambda self: self.fast and self.model == "opus")

    def set_options(self, model=None, fast=None):
        if model:
            self.model = model


def test_apply_updates_agent_and_hud():
    agent = SimpleNamespace(mode="auto", claude=FakeClaude(), claude_first=False)
    ctl = Controller(Hub(), voice_enabled=False)
    ctl.agent = agent
    assert switching.apply(switching.parse("use Claude Opus"), agent, ctl) == "Switching to Claude Opus."
    assert (agent.mode, ctl.mode, agent.claude.model) == ("claude", "claude", "opus")
    here = switching.LABELS["local"]                   # "this PC" on Windows, "this Mac" on a Mac
    assert switching.apply(switching.parse("switch to this PC"), agent) == f"Switching to {here}."
    assert agent.mode == "local"
    assert here in switching.apply(switching.parse("which AI are you using"), agent)


def test_claude_disabled():
    agent = SimpleNamespace(mode="auto", claude=None, claude_first=False)
    assert "isn't enabled" in switching.apply(switching.parse("switch to Claude"), agent)
    assert agent.mode == "auto"
