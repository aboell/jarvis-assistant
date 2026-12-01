"""Model details from Ollama and LM Studio, read-only, with plain-language advice."""

from jarvis import llm_info


class R:
    def __init__(self, data, code=200):
        self.data, self.status_code = data, code

    def json(self):
        return self.data


def test_ollama_details(monkeypatch):
    gets = {
        "/api/version": {"version": "0.40.1"},
        "/api/tags": {"models": [{"name": "qwen3.5:4b", "size": 3_400_000_000,
                                  "details": {"family": "qwen3", "parameter_size": "4.7B", "quantization_level": "Q4_K_M"}}]},
        "/api/ps": {"models": [{"name": "qwen3.5:4b", "context_length": 4096, "size": 4e9, "size_vram": 0},
                               {"name": "other:1b", "context_length": 8192}]},
    }
    posts = []
    monkeypatch.setattr(llm_info.httpx, "get", lambda url, timeout: R(gets[url.split(":11434")[1]]))

    def post(url, json, timeout):
        posts.append(url)
        return R({"capabilities": ["completion", "tools"], "model_info": {"qwen3.general": 1, "qwen3.context_length": 262144},
                  "parameters": "temperature 0.7\nnum_ctx 4096"})

    monkeypatch.setattr(llm_info.httpx, "post", post)
    d = llm_info.describe("http://localhost:11434/v1", "qwen3.5:4b")
    assert d["server"] == "Ollama 0.40.1" and d["found"] and d["parameters"] == "4.7B" and d["disk_gb"] == 3.4
    assert d["tools"] is True and d["thinking"] is False and d["trained_context"] == 262144 and d["set_context"] == 4096
    assert d["loaded"]["context"] == 4096 and d["loaded"]["on_gpu_pct"] == 0
    assert any("4,096 tokens" in a for a in d["advice"]) and any("other:1b" in a for a in d["advice"])
    assert posts == ["http://127.0.0.1:11434/api/show"]          # read-only: nothing but /api/show is posted


def test_lm_studio_details(monkeypatch):
    def get(url, timeout):
        if url.endswith("/api/version"):
            return R({}, 404)
        return R({"id": "gemma", "arch": "gemma4", "quantization": "Q4_K_M", "max_context_length": 131072,
                  "loaded_context_length": 8192, "state": "loaded", "capabilities": ["tool_use"]})

    monkeypatch.setattr(llm_info.httpx, "get", get)
    d = llm_info.describe("http://localhost:1234/v1", "gemma")
    assert d["server"] == "LM Studio" and d["tools"] is True and d["loaded"] == {"context": 8192} and d["advice"] == []


def test_missing_model_and_dead_server(monkeypatch):
    monkeypatch.setattr(llm_info.httpx, "get", lambda url, timeout: R({"version": "1"} if "version" in url else {"models": []}))
    monkeypatch.setattr(llm_info.httpx, "post", lambda url, json, timeout: R({}, 404))
    d = llm_info.describe("http://localhost:11434/v1", "nope")
    assert d["found"] is False and "isn't on this server" in d["advice"][0]

    def dead(url, timeout):
        raise OSError("refused")

    monkeypatch.setattr(llm_info.httpx, "get", dead)
    assert "error" in llm_info.describe("http://localhost:11434/v1", "x")
