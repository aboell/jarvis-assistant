"""What a model server says about a model: size, quantization, context (trained / set / loaded), memory,
and whether it can use tools. Read-only: nothing is loaded or changed.

Ollama: /api/version, /api/tags, /api/show, /api/ps. LM Studio: /api/v0/models. Anything else that speaks the
OpenAI API: only whether /v1/models lists the model.
"""

from __future__ import annotations

import re

import httpx
from .persona import name as _name

MIN_CONTEXT = 8192


def _gb(n) -> float | None:
    return round(n / 1e9, 1) if isinstance(n, (int, float)) and n else None


def _get(url: str, timeout: float = 4.0, headers: dict | None = None):
    r = httpx.get(url, timeout=timeout, **({"headers": headers} if headers else {}))
    return r.json() if r.status_code == 200 else None


def describe(base_url: str, model: str, api_key: str = "") -> dict:
    """Everything the server will say about `model`, plus plain-language advice."""
    out: dict = {"model": model, "url": base_url, "server": None, "found": None, "advice": []}
    hdr = {"Authorization": f"Bearer {api_key}"} if api_key else None
    # 127.0.0.1, not localhost: Windows tries IPv6 first, which costs ~2 s per request when nothing listens there
    base_url = base_url.replace("//localhost:", "//127.0.0.1:")
    root = base_url.rstrip("/").removesuffix("/v1")
    try:
        ver = _get(root + "/api/version", 3)
    except Exception:  # noqa: BLE001
        ver = None
    try:
        if ver and "version" in ver:
            out["server"] = f"Ollama {ver['version']}"
            _ollama(root, model, out)
        else:
            lms = None
            try:
                lms = _get(f"{root}/api/v0/models/{model}", 3)
            except Exception:  # noqa: BLE001
                pass
            if lms and lms.get("id"):
                out["server"] = "LM Studio"
                _lmstudio(lms, out)
            else:
                listed = _get(base_url.rstrip("/") + "/models", headers=hdr)
                if listed is None:
                    out["error"] = "The server didn't answer."
                    return out
                out["server"] = "OpenAI-compatible server"
                out["found"] = model in [m.get("id") for m in listed.get("data", [])]
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {e}"[:200]
        return out
    _advise(out)
    return out


def _ollama(root: str, model: str, out: dict) -> None:
    tags = (_get(root + "/api/tags") or {}).get("models", [])
    tag = next((m for m in tags if model in (m.get("name"), m.get("model"))), None)
    out["found"] = tag is not None
    if tag:
        d = tag.get("details") or {}
        out.update(family=d.get("family"), parameters=d.get("parameter_size"),
                   quantization=d.get("quantization_level"), disk_gb=_gb(tag.get("size")))
    r = httpx.post(root + "/api/show", json={"model": model}, timeout=6)
    if r.status_code == 200:
        show = r.json()
        caps = show.get("capabilities") or []
        if caps:
            out.update(tools="tools" in caps, thinking="thinking" in caps, vision="vision" in caps)
        info = show.get("model_info") or {}
        trained = next((v for k, v in info.items() if k.endswith(".context_length")), None)
        out["trained_context"] = trained
        m = re.search(r"^num_ctx\s+(\d+)", show.get("parameters") or "", re.M)
        out["set_context"] = int(m.group(1)) if m else None      # None: the server's default applies
    ps = (_get(root + "/api/ps") or {}).get("models", [])
    loaded = next((m for m in ps if model in (m.get("name"), m.get("model"))), None)
    if loaded:
        size, vram = loaded.get("size") or 0, loaded.get("size_vram") or 0
        out["loaded"] = {"context": loaded.get("context_length"), "memory_gb": _gb(size),
                         "on_gpu_pct": round(100 * vram / size) if size else None,
                         "until": loaded.get("expires_at")}
    else:
        out["loaded"] = None
    out["others_loaded"] = [m.get("name") for m in ps if m is not loaded]


