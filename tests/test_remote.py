import json
import socket
import time
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest

from jarvis.tools import ToolRegistry, params
from jarvis.web.hub import Controller, Hub
from jarvis.web.remote import RemoteServer


def make_registry():
    reg = ToolRegistry(confirm=lambda q: True)
    reg.add("get_weather", "weather", params({}), lambda: "sunny")
    reg.add("open_app", "open", params({"name": {"type": "string"}}), lambda name: f"opened {name}")
    reg.add("forget", "forget", params({}), lambda: "forgot", confirm=True)
    return reg


def test_remote_mode_has_every_tool():
    """The phone app is used away from the car too: every tool, and confirmations become a read-back."""
    reg = make_registry()
    reg.remote = True
    assert {s["function"]["name"] for s in reg.schemas()} == {s["function"]["name"] for s in reg.schemas(remote=False)}
    assert reg.run("get_weather", {}) == "sunny"
    assert reg.run("open_app", {"name": "notepad"}) == "opened notepad"
    out = reg.run("forget", {})
    assert out.startswith("WAITING FOR CONFIRMATION") and reg.pending_remote     # nothing done yet
    assert reg.pending_remote["run"]() == "forgot"                               # the user's yes runs it


class FakeAgent:
    def __init__(self, tools):
        self.tools, self.mode, self.claude_first, self.last_backend = tools, "auto", False, "primary"
        self.seen_remote = None
        self.history = []

    def reset(self):
        self.history.clear()

    def ask(self, text, on_text=None):
        self.seen_remote = self.tools.remote
        self.seen_text, self.seen_position = text, self.tools.position
        reply = "reply to " + text.split("\n")[0]
        if on_text:
            on_text(reply)
        return reply


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def call(port, path, body=None, key="k" * 40):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}",
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def start(allow, port):
    hub = Hub()
    ctl = Controller(hub, voice_enabled=False)
    ctl.agent = SimpleNamespace(tools=make_registry(), mode="auto", claude_first=False)
    srv = RemoteServer(SimpleNamespace(assistant=SimpleNamespace(name="Jarvis")), ctl, hub,
                       {"host": "127.0.0.1", "port": port, "allow": allow, "key": "k" * 40})
    fake = FakeAgent(ctl.agent.tools)
    srv._agent = fake
    srv.start()
    time.sleep(0.5)
    return srv, fake


def test_remote_api_key_subnet_and_ask():
    port = free_port()
    srv, fake = start(["127.0.0.0/8"], port)
    assert call(port, "/v1/ping")[1]["ok"] is True
    assert call(port, "/api/mobile/health")[0] == 200
    assert call(port, "/v1/ping", key="wrong" * 8)[0] == 401
    st, out = call(port, "/v1/ask", {"text": "weather?"})
    assert st == 200 and out["reply"] == "reply to weather?"
    assert fake.seen_remote is True and fake.tools.remote is False     # restricted only during the turn
    assert fake.seen_position is None and "latitude" not in fake.seen_text


def test_ask_with_gps_location():
    port = free_port()
    srv, fake = start(["127.0.0.0/8"], port)
    loc = {"lat": 39.6, "lon": -89.5, "accuracy_m": 8, "speed_mps": 29.1, "heading_deg": 182,
           "altitude_m": 370, "age_s": 3, "time": "2026-11-23T20:41:07Z"}
    st, out = call(port, "/v1/ask", {"text": "how long until I'm home?", "voice": False, "in_car": True,
                                     "location": loc})
    assert st == 200
    assert fake.seen_position["lat"] == 39.6 and fake.tools.position is None   # only during the turn
    assert "39.6" not in fake.seen_text and "driving at about 65 mph" in fake.seen_text
    assert all("latitude" not in str(m.get("content")) for m in fake.history)   # not kept in history
    # a follow-up without a fix still knows where the user was a moment ago
    call(port, "/v1/ask", {"text": "and to Springfield?", "in_car": True})
    assert fake.seen_position["lat"] == 39.6
    # nonsense is ignored, not an error
    st, _ = call(port, "/v1/ask", {"text": "hi", "location": {"lat": "?"}})
    assert st == 200


def test_remote_api_rejects_other_subnets():
    port = free_port()
    start(["10.9.8.0/24"], port)
    assert call(port, "/v1/ping")[0] == 403                            # 127.0.0.1 isn't in the WireGuard subnet


def test_remote_requires_strong_key():
    with pytest.raises(ValueError):
        RemoteServer(None, None, None, {"host": "127.0.0.1", "allow": ["127.0.0.0/8"], "key": "short"})


