"""Home devices on the local network: Roku TVs, Google speakers (Cast), Google TVs, the Bose soundbar,
Lutron lights/shades/fans and the printer; plus every manufacturer in tools/home_brands.py (each brand's
module declares its own words, instructions, alerts and HUD examples, so nothing here names a brand).

One tool, `home(device, action, value)`, keeps the prompt small. Devices come from [home] in config.toml;
Lutron's lights are read from the bridge once it is paired. Pairing (one time, needs the user):
  Lutron     "pair the Lutron bridge" -> press the small button on the back of the bridge within 3 minutes
  Google TV  "pair the living room TV" -> a code shows on the TV -> "the TV code is 1A2B3C"
Certificates live in data/home/ (gitignored).

Network: the FortiGate lets only this PC reach these devices, one-way (policies 141-144 and 16).
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import re
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from ..config import PROJECT_ROOT
from . import ToolRegistry, home_brands, params
from ..persona import name as _name

log = logging.getLogger(__name__)
DATA = PROJECT_ROOT / "data" / "home"
HTTP_TIMEOUT = 4
MAX_CALLS_PER_TURN = 8

# Roku "Limited" network mode blocks listing apps, so launches use the well-known channel ids
ROKU_APPS = {"netflix": 12, "youtube": 837, "prime video": 13, "amazon": 13, "prime": 13, "hulu": 2285,
             "disney": 291097, "disney+": 291097, "disney plus": 291097, "max": 61322, "hbo": 61322,
             "plex": 13535, "apple tv": 551012, "paramount": 31440, "paramount+": 31440, "peacock": 593099,
             "spotify": 22297, "espn": 34376, "youtube tv": 195316, "pluto": 74519, "pluto tv": 74519,
             "sling": 46041, "roku channel": 151908, "the roku channel": 151908, "tubi": 41468,
             "pandora": 28, "fubo": 43465, "philo": 196460, "discovery+": 614865, "crunchyroll": 2595}
ROKU_KEYS = {"home": "Home", "back": "Back", "select": "Select", "ok": "Select", "up": "Up", "down": "Down",
             "left": "Left", "right": "Right", "play": "Play", "pause": "Play", "rewind": "Rev",
             "fast forward": "Fwd", "forward": "Fwd", "replay": "InstantReplay", "info": "Info",
             "options": "Info", "mute": "VolumeMute", "unmute": "VolumeMute", "volume up": "VolumeUp",
             "volume down": "VolumeDown", "input hdmi1": "InputHDMI1", "input hdmi2": "InputHDMI2",
             "input hdmi3": "InputHDMI3", "input tuner": "InputTuner", "input av": "InputAV1"}
ATV_APPS = {"netflix": "com.netflix.ninja", "youtube": "com.google.android.youtube.tv",
            "prime video": "com.amazon.amazonvideo.livingroom", "amazon": "com.amazon.amazonvideo.livingroom",
            "prime": "com.amazon.amazonvideo.livingroom", "disney": "com.disney.disneyplus",
            "disney+": "com.disney.disneyplus", "disney plus": "com.disney.disneyplus",
            "hulu": "com.hulu.livingroomplus", "max": "com.wbd.stream", "hbo": "com.wbd.stream",
            "plex": "com.plexapp.android", "spotify": "com.spotify.tv.android",
            "youtube tv": "com.google.android.youtube.tvunplugged", "peacock": "com.peacocktv.peacockandroid",
            "paramount": "com.cbs.ott", "paramount+": "com.cbs.ott", "apple tv": "com.apple.atve.androidtv.appletv",
            "espn": "com.espn.score_center", "pluto": "tv.pluto.android", "tubi": "com.tubitv"}
ATV_KEYS = {"home": "HOME", "back": "BACK", "select": "DPAD_CENTER", "ok": "DPAD_CENTER", "up": "DPAD_UP",
            "down": "DPAD_DOWN", "left": "DPAD_LEFT", "right": "DPAD_RIGHT", "play": "MEDIA_PLAY",
            "pause": "MEDIA_PAUSE", "play pause": "MEDIA_PLAY_PAUSE", "next": "MEDIA_NEXT",
            "previous": "MEDIA_PREVIOUS", "rewind": "MEDIA_REWIND", "fast forward": "MEDIA_FAST_FORWARD",
            "mute": "VOLUME_MUTE", "unmute": "VOLUME_MUTE", "volume up": "VOLUME_UP",
            "volume down": "VOLUME_DOWN", "input": "TV_INPUT", "guide": "GUIDE", "settings": "SETTINGS"}


LIMITED = ("NOT DONE: this Roku only allows status checks from this PC. On the TV: Settings > System > Advanced "
           "system settings > Control by mobile apps > Network access > set it to Default (or Permissive).")


class NeedsPairing(Exception):
    pass


# ---------------------------------------------------------------- helpers
def http(method: str, url: str, body: bytes | None = None, ctype: str = "text/xml") -> tuple[int, str]:
    req = urllib.request.Request(url, data=body, method=method, headers={"Content-Type": ctype} if body else {})
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def xml_text(xml: str, tag: str) -> str:
    m = re.search(rf"<{tag}[^>]*>([^<]*)</{tag}>", xml)
    return m.group(1).strip() if m else ""


def pct(value, current: int | None = None, step: int = 10) -> int | None:
    """'40' / '40%' -> 40; 'up' / 'down' -> current +/- step; anything else -> None."""
    v = str(value or "").strip().lower()
    m = re.search(r"-?\d+", v)
    if "up" in v or "louder" in v or "raise" in v or "higher" in v:
        return min(100, (current or 0) + (int(m.group()) if m else step))
    if "down" in v or "quieter" in v or "lower" in v or "softer" in v:
        return max(0, (current or 0) - (int(m.group()) if m else step))
    if m:
        return max(0, min(100, int(m.group())))
    return None


class Loop:
    """One background asyncio loop for the async device libraries (Lutron, Android TV)."""

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, name="home-async", daemon=True).start()

    def run(self, coro, timeout: float = 20):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)


@dataclass
class Device:
    name: str
    kind: str                      # roku | cast | bose | androidtv | printer | light | switch | shade | fan
    host: str = ""
    aliases: list[str] = field(default_factory=list)
    ref: object = None             # lutron: device id

    def words(self) -> set[str]:
        text = " ".join([self.name, *self.aliases]).lower().replace("'s", "").replace("_", " ")
        return set(re.findall(r"[a-z0-9]+", text))


KIND_WORDS = {"roku": {"tv", "tvs", "television", "roku", "rokus"},
              "androidtv": {"tv", "tvs", "television"},
              "cast": {"speaker", "speakers", "google", "nest", "home"},
              "bose": {"soundbar", "speaker", "speakers", "bose", "sound", "cinemate"},
              "printer": {"printer"},
              "light": {"light", "lights", "lamp", "lamps", "dimmer"},
              "switch": {"light", "lights", "switch", "switches", "lamp"},
              "shade": {"shade", "shades", "blind", "blinds"},
              "fan": {"fan", "fans"}}
for _kind, _words in home_brands.kind_words().items():      # each brand's own words ("sprinklers", "purifier")
    KIND_WORDS.setdefault(_kind, set()).update(_words)
FILLER = {"the", "a", "my", "in", "on", "of", "all", "every", "everything", "please", "s", "both"}


def is_group(text: str) -> bool:
    """'all the lights', 'both speakers', 'kitchen lights': more than one device is meant."""
    return bool(re.search(r"\b(all|every|everything|both|lights|speakers|tvs|shades|blinds|fans|rokus|lamps)\b",
                          text or "", re.I))


# ---------------------------------------------------------------- drivers
class Roku:
    def __init__(self, dev: Device):
        self.base = f"http://{dev.host}:8060"

    def key(self, k: str, times: int = 1) -> str:
        for _ in range(max(1, min(times, 30))):
            code, body = http("POST", f"{self.base}/keypress/{k}")
            if code == 403:
                return LIMITED
            if code >= 300:
                return f"failed ({code} {body[:60]})"
        return "ok"

    def apps(self) -> dict[str, str]:
        """{lowercase app name: id} from the Roku, or {} when it's in Limited mode."""
        code, body = http("GET", f"{self.base}/query/apps")
        if code != 200:
            return {}
        return {m.group(2).strip().lower().replace("&amp;", "&"): m.group(1)
                for m in re.finditer(r'<app id="(\d+)"[^>]*>([^<]+)</app>', body)}

    def status(self) -> str:
        _, info = http("GET", f"{self.base}/query/device-info")
        _, app = http("GET", f"{self.base}/query/active-app")
        power = xml_text(info, "power-mode")
        on = power in ("PowerOn", "") or "home" not in app and "<app" in app
        appname = re.search(r"<app[^>]*>([^<]+)</app>", app)
        state = "on" if power == "PowerOn" else "off (standby)" if power else "unknown"
        a = html.unescape(appname.group(1)) if appname and power == "PowerOn" else ""   # "Free Movies &amp; TV"
        return f"{state}" + (f", showing {a}" if a and "Dynamic Menu" not in a else ", on the home screen" if on and power == "PowerOn" else "")

    def act(self, action: str, value: str) -> str:
        if action == "status":
            return self.status()
        if action == "on":
            return self.key("PowerOn")
        if action == "off":
            return self.key("PowerOff")
        if action == "volume":
            n = re.search(r"\d+", value or "")
            steps = min(int(n.group()), 20) if n else 3
            if re.search(r"down|lower|quiet|soft", value or "", re.I):
                return self.key("VolumeDown", steps) + f" (down {steps} steps)"
            if re.search(r"up|raise|loud|higher", value or "", re.I):
                return self.key("VolumeUp", steps) + f" (up {steps} steps)"
            return "Roku TVs can only step the volume up or down: say 'up', 'down', optionally with a number of steps."
        if action in ("mute", "unmute"):
            return self.key("VolumeMute")
        if action in ("play", "pause"):
            return self.key("Play")
        if action == "launch":
            app = (value or "").lower().strip()
            installed = self.apps()          # the Roku's own list (not available in Limited mode)
            appid = (installed.get(app) or next((v for k, v in installed.items() if app and app in k), None)
                     or ROKU_APPS.get(app) or next((v for k, v in ROKU_APPS.items() if k in app), None))
            if not appid and installed:
                return f"{value!r} isn't installed on this Roku. Installed: {', '.join(sorted(installed))}"
            if not appid:
                return f"I don't know the Roku channel id for {value!r}. Known: {', '.join(sorted(set(ROKU_APPS)))}"
            code, body = http("POST", f"{self.base}/launch/{appid}")
            return "ok" if code < 300 else LIMITED if code == 403 else f"failed ({code}; the channel may not be installed)"
        if action == "key":
            k = ROKU_KEYS.get((value or "").lower().strip())
            return self.key(k) if k else f"Unknown key. Keys: {', '.join(ROKU_KEYS)}"
        return f"Rokus support: status, on, off, volume up/down, mute, play/pause, launch <app>, key <{'/'.join(list(ROKU_KEYS)[:8])}...>"


