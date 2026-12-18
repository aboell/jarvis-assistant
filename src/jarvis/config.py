"""Configuration loading and the local-only LLM guard."""

from __future__ import annotations

import ipaddress
import re
import socket
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = PROJECT_ROOT / "config.toml"
EXAMPLE_CONFIG = PROJECT_ROOT / "config.example.toml"


class ConfigError(Exception):
    pass


@dataclass
class LLMConfig:
    base_url: str = "http://localhost:1234/v1"
    model: str = "gemma-4-e4b-it"
    temperature: float = 0.4
    max_tool_rounds: int = 6
    history_char_budget: int = 18000
    allow_non_local_llm: bool = False
    # "none" disables the model's hidden thinking step (much faster replies);
    # "low"/"medium"/"high" enable it; "" leaves the server default.
    reasoning_effort: str = "none"
    # Optional SSH port-forward to reach a model server that only listens on
    # its own localhost: {"ssh_host": "ai", "local_port": 11435, "remote_port": 11434}
    tunnel: dict = field(default_factory=dict)
    # Optional VPN the way to the model server depends on (tunnel.LinkWatch): a host only reachable over
    # the VPN, and the command that restarts it when it drops:
    # {"check_host": "jump.vpn.example", "check_port": 22, "restart_command": "schtasks /run /tn ...",
    #  "fail_checks": 3, "max_restarts_per_hour": 3}
    vpn: dict = field(default_factory=dict)
    # Optional second local server used when the primary is unreachable:
    # {"base_url": "http://localhost:1234/v1", "model": "...", "reasoning_effort": "none"}
    fallback: dict = field(default_factory=dict)
    # With a fallback configured: if the primary hasn't produced its first
    # word within this many seconds (busy GPU, model reloading), cancel and use
    # the fallback, then skip the primary for slow_backoff_seconds. 0 = never.
    first_token_timeout: float = 6.0
    slow_backoff_seconds: int = 30
    # Ollama "good neighbor" check (needs a fallback): before using the primary,
    # ask Ollama what's loaded. If another model is loaded, or this model is
    # loaded with a different context size (someone else's job), go straight to
    # the fallback instead of forcing Ollama to swap/reload and disrupting them.
    # Set to the server's OLLAMA_CONTEXT_LENGTH; 0 disables the check.
    ollama_context: int = 0
    # AUTO's order: "local" (the AI server + its fallback), "claude", "chatgpt". Empty = worked out from
    # the older per-tier prefer / auto_fallback settings (local first, then Claude, then ChatGPT).
    order: list = field(default_factory=list)
    # Optional Claude tier via the Claude Code CLI and the user's claude.ai
    # subscription (no API key; counts against plan usage limits):
    # {"enabled": true, "model": "sonnet", "max_turns": 8, "timeout": 150}
    claude: dict = field(default_factory=dict)
    # Optional ChatGPT tier via OpenAI's Codex CLI and the user's ChatGPT plan
    # (no API key; counts against plan usage limits):
    # {"enabled": true, "model": "", "reasoning_effort": "low"}
    chatgpt: dict = field(default_factory=dict)
    # Optional Remote Jarvis: another Jarvis (its [remote] API) answers:
    # {"enabled": true, "url": "http://192.168.1.20:8765", "key": "<its [remote] key>", "timeout": 120}
    remote_jarvis: dict = field(default_factory=dict)


@dataclass
class AssistantConfig:
    name: str = "Jarvis"
    user_name: str = ""
    home_location: str = ""
    units: str = "imperial"
    greeting: str = ""          # spoken at start; "" = default. {user} / {name} placeholders
    humor: int = 6              # 0 = strictly professional ... 10 = maximum sass
    personality: str = ""       # extra style instructions in the user's words