def test_action_tools_limited_per_request():
    reg = ToolRegistry()
    for n in ("play_music", "media_control", "open_app", "remember"):
        reg.add(n, n, params({}), (lambda n: lambda: f"{n} done")(n))
    reg.turn_actions = []
    assert reg.run("play_music", {}) == "play_music done"
    assert reg.run("play_music", {}).startswith("NOT DONE")        # same action twice
    assert reg.run("media_control", {}) == "media_control done"
    assert reg.run("open_app", {}) == "open_app done"
    assert reg.run("remember", {}).startswith("NOT DONE")          # over the per-request limit
    reg.turn_actions = []                                          # next request
    assert reg.run("remember", {}) == "remember done"


def test_speech_wav_has_lead_in_for_the_phone():
    import io
    import wave

    import numpy as np

    sp = SimpleNamespace(sample_rate=24000, synthesize=lambda t: np.full(2400, 9000, np.int16))   # 0.1 s "speech"
    ctl = SimpleNamespace(speaker=sp)
    srv = RemoteServer(None, ctl, None, {"host": "127.0.0.1", "allow": ["127.0.0.0/8"], "key": "k" * 40})

    def first_sound_ms(raw):
        w = wave.open(io.BytesIO(raw))
        a = np.frombuffer(w.readframes(w.getnframes()), np.int16)
        return 1000 * int(np.argmax(np.abs(a) > 100)) / w.getframerate(), 1000 * len(a) / w.getframerate()

    start_ms, total = first_sound_ms(srv._wav("Mixing red and blue creates purple."))
    assert start_ms == 600 and total == 600 + 100 + 200        # default lead-in + speech + tail
    assert srv._lead({"lead_in_ms": 300}) == 300 and srv._lead({"lead_in_ms": 99999}) == 2000
    assert first_sound_ms(srv._wav("x", 0))[0] == 0


class FakeSTT:
    def __init__(self):
        self.got = None

    def transcribe(self, audio, vad=False):
        self.got = (len(audio), audio.dtype, vad)
        return "what is two plus two" if audio.any() else "you"     # Whisper's "you" on silence


def _wav(seconds=2.0, rate=16000, channels=1, silent=False):
    import io
    import wave

    import numpy as np

    n = int(seconds * rate)
    a = np.zeros(n, np.int16) if silent else (np.sin(np.arange(n) * 0.05) * 8000).astype(np.int16)
    if channels == 2:
        a = np.repeat(a, 2)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels), w.setsampwidth(2), w.setframerate(rate)
        w.writeframes(a.tobytes())
    return buf.getvalue()


def _post_raw(port, path, body, ctype, key="k" * 40):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=body, method="POST",
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": ctype})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_transcribe_endpoint():
    import base64

    port = free_port()
    srv, fake = start(["127.0.0.0/8"], port)
    stt = srv.ctl.stt = FakeSTT()
    # the app's format: raw 16 kHz mono 16-bit WAV body, ~300 KB (over the old 64 KB limit)
    st, out = _post_raw(port, "/v1/transcribe", _wav(9.5), "audio/wav")
    assert st == 200 and out == {"text": "what is two plus two"}
    assert stt.got == (152000, "int16", True)                      # 9.5 s at 16 kHz, noise filter on
    # silence -> "" (the app then falls back to the phone's recognizer)
    assert _post_raw(port, "/v1/transcribe", _wav(silent=True), "audio/wav") == (200, {"text": ""})
    # stereo 44.1 kHz is converted to 16 kHz mono
    _post_raw(port, "/v1/transcribe", _wav(1.0, 44100, 2), "audio/wav")
    assert stt.got[0] == 16000
    # base64 in JSON and a multipart form also work
    b64 = base64.b64encode(_wav(1.0)).decode()
    assert _post_raw(port, "/v1/transcribe", json.dumps({"audio": b64}).encode(), "application/json")[0] == 200
    bnd = "XyZ"
    form = (f"--{bnd}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.wav\"\r\n"
            f"Content-Type: audio/wav\r\n\r\n").encode() + _wav(1.0) + f"\r\n--{bnd}--\r\n".encode()
    assert _post_raw(port, "/v1/transcribe", form, f"multipart/form-data; boundary={bnd}")[1]["text"]
    # bad input and a bad key
    assert _post_raw(port, "/v1/transcribe", b"", "audio/wav")[0] == 400
    assert _post_raw(port, "/v1/transcribe", _wav(1.0), "audio/wav", key="x" * 40)[0] == 401
    assert fake.seen_remote is None                                  # no agent turn happened