def _lmstudio(m: dict, out: dict) -> None:
    out.update(found=True, family=m.get("arch"), quantization=m.get("quantization"),
               trained_context=m.get("max_context_length"), set_context=None)
    caps = m.get("capabilities")
    if isinstance(caps, list):
        out["tools"] = "tool_use" in caps
    loaded = m.get("state") == "loaded"
    out["loaded"] = {"context": m.get("loaded_context_length")} if loaded else None


LOCAL_SERVERS = {"Ollama on this PC": "http://localhost:11434/v1", "LM Studio on this PC": "http://localhost:1234/v1"}
WANT_CONTEXT = 16384


def _norm(url: str) -> str:
    return url.replace("//localhost:", "//127.0.0.1:").rstrip("/")


def _models_at(url: str, api_key: str = "") -> list[str]:
    hdr = {"Authorization": f"Bearer {api_key}"} if api_key else None
    try:
        d = _get(_norm(url) + "/models", 2, hdr)
        return [m.get("id") for m in (d or {}).get("data", []) if m.get("id")]
    except Exception:  # noqa: BLE001
        return []


def suggest(described: list[dict], llm: dict) -> None:
    """Add "suggest" to each backend described: setting changes that match what the servers report.
    Each is {key, value | choices, reason} or {action: "grow", ...}; the HUD asks before applying any."""
    has_fallback = any(d.get("role") == "fallback" for d in described)
    for d in described:
        out, prefix = [], "llm." if d.get("role") == "primary" else "llm.fallback."
        url, model = d.get("url", ""), d.get("model", "")
        if d.get("found") is False or d.get("error"):
            for name, local in LOCAL_SERVERS.items():
                if _norm(local) != _norm(url) and model in _models_at(local):
                    out.append({"key": prefix + "base_url", "value": local,
                                "reason": f"{model} is on {name} ({local}); this address reaches "
                                          f"{d.get('server') or 'a different server'}."})
            if not out:
                here = _models_at(url)
                if here:
                    base = model.split(":")[0]
                    best = next((m for m in here if m.split(":")[0] == base), here[0])
                    out.append({"key": prefix + "model", "value": best, "choices": here,
                                "reason": f"{model} isn't on this server. Pick one it has."})
        server = d.get("server") or ""
        loaded = (d.get("loaded") or {}).get("context")
        if (d.get("role") == "primary" and has_fallback and server.startswith("Ollama") and loaded
                and int(llm.get("ollama_context") or 0) != int(loaded)):
            out.append({"key": "llm.ollama_context", "value": int(loaded),
                        "reason": f"The server has {model} loaded with {loaded:,} tokens; ollama_context should match "
                                  f"so {_name()} can tell when another job changed it."})
        ctx = loaded or d.get("set_context")
        if server.startswith("Ollama") and d.get("found") and ctx and ctx < WANT_CONTEXT:
            out.append({"action": "grow", "key": prefix + "model", "url": url, "model": model,
                        "reason": f"{model} has {ctx:,} tokens of context; {_name()} works best with 16k. Make a 16k copy "
                                  "on that Ollama server (shares the model's files) and use it?"})
        d["suggest"] = out


def _advise(out: dict) -> None:
    a = out["advice"]
    if out.get("found") is False:
        a.append(f"{out['model']} isn't on this server.")
        return
    if out.get("tools") is False:
        a.append(f"This model can't use tools, which {_name()} needs: pick one that can.")
    ctx = (out.get("loaded") or {}).get("context") or out.get("set_context")
    if ctx and ctx < MIN_CONTEXT:
        a.append(f"It has only {ctx:,} tokens of context; {_name()} needs at least {MIN_CONTEXT:,} (16k is best).")
    if out.get("loaded") is None and out.get("found"):
        a.append("Not loaded right now: the first question loads it, which takes a moment.")
    others = out.get("others_loaded") or []
    if others:
        a.append(f"Also loaded on this server: {', '.join(others)}.")
