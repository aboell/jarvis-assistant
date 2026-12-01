"""CHECK AI MODELS suggests setting changes that match what the servers report (applied only after asking)."""

from jarvis import llm_info


def test_wrong_address_points_at_the_server_that_has_the_model(monkeypatch):
    lists = {"http://127.0.0.1:11434/v1": ["qwen3.5:4b-16k"], "http://127.0.0.1:1234/v1": [],
             "http://127.0.0.1:11435/v1": ["qwen3-coder:30b"]}
    monkeypatch.setattr(llm_info, "_models_at", lambda url: lists[llm_info._norm(url)])
    d = [{"role": "primary", "url": "http://127.0.0.1:11435/v1", "model": "qwen3-coder:30b", "found": True,
          "server": "Ollama 0.40", "loaded": {"context": 131072}},
         {"role": "fallback", "url": "http://localhost:11435/v1", "model": "qwen3.5:4b-16k", "found": False,
          "server": "Ollama 0.40"}]
    llm_info.suggest(d, {"ollama_context": 0})
    assert d[1]["suggest"][0]["key"] == "llm.fallback.base_url"
    assert d[1]["suggest"][0]["value"] == "http://localhost:11434/v1"
    assert d[0]["suggest"] == [{"key": "llm.ollama_context", "value": 131072, "reason": d[0]["suggest"][0]["reason"]}]


def test_missing_model_offers_the_servers_models(monkeypatch):
    monkeypatch.setattr(llm_info, "_models_at", lambda url: ["qwen3:8b", "llama3:8b"] if "9999" in url else [])
    d = [{"role": "primary", "url": "http://127.0.0.1:9999/v1", "model": "qwen3:4b", "found": False}]
    llm_info.suggest(d, {})
    s = d[0]["suggest"][0]
    assert s["key"] == "llm.model" and s["value"] == "qwen3:8b" and s["choices"] == ["qwen3:8b", "llama3:8b"]


def test_small_ollama_context_offers_a_16k_copy(monkeypatch):
    monkeypatch.setattr(llm_info, "_models_at", lambda url: [])
    d = [{"role": "primary", "url": "http://127.0.0.1:11434/v1", "model": "qwen3.5:4b", "found": True,
          "server": "Ollama 0.40", "loaded": {"context": 4096}}]
    llm_info.suggest(d, {"ollama_context": 0})       # no fallback: ollama_context isn't suggested
    assert [s.get("action") for s in d[0]["suggest"]] == ["grow"]
    assert d[0]["suggest"][0]["key"] == "llm.model"


def test_nothing_to_suggest_when_all_is_well(monkeypatch):
    monkeypatch.setattr(llm_info, "_models_at", lambda url: [])
    d = [{"role": "primary", "url": "http://127.0.0.1:1234/v1", "model": "gemma", "found": True,
          "server": "LM Studio", "loaded": {"context": 16384}}]
    llm_info.suggest(d, {})
    assert d[0]["suggest"] == []