FORMATS = [  # (name, ffmpeg output args) - what phones and browsers commonly record/send
    ("m4a-aac (moov at end, Android MediaRecorder)", ["-c:a", "aac", "-f", "mp4"]),
    ("3gp-amr (old Android)", ["-ar", "8000", "-c:a", "libopencore_amrnb", "-b:a", "12.2k", "-f", "3gp"]),
    ("ogg-opus (Android, WhatsApp)", ["-c:a", "libopus", "-f", "ogg"]),
    ("webm-opus (browser MediaRecorder)", ["-c:a", "libopus", "-f", "webm"]),
    ("ogg-vorbis", ["-c:a", "libvorbis", "-f", "ogg"]),
    ("mp3", ["-c:a", "libmp3lame", "-f", "mp3"]),
    ("flac", ["-c:a", "flac", "-f", "flac"]),
    ("aac-adts", ["-c:a", "aac", "-f", "adts"]),
    ("caf-alac (iPhone)", ["-c:a", "alac", "-f", "caf"]),
    ("wma", ["-c:a", "wmav2", "-f", "asf"]),
    ("wav 24-bit 48 kHz stereo", ["-ac", "2", "-ar", "48000", "-c:a", "pcm_s24le", "-f", "wav"]),
    ("wav float32", ["-c:a", "pcm_f32le", "-f", "wav"]),
    ("wav mu-law 8 kHz", ["-ar", "8000", "-c:a", "pcm_mulaw", "-f", "wav"]),
    ("wav 8-bit", ["-c:a", "pcm_u8", "-f", "wav"]),
]


@pytest.mark.parametrize("name,args", FORMATS, ids=[f[0] for f in FORMATS])
def test_transcribe_decodes_common_formats(name, args, tmp_path):
    import shutil
    import subprocess

    import numpy as np

    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg")
    out = tmp_path / "clip"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
                    "-ac", "1", "-ar", "16000", *args, "-y", str(out)], check=True)
    a = RemoteServer._pcm16k(out.read_bytes(), "application/octet-stream")
    assert abs(len(a) / 16000 - 2.0) < 0.15, f"{name}: {len(a) / 16000:.2f}s"
    assert np.abs(a.astype(np.int32)).mean() > 300, f"{name}: silent"


def test_transcribe_raw_pcm_by_content_type():
    import numpy as np

    tone = (np.sin(np.arange(16000) * 0.1) * 8000).astype(np.int16)
    assert len(RemoteServer._pcm16k(tone.tobytes(), "audio/pcm")) == 16000
    assert len(RemoteServer._pcm16k(tone.byteswap().tobytes(), "audio/L16; rate=8000; channels=1")) == 32000
    with pytest.raises(ValueError):
        RemoteServer._pcm16k(b"this is not audio at all" * 50, "application/octet-stream")


# ---------- spoken replies: pieces, prepared audio, Opus ----------
def test_speech_pieces_split_a_long_first_sentence():
    from jarvis.web.speechprep import speech_pieces

    p = speech_pieces("Tomorrow in Springfield, it'll be partly cloudy with a high of 36 and a low of 28. "
                      "No snow expected, sir. **Bundle up.**")
    assert p == ["Tomorrow in Springfield,", "it'll be partly cloudy with a high of 36 and a low of 28.",
                 "No snow expected, sir.", "Bundle up."]
    assert speech_pieces("Yes, sir. It's 4:30.") == ["Yes, sir.", "It's 4:30."]       # short: not cut


def test_wants_opus_from_accept_header():
    from jarvis.web import speechprep

    if not speechprep.FFMPEG:
        pytest.skip("needs ffmpeg")
    w = speechprep.wants_opus
    assert w("audio/ogg; codecs=opus, audio/mpeg;q=0.8, audio/wav;q=0.5")      # what the app sends
    assert not w("audio/wav")
    assert not w("")
    assert not w("audio/wav, audio/ogg;q=0.5")
    assert w("", "opus") and not w("audio/ogg", "wav")


def test_prepared_speech_is_reused():
    import numpy as np

    from jarvis.web.speechprep import PieceFeeder, SpeechPrep

    made = []
    prep = SpeechPrep(lambda t: made.append(t) or np.full(100, 7, np.int16))
    f = PieceFeeder(prep)
    for chunk in ["Tomorrow will be ", "cold. Bundle ", "up, sir."]:
        f.feed(chunk)
    assert f.finish("Tomorrow will be cold. Bundle up, sir.") == ["Tomorrow will be cold.", "Bundle up, sir."]
    assert prep.get("Tomorrow will be cold.") is not None and prep.get("bundle up, sir") is not None
    assert made == ["Tomorrow will be cold.", "Bundle up, sir."]                   # each made once, in order
    assert prep.get("Something never prepared.") is None


