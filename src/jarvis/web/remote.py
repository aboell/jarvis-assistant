"""Remote API for the Android Auto app, reached over WireGuard.

A separate small HTTP API (not the HUD) that listens only on the WireGuard
address from `[remote]` in config.toml. Every request must

* come from an address inside `allow` (the WireGuard subnet), and
* carry `Authorization: Bearer <key>` (the long-lived key in config.toml).

Remote turns can use every tool, the PC's own actions (apps, files, web pages, music, media
keys) included, since the phone app is used away from the car too; actions that need a yes/no
go through the confirm read-back (the next request answers it). They use their own conversation, separate from the
desk session, and appear in the HUD log tagged CAR.

Endpoints (JSON):
  GET  /v1/ping                       -> {"ok": true, "name": ...}
  POST /v1/ask   {"text", "voice", "in_car"?, "location"?, "open_here"?}
                                      -> {"reply", "backend", "seconds", "audio_wav_base64"?,
                                          "map"?, "places"?, "navigate"?, "open"?}
                 open_here true (a Remote Jarvis asking): web pages the answer opens aren't opened on this PC
                          but come back as "open" [{"url"}] for the asking device to open
                 location {"lat", "lon", "accuracy_m", "speed_mps", "heading_deg", "age_s", ...} is the
                 phone's GPS fix: context for the model, and the start point of get_eta driving times
                 map      {"id", "url", "caption"}: a picture to show (GET the url with the same key)
                 places   [{"n", "name", "address", "lat", "lon", "drive_minutes", "hours", "phone"}]:
                          find_nearby results ("take me to the second one" works by voice)
                 navigate {"name", "address", "lat", "lon"}: start turn-by-turn navigation there
                 confirm  {"question", "expires_in", "yes", "no"}: the reply is a read-back waiting for a
                          yes/no (email, download, calendar); send "yes" or "no" as the next /v1/ask
  GET  /v1/map/<id>.png?w=640&h=400&theme=dark|light  -> image/png (map + live traffic + markers)
  GET  /v1/tile/<kind>/<z>/<x>/<y>.png?theme=dark|light
                                      -> image/png: one 256-px slippy-map tile from TomTom (cached on the PC),
                                         kind "base" (streets) or "traffic" (flow overlay), z 0-22 for the
                                         phone's own route map. Cache-Control max-age 86400 (base) / 60
                                         (traffic). 400 bad kind/z/x/y, 501 no TomTom key, 502 TomTom failed.
  GET  /v1/radar/<id>.png?w=&h=&theme=dark|light[&lat=&lon=&heading=]
                                      -> image/jpeg: weather radar (tools/radar.py), redrawn on every request
                                         (the same URL is always the latest radar). The reply's "map" for it has
                                         "kind": "radar" and "refresh_s" (fetch it again that often); lat/lon
                                         (the car now) re-centre a radar around the car and place the car arrow
                                         (pointing along heading). Base map with "Radar unavailable" when the
                                         radar feed is down; 404 once the id has gone unused for 3 hours.
  POST /v1/speak {"text"}             -> audio/wav (Jarvis's voice)
  Each WAV starts with `lead_in_ms` of silence (default 600, [remote] lead_in_ms, or per request in the
  JSON body) so the phone's audio path is open before the first word; plus 200 ms at the end.
  POST /v1/reset                      -> clears the remote conversation
  POST /v1/route {"location"}         -> turn-by-turn for the watched trip (TomTom): {"destination", "arrive",
                                         "duration_s", "distance_m", "traffic_delay_s", "points", "steps"};
                                         {"trip": null} if none; 400 no GPS, 501 no TomTom, 502 TomTom failed,
                                         503 still starting (retry)
  POST /v1/trip {"destination", "lat"?, "lon"?, "location"?}
                                      -> start (or replace) the watched trip to a place picked in the car app:
                                         {"trip": {"destination", "arrive", "minutes_left"}} (as the heartbeat);
                                         with lat/lon it goes exactly there; 400 no destination / no GPS,
                                         422 place not found, 501 no TomTom, 502 TomTom failed, 503 still starting.
                                         Failures: {"ok": false, "error": <say this>, "reason": no_destination |
                                         no_position | not_found | no_tomtom | routing | starting} - only
                                         not_found means "ask Jarvis instead" (POST /v1/ask, not this again).
                                         The request and its result show in COMMS and the car conversation.
  POST /v1/texts {"messages": [{"id", "at_ms", "sent", "number", "name", "text", "thread", "picture"}]}
                                      -> {"ok", "stored", "skipped", "count", "latest_ms"}: the phone app's own
                                         SMS/MMS (its text sync), up to 1000 a request; the same id again
                                         replaces it. Kept 30 days (tools/texts.py PhoneStore) for the HUD,
                                         read_texts and announcements; they win over Phone Link while the app
                                         keeps sending. id unique per message ("sms:123", "mms:45"); at_ms epoch
                                         ms; sent true for the user's own; number the other party (group: comma
                                         separated); name the phone's contact name ("" if none). 403 reason
                                         "disabled" when texts are off on the home Jarvis ([texts] enabled).
  GET  /v1/texts/state                -> {"enabled", "count", "latest_ms", "last_push", "keep_days", "source"}:
                                         where to resume (send what's newer than latest_ms)
  DELETE /v1/texts                    -> {"ok"}: everything the phone sent, deleted (sync turned off there)
  POST /v1/heartbeat {"in_car", "location"}  (every ~60 s while driving)
                                      -> {"alerts": [{"id", "text", "kind", "sentences", "category"?}],
                                          "trip": {...} | null}
                                         traffic alerts for a watched trip (watch_trip), and home alerts
                                         (kind "home"; category laundry | dishwasher | car | motion | leak |
                                         freezer | sensor | network | fence | sprinkler), each delivered once, home ones up to
                                         30 minutes old; speak each one. New email: kind "email" with "account",
                                         "count" and "messages" [{"from", "subject"}] (the last 5), the sentence the
                                         desk spoke ("New email on Work from Alex: dinner plans"); only what the
                                         desk announced (focus mode holds non-VIP mail, quiet hours stay silent),
                                         each once, up to 30 minutes old. In the car speak it with a chime; on the
                                         phone show it as an EMAIL item and a notification, not spoken
  GET  /v1/home?fresh=1              -> {"groups": [{"id", "title", "items": [{"name", "kind", "text",
                                          "state", "level", "temp"}]}], "network": {...}, "alerts": [...], "at"}
                                         every home device (cached 20 s; fresh=1 re-reads, ~3-8 s)
  POST /v1/home/control {"name", "action", "value"}  -> {"text", "item"}; actions: home_view.CONTROL_ACTIONS
                                         (the siren and pairing are voice-only: use /v1/ask)
  GET  /v1/home/camera?name=...       -> image/jpeg, the camera's latest picture (X-Snapshot-Note: its age)
  GET  /v1/home/history?name=...&range=24h|7d|30d|1y  (name @network: internet, Wi-Fi, who's home)
                                      -> {"title", "charts": [{"title", "unit", "series": [{"label", "points":
                                          [[t, value, low, high]...]}]}], "timelines": [{"subject", "spans":
                                          [{"state", "detail", "start", "end"}]}], "daily": [{"day", "on"}],
                                          "sessions": [...], "events": [...]}
  /v1/ask replies may also carry picture {"name", "url", "caption"} ("show me the backyard camera"):
                                         GET the url with the same key
  POST /v1/transcribe  (body: WAV, 16 kHz mono 16-bit; other formats via ffmpeg)
                                      -> {"text": "..."} ("" if nothing intelligible); uses the desk's
                                         Whisper model, no agent turn, not shown in the HUD
"""

