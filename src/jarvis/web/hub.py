"""Thread-safe bridge between Jarvis (voice/agent threads) and web clients.

Jarvis code calls hub.publish({...}) from any thread; the web server's
asyncio loop fans events out to every connected browser. Browser commands
(mode changes, mic toggle, typed messages, "talk") land in Controller.
"""

from __future__ import annotations

import asyncio
import json
import logging
import queue
import threading
import time
from collections import deque

from ..config import PROJECT_ROOT

log = logging.getLogger(__name__)
CONTROLS_PATH = PROJECT_ROOT / "data" / "controls.json"     # HUD switches kept across restarts (Speak)


class Hub:
    def __init__(self, history: int = 200):
        self.loop: asyncio.AbstractEventLoop | None = None
        self.clients: set = set()
        self.recent: deque = deque(maxlen=history)   # conversation replay for new clients
        self.state = {"status": "idle", "detail": ""}
        self.listeners: list = []      # fn(event) for in-process watchers (the mini window), any thread

    # called from any thread
    def publish(self, event: dict) -> None:
        event.setdefault("t", time.time())
        kind = event.get("type")
        if kind == "state":
            self.state = {"status": event.get("status", "idle"), "detail": event.get("detail", "")}
        if kind in ("user", "assistant", "tool", "notice", "reminder", "mail", "traffic", "map"):
            self.recent.append(event)
        for fn in list(self.listeners):
            try:
                fn(event)
            except Exception:
                log.exception("hub listener failed")
        loop = self.loop
        if loop is None or not self.clients:
            return
        data = json.dumps(event, default=str)
        try:
            loop.call_soon_threadsafe(self._fanout, data)
        except RuntimeError:
            pass  # loop closed

    def _fanout(self, data: str) -> None:
        for ws in list(self.clients):
            if ws.closed:
                self.clients.discard(ws)
                continue
            asyncio.ensure_future(self._send(ws, data))

    async def _send(self, ws, data: str) -> None:
        try:
            await ws.send_str(data)
        except Exception:
            self.clients.discard(ws)


def _launcher() -> str:
    """How the user starts Jarvis again (named on the QUIT screen)."""
    from .. import platforms as osx

    return osx.LAUNCHER


