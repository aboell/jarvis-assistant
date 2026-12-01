"""AUTO's order ([llm] order): one list for local models, Claude and ChatGPT; older per-tier settings still work."""

import types

import pytest

from jarvis import agent as agent_mod
from jarvis.agent import auto_order


def llm(**kw):
    base = {"order": [], "claude": {}, "chatgpt": {}}
    base.update(kw)
    return types.SimpleNamespace(**base)


def test_order_setting_wins_and_is_cleaned():
    assert auto_order(llm(order=["ChatGPT", "local", "chatgpt", "nonsense", "claude"])) == ["chatgpt", "local", "claude"]
    assert auto_order(llm(order=["bogus"])) == ["local"]


def test_older_per_tier_settings_still_work():
    assert auto_order(llm()) == ["local"]
    on = {"enabled": True}
    assert auto_order(llm(claude=on, chatgpt=on)) == ["local", "claude", "chatgpt"]
    assert auto_order(llm(claude=on, chatgpt={"enabled": True, "prefer": "chatgpt"})) == ["chatgpt", "local", "claude"]
    assert auto_order(llm(claude={"enabled": True, "auto_fallback": False}, chatgpt=on)) == ["local", "chatgpt"]


def test_claude_first_switch_moves_claude():
    a = object.__new__(agent_mod.Agent)
    a.order = ["local", "claude", "chatgpt"]
    assert a.claude_first is False
    a.claude_first = True
    assert a.order == ["claude", "local", "chatgpt"] and a.claude_first
    a.claude_first = False
    assert a.order == ["local", "claude", "chatgpt"]


class Tier:
    def __init__(self, name, log, ok=True):
        self.name, self.log, self.ok = name, log, ok


@pytest.fixture()
def routed(monkeypatch):
    """An Agent whose tiers just record that they were asked."""
    asked = []
    a = object.__new__(agent_mod.Agent)
    a.claude, a.chatgpt = object(), object()
    a.history = []

    def tier(name, ok):
        def ask(on_text, raise_errors=False):
            asked.append(name)
            if not ok[name]:
                if raise_errors:
                    raise RuntimeError(f"{name} down")
                return f"I couldn't reach {name}"
            return f"{name} answered"
        return ask

    ok = {"claude": True, "chatgpt": True}
    a._ask_claude, a._ask_chatgpt = tier("claude", ok), tier("chatgpt", ok)
    return a, asked, ok


def test_chain_goes_down_the_list(routed):
    a, asked, ok = routed
    ok["claude"] = False
    assert a._cloud_chain(["claude", "chatgpt"], None, last_resort=False) == "chatgpt answered"
    assert asked == ["claude", "chatgpt"]
    ok["chatgpt"] = False
    assert a._cloud_chain(["claude", "chatgpt"], None, last_resort=False) is None
    assert a._cloud_chain(["claude", "chatgpt"], None, last_resort=True) == "I couldn't reach chatgpt"
    a.chatgpt = None                                           # not enabled: skipped
    asked.clear()
    a._cloud_chain(["chatgpt", "claude"], None, last_resort=True)
    assert asked == ["claude"]