def test_speak_returns_opus_when_asked_and_uses_prepared_audio():
    import numpy as np

    from jarvis.web import speechprep

    if not speechprep.FFMPEG:
        pytest.skip("needs ffmpeg")
    port = free_port()
    srv, fake = start(["127.0.0.0/8"], port)
    calls = []
    srv.ctl.speaker = SimpleNamespace(sample_rate=24000, synthesize=lambda t: calls.append(t) or
                                      (np.sin(np.arange(24000) * 0.05) * 8000).astype(np.int16))
    st, out = call(port, "/v1/ask", {"text": "Weather?"})
    assert out["sentences"] == ["reply to Weather?"]
    time.sleep(0.5)                                                         # prepared in the background
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/speak", method="POST",
                                 data=json.dumps({"text": "reply to Weather?"}).encode(),
                                 headers={"Authorization": "Bearer " + "k" * 40, "Content-Type": "application/json",
                                          "Accept": "audio/ogg; codecs=opus, audio/wav;q=0.5"})
    with urllib.request.urlopen(req, timeout=20) as r:
        body, ctype = r.read(), r.headers["Content-Type"]
    assert ctype.startswith("audio/ogg") and body[:4] == b"OggS"
    assert calls == ["reply to Weather?"]                                    # synthesized once, by /v1/ask


def test_first_piece_prepared_before_the_sentence_ends():
    import numpy as np

    from jarvis.web.speechprep import PieceFeeder, SpeechPrep

    made = []
    prep = SpeechPrep(lambda t: made.append(t) or np.zeros(10, np.int16))
    f = PieceFeeder(prep)
    f.feed("Tomorrow in Springfield, it'll be partly cloudy with a high of 36 and")   # sentence not finished
    time.sleep(0.2)
    assert made == ["Tomorrow in Springfield,"]                                          # already started
    f.feed(" a low of 28. Bundle up.")
    pieces = f.finish("Tomorrow in Springfield, it'll be partly cloudy with a high of 36 and a low of 28. Bundle up.")
    time.sleep(0.2)
    assert pieces[0] == "Tomorrow in Springfield," and made == pieces                     # same split, each once


def test_joined_pieces_are_built_from_prepared_audio():
    import numpy as np

    from jarvis.web.speechprep import PieceFeeder, SpeechPrep

    made = []
    prep = SpeechPrep(lambda t: made.append(t) or np.full(1000, len(made), np.int16))
    pieces = PieceFeeder(prep).finish("Ah, testing again, sir. How delightfully futuristic. I do hope it works.")
    assert pieces == ["Ah, testing again, sir.", "How delightfully futuristic.", "I do hope it works."]
    # the app joined the 2nd and 3rd sentences into one request
    joined = "How delightfully futuristic. I do hope it works."
    assert prep.has(joined)
    a = prep.get(joined)
    assert a is not None and len(a) > 2000                      # both parts plus a short pause
    assert made == pieces                                        # nothing generated twice
    assert not prep.has("How delightfully futuristic. Something else.")


def test_heartbeat_delivers_traffic_alerts_once():
    from jarvis.tools import route

    port = free_port()
    srv, fake = start(["127.0.0.0/8"], port)
    mon = route.TripMonitor(route.Eta(fake.tools, None, {}))
    fake.tools.trips = srv.ctl.agent.tools.trips = mon
    loc = {"lat": 39.6, "lon": -89.5, "age_s": 1}
    st, out = call(port, "/v1/heartbeat", {"in_car": True, "location": loc})
    assert st == 200 and out["alerts"] == [] and out["trip"] is None
    assert mon.position["lat"] == 39.6                       # the monitor gets the phone's fix
    mon._alert("Traffic update: a traffic jam ahead. You'll now reach X around 4:12, about 7 minutes later.", "slower")
    st, out = call(port, "/v1/heartbeat", {"in_car": True, "location": loc})
    assert out["alerts"][0]["kind"] == "slower" and out["alerts"][0]["sentences"]
    assert call(port, "/v1/heartbeat", {"in_car": True})[1]["alerts"] == []      # delivered once
    # with no heartbeat in between, the next answer starts with the alert
    mon._alert("Good news, traffic has eased.", "faster")
    st, out = call(port, "/v1/ask", {"text": "weather?", "in_car": True})
    assert out["reply"].startswith("Good news, traffic has eased.\n\nreply to weather?")
    assert out["sentences"][0] == "Good news, traffic has eased."


