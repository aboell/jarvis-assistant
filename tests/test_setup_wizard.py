"""First-run setup: answers saved into config.toml; texts stay off unless chosen; only local AI servers."""

import tomllib

import pytest

from jarvis import config_editor as ce
from jarvis import setup_wizard as sw
from jarvis.config import ConfigError

EXAMPLE = '''[assistant]
name = "Jarvis"
# How Jarvis addresses you
user_name = ""
home_location = ""
units = "imperial"

[llm]
base_url = "http://localhost:1234/v1"
model = "m"

[voice]
input_device = ""
output_device = ""
'''


@pytest.fixture()
def cfg(tmp_path, monkeypatch):
    example = tmp_path / "config.example.toml"
    example.write_text(EXAMPLE, encoding="utf-8")
    target = tmp_path / "config.toml"
    monkeypatch.setattr(ce, "DEFAULT_CONFIG", target)
    monkeypatch.setattr(ce, "EXAMPLE_CONFIG", example)
    monkeypatch.setattr(ce, "BACKUPS", tmp_path / "backups")
    monkeypatch.setattr(ce, "load_config", lambda path: None)
    return target


def answers(**kw):
    a = {"name": "Friday", "address": "Sam", "location": "Springfield, Illinois", "units": "metric",
         "ai": "local", "url": "http://localhost:11434/v1", "model": "qwen3:8b"}
    a.update(kw)
    return a


def test_first_run_creates_config_from_the_example(cfg):
    sw.save(answers())
    text = cfg.read_text(encoding="utf-8")
    d = tomllib.loads(text)
    assert d["assistant"] == {"name": "Friday", "user_name": "Sam", "home_location": "Springfield, Illinois",
                              "units": "metric"}
    assert d["llm"]["base_url"] == "http://localhost:11434/v1" and d["llm"]["model"] == "qwen3:8b"
    assert d["texts"] == {"enabled": False, "announce": False}              # private: off unless chosen
    assert "# How Jarvis addresses you" in text                               # the example's notes stay


def test_texts_announce_needs_show(cfg):
    sw.save(answers(texts_show=False, texts_announce=True))
    assert tomllib.loads(cfg.read_text(encoding="utf-8"))["texts"] == {"enabled": False, "announce": False}
    sw.save(answers(texts_show=True, texts_announce=True))
    assert tomllib.loads(cfg.read_text(encoding="utf-8"))["texts"] == {"enabled": True, "announce": True}


def test_ssh_and_claude_choices(cfg):
    sw.save(answers(ai="ssh", ssh_host="gpu-box", model="llama3", local_port="11435", remote_port="11434"))
    d = tomllib.loads(cfg.read_text(encoding="utf-8"))
    assert d["llm"]["tunnel"] == {"ssh_host": "gpu-box", "local_port": 11435, "remote_port": 11434}
    assert d["llm"]["base_url"] == "http://localhost:11435/v1"
    sw.save(answers(ai="claude", model=""))
    d = tomllib.loads(cfg.read_text(encoding="utf-8"))
    assert d["llm"]["claude"] == {"enabled": True, "prefer": "claude"} and "tunnel" in d["llm"]


def test_bad_answers_are_refused(cfg):
    with pytest.raises(ConfigError):
        sw.save(answers(ai="ssh", ssh_host=""))
    with pytest.raises(ConfigError):
        sw.save(answers(model=""))
    with pytest.raises(ConfigError):
        sw.save(answers(ai="network", url="https://api.example.com/v1"))   # public: not allowed
    assert not cfg.exists()


def test_probe_refuses_public_servers(monkeypatch):
    called = []
    monkeypatch.setattr(sw.httpx, "get", lambda *a, **k: called.append(a))
    assert "own network" in sw.probe("https://api.example.com/v1")["error"]
    assert "web address" in sw.probe("localhost:1234")["error"]
    assert called == []


def test_probe_lists_models_and_tests_one(monkeypatch):
    class R:
        def __init__(self, data):
            self.data = data

        def raise_for_status(self):
            pass

        def json(self):
            return self.data

    monkeypatch.setattr(sw.httpx, "get", lambda url, timeout: R({"data": [{"id": "b"}, {"id": "a"}]}))
    monkeypatch.setattr(sw.httpx, "post", lambda url, timeout, json: R({"choices": [{"message": {"content": " ready "}}]}))
    assert sw.probe("http://localhost:1234/v1") == {"models": ["a", "b"]}
    out = sw.probe("http://localhost:1234/v1", "a")
    assert out["ok"] and out["reply"] == "ready"


def test_test_flags_a_too_small_context(monkeypatch):
    class R:
        def __init__(self, data, code=200):
            self.data, self.status_code = data, code

        def raise_for_status(self):
            pass

        def json(self):
            return self.data

    def get(url, timeout):
        if url.endswith("/api/ps"):
            return R({"models": [{"name": "qwen3.5:4b", "context_length": 4096}]})
        return R({"data": [{"id": "qwen3.5:4b"}]})

    monkeypatch.setattr(sw.httpx, "get", get)
    monkeypatch.setattr(sw.httpx, "post", lambda url, timeout, json: R({"choices": [{"message": {"content": "ready"}}]}))
    out = sw.probe("http://localhost:11434/v1", "qwen3.5:4b")
    assert out["ok"] is False and out["context"] == 4096 and "16k" in out["error"]