class Controller:
    """Settings and commands shared by the web UI and the voice loop."""

    MODES = ("auto", "server", "local", "claude", "chatgpt", "remote_jarvis")

    def __init__(self, hub: Hub, voice_enabled: bool):
        self.hub = hub
        self.voice_enabled = voice_enabled          # is a microphone pipeline running at all
        self.mic_enabled = threading.Event()
        if voice_enabled:
            self.mic_enabled.set()
        # Speak off mutes everything Jarvis would say (replies and announcements); kept across restarts so a
        # restart during a meeting doesn't turn the voice back on
        self.speak_replies = voice_enabled and self._saved_speak()
        # the language switch: "auto" (each request's language is detected) or a code ("es") that Jarvis hears
        # and answers in; set_languages() gives the choices (the [voice] languages), kept across restarts
        self.language_choices: list[dict] = []
        self.language = str(self._saved("language", "auto"))
        self.on_sample = None                        # set by the voice session: play a voice sample
        self.mode = "auto"
        self.talk_requested = threading.Event()     # web "talk" button
        self.inbox: queue.Queue[str] = queue.Queue()  # typed messages from the web
        self.agent_lock = threading.Lock()           # one turn at a time
        self.mic_level = 0.0
        self.speaker_level = 0.0
        self.agent = None                            # set by the session
        self.on_stop = None                          # set by the voice session: interrupt speech
        self._confirms: dict[str, dict] = {}
        self.linked_devices: list[str] = []          # devices LINKED to this Jarvis now (shown on the HUD)
        self.link = None                             # this device's link to another Jarvis ([link]; link.py)
        # is the HUD page the window in front? (reported by the page; the mini window shows when it isn't)
        self.hud_focused = False
        self.hud_seen = 0.0

    @staticmethod
    def _saved_speak() -> bool:
        try:
            return bool(json.loads(CONTROLS_PATH.read_text(encoding="utf-8")).get("speak", True))
        except (OSError, ValueError, AttributeError):
            return True

    @staticmethod
    def _saved(key: str, default):
        try:
            return json.loads(CONTROLS_PATH.read_text(encoding="utf-8")).get(key, default)
        except (OSError, ValueError, AttributeError):
            return default

    @staticmethod
    def _save(key: str, value) -> None:
        """Keep a HUD switch across restarts (data/controls.json), with the others saved there."""
        try:
            CONTROLS_PATH.parent.mkdir(parents=True, exist_ok=True)
            try:
                saved = json.loads(CONTROLS_PATH.read_text(encoding="utf-8"))
                saved = saved if isinstance(saved, dict) else {}
            except (OSError, ValueError):
                saved = {}
            CONTROLS_PATH.write_text(json.dumps({**saved, key: value}), encoding="utf-8")
        except OSError as e:
            log.warning("couldn't save the %s setting: %s", key, e)

    def set_languages(self, langs) -> None:
        """The languages the switch offers (languages.Language objects, the main one first)."""
        self.language_choices = [{"code": l.code, "name": l.name, "native": l.native} for l in langs]
        if self.language != "auto" and self.language not in {c["code"] for c in self.language_choices}:
            self.language = "auto"               # a saved choice that's no longer listed

    def forced_language(self) -> str | None:
        """The language the switch has fixed, or None (AUTO, or only one language)."""
        if len(self.language_choices) < 2 or self.language == "auto":
            return None
        return self.language

    def request_stop(self, source: str = "web") -> bool:
        """Stop whatever Jarvis is doing now (HUD / mini window stop button, Esc): the reply being spoken
        or generated, listening, an announcement, a yes/no question waiting (answered no). Jarvis keeps
        working normally afterwards."""
        for c in list(self._confirms.values()):
            c["answer"] = False
            c["event"].set()
        if self.on_stop is None:
            return False
        self.on_stop(source)
        return True

    def set_presence(self, focused: bool) -> None:
        self.hud_focused = bool(focused)
        self.hud_seen = time.time()

    # ---- confirmations answered in the browser
    def ask_confirm(self, question: str, timeout: float = 45.0) -> bool:
        import secrets

        cid = secrets.token_hex(6)
        ev = threading.Event()
        self._confirms[cid] = {"event": ev, "answer": False}
        self.hub.publish({"type": "confirm", "id": cid, "question": question, "timeout": timeout})
        ev.wait(timeout)
        answer = self._confirms.pop(cid, {}).get("answer", False)
        self.hub.publish({"type": "confirm_done", "id": cid, "answer": answer})
        return answer

    def answer_confirm(self, cid: str, answer: bool) -> bool:
        if cid.startswith("link:") and self.link is not None:      # the linked Jarvis is asking
            return self.link.answer_confirm(cid[5:], answer)
        c = self._confirms.get(cid)
        if not c:
            return False
        c["answer"] = bool(answer)
        c["event"].set()
        return True

    def settings(self) -> dict:
        return {
            "mode": self.mode,
            "claude_available": bool(self.agent and self.agent.claude),
            "claude_first": bool(self.agent and self.agent.claude and self.agent.claude_first),
            "claude_model": self.agent.claude.model if (self.agent and self.agent.claude) else None,
            "claude_fast": bool(self.agent and self.agent.claude and self.agent.claude.fast),
            "claude_fast_spent": round(self.agent.claude.fast_spent, 4) if (self.agent and self.agent.claude) else 0,
            "chatgpt_available": bool(self.agent and getattr(self.agent, "chatgpt", None)),
            "remote_jarvis_available": bool(self.agent and getattr(self.agent, "remote_jarvis", None)),
            "order": [t for t in getattr(self.agent, "order", ["local"])
                      if t == "local" or getattr(self.agent, t, None)] if self.agent else ["local"],
            "mic": self.mic_enabled.is_set(),
            "speak": self.speak_replies,
            "languages": list(self.language_choices),
            "language": self.language,
            "voice_available": self.voice_enabled,
            "launcher": _launcher(),
            "linked_devices": list(self.linked_devices),
            "link": self.link.state() if self.link is not None else None,
        }

    def update(self, data: dict) -> dict:
        if data.get("mode") in self.MODES:
            if data["mode"] == "claude" and not (self.agent and self.agent.claude):
                self.hub.publish({"type": "notice", "text": "Claude isn't enabled ([llm.claude] in config.toml)."})
            elif data["mode"] == "chatgpt" and not (self.agent and getattr(self.agent, "chatgpt", None)):
                self.hub.publish({"type": "notice", "text": "ChatGPT isn't enabled ([llm.chatgpt] in config.toml)."})
            elif data["mode"] == "remote_jarvis" and not (self.agent and getattr(self.agent, "remote_jarvis", None)):
                self.hub.publish({"type": "notice", "text": "Remote Jarvis isn't enabled ([llm.remote_jarvis] in config.toml)."})
            else:
                self.mode = data["mode"]
            if self.agent is not None:
                self.agent.mode = self.mode
        if "claude_first" in data and self.agent is not None and self.agent.claude:
            self.agent.claude_first = bool(data["claude_first"])
        if self.agent is not None and self.agent.claude and ("claude_model" in data or "claude_fast" in data):
            self.agent.claude.set_options(model=data.get("claude_model"),
                                          fast=data["claude_fast"] if "claude_fast" in data else None)
        if "linked" in data and self.link is not None:       # LINK TO ... on / off
            self.link.set_active(bool(data["linked"]))
        if data.get("fs_source") in ("local", "link") and self.link is not None:
            self.link.set_fs(data["fs_source"])
        if "mic" in data and self.voice_enabled:
            (self.mic_enabled.set if data["mic"] else self.mic_enabled.clear)()
        if "language" in data:
            want = str(data["language"]).lower()
            if want == "auto" or want in {c["code"] for c in self.language_choices}:
                self.language = want
                self._save("language", want)
        if "speak" in data and self.voice_enabled:
            self.speak_replies = bool(data["speak"])
            try:
                CONTROLS_PATH.parent.mkdir(parents=True, exist_ok=True)
                try:                                          # keep the other saved switches (LINK)
                    saved = json.loads(CONTROLS_PATH.read_text(encoding="utf-8"))
                    saved = saved if isinstance(saved, dict) else {}
                except (OSError, ValueError):
                    saved = {}
                CONTROLS_PATH.write_text(json.dumps({**saved, "speak": self.speak_replies}), encoding="utf-8")
            except OSError as e:
                log.warning("couldn't save the Speak setting: %s", e)
        s = self.settings()
        self.hub.publish({"type": "settings", **s})
        return s