class FakeHome:
    """Stands in for tools.home: two devices, a camera, and a record of the button presses."""

    def __init__(self):
        from jarvis.tools.home import Device

        self.devs = [Device("Front lights", "light"), Device("Backyard camera", "camera", "", [], 7)]
        self.state = {"Front lights": "off", "Backyard camera": "online, battery 79%"}
        self.pressed = []
        self.ring = SimpleNamespace(snapshot_bytes=lambda d: (b"\xff\xd8jpeg", "taken 3 minutes ago"))

    def all(self):
        return self.devs

    def control(self, d, action, value):
        if action != "status":
            self.pressed.append((d.name, action, value))
            if d.kind == "light":
                self.state[d.name] = "on at 100%" if action == "on" else "off"
            return "ok"
        return self.state[d.name]


def _raw(port, path, key="k" * 40):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers={"Authorization": f"Bearer {key}"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.status, r.headers.get("Content-Type"), r.headers.get("X-Snapshot-Note"), r.read()


def test_home_endpoints_for_the_car_app():
    from jarvis.tools import home_view

    port = free_port()
    srv, fake = start(["127.0.0.0/8"], port)
    home = FakeHome()
    srv.ctl.agent.tools.home = home
    home_view.forget()

    st, snap = call(port, "/v1/home?fresh=1")
    assert st == 200 and [g["id"] for g in snap["groups"]] == ["lights", "security"]
    assert {k: v for k, v in snap["groups"][0]["items"][0].items() if k != "at"} == {"name": "Front lights", "kind": "light", "text": "off",
                                              "state": "off", "level": None, "temp": None}
    assert call(port, "/api/mobile/home")[0] == 200                        # the app's alias works too

    st, out = call(port, "/v1/home/control", {"name": "Front lights", "action": "on"})
    assert st == 200 and out["item"]["state"] == "on" and out["item"]["level"] == 100
    assert home.pressed == [("Front lights", "on", "")]
    assert call(port, "/v1/home/control", {"name": "Backyard camera", "action": "siren"})[0] == 400  # voice-only
    assert call(port, "/v1/home/control", {"name": "Nope", "action": "on"})[0] == 404
    assert call(port, "/v1/home", key="wrong" * 8)[0] == 401              # same key as the rest of the API

    st, ctype, note, body = _raw(port, "/v1/home/camera?name=Backyard%20camera")
    assert st == 200 and ctype == "image/jpeg" and body.startswith(b"\xff\xd8") and note == "taken 3 minutes ago"
    assert call(port, "/v1/home/camera?name=Front%20lights")[0] == 404


def test_home_alerts_arrive_with_the_heartbeat():
    from jarvis.tools import home_view
    from jarvis.tools.home import notify_for

    port = free_port()
    srv, fake = start(["127.0.0.0/8"], port)
    home_view.take_alerts()                                                 # start from an empty queue
    said = []
    srv.ctl.agent.tools.announce = said.append
    notify_for(srv.ctl.agent.tools, "laundry")("Sir, the dryer has finished.")
    notify_for(srv.ctl.agent.tools, "sensor")("Sir, the Freezer 1 is at 15 degrees, above your limit of 10.")
    assert said == ["The dryer has finished.",                            # still spoken at the desk; no
                    "The Freezer 1 is at 15 degrees, above your limit of 10."]  # user_name: no "sir"
    st, out = call(port, "/v1/heartbeat", {"in_car": True})
    assert st == 200
    assert [(a["kind"], a["category"]) for a in out["alerts"]] == [("home", "laundry"), ("home", "freezer")]
    assert out["alerts"][0]["sentences"] == ["The dryer has finished."]
    assert call(port, "/v1/heartbeat", {"in_car": True})[1]["alerts"] == []   # each delivered once

    home_view.push_alert("motion", "Sir, motion at the backyard camera.")
    assert home_view.take_alerts(now=time.time() + home_view.ALERT_MAX_AGE + 5) == []   # too old: dropped


def test_new_email_arrives_with_the_heartbeat():
    from jarvis.tools import mail

    port = free_port()
    srv, fake = start(["127.0.0.0/8"], port)
    mail.take_alerts()                                                      # start from an empty queue
    one = [{"from": "Alex", "subject": "dinner plans", "folder": "Inbox"}]
    assert mail.mail_sentence("Work", one) == "New email on Work from Alex: dinner plans"
    mail.push_alert("Work", one)
    three = [{"from": f"P{i}", "subject": f"s{i}"} for i in range(3)]
    mail.push_alert("Personal", three)
    st, out = call(port, "/v1/heartbeat", {"in_car": True})
    assert st == 200
    a, b = out["alerts"]
    assert (a["kind"], a["account"], a["count"], a["text"]) == ("email", "Work", 1, "New email on Work from Alex: dinner plans")
    assert a["messages"] == [{"from": "Alex", "subject": "dinner plans"}] and a["sentences"] == [a["text"]]
    assert b["text"] == "3 new emails on Personal, from P0, P1, P2." and len(b["messages"]) == 3
    assert call(port, "/v1/heartbeat", {"in_car": True})[1]["alerts"] == []   # each delivered once
    mail.push_alert("Work", one)
    assert mail.take_alerts(now=time.time() + mail.ALERT_MAX_AGE + 5) == []   # too old: dropped


def test_ring_picture_goes_to_the_phone_from_the_car():
    from jarvis.tools import ring
    from jarvis.tools.home import Device

    reg = SimpleNamespace(remote=True, turn_picture=None)
    r = ring.Ring({}, SimpleNamespace(run=None), reg=reg)
    r._cams = {"7": SimpleNamespace(id=7)}
    r.loop = SimpleNamespace(run=lambda coro, timeout=None: (coro.close(), (b"\xff\xd8jpeg", 0.0, True))[1])
    reply = r.snapshot(Device("Backyard camera", "camera", "", [], 7))
    assert reply.startswith("The picture is on the phone")
    assert reg.turn_picture == {"name": "Backyard camera", "url": "/v1/home/camera?name=Backyard%20camera",
                                "caption": "Backyard camera"}
    assert r.snapshot_bytes(Device("Backyard camera", "camera", "", [], 7))[0] == b"\xff\xd8jpeg"   # reused


def test_route_endpoint():
    from jarvis.tools import route

    class GuideRouter:
        traffic = True

        def guide(self, a, b):
            return {"duration_s": 300, "distance_m": 2000, "traffic_delay_s": 0,
                    "points": [[a[0], a[1]], [b[0], b[1]]],
                    "steps": [{"offset_m": 0, "lat": a[0], "lon": a[1], "maneuver": "DEPART", "text": "Go", "street": ""},
                              {"offset_m": 2000, "lat": b[0], "lon": b[1], "maneuver": "ARRIVE", "text": "Arrive",
                               "street": ""}]}

    port = free_port()
    srv, fake = start(["127.0.0.0/8"], port)
    router = GuideRouter()
    mon = route.TripMonitor(route.Eta(fake.tools, router, {}))
    fake.tools.trips = srv.ctl.agent.tools.trips = mon
    loc = {"lat": 39.6, "lon": -89.5, "age_s": 1}

    st, out = call(port, "/v1/route", {"location": loc})
    assert st == 200 and out == {"ok": True, "trip": None}                  # nothing watched

    mon.trip = {"name": "Church", "lat": 39.7, "lon": -89.6, "started": 0, "last_check": 0,
                "told_arrive": time.time() + 300, "told": set()}
    st, out = call(port, "/v1/route", {"location": loc})
    assert st == 200 and out["destination"] == "Church"
    assert out["destination"] == call(port, "/v1/heartbeat", {"in_car": True, "location": loc})[1]["trip"]["destination"]
    assert out["steps"][-1]["maneuver"] == "ARRIVE" and out["arrive"] and len(out["points"]) == 2
    assert call(port, "/v1/route", {})[0] == 400                             # no GPS

    def broken(a, b):
        raise ConnectionError("down")

    router.guide = broken
    st, out = call(port, "/v1/route", {"location": loc})
    assert st == 502 and "ConnectionError" in out["error"]                   # TomTom failed

    router.traffic = False
    assert call(port, "/v1/route", {"location": loc})[0] == 501             # OSRM only

    desk, srv.ctl.agent = srv.ctl.agent, None
    st, out = call(port, "/v1/route", {"location": loc})
    assert st == 503 and out["error"] == "Jarvis is still starting."       # just restarted: retry
    srv.ctl.agent = desk


def test_trip_endpoint():
    from jarvis.tools import route

    class Router:
        traffic = True

        def __init__(self):
            self.geocoded, self.routed = [], []

        def geocode(self, q, near=None):
            self.geocoded.append(q)
            return None if q == "Nowhere" else {"lat": 38.8, "lon": -89.7, "name": "Peoria, IL"}

        def route(self, a, b, detail=False):
            self.routed.append(b)
            return {"seconds": 1200, "meters": 20000, "delay_s": 0, "traffic": True, "incidents": []}

        def reverse(self, lat, lon):
            return "4501 Abbott Dr, Springfield, NE"

        def guide(self, a, b):
            self.routed.append(b)
            return {"duration_s": 1200, "distance_m": 20000, "traffic_delay_s": 0, "points": [list(a), list(b)],
                    "steps": [{"offset_m": 0, "lat": a[0], "lon": a[1], "maneuver": "DEPART", "text": "Go",
                               "street": ""}]}

    port = free_port()
    srv, fake = start(["127.0.0.0/8"], port)
    router = Router()
    mon = route.TripMonitor(route.Eta(fake.tools, router, {}))
    mon._ensure_thread = lambda: None
    fake.tools.trips = srv.ctl.agent.tools.trips = mon
    loc = {"lat": 39.26, "lon": -88.93, "age_s": 1}

    # a place picked in the car app, with coordinates: exactly there, no geocoding
    st, out = call(port, "/v1/trip", {"destination": "Eppley Airfield", "lat": 39.3032, "lon": -88.8941,
                                      "location": loc})
    assert st == 200 and out["ok"] and out["trip"]["destination"] == "Eppley Airfield"
    assert out["trip"]["minutes_left"] == 20 and out["trip"]["arrive"]
    assert router.geocoded == []
    assert call(port, "/v1/heartbeat", {"in_car": True, "location": loc})[1]["trip"]["destination"] == "Eppley Airfield"
    st, out = call(port, "/v1/route", {"location": loc})
    assert st == 200 and out["destination"] == "Eppley Airfield" and router.routed[-1] == (39.3032, -88.8941)

    # a name only: geocoded; replaces the trip
    st, out = call(port, "/v1/trip", {"destination": "Peoria", "location": loc})
    assert st == 200 and out["trip"]["destination"] == "Peoria, IL" and router.geocoded == ["Peoria"]
    # bare coordinates as the name: the street address instead
    st, out = call(port, "/v1/trip", {"destination": "39.3032,-88.8941", "lat": 39.3032, "lon": -88.8941,
                                      "location": loc})
    assert out["trip"]["destination"] == "4501 Abbott Dr, Springfield, NE"
    # a bad or half coordinate pair is ignored (geocoded instead)
    call(port, "/v1/trip", {"destination": "Peoria", "lat": 141.0, "lon": -88.9, "location": loc})
    assert router.geocoded[-1] == "Peoria"

    st, out = call(port, "/v1/trip", {"destination": "Nowhere", "location": loc})
    assert st == 422 and out == {"ok": False, "error": "Couldn't find Nowhere on the map. Try its street address.",
                                 "reason": "not_found"}
    st, out = call(port, "/v1/trip", {"location": loc})
    assert st == 400 and out["reason"] == "no_destination"

    # each request and its result: in COMMS and the car conversation (the app never sent it through /v1/ask)
    said = [(e["type"], e["text"]) for e in srv.hub.recent if e.get("source") == "car"]
    hist = [m["content"] for m in srv._get_agent().history]
    assert "Navigate to Peoria" in hist and "Taking you to Peoria, IL, about 20 minutes away." in hist
    assert hist[-2:] == ["Navigate to Nowhere", "Couldn't find Nowhere on the map. Try its street address."]
    assert ("user", "Navigate to Nowhere") in said
    assert ("assistant", "Taking you to Peoria, IL, about 20 minutes away.") in said

    mon.position = None
    st, out = call(port, "/v1/trip", {"destination": "Peoria"})
    assert st == 400 and out["error"] == "No GPS position from the phone." and out["reason"] == "no_position"

    def down(*a, **k):
        raise ConnectionError("x")

    router.route = down
    st, out = call(port, "/v1/trip", {"destination": "Peoria", "location": loc})
    assert st == 502 and "ConnectionError" in out["error"] and out["reason"] == "routing"
    router.traffic = False
    st, out = call(port, "/v1/trip", {"destination": "Peoria", "location": loc})
    assert st == 501 and out["reason"] == "no_tomtom"
    desk, srv.ctl.agent = srv.ctl.agent, None
    st, out = call(port, "/v1/trip", {"destination": "Peoria", "location": loc})
    assert st == 503 and out["error"] == "Jarvis is still starting." and out["reason"] == "starting"
    srv.ctl.agent = desk


def test_listens_on_several_addresses_and_a_missing_one_waits():
    """host as a list: every address answers; one that isn't on this PC (a VPN that's down) doesn't block them."""
    import socket as _s
    import time as _t
    import urllib.request as _u

    try:                         # macOS only answers on 127.0.0.1 unless another loopback address is added
        with _s.socket() as probe:
            probe.bind(("127.0.0.2", 0))
    except OSError:
        pytest.skip("this computer has no 127.0.0.2")
    port = free_port()
    hub = Hub()
    ctl = Controller(hub, voice_enabled=False)
    srv = RemoteServer(SimpleNamespace(assistant=SimpleNamespace(name="Jarvis")), ctl, hub,
                       {"host": ["127.0.0.1", "127.0.0.2", "10.255.255.254"], "port": port,
                        "allow": ["127.0.0.0/8"], "key": "k" * 40})
    assert srv.hosts == ["127.0.0.1", "127.0.0.2", "10.255.255.254"] and srv.host == "127.0.0.1"
    srv.start()
    end = _t.time() + 10
    while _t.time() < end and len(getattr(srv, "listening", [])) < 2:
        _t.sleep(0.1)
    assert sorted(srv.listening) == ["127.0.0.1", "127.0.0.2"]
    for h in ("127.0.0.1", "127.0.0.2"):
        req = _u.Request(f"http://{h}:{port}/v1/ping", headers={"Authorization": "Bearer " + "k" * 40})
        with _u.urlopen(req, timeout=5) as r:
            assert r.status == 200
    one = RemoteServer(None, None, None, {"host": "127.0.0.1", "allow": ["127.0.0.0/8"], "key": "k" * 40})
    assert one.hosts == ["127.0.0.1"]                                   # a single address still works


def test_map_tiles_for_the_phone():
    from jarvis.tools import explore

    class FakeTT:
        def __init__(self):
            self.asked = []

        def tile(self, kind, z, x, y, dark):
            self.asked.append((kind, z, x, y, dark))
            return None if x == 7 else b"\x89PNG fake"

    port = free_port()
    srv, fake = start(["127.0.0.0/8"], port)
    old = explore.MAPS.tt
    try:
        explore.MAPS.tt = None
        assert call(port, "/v1/tile/base/12/1000/1500.png")[0] == 501
        tt = explore.MAPS.tt = FakeTT()
        req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/tile/base/12/1000/1500.png?theme=light",
                                     headers={"Authorization": "Bearer " + "k" * 40})
        with urllib.request.urlopen(req, timeout=10) as r:
            assert r.status == 200 and r.headers["Content-Type"] == "image/png"
            assert r.headers["Cache-Control"] == "private, max-age=86400" and r.read() == b"\x89PNG fake"
        req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/tile/traffic/3/2/5.png",
                                     headers={"Authorization": "Bearer " + "k" * 40})
        with urllib.request.urlopen(req, timeout=10) as r:
            assert r.headers["Cache-Control"] == "private, max-age=60"
        assert tt.asked == [("base", 12, 1000, 1500, False), ("traffic", 3, 2, 5, True)]
        for bad in ("/v1/tile/sat/3/1/1.png", "/v1/tile/base/23/1/1.png", "/v1/tile/base/3/8/1.png",
                    "/v1/tile/base/3/1/-1.png", "/v1/tile/base/x/1/1.png"):
            assert call(port, bad)[0] == 400, bad
        assert call(port, "/v1/tile/base/3/7/1.png")[0] == 502             # TomTom failed
        assert call(port, "/v1/tile/base/3/1/1.png", key="wrong" * 8)[0] == 401
        assert len(tt.asked) == 3
    finally:
        explore.MAPS.tt = old


