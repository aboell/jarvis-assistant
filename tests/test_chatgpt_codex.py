"""ChatGPT tier via the Codex CLI: plan sign-in only, Codex's own tools off, Jarvis's tools via the bridge."""

import io
import json

import pytest

from jarvis import chatgpt_codex as cg


class Tools:
    def schemas(self):
        return []

    def run(self, name, args):
        return "ok"


@pytest.fixture()
def codex(tmp_path, monkeypatch):
    monkeypatch.setattr(cg, "WORK_DIR", tmp_path / "cwd")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-should-not-pass")
    c = cg.CodexChatGPT({"enabled": True, "exe": "codex.exe"}, Tools())
    monkeypatch.setattr(c.bridge, "start", lambda: None)
    c.bridge.port = 5555
    return c


def test_command_is_locked_down(codex):
    cmd = codex.command("C:/x/instructions.md")
    joined = " ".join(cmd)
    assert cmd[:2] == ["codex.exe", "exec"] and cmd[-1] == "-"
    for must in ('forced_login_method="chatgpt"', 'approval_policy="never"', 'web_search="disabled"',
                 "--ignore-user-config", "--ephemeral", "read-only", "features.shell_tool=false",
                 "features.computer_use=false", 'mcp_servers.jarvis.url="http://127.0.0.1:5555/mcp"',
                 'mcp_servers.jarvis.bearer_token_env_var="JARVIS_MCP_TOKEN"', 'model_reasoning_effort="low"'):
        assert must in joined, must
    assert "-m" not in cmd                                     # "" model: Codex's default for the plan
    env = codex._env()
    assert "OPENAI_API_KEY" not in env and env["JARVIS_MCP_TOKEN"] == codex.bridge.token


def test_events():
    line = lambda d: json.dumps(d)  # noqa: E731
    assert cg.parse_event(line({"type": "item.completed", "item": {"type": "agent_message", "text": "Hi"}})) == ("text", "Hi")
    assert cg.parse_event(line({"type": "turn.completed", "usage": {"input_tokens": 5}})) == ("usage", {"input_tokens": 5})
    assert cg.parse_event(line({"type": "turn.failed", "error": {"message": "limit"}})) == ("error", "limit")
    assert cg.parse_event(line({"type": "error", "message": "Reconnecting... 2/5"})) is None
    assert cg.parse_event("not json") is None


def test_status_needs_a_chatgpt_sign_in(codex, monkeypatch):
    def run(out):
        monkeypatch.setattr(cg.subprocess, "run", lambda *a, **k: type("P", (), {"stdout": out, "stderr": ""})())
        codex._status_cache = None
        return codex.status()["status"]

    assert run("Logged in using ChatGPT") == "online"
    assert run("Logged in using an API key - sk-***") == "missing"
    assert run("Not logged in") == "offline"


def test_ask_returns_the_final_message(codex, monkeypatch):
    monkeypatch.setattr(codex, "status", lambda: {"status": "online", "detail": ""})
    events = [{"type": "thread.started"}, {"type": "item.completed", "item": {"type": "agent_message", "text": "One moment."}},
              {"type": "item.completed", "item": {"type": "mcp_tool_call", "tool": "get_time"}},
              {"type": "item.completed", "item": {"type": "agent_message", "text": "It's noon."}},
              {"type": "turn.completed", "usage": {"input_tokens": 900, "output_tokens": 12}}]
    seen = {}

    class P:
        def __init__(self, cmd, **kw):
            seen["cmd"], seen["env"] = cmd, kw["env"]
            self.stdin, self.stdout, self.returncode = io.StringIO(), io.StringIO("\n".join(map(json.dumps, events))), 0
            self.stderr = io.StringIO()

        def wait(self, timeout=None):
            return 0

        def kill(self):
            pass

    monkeypatch.setattr(cg.subprocess, "Popen", P)
    spoken = []
    out = codex.ask("You are Jarvis.", [{"role": "user", "content": "What time is it?"}], spoken.append)
    assert out == "It's noon." and spoken == ["It's noon."]
    assert codex.last_turn["usage"]["output_tokens"] == 12
    assert (cg.WORK_DIR / "instructions.md").read_text(encoding="utf-8").startswith("You are Jarvis.")


def test_ask_refuses_without_a_plan_sign_in(codex, monkeypatch):
    monkeypatch.setattr(codex, "status", lambda: {"status": "missing", "detail": "signed in with an API key"})
    with pytest.raises(RuntimeError, match="API key"):
        codex.ask("x", [{"role": "user", "content": "hi"}])