class Bose:
    def __init__(self, dev: Device):
        self.base = f"http://{dev.host}:8090"

    def key(self, k: str) -> str:
        for state in ("press", "release"):
            code, body = http("POST", f"{self.base}/key", f'<key state="{state}" sender="Gabbo">{k}</key>'.encode())
            if code >= 300:
                return f"failed ({code})"
        return "ok"

    def volume(self) -> tuple[int, bool]:
        _, v = http("GET", f"{self.base}/volume")
        return int(xml_text(v, "actualvolume") or 0), xml_text(v, "muteenabled") == "true"

    def standby(self) -> bool:
        _, now = http("GET", f"{self.base}/now_playing")
        return 'source="STANDBY"' in now

    def status(self) -> str:
        _, now = http("GET", f"{self.base}/now_playing")
        src = re.search(r'source="([^"]+)"', now)
        if not src or src.group(1) == "STANDBY":
            return "off (standby)"
        vol, muted = self.volume()
        bits = [f"on, source {src.group(1).lower()}"]
        track, artist = xml_text(now, "track"), xml_text(now, "artist")
        if track:
            bits.append(f"playing {track}" + (f" by {artist}" if artist else ""))
        bits.append("muted" if muted else f"volume {vol}")
        return ", ".join(bits)

    def act(self, action: str, value: str) -> str:
        if action == "status":
            return self.status()
        if action in ("on", "off"):
            if self.standby() == (action == "off"):
                return f"already {action}"
            return self.key("POWER")
        if action == "volume":
            cur, _ = self.volume()
            target = pct(value, cur, 5)
            if target is None:
                return "Give a volume 0-100, or up/down."
            code, _ = http("POST", f"{self.base}/volume", f"<volume>{target}</volume>".encode())
            return f"volume {target}" if code < 300 else f"failed ({code})"
        if action in ("mute", "unmute"):
            _, muted = self.volume()
            return f"already {action}d" if muted == (action == "mute") else self.key("MUTE")
        keys = {"play": "PLAY", "pause": "PAUSE", "next": "NEXT_TRACK", "previous": "PREV_TRACK", "stop": "PAUSE"}
        if action in keys:
            return self.key(keys[action])
        if action == "preset":
            n = re.search(r"[1-6]", value or "")
            return self.key(f"PRESET_{n.group()}") if n else "Which preset, 1 to 6?"
        if action in ("source", "input", "launch"):
            v = (value or "tv").lower()
            src = ('<ContentItem source="BLUETOOTH"></ContentItem>' if "blue" in v else
                   '<ContentItem source="PRODUCT" sourceAccount="TV"></ContentItem>')
            code, _ = http("POST", f"{self.base}/select", src.encode())
            return "ok" if code < 300 else f"failed ({code})"
        return "The Bose supports: status, on, off, volume <0-100|up|down>, mute, unmute, play, pause, next, previous, preset <1-6>, source <tv|bluetooth>"