from __future__ import annotations

import asyncio
import base64
import io
import ipaddress
import json
import logging
import math
from ..browser import capturing
import secrets
import threading
from ..persona import name as _name
import time
import wave
from datetime import datetime, timedelta

import numpy as np
from aiohttp import web

from . import speechprep
from .link_gateway import DEVICE

log = logging.getLogger(__name__)


def _coord(v, limit: float) -> float | None:
    """A latitude (limit 90) or longitude (180) from JSON, or None if missing or not a sane number."""
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        return None
    try:
        f = float(v)
    except ValueError:
        return None
    return f if f == f and -limit <= f <= limit else None

# Added to every remote request (a phone or car app, another PC, a script), so the model knows it may use
# every tool from there. Whether the user is driving comes separately (in_car -> DRIVING_NOTE).
REMOTE_NOTE = ("\n\n(Asked through the remote API from another device, not at this PC: a phone or car app, another "
               "computer, or a script. Every tool works here as it does at the desk: use them as you normally "
               "would, and never say something can't be done remotely. Actions on the PC itself (opening apps, files or web pages, "
               "music, media keys, the clipboard) happen on the PC at home, where the user may not be; do them and "
               "say briefly that it's on the PC. An action that needs a yes first (sending email, calendar changes, "
               "forgetting a memory) gives you a read-back to say; the user's next reply confirms or cancels it. "
               "When the user says they're driving somewhere, start a trip with watch_trip (it registers the trip "
               "for directions and traffic alerts).)")
DRIVING_NOTE = " The user is driving: keep answers short."


