"""Model-server errors with a known fix are explained; the HUD names where each AI runs."""

from jarvis.agent import backend_label, explain_llm_error


def test_context_too_small_is_explained():
    e = Exception("Error code: 400 - the prompt is longer than the context length currently available to the model")
    assert "Context length to 16k" in explain_llm_error(e)
    assert explain_llm_error(Exception("Connection error.")) is None


def test_labels_say_where_the_ai_runs():
    assert backend_label("http://localhost:11434/v1") == "OLLAMA · THIS PC"
    assert backend_label("http://127.0.0.1:1234/v1") == "LM STUDIO · THIS PC"
    assert backend_label("http://localhost:11435/v1", {"ssh_host": "gpu-box", "local_port": 11435,
                                                       "remote_port": 11434}) == "OLLAMA · VIA SSH GPU-BOX"
    assert backend_label("http://192.168.1.20:8080/v1") == "AI SERVER · 192.168.1.20"