class Cast:
    """Google / Nest speakers (and Google TVs' cast side)."""
    _cache: dict[str, object] = {}
    _lock = threading.Lock()

    def __init__(self, dev: Device):
        self.dev = dev

    def cc(self):
        import pychromecast

        with self._lock:
            cc = self._cache.get(self.dev.host)
            if cc is not None and cc.socket_client.is_connected:
                return cc
            ident = uuid.uuid5(uuid.NAMESPACE_DNS, self.dev.host)
            try:
                _, info = http("GET", f"http://{self.dev.host}:8008/setup/eureka_info?params=name,ssdp_udn")
                udn = json.loads(info).get("ssdp_udn")
                ident = uuid.UUID(udn) if udn else ident
            except Exception:
                pass
            from pychromecast.const import CAST_TYPE_AUDIO, CAST_TYPE_CHROMECAST
            from pychromecast.models import CastInfo, HostServiceInfo

            # model and type given up front: otherwise pychromecast looks them up on port 8443, which
            # the firewall doesn't open, and every connect waits ~15 s for that to time out
            info = CastInfo({HostServiceInfo(self.dev.host, 8009)}, ident, "Google Home", self.dev.name,
                            self.dev.host, 8009,
                            CAST_TYPE_AUDIO if self.dev.kind == "cast" else CAST_TYPE_CHROMECAST, "Google Inc.")
            cc = pychromecast.Chromecast(info, tries=1, timeout=6)
            cc.wait(timeout=8)
            self._cache[self.dev.host] = cc
            return cc

    def status(self) -> str:
        cc = self.cc()
        st = cc.status
        mc = cc.media_controller
        app = (st.display_name or "") if st else ""
        bits = []
        if not app or app == "Backdrop":
            bits.append("idle")
        else:
            m = mc.status
            what = " - ".join(x for x in (m.title, m.artist) if x) if m else ""
            state = (m.player_state or "").lower() if m else ""
            bits.append(f"{app}" + (f" {state}" if state and state != "unknown" else "") + (f": {what}" if what else ""))
        if st:
            bits.append("muted" if st.volume_muted else f"volume {round((st.volume_level or 0) * 100)}")
        return ", ".join(bits)

    def act(self, action: str, value: str) -> str:
        if action == "status":
            return self.status()
        cc = self.cc()
        mc = cc.media_controller
        if action == "volume":
            cur = round((cc.status.volume_level or 0) * 100) if cc.status else 0
            target = pct(value, cur, 10)
            if target is None:
                return "Give a volume 0-100, or up/down."
            cc.set_volume(target / 100)
            return f"volume {target}"
        if action in ("mute", "unmute"):
            cc.set_volume_muted(action == "mute")
            return "ok"
        if action in ("play", "pause", "stop", "next", "previous"):
            try:
                mc.update_status()
            except Exception:
                pass
            {"play": mc.play, "pause": mc.pause, "stop": cc.quit_app, "next": mc.queue_next,
             "previous": mc.queue_prev}[action]()
            return "ok"
        if action == "off":
            cc.quit_app()
            return "stopped what was playing (speakers have no power-off)"
        return "Google speakers support: status, volume <0-100|up|down>, mute, unmute, play, pause, stop, next, previous"


class AndroidTV:
    """Google TVs via the Android TV Remote protocol (needs a one-time pairing with a code on the TV)."""
    pairing: dict[str, object] = {}

    def __init__(self, dev: Device, loop: Loop):
        self.dev, self.loop = dev, loop
        DATA.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"\W+", "-", dev.host)
        self.cert, self.key_file = str(DATA / f"atv-{slug}-cert.pem"), str(DATA / f"atv-{slug}-key.pem")
        self.paired_flag = DATA / f"atv-{slug}.paired"

    def remote(self):
        from androidtvremote2 import AndroidTVRemote

        return AndroidTVRemote("Jarvis", self.cert, self.key_file, self.dev.host, loop=self.loop.loop)

    async def _session(self, fn):
        from androidtvremote2 import InvalidAuth

        r = self.remote()
        await r.async_generate_cert_if_missing()
        try:
            await asyncio.wait_for(r.async_connect(), 4)
        except InvalidAuth:
            raise NeedsPairing()
        try:
            await asyncio.sleep(0.6)            # let is_on / app / volume arrive
            return await fn(r)
        finally:
            r.disconnect()

    async def _start_pair(self):
        r = self.remote()
        await r.async_generate_cert_if_missing()
        await r.async_start_pairing()
        AndroidTV.pairing[self.dev.host] = r

    async def _finish_pair(self, code):
        r = AndroidTV.pairing.pop(self.dev.host)
        await r.async_finish_pairing(code)
        self.paired_flag.write_text(time.strftime("%Y-%m-%d"))

    def act(self, action: str, value: str) -> str:
        if action == "pair":
            code = re.sub(r"[^0-9A-Fa-f]", "", value or "")
            if code and self.dev.host in AndroidTV.pairing:
                self.loop.run(self._finish_pair(code.upper()))
                return f"Paired with the {self.dev.name}. It can be controlled now."
            self.loop.run(self._start_pair())
            return (f"A pairing code is now showing on the {self.dev.name}. Ask the user to read it out, then call "
                    f"home again with device '{self.dev.name}', action 'pair', value '<the code>'.")

        async def run(r):
            if action == "status":
                if not r.is_on:
                    return "off"
                vol = r.volume_info or {}
                pkg = r.current_app or ""
                names = {v: k.title() for k, v in reversed(list(ATV_APPS.items()))}
                app = ("the home screen" if "launcher" in pkg else "the screensaver" if "dream" in pkg
                       else names.get(pkg, pkg.split(".")[-1]))
                return "on" + ((", on the home screen" if app == "the home screen" else f", in {app}") if app else "") + (
                    f", volume {vol.get('level')}/{vol.get('max')}" if vol.get("max") else "") + (
                    ", muted" if vol.get("muted") else "")
            if action in ("on", "off"):
                if bool(r.is_on) == (action == "on"):
                    return f"already {action}"
                r.send_key_command("POWER")
            elif action == "volume":
                n = re.search(r"\d+", value or "")
                steps = min(int(n.group()), 20) if n else 3
                k = "VOLUME_DOWN" if re.search(r"down|lower|quiet|soft", value or "", re.I) else "VOLUME_UP"
                for _ in range(steps):
                    r.send_key_command(k)
                    await asyncio.sleep(0.08)
            elif action in ("mute", "unmute"):
                r.send_key_command("VOLUME_MUTE")
            elif action in ("play", "pause", "next", "previous", "stop"):
                r.send_key_command({"play": "MEDIA_PLAY", "pause": "MEDIA_PAUSE", "next": "MEDIA_NEXT",
                                    "previous": "MEDIA_PREVIOUS", "stop": "MEDIA_STOP"}[action])
            elif action == "launch":
                app = (value or "").lower().strip()
                pkg = ATV_APPS.get(app) or next((v for k, v in ATV_APPS.items() if k in app), None)
                if not pkg:
                    return f"I don't know the app {value!r}. Known: {', '.join(sorted(set(ATV_APPS)))}"
                r.send_launch_app_command(pkg)
            elif action == "key":
                k = ATV_KEYS.get((value or "").lower().strip())
                if not k:
                    return f"Unknown key. Keys: {', '.join(ATV_KEYS)}"
                r.send_key_command(k)
            else:
                return ("Google TVs support: status, on, off, volume up/down, mute, play, pause, next, previous, "
                        "launch <app>, key <home/back/up/down/left/right/select/input...>, pair")
            await asyncio.sleep(0.3)            # let the buffered command go out before disconnecting
            return "ok"

        try:
            return self.loop.run(self._session(run), 20)
        except NeedsPairing:
            return (f"NOT DONE: the {self.dev.name} isn't paired with {_name()} yet. Offer to pair it: call home with "
                    f"device '{self.dev.name}', action 'pair' (a code will appear on the TV).")
        except (asyncio.TimeoutError, TimeoutError, OSError):
            return f"The {self.dev.name} didn't answer; it may be fully powered off or unplugged."


