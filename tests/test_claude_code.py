import json
import urllib.error
import urllib.request

from jarvis.agent import Agent
from jarvis.claude_code import ToolBridge, parse_stream_line, render_transcript
from jarvis.config import load_config
from jarvis.tools import ToolRegistry, params


def test_parse_stream_line():
    delta = {"type": "stream_event", "event": {"type": "content_block_delta",
                                                "delta": {"type": "text_delta", "text": "Hi"}}}
    assert parse_stream_line(json.dumps(delta)) == ("text", "Hi")
    res = {"type": "result", "result": "Done", "is_error": False}
    assert parse_stream_line(json.dumps(res))[0] == "result"
    assert parse_stream_line('{"type":"system","subtype":"init"}') is None
    assert parse_stream_line("not json") is None
    assert parse_stream_line("") is None


def test_render_transcript():
    assert render_transcript([{"role": "user", "content": "Hello"}]) == "Hello"
    h = [
        {"role": "user", "content": "Weather?"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "get_weather", "arguments": "{}"}}]},
        {"role": "tool", "content": "34F clear"},
        {"role": "assistant", "content": "It's 34 and clear."},
        {"role": "user", "content": "And tomorrow?"},
    ]
    t = render_transcript(h)
    assert "User: Weather?" in t and "get_weather" in t and "34F clear" in t
    assert t.rstrip().endswith("Reply to the user's last message.")
    assert t.index("And tomorrow?") > t.index("It's 34")


class _FakeClaude:
    model = "sonnet"
    auto_fallback = True

    def __init__(self):
        self.calls = []

    def ask(self, system_prompt, history, on_text=None):
        self.calls.append(history[-1]["content"])
        if on_text:
            on_text("from claude")
        return "from claude"


class _DeadClient:
    def __init__(self):
        from types import SimpleNamespace as NS

        self.chat = NS(completions=NS(create=self._create))

    def _create(self, **kw):
        from openai import APIConnectionError
        import httpx

        raise APIConnectionError(request=httpx.Request("POST", "http://x"))


def _agent():
    from jarvis import config as _config
    cfg = _config.load_config(_config.EXAMPLE_CONFIG)  # hermetic: a developer's config.toml must not leak into tests
    cfg.llm.ollama_context = 0
    a = Agent(cfg, ToolRegistry())
    a.claude = _FakeClaude()
    return a


def test_claude_mode_routes_to_claude():
    a = _agent()
    a.mode = "claude"
    assert a.ask("hi") == "from claude"
    assert a.last_backend == "claude"
    assert a.history[-1] == {"role": "assistant", "content": "from claude"}


def test_auto_uses_claude_only_when_all_local_fail():
    a = _agent()
    a.backends = [("primary", _DeadClient(), "big", ""), ("fallback", _DeadClient(), "small", "none")]
    assert a.ask("hi") == "from claude"
    a.order = ["local"]                      # Claude left out of AUTO ([llm] order)
    a.mode = "auto"
    try:
        a.ask("again")
        raise AssertionError("expected the local failure to surface")
    except Exception as e:
        assert "Connection" in type(e).__name__ or "connection" in str(e).lower()


def test_claude_first_uses_claude_then_falls_back_to_local():
    a = _agent()
    a.claude_first = True
    assert a.ask("hi") == "from claude"

    class _Broken(_FakeClaude):
        def ask(self, *args, **kw):
            raise RuntimeError("plan limit reached")

    a.claude = _Broken()
    a.claude_first = True
    from tests.test_fallback import _Client  # fake local backends

    a.backends = [("primary", _Client("from server", 0.0), "big", "")]
    assert a.ask("hi again") == "from server"


def test_warm_session_recaps_turns_it_missed():
    from jarvis.claude_code import ClaudeCode

    cc = ClaudeCode({"model": "sonnet"}, ToolRegistry())
    cc.exe = "claude"
    sent = []

    class _S:
        synced, turns, started_day = 0, 0, __import__("time").strftime("%Y-%m-%d")
        config = ("sonnet", False)

        def alive(self): return True
        def start(self, sp): self.synced = 0
        def ask(self, message, on_text, timeout):
            sent.append(message)
            return "ok"

    cc.session = _S()
    h = [{"role": "user", "content": "first"}]
    cc._ask_warm("sys", h, None)                     # Claude answers turn 1
    h += [{"role": "assistant", "content": "ok"},
          {"role": "user", "content": "local question"}, {"role": "assistant", "content": "local answer"},
          {"role": "user", "content": "back to claude"}]
    cc._ask_warm("sys", h, None)
    assert sent[0] == "first"
    assert "local question" in sent[1] and "local answer" in sent[1]
    assert sent[1].rstrip().endswith("back to claude") and "first" not in sent[1]
    h += [{"role": "assistant", "content": "ok"}, {"role": "user", "content": "next"}]
    cc._ask_warm("sys", h, None)
    assert sent[2] == "next"                        # nothing missed -> plain message


def test_fast_mode_flag_only_for_opus(tmp_path):
    from jarvis.claude_code import ClaudeCode

    cc = ClaudeCode({"model": "sonnet", "fast": True}, ToolRegistry())
    cc.exe = "claude"
    sf = tmp_path / "s.txt"
    assert not cc.fast_active and "--settings" not in cc._base_cmd(sf)   # Sonnet can't be fast
    cc.set_options(model="opus")
    cmd = cc._base_cmd(sf)
    assert cc.fast_active and cmd[cmd.index("--settings") + 1] == '{"fastMode": true}'
    cc.set_options(fast=False)
    assert "--settings" not in cc._base_cmd(sf)
    cc.set_options(model="gpt-4")                                       # ignored
    assert cc.model == "opus"
    cc._record_turn(1.2, 0.05, {}, fast=True)
    cc._record_turn(1.0, 0.04, {}, fast=False)                          # plan usage: not counted
    assert round(cc.fast_spent, 2) == 0.05


def test_tool_bridge_requires_token_and_lists_tools():
    reg = ToolRegistry()
    reg.add("ping", "Reply pong", params(), lambda: "pong")
    b = ToolBridge(reg)
    b.start()
    try:
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}).encode()
        hdr = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
               "MCP-Protocol-Version": "2025-06-18"}
        try:
            urllib.request.urlopen(urllib.request.Request(b.url, body, hdr), timeout=5)
            raise AssertionError("expected 401 without token")
        except urllib.error.HTTPError as e:
            assert e.code == 401
        cfg = json.loads(b.mcp_config())["mcpServers"]["jarvis"]
        assert cfg["url"].startswith("http://127.0.0.1:") and cfg["headers"]["Authorization"].startswith("Bearer ")
    finally:
        b.stop()