@dataclass
class VoiceConfig:
    stt_engine: str = "whisper"     # "whisper", or "cohere" (Cohere Transcribe 2.0 Nano, optional)
    stt_model: str = "small.en"
    stt_device: str = "cpu"
    stt_compute_type: str = "int8"
    tts_engine: str = "kokoro"   # "phonon" / "piper" need their optional extras: uv sync --extra phonon
    tts_voice: str = "bm_george"
    tts_speed: float = 1.0
    comma_pause: float = 0.5     # pauses inside a sentence (commas), fraction of the voice's own
    input_device: str = ""
    output_device: str = ""
    wake_word: str = "hey_jarvis"
    # What to say to wake it, shown in the HUD; "" = worked out from wake_word ("Hey Jarvis", or a custom
    # model's file name: hey_friday.onnx -> "Hey Friday")
    wake_phrase: str = ""
    wake_threshold: float = 0.5
    # Say the wake word while Jarvis is talking to stop it and give a new command.
    barge_in: bool = True
    barge_threshold: float = 0.6   # a little stricter: Jarvis's own voice reaches the mic too
    # Lower other apps (music, videos) while Jarvis talks, to duck_percent of their volume.
    duck_music: bool = True
    duck_percent: int = 20
    silence_seconds: float = 0.8
    max_utterance_seconds: float = 20.0
    follow_up_seconds: float = 5.0
    # Names and words speech recognition should expect (e.g. "Siobhan", "Springfield").
    vocabulary: list = field(default_factory=list)
    # Fix-ups applied to every transcript, whole words, any case: {"Jane Smyth" = "Jane Smith"}
    corrections: dict = field(default_factory=dict)
    # Languages Jarvis listens and replies in, the main one first (src/jarvis/languages/<code>.py)
    languages: list = field(default_factory=lambda: ["en"])
    # A voice per extra language, e.g. {es = "em_alex"} (else the language module's default)
    language_voices: dict = field(default_factory=dict)


@dataclass
class CalendarConfig:
    enabled: bool = False
    # Entra (Azure AD) app registration used for all Microsoft accounts.
    client_id: str = ""
    # [{"label": ..., "account": "user@domain", "tenant": "domain"}]
    microsoft: list = field(default_factory=list)
    # [{"label": ..., "url": "https://.../basic.ics"}]
    ics: list = field(default_factory=list)


@dataclass
class Config:
    llm: LLMConfig = field(default_factory=LLMConfig)
    assistant: AssistantConfig = field(default_factory=AssistantConfig)
    apps: dict[str, str] = field(default_factory=dict)
    db_path: Path = PROJECT_ROOT / "data" / "jarvis.db"
    # Where memory embeddings come from ("" = same server as the LLM)
    embed_base_url: str = ""
    embed_model: str = "text-embedding-nomic-embed-text-v1.5"
    # Folders the web HUD's filesystem map may scan (read-only). Empty = none.
    filesystem_allowed: list = field(default_factory=list)
    calendar: CalendarConfig = field(default_factory=CalendarConfig)
    voice: VoiceConfig = field(default_factory=VoiceConfig)
    raw: dict = field(default_factory=dict)


def _section(cls, data: dict):
    known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
    return cls(**known)


_AT = re.compile(r"\s*\(at line (\d+), column (\d+)\)\s*$")
_BARE_ADDRESS = re.compile(r"""(?<!["'\w.])\d{1,3}(\.\d{1,3}){2,3}(/\d{1,2})?(?!["'\w.])""")


def _toml_hint(line: str, msg: str) -> str:
    """The likely fix for one TOML parse error, in plain words."""
    value = line.split("=", 1)[1] if "=" in line else line
    m = _BARE_ADDRESS.search(value.split("#", 1)[0])
    if m:
        key = line.split("=", 1)[0].strip() or "host"
        quoted = '["' + m.group(0) + '"]' if "[" in value else '"' + m.group(0) + '"'
        return f"Addresses need quotes around them, like this: {key} = {quoted}"
    if re.search(r'"[^"]*\\', value) and ("\\" in msg or "hex" in msg or "escape" in msg.lower()):
        return (r"A Windows path in double quotes needs each \ doubled (\\). Or use single quotes: "
                r"'C:\Users\me\Music'")
    if msg.startswith(("Unterminated string", "Illegal character")):
        return "A text value is missing its closing quote."
    if msg.startswith("Unclosed array"):
        return ('A list needs commas between items, quotes around each text item and a closing ], '
                'like this: allow = ["192.168.1.0/24", "10.0.0.0/24"]')
    if msg.startswith(("Cannot overwrite", "Cannot declare")):
        return "This setting or [section] appears twice in the file. Keep one and delete the other."
    if msg.startswith("Invalid value"):
        return ('Text needs quotes around it, like name = "Jarvis". Numbers and true/false don\'t.')
    if msg.startswith("Expected '=' after a key"):
        return 'Each setting is written as name = value. Text that isn\'t a setting needs a # in front.'
    return "Compare that line with the same setting in config.example.toml."