class Printer:
    """Status over IPP (works on any network printer)."""

    def __init__(self, dev: Device):
        self.dev = dev

    @staticmethod
    def request(host: str) -> bytes:
        def attr(tag, name, value):
            n, v = name.encode(), value.encode()
            return bytes([tag]) + struct.pack(">H", len(n)) + n + struct.pack(">H", len(v)) + v

        body = struct.pack(">BBHI", 1, 1, 0x000B, 1) + b"\x01"
        body += attr(0x47, "attributes-charset", "utf-8") + attr(0x48, "attributes-natural-language", "en")
        body += attr(0x45, "printer-uri", f"ipp://{host}:631/ipp/print")
        for i, a in enumerate(("printer-state", "printer-state-reasons", "printer-state-message", "marker-names",
                               "marker-levels", "printer-make-and-model")):
            body += attr(0x44, "requested-attributes" if i == 0 else "", a)
        return body + b"\x03"

    @staticmethod
    def parse(data: bytes) -> dict[str, list]:
        out: dict[str, list] = {}
        i, name = 8, ""
        while i < len(data):
            tag = data[i]
            i += 1
            if tag == 0x03:
                break
            if tag < 0x10:                  # a delimiter (group) tag
                continue
            nl = struct.unpack(">H", data[i:i + 2])[0]
            i += 2
            if nl:
                name = data[i:i + nl].decode("utf-8", "replace")
            i += nl
            vl = struct.unpack(">H", data[i:i + 2])[0]
            i += 2
            raw = data[i:i + vl]
            i += vl
            val = struct.unpack(">i", raw)[0] if tag in (0x21, 0x23) and vl == 4 else raw.decode("utf-8", "replace")
            out.setdefault(name, []).append(val)
        return out

    def act(self, action: str, value: str) -> str:
        if action not in ("status", ""):
            return "The printer only reports status (ink/toner, paper, errors)."
        req = urllib.request.Request(f"http://{self.dev.host}:631/ipp/print", data=self.request(self.dev.host),
                                     headers={"Content-Type": "application/ipp"})
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
            a = self.parse(r.read())
        state = {3: "idle", 4: "printing", 5: "stopped"}.get((a.get("printer-state") or [0])[0], "unknown")
        reasons = [x for x in a.get("printer-state-reasons", []) if x and x != "none"]
        levels = ", ".join(f"{n} {l}%" if isinstance(l, int) and l >= 0 else f"{n} unknown"
                           for n, l in zip(a.get("marker-names", []), a.get("marker-levels", [])))
        return f"{state}" + (f"; issues: {', '.join(reasons)}" if reasons else "") + (f"; supplies: {levels}" if levels else "")


