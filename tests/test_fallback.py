import time
from types import SimpleNamespace as NS

from jarvis.agent import Agent
from jarvis.config import load_config
from jarvis.tools import ToolRegistry


def _chunk(text):
    return NS(choices=[NS(delta=NS(content=text, tool_calls=None))])


class _Stream:
    def __init__(self, texts, delay_first):
        self.texts, self.delay_first, self.closed = texts, delay_first, False

    def __iter__(self):
        time.sleep(self.delay_first)  # time until the first token
        for t in self.texts:
            if self.closed:
                return
            yield _chunk(t)

    def close(self):
        self.closed = True


class _Client:
    def __init__(self, reply, delay_first):
        self.reply, self.delay_first, self.calls = reply, delay_first, 0
        self.chat = NS(completions=NS(create=self._create))

    def _create(self, **kw):
        self.calls += 1
        return _Stream([self.reply], self.delay_first)


def _agent(primary_delay):
    cfg = load_config()
    cfg.llm.first_token_timeout = 0.5
    cfg.llm.slow_backoff_seconds = 30
    cfg.llm.ollama_context = 0  # no real /api/ps calls unless a test enables it
    a = Agent(cfg, ToolRegistry())
    primary = _Client("from server", primary_delay)
    fallback = _Client("from gemma", 0.0)
    a.backends = [("primary", primary, "big", ""), ("fallback", fallback, "small", "none")]
    return a, primary, fallback


def test_fast_primary_is_used():
    a, p, f = _agent(primary_delay=0.0)
    assert a.ask("hi") == "from server"
    assert f.calls == 0


def test_slow_primary_falls_back_and_backs_off():
    a, p, f = _agent(primary_delay=2.0)
    t = time.perf_counter()
    assert a.ask("hi") == "from gemma"
    assert time.perf_counter() - t < 1.5          # waited ~timeout, not the full 2 s
    assert a.last_backend == "fallback"
    # within the back-off window the slow server isn't tried again
    assert a.ask("again") == "from gemma"
    assert p.calls == 1 and f.calls == 2


def _ps(monkeypatch, models):
    class R:
        def raise_for_status(self): pass
        def json(self): return {"models": models}
    monkeypatch.setattr("httpx.get", lambda url, timeout=None: R())


def test_neighbor_check_skips_server_used_by_other_job(monkeypatch):
    a, p, f = _agent(primary_delay=0.0)
    a.cfg.llm.ollama_context = 32768
    a.cfg.llm.model = "big"
    _ps(monkeypatch, [{"name": "big", "context_length": 262144}])
    assert a.ask("hi") == "from gemma"
    assert p.calls == 0               # never sent to the server, so no forced reload


def test_neighbor_check_allows_own_runner_or_idle(monkeypatch):
    a, p, f = _agent(primary_delay=0.0)
    a.cfg.llm.ollama_context = 32768
    a.cfg.llm.model = "big"
    _ps(monkeypatch, [{"name": "big", "context_length": 32768}])
    assert a.ask("hi") == "from server"
    a._ps_cache = None
    _ps(monkeypatch, [])              # nothing loaded: GPU idle, fine to use
    assert a.ask("hi again") == "from server"


def test_neighbor_check_other_model_loaded(monkeypatch):
    a, p, f = _agent(primary_delay=0.0)
    a.cfg.llm.ollama_context = 32768
    a.cfg.llm.model = "big"
    _ps(monkeypatch, [{"name": "llama3.1:8b", "context_length": 32768}])
    assert a.ask("hi") == "from gemma" and p.calls == 0


def test_primary_retried_after_backoff():
    a, p, f = _agent(primary_delay=2.0)
    a.ask("hi")
    a._primary_down_until = 0          # back-off expired
    p.delay_first = 0.0                # server is free again
    assert a.ask("now?") == "from server"
