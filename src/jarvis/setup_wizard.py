"""First-run setup (the HUD's SETUP window): what this PC has, checking an AI server, and saving the answers.

The answers go into config.toml through config_editor.apply_changes, so a config.toml the user already has
keeps its comments and everything the wizard didn't ask about.
"""

from __future__ import annotations

import logging
import re
import shutil
import time
from urllib.parse import urlparse

import httpx

from . import config_editor
from .config import DEFAULT_CONFIG, ConfigError, _is_local_address
from .persona import name as _name

log = logging.getLogger(__name__)

# where the usual local model servers listen (OpenAI-compatible)
KNOWN_SERVERS = {"lmstudio": "http://localhost:1234/v1", "ollama": "http://localhost:11434/v1"}


def _audio_devices() -> dict:
    try:
        import sounddevice as sd

        ins, outs = [], []
        for d in sd.query_devices():
            name = str(d.get("name", "")).strip()
            if d.get("max_input_channels", 0) > 0 and name not in ins:
                ins.append(name)
            if d.get("max_output_channels", 0) > 0 and name not in outs:
                outs.append(name)
        return {"inputs": ins[:40], "outputs": outs[:40]}
    except Exception:  # noqa: BLE001
        return {"inputs": [], "outputs": []}


def status() -> dict:
    """What the wizard needs to know about this PC."""
    from .tools.texts import PhoneLink

    try:
        phone_link = PhoneLink().available()
    except Exception:  # noqa: BLE001
        phone_link = False
    from concurrent.futures import ThreadPoolExecutor

    # 127.0.0.1, not localhost: Windows tries IPv6 first, which adds seconds when nothing listens there
    def found(url: str) -> bool:
        return bool(_models(url.replace("//localhost:", "//127.0.0.1:"), timeout=1.5).get("models"))

    with ThreadPoolExecutor(len(KNOWN_SERVERS)) as pool:
        servers = dict(zip(KNOWN_SERVERS, pool.map(found, KNOWN_SERVERS.values())))
    return {"configured": DEFAULT_CONFIG.exists(), "phone_link": phone_link,
            "claude_cli": shutil.which("claude") is not None, "codex_cli": _codex_found(),
            "servers": servers, "vpn": _current_vpn(), "texts_span": _current_texts_span(), **_audio_devices()}


def _current_texts_span() -> str:
    """[texts] show as config.toml has it now ("" when unset), so the wizard starts from it."""
    import tomllib

    try:
        v = tomllib.loads(DEFAULT_CONFIG.read_text(encoding="utf-8")).get("texts", {}).get("show", "")
    except Exception:  # noqa: BLE001
        return ""
    return str(v) if isinstance(v, (str, int, float)) and not isinstance(v, bool) else ""


def _current_vpn() -> dict:
    """[llm.vpn] as config.toml has it now, so the wizard starts from it (and saving doesn't drop it)."""
    import tomllib

    try:
        v = tomllib.loads(DEFAULT_CONFIG.read_text(encoding="utf-8")).get("llm", {}).get("vpn", {})
    except Exception:  # noqa: BLE001
        return {}
    return {k: str(v[k]) for k in ("check_host", "restart_command") if isinstance(v, dict) and v.get(k)}


def _codex_found() -> bool:
    from .chatgpt_codex import find_codex

    return find_codex() is not None


def _check_url(url: str) -> str:
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ConfigError("That isn't a web address (it should look like http://localhost:1234/v1).")
    if not _is_local_address(u.hostname):
        raise ConfigError("The AI server has to be on this PC or your own network.")
    return url.rstrip("/")


def _models(url: str, timeout: float = 4.0) -> dict:
    try:
        r = httpx.get(_check_url(url) + "/models", timeout=timeout)
        r.raise_for_status()
        ids = [m.get("id") for m in r.json().get("data", []) if m.get("id")]
        return {"models": sorted(set(ids))}
    except ConfigError as e:
        return {"error": str(e)}
    except Exception as e:  # noqa: BLE001
        return {"error": f"No answer from {url} ({type(e).__name__})."}