class Lutron:
    """Lutron Caseta / RA2 Select bridge over LEAP (one-time pairing: button on the back of the bridge)."""

    def __init__(self, host: str, loop: Loop, names: dict | None = None):
        self.host, self.loop = host, loop
        # optional shorter names: bridge name ("Basement Sitting Area Main Lights") -> name Jarvis uses
        self.names = {str(k).replace("_", " ").lower(): str(v) for k, v in (names or {}).items()}
        DATA.mkdir(parents=True, exist_ok=True)
        self.key_file, self.cert, self.ca = (str(DATA / "lutron-key.pem"), str(DATA / "lutron-cert.pem"),
                                             str(DATA / "lutron-ca.pem"))
        self.bridge = None
        self.devices: list[Device] = []
        self.scenes: dict[str, str] = {}
        self.pairing = False

    def paired(self) -> bool:
        return all((DATA / f).exists() for f in ("lutron-key.pem", "lutron-cert.pem", "lutron-ca.pem"))

    def pair(self, announce) -> str:
        if self.pairing:
            return "Already waiting for the button press on the Lutron bridge."
        from pylutron_caseta.pairing import async_pair

        windows_safe_lutron_pairing()

        def worker():
            self.pairing = True
            try:
                data = self.loop.run(async_pair(self.host), 200)
                for f, k in (("lutron-key.pem", "key"), ("lutron-cert.pem", "cert"), ("lutron-ca.pem", "ca")):
                    (DATA / f).write_text(data[k])
                self.bridge = None
                n = len(self.load())
                msg = f"The Lutron bridge is paired, sir. I can see {n} lights, shades and fans."
            except Exception as e:
                log.warning("Lutron pairing failed: %s", e)
                msg = "Lutron pairing didn't complete; the button wasn't pressed in time. Ask me again to retry."
            finally:
                self.pairing = False
            if announce:
                announce(msg)

        threading.Thread(target=worker, name="lutron-pair", daemon=True).start()
        return ("Pairing started. Tell the user: press and release the small black button on the back of the "
                "Lutron Smart Bridge within the next 3 minutes; I'll say when it's done.")

    async def _connect(self):
        from pylutron_caseta.smartbridge import Smartbridge

        if self.bridge is not None and self.bridge.is_connected():
            return self.bridge
        b = Smartbridge.create_tls(self.host, self.key_file, self.cert, self.ca)
        await asyncio.wait_for(b.connect(), 10)
        self.bridge = b
        return b

    def load(self) -> list[Device]:
        if not self.paired():
            raise NeedsPairing()

        async def go():
            # A fresh connection each time: the bridge library reads the device list only when it connects, so
            # a light added in the Lutron app later would stay unknown (and its updates fail with "No device
            # associated with zone N"). The new connection takes over first; the old one closes a little later,
            # so a command still using it finishes.
            from pylutron_caseta.smartbridge import Smartbridge

            old = self.bridge
            b = Smartbridge.create_tls(self.host, self.key_file, self.cert, self.ca)
            await asyncio.wait_for(b.connect(), 10)
            self.bridge = b
            if old is not None:
                async def close_later():
                    await asyncio.sleep(10)
                    try:
                        await old.close()
                    except Exception:
                        pass

                asyncio.get_running_loop().create_task(close_later())
            return b.get_devices(), b.get_scenes()

        devs, scenes = self.loop.run(go())
        kinds = {"light": "light", "switch": "switch", "cover": "shade", "fan": "fan"}
        out = []
        for d in devs.values():
            dom = next((v for k, v in kinds.items() if d.get("type") in _lutron_types(k)), None)
            if dom:
                name = d["name"].replace("_", " ")
                short = self.names.get(name.lower())       # the bridge's name stays an alias
                out.append(Device(short or name, dom, self.host, [name] if short else [], d["device_id"]))
        self.devices = out
        self.scenes = {s["name"].lower(): s["scene_id"] for s in scenes.values()}
        return out

    def state(self, dev: Device) -> str:
        b = self.loop.run(self._connect())
        d = b.get_device_by_id(dev.ref) or {}
        lvl = d.get("current_state", -1)
        if dev.kind == "fan":
            return f"fan {d.get('fan_speed') or 'off'}"
        if dev.kind == "shade":
            return f"{lvl}% open" if lvl >= 0 else "unknown"
        if dev.kind == "switch":
            return "on" if lvl > 0 else "off"
        return f"on at {lvl}%" if lvl > 0 else "off"

    def act(self, dev: Device, action: str, value: str) -> str:
        async def go():
            b = await self._connect()
            i = dev.ref
            if action == "status":
                return None
            if dev.kind == "fan":
                from pylutron_caseta import FAN_HIGH, FAN_LOW, FAN_MEDIUM, FAN_MEDIUM_HIGH, FAN_OFF

                v = (value or "").lower()
                speed = (FAN_OFF if action == "off" or "off" in v else FAN_LOW if "low" in v else
                         FAN_MEDIUM_HIGH if "medium high" in v else FAN_MEDIUM if "med" in v else FAN_HIGH)
                await b.set_fan(i, speed)
            elif dev.kind == "shade":
                if action in ("open", "on", "raise", "up"):
                    await b.raise_cover(i)
                elif action in ("close", "off", "lower", "down"):
                    await b.lower_cover(i)
                elif action == "stop":
                    await b.stop_cover(i)
                else:
                    p = pct(value)
                    if p is None:
                        return "Say open, close, stop, or a position 0-100."
                    await b.set_value(i, p)
            elif action == "on":
                await b.turn_on(i)
            elif action == "off":
                await b.turn_off(i)
            elif action in ("level", "dim", "brightness", "volume", "set"):
                if dev.kind == "switch":
                    return "That's an on/off switch; it can't dim."
                cur = (b.get_device_by_id(i) or {}).get("current_state", 0)
                p = pct(value, max(cur, 0), 20)
                if p is None:
                    return "Give a brightness 0-100, or up/down."
                await b.set_value(i, p)
            else:
                return "Lights support on, off and level <0-100|up|down>; shades open/close/stop/<position>; fans off/low/medium/high."
            await asyncio.sleep(0.8)
            return "ok"

        r = self.loop.run(go())
        return r if r else self.state(dev)

    def scene(self, name: str) -> str:
        if not self.scenes:
            self.load()
        n = (name or "").lower().strip()
        sid = self.scenes.get(n) or next((v for k, v in self.scenes.items() if n and (n in k or k in n)), None)
        if not sid:
            return f"No Lutron scene called {name!r}. Scenes: {', '.join(self.scenes) or 'none set up'}"

        async def go():
            b = await self._connect()
            await b.activate_scene(sid)

        self.loop.run(go())
        return "ok"


def windows_safe_lutron_pairing() -> None:
    """pylutron_caseta's pairing writes certs to NamedTemporaryFile and re-opens them while still open,
    which Windows refuses (PermissionError). Swap in temp files that are closed before use."""
    import contextlib
    import os
    import tempfile

    from pylutron_caseta import pairing

    @contextlib.asynccontextmanager
    async def temp_files(*contents: bytes):
        paths = []
        try:
            for data in contents:
                fd, path = tempfile.mkstemp(suffix=".pem")
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                paths.append(path)
            yield paths
        finally:
            for p in paths:
                with contextlib.suppress(OSError):
                    os.remove(p)

    pairing._temp_files = temp_files


def _lutron_types(domain: str) -> set[str]:
    import pylutron_caseta

    types = getattr(pylutron_caseta, "_LEAP_DEVICE_TYPES", None) or getattr(pylutron_caseta, "DEVICE_TYPE_WHITELIST", {})
    return set(types.get(domain, []))