def test_texts_from_the_phone_app(tmp_path):
    from jarvis.tools import texts

    port = free_port()
    srv, fake = start(["127.0.0.0/8"], port)
    assert call(port, "/v1/texts", {"messages": []})[0] == 403                 # texts off: refused
    assert call(port, "/v1/texts/state")[1]["enabled"] is False
    store = texts.PhoneStore(tmp_path / "texts.db")
    srv.ctl.agent.tools.texts = texts.Texts(None, store)
    seen = []
    texts.LISTENERS.append(seen.append)
    at = int(time.time() * 1000) - 60000
    st, out = call(port, "/v1/texts", {"messages": [
        {"id": "sms:1", "at_ms": at, "sent": False, "number": "+12175550101", "name": "Alex", "text": "Hi"},
        {"id": "bad"}]})
    assert st == 200 and out["ok"] and out["stored"] == 1 and out["skipped"] == 1 and out["latest_ms"] == at
    assert seen == [{"type": "texts"}]
    st, state = call(port, "/v1/texts/state")
    assert state["enabled"] and state["count"] == 1 and state["latest_ms"] == at and state["source"] == "phone"
    assert state["keep_days"] == 30
    assert call(port, "/v1/texts", {"nope": 1})[0] == 400
    assert call(port, "/v1/texts", {"messages": [{}] * 1001})[0] == 413
    assert call(port, "/v1/texts", {"messages": []}, key="wrong" * 8)[0] == 401
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/texts", method="DELETE",
                                 headers={"Authorization": "Bearer " + "k" * 40})
    with urllib.request.urlopen(req, timeout=10) as r:
        assert json.loads(r.read()) == {"ok": True}
    assert not store.path.exists() and call(port, "/v1/texts/state")[1]["count"] == 0
