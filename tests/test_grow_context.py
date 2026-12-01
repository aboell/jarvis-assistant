"""An existing install whose Ollama model has too little context gets a 16k copy, switched to and saved."""

import types

from jarvis import agent as agent_mod
from jarvis import config_editor, setup_wizard


class _Resp:
    status_code = 200


def make_agent(monkeypatch, created, saved, ollama=True):
    a = object.__new__(agent_mod.Agent)
    client = types.SimpleNamespace(base_url="http://localhost:11434/v1/")
    a.backends = [("primary", client, "qwen3.5:4b", "none")]
    a.cfg = types.SimpleNamespace(llm=types.SimpleNamespace(model="qwen3.5:4b"))
    a.on_event = lambda e: created.append(("notice", e["text"]))
    resp = _Resp()
    resp.status_code = 200 if ollama else 404
    monkeypatch.setattr("httpx.get", lambda url, timeout: resp)

    def make_copy(url, model, n):
        created.append(("create", model, n))
        return f"{model}-{n // 1024}k"

    monkeypatch.setattr(setup_wizard, "ollama_with_context", make_copy)
    monkeypatch.setattr(config_editor, "apply_changes", lambda ch: saved.append(ch))
    return a


CTX = Exception("Error code: 400 - the prompt is longer than the context length currently available to the model")


def test_switches_to_a_16k_copy_and_saves_it(monkeypatch):
    created, saved = [], []
    a = make_agent(monkeypatch, created, saved)
    assert a._grow_context("primary", CTX) is True
    assert a.backends[0][2] == "qwen3.5:4b-16k" and a.cfg.llm.model == "qwen3.5:4b-16k"
    assert saved == [{"llm.model": "qwen3.5:4b-16k"}]
    assert ("create", "qwen3.5:4b", 16384) in created and any(c[0] == "notice" for c in created)
    assert a._grow_context("primary", CTX) is False          # only tried once


def test_leaves_other_errors_and_servers_alone(monkeypatch):
    created, saved = [], []
    a = make_agent(monkeypatch, created, saved)
    assert a._grow_context("primary", Exception("Connection error.")) is False
    b = make_agent(monkeypatch, created, saved, ollama=False)      # LM Studio: no /api/version
    assert b._grow_context("primary", CTX) is False
    assert saved == [] and not any(c[0] == "create" for c in created)