# ---------------------------------------------------------------- the house
class Home:
    def __init__(self, cfg_home: dict, announce=None):
        self.drivers: dict[str, object] = {}       # brand key -> driver (tools/home_brands.py)
        self._loaded: dict[str, float] = {}        # brand key -> when its device list was last read
        self._retry: dict[str, float] = {}         # brand key -> don't try its device list again before this
        self._refreshing = threading.Lock()
        self.health = home_brands.BrandHealth()    # which brands can be reached; NO ACCESS tiles; announcements
        self.configured: list = []                 # every brand set up in config.toml, even one that didn't start
        self.loop = Loop()
        self.announce = announce
        self.devices: list[Device] = []
        self.lutron: Lutron | None = None
        for d in cfg_home.get("devices", []):
            kind = d.get("kind", "").lower()
            if kind == "lutron":
                self.lutron = Lutron(d["host"], self.loop, d.get("names"))
                continue
            self.devices.append(Device(d["name"], kind, d.get("host", ""), list(d.get("aliases", []))))
        self._lutron_loaded = 0.0
        # every configured manufacturer (tools/home_brands.py): brand key -> its driver; home.ring etc. read it
        for b in home_brands.brands():
            if b.enabled(cfg_home):
                self.configured.append(b)
                try:
                    self.drivers[b.key] = home_brands.make_driver(b, cfg_home, self.loop, announce)
                except Exception as e:
                    log.exception("home: %s didn't start", b.title)
                    self.health.fail(b, home_brands.classify(e), f"{type(e).__name__}: {e}", quiet=True)
        self.plex = None               # set by register() when [plex] is configured: what a TV plays in Plex

    # devices, including Lutron's (read from the bridge, refreshed every 10 minutes)
    def all(self) -> list[Device]:
        if self.lutron and self.lutron.paired() and time.time() - self._lutron_loaded > 600:
            try:
                self.lutron.load()
                self._lutron_loaded = time.time()
            except Exception as e:
                log.warning("Lutron device list: %s", e)
        if self._refreshing.acquire(blocking=False):   # one thread reads the lists; the others use what's there
            try:
                self._refresh_brands()
            finally:
                self._refreshing.release()
        return (self.devices + (self.lutron.devices if self.lutron else [])
                + [d for _, drv in self.brands_on() for d in (getattr(drv, "devices", None) or [])])

    def _refresh_brands(self) -> None:
        """Each brand's device list, read again every reload_every; a failure is tried again in 10 minutes and
        recorded in self.health (which announces a brand that stops working, and its return)."""
        now = time.time()
        for b, drv in self.brands_on():
            if not callable(getattr(drv, "load", None)):
                continue
            last = self._loaded.get(b.key)
            if last is not None and (not b.reload_every or now - last <= b.reload_every):
                continue
            if now < self._retry.get(b.key, 0):
                continue
            if not home_brands.signed_in(drv):
                self._retry[b.key] = now + home_brands.RETRY_SECONDS
                self.health.fail(b, "signedout")
                continue
            try:
                drv.load()
            except Exception as e:
                log.warning("%s device list: %s", b.title, e)
                self._retry[b.key] = time.time() + home_brands.RETRY_SECONDS
                self.health.fail(b, home_brands.classify(e), f"{type(e).__name__}: {e}")
                continue
            self._loaded[b.key] = time.time()
            self._retry.pop(b.key, None)
            self.health.ok(b, getattr(drv, "devices", None) or [])

    def problems(self) -> list[tuple]:
        """(brand, outage) for every set-up brand that can't be reached now."""
        out = []
        for b in self.configured:
            down = self.health.down(b.key)
            if down:
                out.append((b, down))
        return out

    def problem_lines(self) -> list[str]:
        return [f"{b.title}: UNAVAILABLE, {home_brands.problem_text(b, down)}" for b, down in self.problems()]

    # ------------------------------------------------------------ brands
    def __getattr__(self, name):
        """home.govee, home.ring...: that brand's driver, or None when it isn't set up."""
        if name.startswith("__") or name in ("drivers", "_loaded"):
            raise AttributeError(name)
        if name in home_brands.keys():
            return self.__dict__.get("drivers", {}).get(name)
        raise AttributeError(name)

    def __setattr__(self, name, value):
        m = re.fullmatch(r"_(\w+)_loaded", name)
        if name in home_brands.keys():
            self.use(name, value)
        elif m and m.group(1) in home_brands.keys():
            self.__dict__.setdefault("_loaded", {})[m.group(1)] = value
        else:
            super().__setattr__(name, value)

    def use(self, key: str, driver, loaded: bool = False) -> None:
        """Put a brand's driver in place (or None to remove it); loaded=True: don't read its device list."""
        if driver is None:
            self.drivers.pop(key, None)
        else:
            self.drivers[key] = driver
        if loaded:
            self._loaded[key] = float("inf")

    def brands_on(self):
        """(brand, driver) for every configured brand, in registry order."""
        for key, drv in list(self.drivers.items()):
            b = home_brands.get(key)
            if b is not None:
                yield b, drv

    def owner(self, d: Device):
        """(brand, driver) a device belongs to, or (None, None) for the local ones."""
        for b, drv in self.brands_on():
            if d in (getattr(drv, "devices", None) or []):
                return b, drv
        return None, None

    def find(self, query: str) -> list[Device]:
        q = (query or "").lower().replace("'s", "").replace("_", " ")
        devs = self.all()
        def norm(text: str) -> str:                       # "the bedroom TV" == "Bedroom TV"
            return " ".join(w for w in re.findall(r"[a-z0-9]+", text.lower().replace("'s", "")) if w not in FILLER)

        for d in devs:                                   # exact name / alias
            if norm(q) in [norm(d.name), *[norm(a) for a in d.aliases]]:
                return [d]
        words = set(re.findall(r"[a-z0-9]+", q)) - FILLER
        if not words:
            return []
        every_kind_word = set().union(*KIND_WORDS.values())
        kinds = {k for k, ws in KIND_WORDS.items() if words & ws}
        place = words - every_kind_word
        group = is_group(q)
        scored = []
        for d in devs:
            dw = d.words()
            if kinds and d.kind not in kinds and not (words & every_kind_word & dw):
                continue                                 # "lights" never matches a speaker
            if place and not place & dw:
                continue                                 # "kitchen" must be in the name
            score = 2 * len(place & dw) + len(words & every_kind_word & dw) + (d.kind in kinds)
            if score:
                scored.append((score, d))
        if not scored:
            return []
        if group:
            return [d for _, d in scored]
        best = max(s for s, _ in scored)
        return [d for s, d in scored if s == best]

    def driver(self, d: Device):
        return {"roku": Roku, "bose": Bose, "cast": Cast, "printer": Printer}.get(d.kind, None)

    def control(self, d: Device, action: str, value: str) -> str:
        text = self._control(d, action, value)
        if action == "status" and d.kind in TV_KINDS and isinstance(text, str):
            text = self.what_is_playing(d, text)
        return text

    def what_is_playing(self, d: Device, text: str) -> str:
        """A TV's status names the app; when the app is Plex, Plex itself says what is on (show, episode, how far
        in). Otherwise the status says plainly that the title isn't known, so nobody guesses one."""
        low = text.lower()
        if not low.startswith("on") or re.search(r"home screen|screensaver|playing |paused on ", low):
            return text
        if "plex" in low and self.plex is not None:
            try:
                now = self.plex.now_playing(d.name, d.host)
            except Exception as e:
                log.debug("plex now playing: %s", e)
                return text + " (Plex didn't answer, so the title isn't known)"
            if now:
                return re.sub(r"(in Plex[^,]*)", r"\1, " + now.replace("\\", r"\\"), text, count=1, flags=re.I) \
                    if re.search(r"in Plex", text, re.I) else f"{text}, {now}"
            return text + " (Plex doesn't list anything playing on it)"
        if re.search(r",\s*(?:in|showing) [^,]+", text):
            return text + " (the TV doesn't say which title is on)"
        return text

    def _control(self, d: Device, action: str, value: str) -> str:
        try:
            _, drv = self.owner(d)
            if drv is not None:                          # a brand's device: its own driver
                return drv.act(d, action, value)
            if d.kind in ("light", "switch", "shade", "fan"):
                return self.lutron.act(d, action, value)
            if d.kind == "androidtv":
                return AndroidTV(d, self.loop).act(action, value)
            drv = self.driver(d)
            if not drv:
                return f"no driver for {d.kind}"
            return drv(d).act(action, value)
        except NeedsPairing:
            return "NOT DONE: the Lutron bridge isn't paired yet. Offer to pair it (action 'pair', device 'lutron')."
        except (urllib.error.URLError, OSError, TimeoutError) as e:
            return f"didn't answer ({type(e).__name__}); it may be off or unplugged"
        except Exception as e:
            log.exception("home %s %s", d.name, action)
            return f"error: {e}"

    def listing(self) -> str:
        devs = self.all()
        lines = [f"- {d.name} ({d.kind})" for d in devs]
        if self.lutron and not self.lutron.paired():
            lines.append("- Lutron lights: not paired yet (action 'pair', device 'lutron')")
        if self.lutron and self.lutron.scenes:
            lines.append("Lutron scenes: " + ", ".join(self.lutron.scenes))
        lines += [f"- {p}" for p in self.problem_lines()]
        return "Home devices:\n" + "\n".join(lines)