def friendly_toml_error(path: Path, e: Exception) -> str:
    """A TOML parse error as something a person can act on: the line, where on it, and the likely fix."""
    raw = str(e)
    at = _AT.search(raw)
    msg = _AT.sub("", raw)
    if not at:
        return f"{path.name} has a mistake, so Jarvis can't start: {msg}.\nFix it in {path} and start Jarvis again."
    n, col = int(at.group(1)), int(at.group(2))
    try:
        lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except OSError:
        lines = []
    line = lines[n - 1] if 0 < n <= len(lines) else ""
    shown = line.rstrip()
    if len(shown) > 100:
        shown = shown[:max(100, col + 10)].rstrip() + " ..."
    prefix = f"  {n} | "
    out = [f"{path.name} has a mistake on line {n}, so Jarvis can't start.", ""]
    if shown:
        out += [prefix + shown, " " * (len(prefix) + max(col - 1, 0)) + "^", ""]
    out.append(_toml_hint(line, msg))
    out += ["", f"Fix that line in {path} (Notepad is fine) and start Jarvis again."]
    backups = PROJECT_ROOT / "data" / "config_backups"
    if path.resolve() == DEFAULT_CONFIG.resolve() and any(backups.glob("config-*.toml")):
        out.append(f"Copies from before each Settings-page save are in {backups}.")
    out.append(f"(Details: {msg} at line {n}, column {col}.)")
    return "\n".join(out)


def load_config(path: Path | None = None) -> Config:
    path = path or (DEFAULT_CONFIG if DEFAULT_CONFIG.exists() else EXAMPLE_CONFIG)
    if not path.exists():
        raise ConfigError(f"No config file found at {path}")
    try:
        data = tomllib.loads(path.read_bytes().decode("utf-8-sig"))
    except UnicodeDecodeError:
        raise ConfigError(f"{path.name} isn't saved as UTF-8, so Jarvis can't read it.\n\n"
                          f"Open {path} in Notepad, choose File > Save As, set Encoding to UTF-8, "
                          "save, and start Jarvis again.") from None
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(friendly_toml_error(path, e)) from None

    db = data.get("memory", {}).get("db_path", "data/jarvis.db")
    db_path = Path(db)
    if not db_path.is_absolute():
        db_path = PROJECT_ROOT / db_path

    cfg = Config(
        llm=_section(LLMConfig, data.get("llm", {})),
        assistant=_section(AssistantConfig, data.get("assistant", {})),
        apps={k.lower(): str(v) for k, v in data.get("apps", {}).items()},
        db_path=db_path,
        embed_base_url=data.get("memory", {}).get("embed_base_url", ""),
        embed_model=data.get("memory", {}).get("embed_model", "text-embedding-nomic-embed-text-v1.5"),
        filesystem_allowed=list(data.get("filesystem", {}).get("allowed", [])),
        calendar=_section(CalendarConfig, data.get("calendar", {})),
        voice=_section(VoiceConfig, data.get("voice", {})),
        raw=data,
    )
    from .settings import apply_overrides   # changes the user made by voice ("change your greeting")

    apply_overrides(cfg)
    return cfg


def _is_local_address(host: str) -> bool:
    """True if every address the host resolves to is loopback or private-LAN."""
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return False
    addrs = {info[4][0] for info in infos}
    if not addrs:
        return False
    for a in addrs:
        ip = ipaddress.ip_address(a.split("%")[0])
        if not (ip.is_loopback or ip.is_private or ip.is_link_local):
            return False
    return True


def assert_local_llm(llm: LLMConfig) -> None:
    """Refuse to talk to an AI endpoint on the public internet.

    This is the code-level guarantee that Jarvis never depends on an external
    AI provider: the model server must be on this PC or the local network.
    """
    if llm.allow_non_local_llm:
        return
    urls = {"llm.base_url": llm.base_url}
    if llm.fallback.get("base_url"):
        urls["llm.fallback.base_url"] = llm.fallback["base_url"]
    for name, url in urls.items():
        host = urlparse(url).hostname
        if not host:
            raise ConfigError(f"{name} is not a valid URL: {url!r}")
        if not _is_local_address(host):
            raise ConfigError(
                f"{name} points at {host!r}, which is not a local or LAN address. "
                "Jarvis only uses locally hosted models. (Set llm.allow_non_local_llm "
                "= true only if you really mean it.)"
            )