class RemoteServer:
    def __init__(self, cfg, ctl, hub, settings: dict):
        self.cfg, self.ctl, self.hub = cfg, ctl, hub
        # one address or several (e.g. ["100.64.0.2", "192.168.1.20"]: a VPN and the home network)
        h = settings.get("host", "")
        self.hosts = [s for s in (str(x).strip() for x in (h if isinstance(h, (list, tuple)) else [h])) if s]
        self.host = self.hosts[0] if self.hosts else ""
        self.port = int(settings.get("port", 8765))
        self.networks = [ipaddress.ip_network(n, strict=False) for n in settings.get("allow", [])]
        self.key = str(settings.get("key", ""))
        # one key per device ([[remote.devices]] name, key): revoke one without changing the others; the
        # device's name shows on the HUD when it's linked
        self.device_keys = {str(d.get("key", "")): str(d.get("name") or "device")[:40]
                            for d in settings.get("devices", []) or [] if len(str(d.get("key", ""))) >= 32}
        self.web = None                       # the HUD server (set by the session): linked devices use its API
        self.link = None
        if settings.get("link"):              # devices may LINK to this Jarvis (web/link_gateway.py)
            from .link_gateway import LinkGateway

            self.link = LinkGateway(self, settings)
        # Silence before/after each WAV: a phone (and Bluetooth / Android Auto) takes a few hundred ms to
        # open its audio path, and swallows the start of a clip that begins with speech immediately.
        self.lead_ms = int(settings.get("lead_in_ms", 600))
        self.tail_ms = int(settings.get("tail_ms", 200))
        self.idle_reset = float(settings.get("idle_reset_minutes", 15)) * 60
        # generate each reply sentence's voice while the reply is still being written
        self.prepare_default = bool(settings.get("prepare_speech", True))
        self.prep = speechprep.SpeechPrep(self._pcm) if self.prepare_default else None
        self._last_ask = 0.0
        self._last_pos: tuple[dict, bool] | None = None    # (GPS fix, in_car) from the phone
        self._agent = None
        self._speaker = None
        self._stt = None
        self._lock = threading.Lock()
        self._last_seen: dict[str, float] = {}
        if not self.hosts or not self.networks or len(self.key) < 32:
            raise ValueError("[remote] needs host (one address or a list), allow (subnets) and a key of 32+ characters")

    # ------------------------------------------------------------ lifecycle
    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True, name="remote-api").start()

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        # 8 MB: room for a spoken clip to /v1/transcribe (~32 KB per second of 16 kHz WAV)
        app = web.Application(middlewares=[self._auth], client_max_size=8 * 1024 * 1024)
        app.add_routes([
            web.get("/v1/ping", self.ping),
            web.post("/v1/ask", self.ask),
            web.post("/v1/speak", self.speak),
            web.post("/v1/reset", self.reset),
            web.post("/v1/heartbeat", self.heartbeat),
            web.post("/api/mobile/heartbeat", self.heartbeat),
            web.post("/v1/route", self.route),
            web.post("/api/mobile/route", self.route),
            web.post("/v1/trip", self.trip),
            web.post("/api/mobile/trip", self.trip),
            web.post("/v1/transcribe", self.transcribe),
            web.get("/v1/home", self.home_get),
            web.post("/v1/home/control", self.home_control),
            web.get("/v1/home/camera", self.home_camera),
            web.get("/v1/home/history", self.home_history),
            web.get("/api/mobile/home", self.home_get),
            web.post("/api/mobile/home/control", self.home_control),
            web.get("/api/mobile/home/camera", self.home_camera),
            web.get("/v1/map/{id}.png", self.map_png),
            web.get("/v1/radar/{id}.png", self.radar_png),
            web.get("/v1/tile/{kind}/{z}/{x}/{y}.png", self.tile_png),
            web.post("/v1/texts", self.texts_post),
            web.get("/v1/texts/state", self.texts_state),
            web.delete("/v1/texts", self.texts_delete),
            web.get("/api/mobile/map/{id}.png", self.map_png),
            web.post("/api/mobile/transcribe", self.transcribe),
            web.post("/api/mobile/stt", self.transcribe),
            # paths the Android app ("Jarvis Mobile Link") uses
            web.get("/api/mobile/health", self.ping),
            web.get("/api/mobile/ping", self.ping),
            web.get("/api/mobile/status", self.ping),
            *[web.post(f"/api/mobile/{p}", self.ask) for p in ("ask", "chat", "message", "command", "query")],
            *[web.post(f"/api/mobile/{p}", self.speak) for p in ("tts", "speak")],
            web.post("/api/mobile/reset", self.reset),
            *(self.link.routes() if self.link else []),
        ])
        runner = web.AppRunner(app, access_log=None)
        loop.run_until_complete(runner.setup())
        self.listening: list[str] = []

        async def listen(host: str) -> None:
            # each address on its own: a VPN interface that isn't up yet doesn't hold up the others
            while True:
                try:
                    await web.TCPSite(runner, host, self.port).start()
                    self.listening.append(host)
                    log.info("Remote API on http://%s:%d (allowed: %s)", host, self.port,
                             ", ".join(map(str, self.networks)))
                    return
                except OSError as e:
                    log.warning("remote API can't listen on %s:%d yet (%s); retrying in 30 s", host, self.port, e)
                    await asyncio.sleep(30)

        for h in self.hosts:
            loop.create_task(listen(h))
        loop.run_forever()

    # ------------------------------------------------------------ security
    @web.middleware
    async def _auth(self, request: web.Request, handler):
        peer = request.remote or ""
        try:
            ip = ipaddress.ip_address(peer)
        except ValueError:
            return web.json_response({"error": "forbidden"}, status=403)
        if not any(ip in n for n in self.networks):
            log.warning("remote API: refused %s (not in allowed subnets)", peer)
            return web.json_response({"error": "forbidden"}, status=403)
        auth = request.headers.get("Authorization", "")
        tok = auth[7:] if auth.startswith("Bearer ") else ""
        device = next((n for k, n in self.device_keys.items() if tok and secrets.compare_digest(tok.encode(), k.encode())),
                      None)
        if device is None and (not tok or not secrets.compare_digest(tok.encode(), self.key.encode())):
            log.warning("remote API: bad key from %s", peer)
            return web.json_response({"error": "unauthorized"}, status=401)
        request[DEVICE] = device
        try:
            resp = await handler(request)
        except web.HTTPException as e:
            resp = e
        status = getattr(resp, "status", 200)
        if status >= 400:
            log.warning("remote API: %s %s from %s -> %d", request.method, request.path_qs, peer, status)
        else:
            self._seen(peer)
        if isinstance(resp, web.HTTPException):
            raise resp
        return resp

    def _seen(self, peer: str) -> None:
        """Log an authorized client once every 10 minutes (proof the app connects)."""
        now = time.time()
        if now - self._last_seen.get(peer, 0) > 600:
            self._last_seen[peer] = now
            log.warning("remote API: authorized client %s connected", peer)

    # ------------------------------------------------------------ helpers
    def _get_agent(self):
        from ..agent import Agent

        desk = self.ctl.agent
        if desk is None:
            raise RuntimeError(f"{_name()} is still starting")
        if self._agent is None:
            self._agent = Agent(self.cfg, desk.tools, voice=True)
            self._agent.on_event = self.hub.publish
            self._agent.on_tool = lambda n, a, r: self.hub.publish(
                {"type": "tool", "name": n, "args": a, "result": r[:600]})
        # follow the HUD's AI selection
        self._agent.mode = desk.mode
        if getattr(desk, "order", None):
            self._agent.order = list(desk.order)
        return self._agent

    def _ask_sync(self, text: str, prepare: bool = True, pos: dict | None = None, in_car: bool = False,
                  open_here: bool = False) -> dict:
        from ..tools.route import POSITION_MAX_AGE, position_note

        agent = self._get_agent()
        t0 = time.perf_counter()
        # voice for each sentence is generated as soon as the model has written it
        feeder = speechprep.PieceFeeder(self.prep) if prepare and self.prep else None
        with self.ctl.agent_lock:           # one turn at a time (desk or car)
            # a new trip / a long break starts a fresh conversation
            if time.time() - self._last_ask > self.idle_reset:
                agent.reset()
            self._last_ask = time.time()
            tools = agent.tools
            answered = self._confirm_pending(tools, agent, text)
            if answered is not None:
                return {"reply": answered, "backend": "system", "seconds": round(time.perf_counter() - t0, 2),
                        "sentences": speechprep.speech_pieces(answered)}
            # where the user is: this request's GPS fix, or the last one while it's still fresh
            if pos:
                self._last_pos = (pos, in_car)
            elif self._last_pos and time.time() - self._last_pos[0]["at"] <= POSITION_MAX_AGE:
                pos, in_car = self._last_pos
            trips = self._trips(tools)
            if trips:
                trips.set_position(pos)
            place = trips.eta.place_at(pos) if trips else ""
            note = REMOTE_NOTE[:-1] + (DRIVING_NOTE if in_car else "") + position_note(pos, in_car, getattr(self.cfg.assistant, "units", "") != "metric",
                                                    place)
            if trips and trips.trip:
                note += (f" You're watching the user's drive to {trips.trip['name']} for traffic "
                         "(trip_status for an update, end_trip to stop).")
            if open_here:
                note += (" To open a web page, search the web, play music or open a news article, call the tool as "
                         "usual: the page then opens on the device that asked, not on this PC.")
            note += ")"
            tools.remote, tools.position = True, pos
            tools.turn_map = tools.turn_places = tools.turn_navigate = tools.turn_picture = None
            pages: list[dict] = []
            try:
                if open_here:                # pages go back with the answer, to open on the asking device
                    with capturing() as pages:
                        reply = agent.ask(text + note, on_text=feeder.feed if feeder else None)
                else:
                    reply = agent.ask(text + note, on_text=feeder.feed if feeder else None)
            finally:
                tools.remote, tools.position = False, None
                # the note only matters for the current question; keep it out of the saved history
                for m in agent.history:
                    if m.get("role") == "user" and isinstance(m.get("content"), str) and note in m["content"]:
                        m["content"] = m["content"].replace(note, "")
        pieces = feeder.finish(reply) if feeder else speechprep.speech_pieces(reply)
        # a traffic alert the phone hasn't heard yet (no heartbeat since): say it first
        alerts = trips.take_alerts() if trips else []
        if alerts:
            lead = " ".join(a["text"] for a in alerts)
            lead_pieces = speechprep.speech_pieces(lead)
            if self.prep:
                for p in lead_pieces:
                    self.prep.prepare(p)
            reply, pieces = f"{lead}\n\n{reply}", lead_pieces + pieces
        out = {"reply": reply, "backend": agent.last_backend, "seconds": round(time.perf_counter() - t0, 2),
               "sentences": pieces}
        if pages:
            out["open"] = pages                 # web pages for the asking device to open
        # what the tools produced for the phone's screen this turn
        if tools.turn_map:
            m = tools.turn_map
            out["map"] = {"id": m["id"], "url": m.get("url") or f"/v1/map/{m['id']}.png", "caption": m["caption"]}
            for k in ("kind", "refresh_s"):              # a radar: the app keeps it fresh
                if m.get(k):
                    out["map"][k] = m[k]
        if tools.turn_places:
            out["places"] = tools.turn_places
        if tools.turn_picture:
            out["picture"] = tools.turn_picture
        if tools.turn_navigate:
            out["navigate"] = tools.turn_navigate
            log.warning("remote: navigation handed to the phone (%s)", tools.turn_navigate["name"][:40])
        tools.turn_map = tools.turn_places = tools.turn_navigate = tools.turn_picture = None
        # a read-back waiting for the user's yes/no (email, download, calendar): the app can show buttons
        pend = getattr(tools, "pending_remote", None)
        if pend and pend.get("expires", 0) > time.time():
            out["confirm"] = {"question": pend["question"], "expires_in": round(pend["expires"] - time.time()),
                              "yes": "yes", "no": "no"}
        return out

    def _trips(self, tools=None):
        """The trip monitor (tools/route.py), with its alerts shown on the HUD."""
        if tools is None:
            agent = self.ctl.agent
            tools = agent.tools if agent is not None else None
        trips = getattr(tools, "trips", None) if tools is not None else None
        if trips is not None and trips.on_alert is None:
            trips.on_alert = lambda text: self.hub.publish({"type": "traffic", "text": text, "source": "car"})
        return trips

    @staticmethod
    def _confirm_pending(tools, agent, text: str) -> str | None:
        """An email (or other action) read back on the previous turn waits for the user's yes/no.
        Returns the reply if this request answered it; None to handle the request normally."""
        from ..tools import NO_REPLY, YES_REPLY

        pending, tools.pending_remote = getattr(tools, "pending_remote", None), None
        if not pending or time.time() > pending["expires"]:
            return None
        said = text.strip()
        if NO_REPLY.match(said):
            from ..persona import sir

            reply = sir(pending.get("no_reply") or "Okay, sir, I won't.")
        elif YES_REPLY.match(said) and len(said.split()) <= 6:
            reply = pending["run"]()
        else:
            return None            # something else (e.g. "change the subject"): the pending one is dropped
        agent.history += [{"role": "user", "content": said}, {"role": "assistant", "content": reply}]
        log.warning("remote confirmation: %r -> %s", said[:40], reply[:80])
        return reply

    def _lead(self, data: dict) -> int:
        """Lead-in for this request: `lead_in_ms` in the JSON body overrides the config (0-2000)."""
        try:
            return max(0, min(2000, int(data.get("lead_in_ms", self.lead_ms))))
        except (TypeError, ValueError):
            return self.lead_ms

    def _get_speaker(self):
        sp = getattr(self.ctl, "speaker", None)
        if sp is None:
            with self._lock:
                if self._speaker is None:
                    from ..voice.tts import Speaker

                    v = self.cfg.voice
                    self._speaker = Speaker(v.tts_voice, speed=v.tts_speed, engine=v.tts_engine,
                                           comma_pause=v.comma_pause)
            sp = self._speaker
        return sp

    def _pcm(self, text: str) -> np.ndarray:
        """Jarvis's voice for `text` (int16 at the speaker's rate), without lead-in/tail."""
        from ..voice.tts import clean_for_speech

        return self._get_speaker().synthesize(clean_for_speech(text) or "Okay.").astype(np.int16)

    def _padded(self, audio: np.ndarray, lead_ms: int | None, tail_ms: int | None = None) -> np.ndarray:
        sr = self._get_speaker().sample_rate
        lead = self.lead_ms if lead_ms is None else lead_ms
        tail = self.tail_ms if tail_ms is None else tail_ms
        return np.concatenate([np.zeros(int(sr * lead / 1000), np.int16), audio.astype(np.int16),
                               np.zeros(int(sr * tail / 1000), np.int16)])

    def _speech(self, text: str, lead_ms: int | None = None, opus: bool = False) -> tuple[bytes, str]:
        """(audio bytes, content type) for `text`: prepared audio if /v1/ask already made it."""
        audio = self.prep.get(text) if self.prep else None
        if audio is None:
            audio = self._pcm(text)
        # a piece cut mid-sentence ("Tomorrow in Springfield,") runs straight into the next one
        tail = 0 if not text.rstrip().rstrip("\"')]").endswith((".", "!", "?", ":", ";")) else None
        return speechprep.encode(self._padded(audio, lead_ms, tail), self._get_speaker().sample_rate, opus)

    def _wav(self, text: str, lead_ms: int | None = None) -> bytes:
        return self._speech(text, lead_ms, opus=False)[0]

    # ------------------------------------------------------------ endpoints
    async def ping(self, request):
        return web.json_response({"ok": True, "status": "online", "online": True,
                                  "name": self.cfg.assistant.name, "version": "1", "link": self.link is not None})

    @staticmethod
    def _text_of(data: dict) -> str:
        for k in ("text", "message", "query", "prompt", "input", "q", "command", "utterance"):
            if isinstance(data.get(k), str) and data[k].strip():
                return data[k].strip()
        return ""

    async def ask(self, request):
        try:
            data = await request.json()
        except Exception:
            data = {}
        text = self._text_of(data)[:2000]
        if not text:
            log.warning("remote API: %s with no message text; fields were %s", request.path, sorted(data))
        if not text:
            return web.json_response({"error": "empty"}, status=400)
        from ..tools.route import parse_location

        pos = parse_location(data.get("location"))
        in_car = bool(data.get("in_car"))
        log.warning("remote ask: %d chars, %s%s", len(text), "in car, " if in_car else "",
                    f"GPS fix ±{round(pos['accuracy_m'] or 0)} m, {round(pos['age_s'])} s old" if pos
                    else (f"unusable location {str(data['location'])[:20]!r}…" if data.get("location")
                          else "no location"))
        self.hub.publish({"type": "user", "text": text, "source": "car"})
        loop = asyncio.get_running_loop()
        try:
            out = await loop.run_in_executor(None, self._ask_sync, text, self.prepare_default and
                                             bool(data.get("prepare_speech", True)), pos, in_car,
                                             bool(data.get("open_here")))
        except Exception as e:
            log.exception("remote ask failed")
            return web.json_response({"error": str(e)[:200]}, status=503)
        self.hub.publish({"type": "assistant", "text": out["reply"], "backend": out["backend"],
                          "seconds": out["seconds"], "source": "car"})
        # the same answer under the field names apps commonly expect
        out.update(ok=True, text=out["reply"], response=out["reply"], answer=out["reply"], message=out["reply"])
        if data.get("voice") or data.get("tts") or data.get("audio") or data.get("speak"):
            wav = await loop.run_in_executor(None, self._wav, out["reply"], self._lead(data))
            b64 = base64.b64encode(wav).decode()
            out.update(audio_wav_base64=b64, audio=b64, audio_base64=b64, audio_mime="audio/wav")
        return web.json_response(out)

    async def heartbeat(self, request):
        """The app checks in while driving (every ~60 s): its GPS fix in, traffic alerts out."""
        try:
            data = await request.json()
        except Exception:
            data = {}
        from ..tools.route import parse_location

        pos = parse_location(data.get("location"))
        if pos:
            self._last_pos = (pos, bool(data.get("in_car")))
        trips = self._trips()
        alerts = []
        if trips is not None:
            trips.set_position(pos)
            alerts = trips.take_alerts()
        try:                                 # home alerts too: "the dryer has finished", motion, a leak...
            from ..tools import home_view

            home = home_view.take_alerts()
        except ImportError:
            home = []
        try:                                 # new email, the sentence the desk announced
            from ..tools import mail as mail_tools

            mail = mail_tools.take_alerts()
        except ImportError:
            mail = []
        if alerts or home or mail:
            log.warning("remote heartbeat: delivered %d traffic, %d home and %d email alert(s)",
                        len(alerts), len(home), len(mail))
            if self.prep:                    # the app fetches the voice next: have it ready
                for a in alerts + home + mail:
                    for p in speechprep.speech_pieces(a["text"]):
                        self.prep.prepare(p)
        out = [{"id": a["id"], "text": a["text"], "kind": a["kind"],
                "sentences": speechprep.speech_pieces(a["text"])} for a in alerts]
        out += [{"id": a["id"], "text": a["text"], "kind": "home", "category": a["category"],
                 "sentences": speechprep.speech_pieces(a["text"])} for a in home]
        out += [{"id": a["id"], "text": a["text"], "kind": "email", "account": a["account"], "count": a["count"],
                 "messages": a["messages"], "sentences": speechprep.speech_pieces(a["text"])} for a in mail]
        return web.json_response({"ok": True, "trip": trips.summary() if trips is not None else None,
                                  "alerts": out})

    async def route(self, request):
        """Turn-by-turn for the watched trip, from the car's position (JarvisAuto's own directions).
        200 with the route, 200 {"trip": null} when nothing is watched, 400 without a GPS fix, 501 without
        TomTom (or routing), 502 when TomTom fails, 503 while Jarvis is still starting (retry). Nothing is
        stored, and coordinates aren't logged."""
        try:
            data = await request.json()
        except Exception:
            data = {}
        from ..tools.route import parse_location

        pos = parse_location(data.get("location"))
        if self.ctl.agent is None:           # the first seconds after a restart: the tools aren't loaded yet
            return web.json_response({"ok": False, "error": f"{_name()} is still starting."}, status=503)
        trips = self._trips()
        if trips is None:
            return web.json_response({"ok": False, "error": f"Routing isn't set up on the home {_name()}."}, status=501)
        t = trips.trip                       # read once: the monitor thread can clear it
        if t is None:
            return web.json_response({"ok": True, "trip": None})
        if pos is None:
            return web.json_response({"ok": False, "error": "No GPS position from the phone."}, status=400)
        router = trips.eta.router
        if router is None or not router.traffic:
            return web.json_response({"ok": False, "error": "Directions need a TomTom key ([remote.route] tomtom_key)."},
                                     status=501)
        trips.set_position(pos)
        if trips.trip is not t:              # that fix was at the destination: the trip is over
            return web.json_response({"ok": True, "trip": None})
        loop = asyncio.get_running_loop()
        try:
            g = await loop.run_in_executor(None, router.guide, (pos["lat"], pos["lon"]), (t["lat"], t["lon"]))
        except Exception as e:
            log.warning("route failed: %s", type(e).__name__)
            return web.json_response({"ok": False, "error": f"The routing service didn't answer ({type(e).__name__})."},
                                     status=502)
        arrive = datetime.now().astimezone() + timedelta(seconds=g["duration_s"])
        log.info("route: %d steps, %d m to the watched trip", len(g["steps"]), g["distance_m"])
        return web.json_response({"ok": True, "destination": t["name"],
                                  "arrive": arrive.isoformat(timespec="seconds"), **g})

    async def trip(self, request):
        """Start a watched trip to a place the driver picked in the car app (TripMonitor.start, the same path
        as the watch_trip tool, without a model call or a spoken reply). Statuses in the module docstring;
        never 404 (the app reads that as an older desktop). Neither the place nor coordinates are logged; the
        request and its result go to COMMS and the car conversation (as a /v1/ask turn would)."""
        try:
            data = await request.json()
        except Exception:
            data = {}
        if not isinstance(data, dict):
            data = {}
        from ..tools.route import TripError, parse_location

        if self.ctl.agent is None:
            return web.json_response({"ok": False, "error": f"{_name()} is still starting.", "reason": "starting"},
                                     status=503)
        dest = str(data.get("destination") or "").strip()
        if not dest:
            return web.json_response({"ok": False, "error": "No destination.", "reason": "no_destination"},
                                     status=400)
        trips = self._trips()
        if trips is None:
            return web.json_response({"ok": False, "error": f"Routing isn't set up on the home {_name()}.",
                                      "reason": "no_tomtom"}, status=501)
        trips.set_position(parse_location(data.get("location")))
        lat, lon = _coord(data.get("lat"), 90), _coord(data.get("lon"), 180)
        if lat is None or lon is None:
            lat = lon = None                 # both or neither
        loop = asyncio.get_running_loop()
        try:
            await loop.run_in_executor(None, trips.start, dest, lat, lon)
        except TripError as e:
            log.warning("car app trip not started (%s)", e.kind)
            await loop.run_in_executor(None, self._trip_said, dest, str(e))
            return web.json_response({"ok": False, "error": str(e), "reason": e.kind}, status=e.status)
        log.warning("car app started a trip (%s)", "a picked place" if lat is not None else "a place by name")
        summary = trips.summary()
        if summary:
            mins = summary["minutes_left"]
            await loop.run_in_executor(None, self._trip_said, dest, f"Taking you to {summary['destination']}, "
                                       f"about {mins} minute{'' if mins == 1 else 's'} away.")
        return web.json_response({"ok": True, "trip": summary})

    def _trip_said(self, dest: str, reply: str) -> None:
        """A trip the car app started (or couldn't): in COMMS and the car conversation, so a follow-up
        ("how long now?", "not that one") has it, as if it had been asked through /v1/ask."""
        said = f"Navigate to {dest}"
        self.hub.publish({"type": "user", "text": said, "source": "car"})
        self.hub.publish({"type": "assistant", "text": reply, "backend": "system", "seconds": 0, "source": "car"})
        try:
            agent = self._get_agent()
            with self.ctl.agent_lock:
                if time.time() - self._last_ask > self.idle_reset:
                    agent.reset()
                self._last_ask = time.time()
                agent.history += [{"role": "user", "content": said}, {"role": "assistant", "content": reply}]
        except Exception:
            log.exception("couldn't add the car app's trip to the conversation")

    # ------------------------------------------------------------ home devices (the app's Home screens)
    def _home(self):
        desk = self.ctl.agent
        tools = desk.tools if desk is not None else None
        return getattr(tools, "home", None), getattr(tools, "fortigate", None)

    def _home_device(self, name: str):
        home, _ = self._home()
        if home is None:
            return None, None
        return home, next((d for d in home.all() if d.name == name), None)

    async def home_get(self, request):
        """Every home device, grouped, with a state per device (the same snapshot as the HUD's HOME)."""
        from ..tools import home_view

        home, fg = self._home()
        if home is None:
            return web.json_response({"groups": [], "network": None, "alerts": [], "pending": True})
        try:
            max_age = float(request.query.get("max_age", home_view.SERVE_SECONDS))
        except ValueError:
            max_age = home_view.SERVE_SECONDS
        snap = await asyncio.to_thread(home_view.snapshot, home, fg, request.query.get("fresh") == "1", max_age)
        return web.json_response(snap)

    async def home_control(self, request):
        """One button press: {"name", "action", "value"} -> {"text", "item"}. The siren and pairing are
        voice-only (use /v1/ask, which asks for a yes/no)."""
        from ..tools import home_view

        try:
            body = await request.json()
        except Exception:
            body = {}
        action = str(body.get("action", "")).lower()
        if action not in home_view.CONTROL_ACTIONS:
            return web.json_response({"error": f"{action!r} isn't available as a button; ask {_name()} instead"},
                                     status=400)
        home, dev = self._home_device(str(body.get("name", "")))
        if dev is None:
            return web.json_response({"error": "no such device"}, status=404)
        text = await asyncio.to_thread(home.control, dev, action, str(body.get("value", "")))
        item = await asyncio.to_thread(home_view._item, home, dev)
        home_view.update_item(item)
        log.warning("remote: home %s %s %s", dev.name, action, str(body.get("value", ""))[:20])
        self.hub.publish({"type": "notice", "text": f"Car app: {dev.name} {action} - {text[:80]}"})
        return web.json_response({"text": f"{dev.name}: {text}", "item": item})

    async def home_history(self, request):
        from ..tools.home_history import history_payload

        return web.json_response(await asyncio.to_thread(history_payload, request.query.get("name", ""),
                                                         request.query.get("range", "24h")))

    async def home_camera(self, request):
        """A camera's latest picture (image/jpeg); X-Snapshot-Note says how old it is."""
        home, dev = self._home_device(request.query.get("name", ""))
        if dev is None or dev.kind != "camera" or not getattr(home, "ring", None):
            return web.json_response({"error": "no such camera"}, status=404)
        img, note = await asyncio.to_thread(home.ring.snapshot_bytes, dev)
        if not img:
            return web.json_response({"error": note}, status=502)
        return web.Response(body=img, content_type="image/jpeg",
                            headers={"Cache-Control": "no-store", "X-Snapshot-Note": note[:200]})

    async def map_png(self, request):
        """A map a tool made this session (find_nearby, traffic_report, show_map ...), as a PNG."""
        from ..tools.explore import MAPS

        def num(k, d):
            try:
                return int(request.query.get(k, d))
            except ValueError:
                return d

        dark = request.query.get("theme", "dark").lower() != "light"
        try:
            png = await asyncio.get_running_loop().run_in_executor(
                None, MAPS.png, request.match_info["id"], num("w", 640), num("h", 400), dark)
        except Exception as e:
            log.exception("map render failed")
            return web.json_response({"error": str(e)[:200]}, status=503)
        if png is None:
            return web.json_response({"error": "no such map (they're kept for the last 30)"}, status=404)
        return web.Response(body=png, content_type="image/png", headers={"Cache-Control": "private, max-age=600"})

    def _texts(self):
        desk = self.ctl.agent
        return getattr(desk.tools if desk is not None else None, "texts", None)

    def _texts_off(self):
        if self.ctl.agent is None:
            return web.json_response({"ok": False, "error": "Still starting.", "reason": "starting"}, status=503)
        return web.json_response({"ok": False, "error": "Texts are turned off on the home computer ([texts] enabled).",
                                  "reason": "disabled"}, status=403)

    async def texts_post(self, request):
        """Texts the phone app sends (its own SMS/MMS): kept for the HUD, read_texts and announcements.
        Only counts are logged, never who or what."""
        from ..tools.texts import _publish

        texts = self._texts()
        if texts is None:
            return self._texts_off()
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = None
        msgs = body.get("messages") if isinstance(body, dict) else None
        if not isinstance(msgs, list):
            return web.json_response({"ok": False, "error": "Send {\"messages\": [...]}.", "reason": "bad_request"},
                                     status=400)
        if len(msgs) > 1000:
            return web.json_response({"ok": False, "error": "At most 1000 messages a request.",
                                      "reason": "too_many"}, status=413)
        res = await asyncio.to_thread(texts.phone.add, msgs)
        log.info("phone app sent %d texts (%d new or changed, %d skipped)", len(msgs), res["stored"], res["skipped"])
        if res["stored"]:
            _publish({"type": "texts"})               # the HUD's TEXT MESSAGES panel reloads
        return web.json_response({"ok": True, **res})

    async def texts_state(self, request):
        texts = self._texts()
        if texts is None:
            return web.json_response({"enabled": False, "pending": self.ctl.agent is None})
        from ..tools.texts import KEEP_DAYS

        st = await asyncio.to_thread(texts.phone.state)
        return web.json_response({"enabled": True, "keep_days": KEEP_DAYS, "source": texts.name(), **st})

    async def texts_delete(self, request):
        from ..tools.texts import _publish

        texts = self._texts()
        if texts is None:
            return self._texts_off()
        await asyncio.to_thread(texts.phone.forget)
        log.warning("phone app's texts deleted (text sync turned off on the phone)")
        _publish({"type": "texts"})
        return web.json_response({"ok": True})

    async def tile_png(self, request):
        """One TomTom map tile for the phone's route map (explore.TomTom.tile, cached on the PC)."""
        from ..tools.explore import MAPS

        kind = request.match_info["kind"]
        try:
            z, x, y = (int(request.match_info[k]) for k in ("z", "x", "y"))
        except ValueError:
            z = x = y = -1
        if kind not in ("base", "traffic") or not 0 <= z <= 22 or not (0 <= x < 2 ** z and 0 <= y < 2 ** z):
            return web.json_response({"error": "bad tile: kind is base or traffic, z 0-22, x and y 0..2^z-1"},
                                     status=400)
        tt = MAPS.tt
        if tt is None:
            return web.json_response({"error": "Map tiles need a TomTom key ([remote.route] tomtom_key)."},
                                     status=501)
        dark = request.query.get("theme", "dark").lower() != "light"
        png = await asyncio.to_thread(tt.tile, kind, z, x, y, dark)
        if not png:
            return web.json_response({"error": "TomTom didn't return the tile"}, status=502)
        age = 86400 if kind == "base" else 60
        return web.Response(body=png, content_type="image/png", headers={"Cache-Control": f"private, max-age={age}"})

    async def radar_png(self, request):
        """A radar view show_radar made, drawn now (tools/radar.py). The car's position isn't logged."""
        from ..tools.radar import RADARS

        def num(k, d):
            try:
                return int(request.query.get(k, d))
            except ValueError:
                return d

        def deg(k, lim):
            try:
                v = float(request.query[k])
            except (KeyError, ValueError):
                return None
            return v if math.isfinite(v) and -lim <= v <= lim else None

        lat, lon = deg("lat", 90), deg("lon", 180)
        if lat is None or lon is None:
            lat = lon = None
        heading = deg("heading", 360)
        dark = request.query.get("theme", "dark").lower() != "light"
        try:
            img = await asyncio.get_running_loop().run_in_executor(
                None, lambda: RADARS.image(request.match_info["id"], num("w", 640), num("h", 400), dark, lat, lon,
                                           heading))
        except Exception as e:
            log.exception("radar render failed")
            return web.json_response({"error": str(e)[:200]}, status=503)
        if img is None:
            return web.json_response({"error": "no such radar (expired): ask for the radar again"}, status=404)
        return web.Response(body=img, content_type="image/jpeg", headers={"Cache-Control": "no-store"})

    async def speak(self, request):
        try:
            data = await request.json()
        except Exception:
            data = {}
        text = self._text_of(data)[:4000]
        if not text:
            return web.json_response({"error": "empty"}, status=400)
        # Ogg/Opus when the Accept header prefers it (or "format": "opus"); WAV otherwise
        opus = speechprep.wants_opus(request.headers.get("Accept", ""), str(data.get("format", "")))
        t0 = time.perf_counter()
        prepared = bool(self.prep and self.prep.has(text))
        body, ctype = await asyncio.get_running_loop().run_in_executor(
            None, self._speech, text, self._lead(data), opus)
        log.warning("remote speak: %d chars -> %s %d KB in %.2fs%s", len(text), ctype.split(";")[0],
                    len(body) // 1024, time.perf_counter() - t0, " (prepared)" if prepared else "")
        resp = web.Response(body=body)
        resp.headers["Content-Type"] = ctype
        return resp

    # ------------------------------------------------------------ speech to text
    def _get_stt(self):
        """The desk's loaded Whisper model, or (text-only mode) our own copy, loaded once."""
        stt = getattr(self.ctl, "stt", None)
        if stt is not None:
            return stt
        with self._lock:
            if self._stt is None:
                from ..voice.stt import Transcriber

                v = self.cfg.voice
                self._stt = Transcriber(v.stt_model, v.stt_device, v.stt_compute_type, v.vocabulary, v.corrections)
            return self._stt

    @staticmethod
    def _pcm16k(body: bytes, content_type: str = "") -> np.ndarray:
        """16 kHz mono int16 samples from an upload in any common audio format.

        16-bit WAV is read directly (fastest). Everything else goes through ffmpeg: M4A/AAC, MP3,
        Ogg/Opus/Vorbis, WebM, 3GP/AMR, FLAC, ALAC, WMA, CAF, other WAV encodings (8/24/32-bit,
        float, mu-law/A-law, any rate). Headerless PCM is accepted when labelled audio/L16 /
        audio/pcm / audio/raw (rate= and channels= parameters, default 16000 Hz mono).
        """
        ctype = content_type.lower()
        base = ctype.split(";")[0].strip()
        if base in ("audio/l16", "audio/pcm", "audio/raw", "audio/x-raw", "audio/s16le"):
            params = dict(p.strip().split("=", 1) for p in ctype.split(";")[1:] if "=" in p)
            rate, ch = int(params.get("rate", 16000)), int(params.get("channels", 1))
            raw = body[: len(body) - len(body) % (2 * ch)]
            a = np.frombuffer(raw, "<i2" if base != "audio/l16" else ">i2").astype(np.int16)
            return RemoteServer._mono16k(a, ch, rate)
        if body[:4] == b"RIFF" and body[8:12] == b"WAVE":
            try:
                with wave.open(io.BytesIO(body)) as w:
                    ch, width, rate = w.getnchannels(), w.getsampwidth(), w.getframerate()
                    raw = w.readframes(w.getnframes())
                if width == 2:
                    raw = raw[: len(raw) - len(raw) % (2 * ch)]
                    return RemoteServer._mono16k(np.frombuffer(raw, np.int16), ch, rate)
            except (wave.Error, EOFError, ValueError):
                pass                                        # other WAV encodings: ffmpeg
        return RemoteServer._ffmpeg_decode(body)

    @staticmethod
    def _mono16k(a: np.ndarray, ch: int, rate: int) -> np.ndarray:
        if ch > 1:
            a = a[: len(a) - len(a) % ch].reshape(-1, ch).mean(axis=1).astype(np.int16)
        if rate != 16000 and len(a):
            n = int(len(a) * 16000 / rate)
            a = np.interp(np.linspace(0, len(a), n, endpoint=False), np.arange(len(a)), a).astype(np.int16)
        return a

    @staticmethod
    def _ffmpeg_decode(body: bytes) -> np.ndarray:
        import os
        import shutil
        import subprocess
        import tempfile

        ff = shutil.which("ffmpeg")
        if not ff:
            raise ValueError("send a 16-bit PCM WAV (ffmpeg isn't installed for other formats)")
        # a temp file, not a pipe: phone M4A/3GP recordings keep their index (moov atom) at the
        # end of the file, which ffmpeg can only reach by seeking
        fd, path = tempfile.mkstemp(prefix="jarvis-stt-", suffix=".audio")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(body)
            r = subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-i", path, "-vn", "-ac", "1",
                                "-ar", "16000", "-f", "s16le", "pipe:1"], capture_output=True, timeout=30,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
        if r.returncode != 0 or not r.stdout:
            raise ValueError("couldn't read that audio (unrecognized or damaged format)")
        return np.frombuffer(r.stdout[: len(r.stdout) // 2 * 2], np.int16)

    def _transcribe_sync(self, body: bytes, content_type: str = "") -> str:
        from ..voice.stt import is_hallucination

        audio = self._pcm16k(body, content_type)
        if len(audio) < 1600:                               # under 0.1 s: nothing said
            return ""
        text = self._get_stt().transcribe(audio, vad=True)  # car noise: skip non-speech parts
        return "" if is_hallucination(text) else text

    async def transcribe(self, request):
        """POST a recorded utterance (audio/wav, 16 kHz mono 16-bit) -> {"text": "..."}.

        Pure speech-to-text: no agent turn (so no agent_lock), no HUD entry; the question
        itself arrives through /v1/ask right after.
        """
        body = await request.read()
        if not body:
            return web.json_response({"error": "empty body: send the WAV as the request body"}, status=400)
        ctype = request.headers.get("Content-Type", "")
        if body[:1] in (b"{", b"[") or request.content_type.startswith("multipart/"):
            body, ctype = await self._extract_upload(request, body)
            if not body:
                return web.json_response({"error": "no audio found in the upload"}, status=400)
        t0 = time.perf_counter()
        try:
            text = await asyncio.get_running_loop().run_in_executor(None, self._transcribe_sync, body, ctype)
        except ValueError as e:
            log.warning("remote transcribe: %s, %d KB -> unreadable (%s)", ctype or "?", len(body) // 1024, e)
            return web.json_response({"error": str(e)}, status=400)
        except Exception as e:
            log.exception("remote transcribe failed")
            return web.json_response({"error": str(e)[:200]}, status=503)
        # format, size and speed only, never the words (the question is logged by /v1/ask)
        log.warning("remote transcribe: %s, %d KB -> %d words in %.2fs", ctype or "?", len(body) // 1024,
                    len(text.split()), time.perf_counter() - t0)
        return web.json_response({"text": text.strip()})

    @staticmethod
    async def _extract_upload(request, body: bytes) -> tuple[bytes, str]:
        """Audio sent as a multipart form field or base64 in JSON, rather than as the raw body.
        Returns (audio bytes, its content type if given)."""
        if request.content_type.startswith("multipart/"):
            import email.parser
            import email.policy

            # the body is already read: parse the form from the bytes
            msg = email.parser.BytesParser(policy=email.policy.default).parsebytes(
                b"Content-Type: " + request.headers.get("Content-Type", "").encode() + b"\r\n\r\n" + body)
            for part in msg.iter_parts():
                data = part.get_payload(decode=True)
                ptype = part.get("Content-Type", "") or ""
                if data and (part.get_filename() or ptype.startswith("audio/")):
                    return data, ptype
            return b"", ""
        try:
            data = json.loads(body)
        except ValueError:
            return body, ""
        if not isinstance(data, dict):
            return b"", ""
        for k in ("audio", "audio_base64", "wav", "data", "file", "content"):
            v = data.get(k)
            if isinstance(v, str) and v:
                # "data:audio/mp4;base64,...." or plain base64
                head, _, b64 = v.rpartition(",")
                mime = head[5:].split(";base64")[0] if head.startswith("data:") else ""
                mime = mime or str(data.get("mime_type") or data.get("mimeType") or data.get("content_type") or "")
                try:
                    return base64.b64decode(b64 + "=" * (-len(b64) % 4)), mime
                except ValueError:
                    return b"", ""
        return b"", ""

    async def reset(self, request):
        if self._agent is not None:
            self._agent.reset()
        return web.json_response({"ok": True})