def notify_for(reg, category: str):
    """An alert function for one kind of home event: spoken at the desk (reg.announce) and queued for the
    car app's heartbeat (home_view.push_alert)."""
    def say(text: str) -> None:
        from ..persona import sir
        from .home_view import push_alert

        text = sir(text)
        push_alert(category, text)
        if reg.announce:
            reg.announce(text)
        else:
            log.info("home alert (%s): %s", category, text)
    return say


def register(reg: ToolRegistry, cfg) -> None:
    conf = cfg.raw.get("home", {})
    if not conf.get("devices") or conf.get("enabled") is False:
        return
    home = Home(conf, announce=lambda t: reg.announce(t) if reg.announce else None)
    pc = (getattr(cfg, "raw", {}) or {}).get("plex") or {}
    if str(pc.get("url", "")).strip() and str(pc.get("token", "")).strip():
        from .plex import Plex                        # "what's on the living room TV": the episode, from Plex

        home.plex = Plex(str(pc["url"]).strip(), str(pc["token"]).strip())
    notify = lambda category: notify_for(reg, category)      # noqa: E731
    reg.home = home

    def brand_changed(b, down) -> None:
        """A brand that worked stopped (down) or is back (None): tell the model, and say it unless silenced
        ([home] announce_unavailable = false, or the same under [home.<brand>]; "stop the Nest alerts")."""
        try:
            reg.get("home").description = describe(home)
        except Exception:
            pass
        text = home_brands.spoken(b, down)
        if conf.get("announce_unavailable", True) is False or \
                (conf.get(b.key) or {}).get("announce_unavailable", True) is False:
            log.info("home (not announced): %s", text)
            return
        notify("access")(text)

    home.health.on_change = brand_changed

    def set_notices(dev: str, value: str) -> str:
        """Turn the spoken 'can't reach it' notices off or on, for one brand or all of them (saved in
        config.toml)."""
        on = str(value or "").strip().lower() in ("on", "yes", "true", "enable", "enabled", "resume", "start")
        words = set(re.findall(r"[a-z0-9]+", (dev or "").lower())) - FILLER - {"alerts", "alert", "notices", "home"}
        if not words or words & {"everything", "all", "any", "every"}:
            keys, names = ["home.announce_unavailable"], "every home service"
        else:
            hit = [b for b in home.configured
                   if words & ({b.key} | set(re.findall(r"[a-z0-9]+", b.title.lower())) | set(b.kinds))]
            if not hit:
                return ("NOT DONE: no set-up home service matches that. Set up: "
                        + ", ".join(b.title for b in home.configured) + ".")
            keys, names = [f"home.{b.key}.announce_unavailable" for b in hit], ", ".join(b.title for b in hit)
        from .. import config_editor

        try:
            config_editor.apply_changes({k: (None if on else False) for k in keys})
        except Exception as e:
            return f"NOT DONE: the setting wasn't saved ({e})"
        for k in keys:                                   # in effect now, without a restart
            sect = conf if k.count(".") == 1 else conf.setdefault(k.split(".")[1], {})
            if on:
                sect.pop("announce_unavailable", None)
            else:
                sect["announce_unavailable"] = False
        return (f"I'll say so again when {names} can't be reached." if on else
                f"I won't announce it any more when {names} can't be reached; it still shows on the HOME screen.")
    calls = {"turn": None, "n": 0}

    def home_tool(device: str = "", action: str = "status", value: str = "", **_) -> str:
        if calls["turn"] != reg.turn_at:
            calls.update(turn=reg.turn_at, n=0)
        calls["n"] += 1
        if calls["n"] > MAX_CALLS_PER_TURN:
            return "NOT DONE: too many device commands for one request. Answer the user with what was done."
        a = (action or "status").lower().strip()
        a = {"turn on": "on", "turn off": "off", "power on": "on", "power off": "off", "dim": "level",
             "brightness": "level", "set": "level", "open app": "launch", "start": "launch", "resume": "play",
             "skip": "next", "back": "previous", "press": "key", "input": "key", "colour": "color",
             "music mode": "music", "effect": "scene"}.get(a, a)
        dev = (device or "").strip()
        if a in ("alerts", "notices", "announcements"):
            return set_notices(dev, value)
        if a in ("show", "display", "screen", "dashboard", "overview"):
            from .home_view import show, snapshot, spoken_summary

            snap = snapshot(home, getattr(reg, "fortigate", None), fresh=True)
            if getattr(reg, "remote", False):          # from the car: just say it; don't flip the HUD at home
                return spoken_summary(snap).replace("The HOME screen is on the HUD. ", "Home status: ")
            show()
            return spoken_summary(snap)
        if a == "list" or (not dev and a == "status"):
            if a == "list":
                return home.listing()
            dev = "everything"
        def has_scenes(d) -> bool:                    # a brand with its own scenes (Govee), not Lutron's
            b, _ = home.owner(d)
            return bool(b and b.scenes)

        brand_scene = False
        if a == "scene":
            scened = [d for d in home.all() if has_scenes(d)]
            brand_scene = any(has_scenes(d) for d in home.find(dev)) if dev else (not home.lutron and len(scened) == 1)
            if brand_scene and not dev:
                dev = scened[0].name
        if a == "scene" and not brand_scene:
            if not home.lutron:
                return "There's no Lutron bridge configured."
            try:
                return home.lutron.scene(value or dev)
            except NeedsPairing:
                return "NOT DONE: the Lutron bridge isn't paired yet. Offer to pair it."
        if a == "pair" and re.search(r"lutron|light|caseta|bridge", dev, re.I):
            if not home.lutron:
                return "There's no Lutron bridge configured."
            return home.lutron.pair(home.announce)
        if dev.lower() in ("everything", "all", "all devices", "the house", "home"):
            targets = [d for d in home.all() if a == "status" or d.kind in ("light", "switch", "roku", "androidtv", "bose")]
        else:
            targets = home.find(dev)
        targets = lights_not_tv(home, dev, targets, reg.turn_text)
        if a == "status" and targets and all(t.kind == "camera" for t in targets) and SNAPSHOT_RX.search(reg.turn_text or ""):
            a = "snapshot"            # "show me the backyard camera" got a status report instead of a picture
        if not targets:
            return f"No device matches {dev!r}. " + home.listing()
        if len(targets) > 1 and a not in ("status", "list") and not is_group(dev) \
                and dev.lower() not in ("everything", "all", "all devices", "the house", "home"):
            return ("NOT DONE: that could be " + ", ".join(d.name for d in targets) +
                    ". Ask the user which one (or 'all').")
        if len(targets) > 12 and a != "status":
            return f"That matches {len(targets)} devices; be more specific."
        with ThreadPoolExecutor(max_workers=8) as ex:
            results = list(ex.map(lambda d: home.control(d, a, value), targets))
        if len(targets) == 1:
            return f"{targets[0].name}: {results[0]}"
        return "\n".join(f"{d.name}: {r}" for d, r in zip(targets, results))

    def home_and_describe(**kw) -> str:
        try:
            return home_tool(**kw)
        finally:                       # e.g. right after pairing, name the new lights for the next request
            reg.get("home").description = describe(home)

    reg.add("home", describe(home),
            params({"device": {"type": "string"}, "action": {"type": "string"}, "value": {"type": "string"}}),
            home_and_describe)

    def history_tool(device: str = "", period: str = "", metric: str = "", **_) -> str:
        from . import home_history as hh

        hist = hh.reader()
        if hist is None:
            return f"There's no home history yet: {_name()} records it while the HUD is running."
        start, end, label = hh.parse_period(period)
        if not device.strip():                        # "what was on the most this week"
            rows = []
            for s in hist.subjects():
                on = sum(v for k, v in hh.per_state(hist.spans(s, start, end)).items() if k in hh.ACTIVE)
                if on >= 60:
                    rows.append((on, s))
            rows.sort(reverse=True)
            return (f"Active time, {label}:\n" + "\n".join(f"- {s}: {hh.dur(v)}" for v, s in rows[:20])
                    if rows else f"Nothing was on or active {label}.")
        subs = hh.resolve(hist, home, device)
        if not subs:
            return f"No history for {device!r}. Recorded: {', '.join(hist.subjects())}."
        return "\n\n".join(hh.summarize(hist, s, start, end, label, metric) for s in subs[:8])

    reg.add("home_history",
            "The home's recorded history (kept from every HOME screen reading, every ~2 minutes): how long a TV "
            "was on or a speaker played (and what), lights / plugs / purifiers / appliances on-time, furnace "
            "heating or cooling time, sprinkler runs (zones, minutes, gallons), the car charging, temperature / "
            "humidity / air quality / freezer lows and highs, ink, camera battery, camera motion counts, who was "
            "home when, internet speed and outages, Wi-Fi clients, and every home alert. Use for any question "
            "about the past or a trend; use 'home' for how things are right now. device: a device, group "
            "('TVs'), person, 'Internet', 'Outside', 'Alerts', or empty for what was on the most. period: "
            "'today', 'yesterday', 'last night', 'this week', 'last 7 days', 'this month'... (default the last 24 "
            "hours). metric (optional): e.g. 'temperature', 'humidity', 'PM2.5'.",
            params({"device": {"type": "string"}, "period": {"type": "string"}, "metric": {"type": "string"}}),
            history_tool)

    def refresh():
        """Read Lutron's lights from the bridge, then name them in the tool description, so the model
        knows 'living room lights' is a light and not the living room TV."""
        home.all()
        reg.get("home").description = describe(home)

    threading.Thread(target=refresh, name="home-devices", daemon=True).start()
    for b, drv in home.brands_on():          # alerts ("the dryer has finished"), live connections
        try:
            home_brands.start(b, drv, reg, notify)
        except Exception:
            log.exception("home: %s didn't start", b.title)


