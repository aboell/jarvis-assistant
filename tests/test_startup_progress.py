"""Start-up progress (startup_progress.StartupProgress) and Agent.warm_up's steps; no real servers."""
import time
from types import SimpleNamespace

from jarvis import agent as agent_mod
from jarvis.startup_progress import StartupProgress


def test_progress_shows_each_step_and_its_seconds(caplog):
    shown = []
    p = StartupProgress(shown.append, every=0.05)
    p.step("Loading the voice models")
    p.t0 -= 3                                          # as if it had taken 3 s so far
    time.sleep(0.2)
    p.step("Warming up the AI server (1 of 2)")
    total = p.done()
    assert shown[0] == "Loading the voice models"
    assert any(s.startswith("Loading the voice models · ") and s.endswith(" s") for s in shown)
    assert "Warming up the AI server (1 of 2)" in shown
    assert "startup: Loading the voice models took" in caplog.text
    assert "startup: ready after" in caplog.text and total >= 0
    n = len(shown)
    time.sleep(0.15)
    assert len(shown) == n                             # nothing more after done()


def test_warm_up_reports_steps_and_skips_a_server_that_doesnt_answer(monkeypatch):
    a = object.__new__(agent_mod.Agent)
    up, down = SimpleNamespace(base_url="http://up/v1"), SimpleNamespace(base_url="http://down/v1")
    a.backends = [("primary", down, "big-model", ""), ("fallback", up, "small-model", "")]
    a.claude, a.chatgpt = SimpleNamespace(warm=lambda prompt: None), None
    a.cfg = SimpleNamespace(llm=SimpleNamespace(ollama_context=0))
    a.voice = False
    warmed = []
    a._primary_busy_elsewhere = lambda: None
    a._answers = lambda client: client is up
    a._warm = lambda backend, prefixes: warmed.append(backend[0]) or True
    a._warm_prefixes = lambda: [(False, False)]
    a._system_prompt = lambda *x: "sys"
    steps = []
    a.warm_up(progress=steps.append)
    assert warmed == ["fallback"]                      # the server that doesn't answer isn't waited on
    assert steps == ["Checking the AI server (big-model) (1 of 3)",
                     "Skipped the AI server (big-model): it doesn't answer (1 of 3)",
                     "Checking the fallback model (small-model) (2 of 3)",
                     "Warming up the fallback model (small-model) (2 of 3)",
                     "Starting Claude (3 of 3)"]
