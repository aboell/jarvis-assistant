"""Tool registry: functions the model may call.

Each tool declares a JSON schema for its arguments. Tools marked
``confirm=True`` require the user to approve before they run.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Callable

log = logging.getLogger(__name__)

ConfirmFn = Callable[[str], bool]


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    func: Callable[..., Any]
    confirm: bool = False
    # Builds the yes/no question shown to the user when confirm=True.
    confirm_prompt: Callable[[dict], str] | None = None

    def schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


def params(properties: dict | None = None, required: list[str] | None = None) -> dict:
    return {
        "type": "object",
        "properties": properties or {},
        "required": required or [],
    }


# Tools that act on this PC (open/play/control). The phone app may use them too (the user asked for every
# tool there); they're listed so each counts as an action below.
PC_ACTIONS = {"open_gmail", "open_app", "open_url", "open_web_search", "media_control", "play_music", "open_file",
                  "clipboard", "meeting_notes"}
# Tools with visible effects on the PC or Jarvis itself. Per request, each may run once and at most
# MAX_ACTIONS_PER_TURN of them in total, so a confused model can't loop on them.
ACTION_TOOLS = PC_ACTIONS | {"change_setting", "remember", "forget", "set_reminder", "cancel_reminder",
                                 "send_email", "calendar_add", "calendar_change", "calendar_cancel",
                                 "watch_trip", "end_trip", "save_place", "navigate_to", "media_download", "run_sync", "plex_scan",
                                 "reply_email", "meeting_notes", "focus_mode"}
MAX_ACTIONS_PER_TURN = 3

# A whole reply that means yes / no to a pending confirmation (e.g. "yes, send it", "no, cancel")
import re as _re

YES_REPLY = _re.compile(r"^\W*(yes|yeah|yep|yup|sure|send it|send|go ahead|do it|confirm(ed)?|affirmative|"
                        r"please do|ok(ay)?|correct|that's right|sounds good)\b", _re.I)
NO_REPLY = _re.compile(r"^\W*(no|nope|don't|do not|cancel|stop|never ?mind|negative|wait|hold on|not yet)\b",
                       _re.I)
CONFIRM_SECONDS = 180        # from the car, a read-back waits this long for the user's yes


def confirm_action(reg, question: str, run: Callable[[], str], no_reply: str = "Okay, sir, I won't.") -> str:
    """Do an action with outside effects (send an email, change a calendar) only after the user's yes
    to `question`, a read-back of exactly what will happen. At the desk: the normal confirmation
    (voice or HUD). From the car app: the read-back becomes Jarvis's reply and the user's next
    request answers it (see web/remote.py)."""
    import time as _time

    if getattr(reg, "remote", False):
        reg.pending_remote = {"question": question, "run": run, "no_reply": no_reply,
                              "expires": _time.time() + CONFIRM_SECONDS}
        return ("WAITING FOR CONFIRMATION (not done yet). Read it back and ask for a yes or no, exactly "
                f"like this: \"{question}\" Don't say it's done.")
    if not reg.confirm(question):
        reg.declined = True
        return "Not done: the user declined."
    return run()


class ToolRegistry:
    def __init__(self, confirm: ConfirmFn | None = None):
        self._tools: dict[str, Tool] = {}
        # True while a request from the phone app (JarvisAuto) runs: every tool, with confirmations as a
        # read-back the user's next request answers (confirm_action).
        self.remote = False
        self.turn_actions: list[str] = []   # action tools run in the current request (reset per request)
        self.turn_text = ""                 # what the user asked in the current request
        self.turn_at = 0.0
        self.prev_turn_text = ""            # the request before it (follow-ups: "it's in my work account")
        self.prev_turn_at = 0.0
        # An action requested from the car that waits for the user's spoken yes/no on the next
        # request: {"question": str, "run": callable -> str, "expires": epoch seconds}
        self.pending_remote: dict | None = None
        # The phone's last GPS fix (tools/route.parse_location), sent with car requests; used by get_eta
        self.position: dict | None = None
        self.trips = None        # tools/route.TripMonitor: a drive being watched for traffic
        self.explorer = None     # tools/explore.Explorer: nearby places, traffic reports, maps
        # set by tools during one request, for the car app's reply (web/remote.py clears and reads them):
        self.turn_map: dict | None = None         # {"id", "caption"}: a map picture to show
        self.turn_places: list | None = None      # find_nearby results
        self.turn_navigate: dict | None = None    # {"name", "address", "lat", "lon"}: start navigation
        self.turn_picture: dict | None = None     # {"name", "url", "caption"}: a camera picture for the phone
        # Default: deny anything that needs confirmation.
        self.confirm: ConfirmFn = confirm or (lambda _q: False)
        # Set when the user declines a confirmation; the agent checks and clears it.
        self.declined = False
        # Shared helpers, filled in as Jarvis starts (None until then / when not available):
        self.memory = None            # memory.Memory (reminders)
        self.announce = None          # fn(text): say something unprompted (voice) / show it (HUD)
        self.complete = None          # fn(system, user, max_tokens) -> str: a plain model call (agent)
        self.mic = self.stt = None    # the voice loop's microphone and Whisper (meeting notes)

    def register(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def add(self, name, description, parameters, func, confirm=False, confirm_prompt=None):
        self.register(Tool(name, description, parameters, func, confirm, confirm_prompt))

    def names(self) -> list[str]:
        return sorted(self._tools)

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def schemas(self, remote: bool | None = None) -> list[dict]:
        """The tool list for the model; remote=True/False asks for the car / desk list explicitly."""
        remote = self.remote if remote is None else remote
        return [t.schema() for t in self._tools.values()]

    def run(self, name: str, raw_args: str | dict | None) -> str:
        from ..persona import sir

        return sir(self._run(name, raw_args))         # "Okay, sir, ..." for how the user is addressed

    def _run(self, name: str, raw_args: str | dict | None) -> str:
        """Execute a tool call and return a string result for the model."""
        tool = self._tools.get(name)
        if tool is None:
            return f"Error: there is no tool named {name!r}."
        try:
            if isinstance(raw_args, dict):
                args = raw_args
            else:
                args = json.loads(raw_args) if raw_args and raw_args.strip() else {}
            if not isinstance(args, dict):
                raise ValueError("arguments must be a JSON object")
        except (json.JSONDecodeError, ValueError) as e:
            return f"Error: invalid arguments for {name}: {e}"

        # Drives and folders open on the HUD map; File Explorer only when the user actually says so.
        if name == "open_app" and "explor" in str(args.get("name", "")).lower() \
                and "explor" not in self.turn_text.lower():
            return ("NOT DONE: File Explorer only opens when the user asks for it by name. To open a drive or "
                    "folder, use show_file_map (it shows it on the HUD).")
        if name == "open_file" and args.get("action") == "explorer" and "explor" not in self.turn_text.lower():
            args = {**args, "action": "open"}          # -> the HUD map

        if name in ACTION_TOOLS:
            if name in self.turn_actions or len(self.turn_actions) >= MAX_ACTIONS_PER_TURN:
                log.warning("blocked repeated/excess action %s (already: %s)", name, self.turn_actions)
                return ("NOT DONE: too many actions for one request. Stop calling tools and answer the user "
                        "now with what you have.")
            self.turn_actions.append(name)

        if tool.confirm:
            question = tool.confirm_prompt(args) if tool.confirm_prompt else f"Allow {name} with {args}?"
            if self.remote:              # from the phone: read it back; the user's next request says yes or no
                return confirm_action(self, question, lambda: self._call(name, tool, args))
            if not self.confirm(question):
                self.declined = True
                return (
                    "NOT DONE: the user declined this action, so nothing was changed. "
                    "Tell the user it was not done. Do not retry unless they ask again."
                )

        return self._call(name, tool, args)

    @staticmethod
    def _call(name: str, tool: Tool, args: dict) -> str:
        try:
            result = tool.func(**args)
        except TypeError as e:
            return f"Error: bad arguments for {name}: {e}"
        except Exception as e:  # tools must never crash the agent
            log.exception("Tool %s failed", name)
            return f"Error while running {name}: {e}"

        if isinstance(result, str):
            return result
        return json.dumps(result, ensure_ascii=False, default=str)


def build_registry(cfg, confirm: ConfirmFn | None = None, memory=None) -> ToolRegistry:
    """Create the registry with every enabled tool."""
    from . import system, web

    reg = ToolRegistry(confirm)
    reg.memory = memory
    from .. import settings

    settings.register(reg, cfg)
    system.register(reg, cfg)
    web.register(reg, cfg)
    try:
        from . import music

        music.register(reg, cfg)
    except ImportError as e:  # optional dependencies missing
        log.warning("music tools disabled: %s", e)
    try:
        from . import news

        news.register(reg, cfg)
    except ImportError as e:
        log.warning("news tools disabled: %s", e)
    try:
        from . import files

        files.register(reg, cfg)
    except ImportError as e:
        log.warning("file search disabled: %s", e)
    if memory is not None:
        from . import memory_tools

        memory_tools.register(reg, cfg, memory)
    if cfg.calendar.enabled:
        from . import calendar

        calendar.register(reg, cfg)
        try:
            from . import calendar_write

            calendar_write.register(reg, cfg)
        except Exception as e:
            log.warning("calendar changes disabled: %s", e)
    try:
        from . import route

        route.register(reg, cfg)
    except Exception as e:
        log.warning("ETA tool disabled: %s", e)
    try:
        from . import plex

        plex.register(reg, cfg)
    except Exception as e:
        log.warning("Plex tools disabled: %s", e)
    try:
        from . import qbit

        qbit.register(reg, cfg)
    except Exception as e:
        log.warning("qBittorrent tool disabled: %s", e)
    try:
        from . import syncback

        syncback.register(reg, cfg)
    except Exception as e:
        log.warning("SyncBack tools disabled: %s", e)
    try:
        from . import media

        media.register(reg, cfg)
    except Exception as e:
        log.warning("Radarr / Sonarr tools disabled: %s", e)
    try:
        from . import mail

        mail.register(reg, cfg)
    except Exception as e:   # e.g. a bad [email] section: keep Jarvis running without email
        log.warning("email disabled: %s", e)
    # productivity: focus / VIPs, inbox helpers, meetings, desk helpers, briefings (these use the above)
    for name in ("focus", "texts", "inbox", "meeting", "desk", "briefing", "home", "fortigate"):
        try:
            __import__(f"{__name__}.{name}", fromlist=["register"]).register(reg, cfg)
        except Exception as e:
            log.warning("%s tools disabled: %s", name, e)
    return reg