LIGHT_KINDS = {"light", "switch"}
TV_KINDS = {"roku", "androidtv"}
SNAPSHOT_RX = re.compile(r"\b(show me|let me see|picture|photo|snapshot|image|what (?:does|can) (?:the|my) \w+ "
                         r"(?:camera )?see|look at|pull up)\b", re.I)



def status_question(text: str, home: Home) -> str | None:
    """A request about the thermostat or the laundry: the device to read before the model answers, so it
    answers from the real reading (it once said "72 degrees" with no look at all). Read-only. Each brand
    says which questions are its own (HomeBrand.read_first)."""
    kinds = {d.kind for d in home.all()}
    for b in home_brands.brands():               # a brand whose devices are here, in registry order
        if b.read_first and kinds & set(b.kinds):
            dev = b.read_first(text or "")
            if dev:
                return dev
    return None


def lights_not_tv(home: Home, dev: str, targets: list[Device], said: str) -> list[Device]:
    """The user said 'living room lights' but the model passed 'Living Room TV': use the room's lights."""
    if not re.search(r"\b(lights?|lamps?)\b", said or "", re.I) or re.search(r"\b(tv|tvs|television)\b", said or "", re.I):
        return targets
    if targets and any(t.kind in LIGHT_KINDS for t in targets):
        return targets
    place = set(re.findall(r"[a-z0-9]+", dev.lower().replace("'s", ""))) - FILLER - set().union(*KIND_WORDS.values())
    if not place:
        return targets
    lights = [d for d in home.find(" ".join(sorted(place)) + " lights") if d.kind in LIGHT_KINDS]
    if lights:
        log.info("home: %r -> %s (the user asked about lights)", dev, [d.name for d in lights])
    return lights or targets


def describe(home: Home) -> str:
    lights = [d for d in (home.lutron.devices if home.lutron else [])]
    other = ", ".join(f"{d.name} ({d.kind})" for d in home.devices if d.kind != "printer")
    lines = ", ".join(f"{d.name} ({d.kind})" for d in lights)
    if home.lutron and not lights:
        lines = "Lutron lights (not paired yet, or the bridge didn't answer)" if not home.lutron.paired() else \
            "Lutron lights (list not loaded yet; use action list)"
    return ("Control and check devices in the house. Pass the exact device name below (or room words / 'all "
            "lights'); empty device = everything. 'X lights' always means a light, never a TV. action = status | "
            "on | off | volume (value 0-100 or 'up'/'down'; TVs: steps) | mute | unmute | play | pause | stop | "
            "next | previous | launch (value = app, e.g. Netflix) | key (value = home/back/select/up/down...) | "
            "level (lights: value 0-100) | open/close (shades) | scene (value = Lutron scene) | pair (first-time "
            "setup; value = the code shown on a Google TV) | list | show (puts the HOME status screen on the "
            "HUD: 'show home status'). "
            "alerts (value off/on; device = a home service such as 'Nest', or 'all': stops or restarts the spoken "
            "notice when that service can't be reached). "
            f"LIGHTS: {lines or 'none'}. OTHER DEVICES: {other}, Printer (status only)."
            + "".join(" " + t for t in (b.describe(drv) for b, drv in home.brands_on()) if t)
            + (" UNAVAILABLE NOW (say so plainly if asked about them; don't guess a reading): "
               + "; ".join(home.problem_lines()) + "." if home.problem_lines() else ""))
