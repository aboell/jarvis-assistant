"""What a model server says about a model: size, quantization, context (trained / set / loaded), memory,
and whether it can use tools. Read-only: nothing is loaded or changed.

Ollama: /api/version, /api/tags, /api/show, /api/ps. LM Studio: /api/v0/models. Anything else that speaks the
OpenAI API: only whether /v1/models lists the model.
"""

from __future__ import annotations

import re

import httpx

MIN_CONTEXT = 8192


def _gb(n) -> float | None:
    return round(n / 1e9, 1) if isinstance(n, (int, float)) and n else None


def _get(url: str, timeout: float = 4.0):
    r = httpx.get(url, timeout=timeout)
    return r.json() if r.status_code == 200 else None


def describe(base_url: str, model: str) -> dict:
    """Everything the server will say about `model`, plus plain-language advice."""
    out: dict = {"model": model, "url": base_url, "server": None, "found": None, "advice": []}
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
                listed = _get(base_url.rstrip("/") + "/models")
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


def _advise(out: dict) -> None:
    a = out["advice"]
    if out.get("found") is False:
        a.append(f"{out['model']} isn't on this server.")
        return
    if out.get("tools") is False:
        a.append("This model can't use tools, which Jarvis needs: pick one that can.")
    ctx = (out.get("loaded") or {}).get("context") or out.get("set_context")
    if ctx and ctx < MIN_CONTEXT:
        a.append(f"It has only {ctx:,} tokens of context; Jarvis needs at least {MIN_CONTEXT:,} (16k is best).")
    if out.get("loaded") is None and out.get("found"):
        a.append("Not loaded right now: the first question loads it, which takes a moment.")
    others = out.get("others_loaded") or []
    if others:
        a.append(f"Also loaded on this server: {', '.join(others)}.")