def probe(url: str, model: str = "") -> dict:
    """The server's models, and (with a model) whether it answers a one-word question, and how fast."""
    out = _models(url)
    if "error" in out or not model:
        return out
    try:
        t0 = time.time()
        text = _ask(url, model)
        out.update(ok=True, seconds=round(time.time() - t0, 1), reply=text.strip()[:60])
    except Exception as e:  # noqa: BLE001
        out.update(ok=False, error=f"{model} didn't answer ({type(e).__name__}).")
        return out
    ctx, server = loaded_context(url, model)   # the test question is tiny; a real one is ~5,000 tokens and up
    if not ctx:
        return out
    out["context"] = ctx
    if ctx < WANT_CONTEXT and server == "ollama":
        # Ollama gives models a small context unless told otherwise: make a 16k copy for Jarvis and use it
        try:
            new = ollama_with_context(url, model, WANT_CONTEXT)
            _ask(url, new)                                   # loads it with the new context
            new_ctx, _ = loaded_context(url, new)
            if new_ctx and new_ctx < MIN_CONTEXT:
                raise RuntimeError(f"Ollama still gave it {new_ctx:,} tokens")
            out.update(model=new, context=new_ctx or WANT_CONTEXT, models_added=[new],
                       adjusted=f"Ollama had given {model} only {ctx:,} tokens of context, too little for {_name()}, "
                                f"so I made {new} with {WANT_CONTEXT // 1024}k (same model, no extra disk space) "
                                "and will use that.")
            return out
        except Exception as e:  # noqa: BLE001
            log.warning("couldn't make a %dk copy of %s: %s", WANT_CONTEXT // 1024, model, e)
    if ctx < MIN_CONTEXT:
        from .agent import CONTEXT_HELP

        out.update(ok=False, error=f"{model} answered, but it's loaded with only {ctx:,} tokens of context. "
                                   f"{_name()} needs at least {MIN_CONTEXT:,} (16k is best). {CONTEXT_HELP} "
                                   "Then click TEST again.")
    return out


MIN_CONTEXT = 8192     # instructions + tools are ~4,500 tokens on a fresh install; the rest is the conversation
WANT_CONTEXT = 16384


def _ask(url: str, model: str) -> str:
    r = httpx.post(_check_url(url) + "/chat/completions", timeout=60, json={
        "model": model, "max_tokens": 8, "temperature": 0,
        "messages": [{"role": "user", "content": "Reply with the single word: ready"}]})
    r.raise_for_status()
    return r.json()["choices"][0]["message"].get("content") or ""


def ollama_with_context(url: str, model: str, num_ctx: int) -> str:
    """Make (or reuse) an Ollama copy of `model` with a bigger context ("qwen3:8b" -> "qwen3:8b-16k").
    It shares the original's files, so it's instant and takes no disk space. The original is unloaded
    so the two don't both sit in memory."""
    root = _check_url(url).removesuffix("/v1")
    name, _, tag = model.partition(":")
    new = f"{name}:{tag or 'latest'}-{num_ctx // 1024}k"
    r = httpx.post(root + "/api/create", timeout=120,
                   json={"model": new, "from": model, "parameters": {"num_ctx": num_ctx}, "stream": False})
    r.raise_for_status()
    try:
        httpx.post(root + "/api/generate", timeout=30, json={"model": model, "keep_alive": 0})
    except Exception:  # noqa: BLE001
        pass
    log.warning("made Ollama model %s (num_ctx %d) from %s", new, num_ctx, model)
    return new


def loaded_context(url: str, model: str) -> tuple[int | None, str | None]:
    """The context length the server gave `model`, and which server said so ("ollama" via /api/ps,
    "lmstudio" via /api/v0/models)."""
    root = url.rstrip("/").removesuffix("/v1")
    try:                                                     # Ollama
        r = httpx.get(root + "/api/ps", timeout=3)
        if r.status_code == 200:
            for m in r.json().get("models", []):
                if model in (m.get("name"), m.get("model")) and m.get("context_length"):
                    return int(m["context_length"]), "ollama"
    except Exception:  # noqa: BLE001
        pass
    try:                                                     # LM Studio
        r = httpx.get(f"{root}/api/v0/models/{model}", timeout=3)
        if r.status_code == 200 and r.json().get("loaded_context_length"):
            return int(r.json()["loaded_context_length"]), "lmstudio"
    except Exception:  # noqa: BLE001
        pass
    return None, None


def save(ans: dict) -> dict:
    """Write the wizard's answers to config.toml."""
    s = lambda k, d="": str(ans.get(k, d) or "").strip()  # noqa: E731
    ch: dict = {
        "assistant.name": s("name", "Jarvis") or "Jarvis",
        "assistant.user_name": s("address"),
        "assistant.home_location": s("location"),
        "assistant.units": "metric" if s("units") == "metric" else "imperial",
        "voice.input_device": s("input_device"),
        "voice.output_device": s("output_device"),
        "texts.enabled": bool(ans.get("texts_show")),
        "texts.announce": bool(ans.get("texts_show")) and bool(ans.get("texts_announce")),
    }
    if ans.get("texts_show"):                  # [texts] show: how far back the HUD panel and "any texts?" look
        span = s("texts_span", "24h").lower().replace(" ", "") or "24h"
        if not re.fullmatch(r"(\d+d)?(\d+h)?", span) or span == "":
            raise ConfigError('How far back to show texts: something like "12h" or "3d".')
        ch["texts.show"] = span
    ai = s("ai")
    if ai in ("local", "network"):
        ch["llm.base_url"] = _check_url(s("url"))
        ch["llm.model"] = s("model")
        ch["llm.tunnel"] = None
    elif ai == "ssh":
        port = int(ans.get("local_port") or 11435)
        ch["llm.tunnel"] = {"ssh_host": s("ssh_host"), "local_port": port,
                            "remote_port": int(ans.get("remote_port") or 11434)}
        ch["llm.base_url"] = f"http://localhost:{port}/v1"
        ch["llm.model"] = s("model")
    if ai == "claude" or ans.get("claude"):
        ch["llm.claude.enabled"] = True
    if ai == "chatgpt" or ans.get("chatgpt"):
        ch["llm.chatgpt.enabled"] = True
    if ai in ("claude", "chatgpt"):            # the chosen cloud AI first in AUTO, own models as backup
        other = "chatgpt" if ai == "claude" else "claude"
        ch["llm.order"] = [ai, "local", other]
    elif ai in ("local", "network", "ssh"):
        ch["llm.order"] = ["local", "claude", "chatgpt"]
    if ai == "ssh" and not s("ssh_host"):
        raise ConfigError("Give the SSH host (a name from your ~/.ssh/config).")
    if ai in ("local", "network", "ssh") and not s("model"):
        raise ConfigError("Pick the model to use.")
    if ai == "local":                          # [llm.vpn]: the way to another computer's model server
        ch["llm.vpn"] = None
    elif ai in ("network", "ssh"):
        if ans.get("vpn"):
            if not s("vpn_host"):
                raise ConfigError("Give the VPN check host (a computer only reachable over the VPN).")
            ch["llm.vpn"] = {"check_host": s("vpn_host"), **({"restart_command": s("vpn_restart")}
                                                               if s("vpn_restart") else {})}
        else:
            ch["llm.vpn"] = None
    res = config_editor.apply_changes(ch)
    log.info("setup saved (%s)", ai or "no AI change")
    return res
