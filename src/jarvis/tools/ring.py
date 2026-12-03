"""Ring cameras through the community `ring_doorbell` library (Ring has no official public API).

Sign in once in a terminal (asks for the Ring email, password and the 2-step code; only a refresh token
is kept, in data/home/ring_token.json; the password is never stored):

    .venv\\Scripts\\python -m jarvis.tools.ring auth

config.toml:
    [home.ring]
    enabled = true
    announce_motion = true          # say "Motion at the backyard camera" (real-time push from Ring)
    motion_cooldown_minutes = 5     # per camera

Jarvis can then: "are the cameras online?", "what's the battery on the front camera?", "any motion
outside?", "show me the driveway camera" (a snapshot), "turn off motion detection on the backyard
camera", "sound the siren on the front camera" (asks first).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sys
import time
import uuid
from datetime import datetime, timezone

from ..config import PROJECT_ROOT
from .home_brands import HomeBrand

log = logging.getLogger(__name__)
DIR = PROJECT_ROOT / "data" / "home"
TOKEN_FILE = DIR / "ring_token.json"
FCM_FILE = DIR / "ring_fcm.json"
HW_FILE = DIR / "ring_hardware_id"
SNAP_DIR = DIR / "ring"
USER_AGENT = "Jarvis-home/1.0"


def hardware_id() -> str:
    try:
        return HW_FILE.read_text().strip()
    except OSError:
        hid = str(uuid.uuid4())
        DIR.mkdir(parents=True, exist_ok=True)
        HW_FILE.write_text(hid)
        return hid


def save_token(token: dict) -> None:
    DIR.mkdir(parents=True, exist_ok=True)
    TOKEN_FILE.write_text(json.dumps(token))


STALE_EVENT_SECONDS = 180     # a push older than this (queued while Jarvis was off) isn't announced


def b64_param(value: str, name: str) -> str:
    """One parameter of a Web Push header as padded base64url. Ring's 'crypto-key' header is
    'dh=<key>;p256ecdsa=<key>'; firebase-messaging 0.4.5 only strips 'dh=' and decodes the rest, which fails
    ('Incorrect padding') and shuts its whole push client down - so motion alerts never arrived."""
    parts = [p.strip() for p in (value or "").split(";") if p.strip()]
    pick = next((p.split("=", 1)[1] for p in parts if p.lower().startswith(f"{name}=")), parts[0] if parts else "")
    pick = pick.rstrip("=")
    return pick + "=" * (-len(pick) % 4)


WATCHDOG_SECONDS = 300


def push_alive(listener) -> bool:
    """Is the listener's push client (firebase-messaging) still running? Unknown counts as alive."""
    receiver = getattr(listener, "_receiver", None)
    check = getattr(receiver, "is_started", None)
    try:
        return bool(check()) if callable(check) else True
    except Exception:
        return True


def patch_push_decrypt() -> None:
    """Make firebase-messaging read the 'dh' key and the salt from Ring's headers correctly (once per process)."""
    from firebase_messaging import fcmpushclient as fpc

    cls = fpc.FcmPushClient
    if getattr(cls, "_jarvis_patched", False):
        return
    orig = cls._decrypt_raw_data

    def decrypt(credentials, crypto_key_str, salt_str, raw_data):
        # the library passes the header minus its first 3 / 5 characters ('dh=' / 'salt='): put the names back
        return orig(credentials, b64_param("dh=" + crypto_key_str, "dh"), b64_param("salt=" + salt_str, "salt"),
                    raw_data)

    cls._decrypt_raw_data = staticmethod(decrypt)
    cls._jarvis_patched = True


def epoch(when) -> float:
    if isinstance(when, (int, float)):
        return float(when)
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.timestamp()


def ago(when) -> str:
    """'12 minutes ago' for a datetime (aware) or epoch seconds."""
    if isinstance(when, (int, float)):
        when = datetime.fromtimestamp(when, timezone.utc)
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    mins = int((datetime.now(timezone.utc) - when).total_seconds() // 60)
    if mins < 1:
        return "just now"
    if mins < 60:
        return f"{mins} minute{'s' * (mins != 1)} ago"
    hrs = mins // 60
    if hrs < 24:
        return f"{hrs} hour{'s' * (hrs != 1)} ago"
    return when.astimezone().strftime("%a %b %-d at %-I:%M %p") if os.name != "nt" else \
        when.astimezone().strftime("%a %b %#d at %#I:%M %p")


class Ring:
    def __init__(self, conf: dict, loop, announce=None, reg=None):
        self.conf, self.loop, self.announce, self.reg = conf, loop, announce, reg
        self.ring = None
        self.devices = []
        self._cams: dict[str, object] = {}
        self._last_said: dict[str, float] = {}
        self.listener = None
        self._lock = None
        self._updated = 0.0
        self._pics: dict = {}          # camera id -> (jpeg, note, when): the last picture, reused for a minute
        self.motion: dict[str, list[float]] = {}   # camera id -> recent motion times (epoch), for the home history

    def signed_in(self) -> bool:
        return TOKEN_FILE.exists()

    async def _session(self):
        from ring_doorbell import Auth, Ring as RingApi

        if self._lock is None:
            self._lock = asyncio.Lock()       # the device list and the motion listener start together
        async with self._lock:
            if self.ring is None:
                auth = Auth(USER_AGENT, json.loads(TOKEN_FILE.read_text()), save_token, hardware_id())
                ring = RingApi(auth)
                await ring.async_create_session()
                self.ring = ring
            if time.time() - self._updated > 20:
                await self.ring.async_update_data()
                self._updated = time.time()
        return self.ring

    def load(self):
        from .home import Device

        async def go():
            r = await self._session()
            return list(r.video_devices())

        cams = self.loop.run(go(), 40)
        out = []
        self._cams = {}
        for c in cams:
            name = c.name if re.search(r"cam|doorbell|bell", c.name, re.I) else f"{c.name} camera"
            out.append(Device(name, "camera", "", [c.name, f"{c.name} ring"], c.id))
            self._cams[str(c.id)] = c
        self.devices = out
        return out

    def cam(self, dev):
        return self._cams[str(dev.ref)]

    async def _status(self, c) -> str:
        await c.async_update_health_data()
        bits = []
        if getattr(c, "connection_status", None) and str(c.connection_status).lower() not in ("online", "none"):
            bits.append(str(c.connection_status).lower())
        else:
            bits.append("online")
        if c.battery_life is not None:
            bits.append(f"battery {c.battery_life}%")
        sig = c.wifi_signal_category
        if sig:
            bits.append(f"wifi {sig}")
        bits.append("motion detection " + ("on" if c.motion_detection else "off"))
        try:
            h = await c.async_history(limit=10, kind="motion")
            if h:
                bits.append("last motion " + ago(h[0]["created_at"]))
                self.motion[str(c.id)] = [epoch(e["created_at"]) for e in h if e.get("created_at")]
        except Exception as e:
            log.debug("ring history: %s", e)
        return ", ".join(bits)

    def card(self, dev) -> dict:
        """The HOME card: recent motion times, for the history graph."""
        return {"motion": self.motion.get(str(dev.ref), [])} if dev.kind == "camera" and self.motion else {}

    def act(self, dev, action: str, value: str) -> str:
        c = self.cam(dev)
        v = (value or "").lower()

        async def go():
            await self._session()
            if action == "status":
                return await self._status(c)
            if action in ("history", "events", "motion history", "activity"):
                h = await c.async_history(limit=5)
                if not h:
                    return "no recent events"
                return "; ".join(f"{e.get('kind', 'event')} {ago(e['created_at'])}" for e in h)
            if action in ("motion", "arm", "disarm", "detection"):
                on = action == "arm" or (action != "disarm" and not re.search(r"\b(off|disable|stop|no)\b", v))
                await c.async_set_motion_detection(on)
                return "motion detection " + ("on" if on else "off")
            if action in ("on", "off") and c.has_capability("light"):
                await c.async_set_lights("on" if action == "on" else "off")
                return f"lights {action}"
            if action in ("on", "off"):
                return ("Ring cameras have no power switch. Did you mean motion detection (action motion, value "
                        "on/off)?")
            return None

        if action in ("snapshot", "picture", "photo", "show", "view", "look"):
            return self.snapshot(dev)
        if action == "siren":
            return self.siren(dev, v)
        r = self.loop.run(go(), 40)
        return r or ("Ring cameras support: status, history, motion on/off, snapshot, siren (asks first)"
                     + (", lights on/off" if c.has_capability("light") else "") + ".")

    def snapshot_bytes(self, dev) -> tuple[bytes | None, str]:
        """(jpeg, note) for the HUD's HOME screen and the car app. A picture taken in the last minute is
        reused: right after "show me the backyard camera" from the car, the phone fetches it."""
        hit = self._pics.get(dev.ref)
        if hit and time.time() - hit[2] < 60:
            return hit[0], hit[1]
        return self.snapshot(dev, raw=True)

    def snapshot(self, dev, raw: bool = False):
        c = self.cam(dev)

        async def go():
            """Ask for a fresh picture; battery cameras can take 20-30 s to wake and send one. If none
            arrives in time, use the latest one Ring has (with its age)."""
            from ring_doorbell.const import SNAPSHOT_ENDPOINT, SNAPSHOT_TIMESTAMP_ENDPOINT

            r = await self._session()
            body = {"doorbot_ids": [c.id]}

            async def taken() -> float:
                resp = await r.async_query(SNAPSHOT_TIMESTAMP_ENDPOINT, method="POST", json=body)
                ts = resp.json().get("timestamps") or [{}]
                return (ts[0].get("timestamp") or 0) / 1000

            asked = time.time()
            await taken()                              # this request makes the camera take one
            when = 0.0
            # Battery Stick Up Cams don't take one on request (only on the Snapshot Capture schedule set in
            # the Ring app), so don't keep the user waiting: a short look, then the latest one with its age.
            for _ in range(3):
                await asyncio.sleep(2)
                when = await taken()
                if when > asked:
                    break
            img = (await r.async_query(SNAPSHOT_ENDPOINT.format(c.id))).content
            return img, when, when > asked

        img, when, fresh = self.loop.run(go(), 75)
        if not img:
            msg = "The camera didn't return a picture (it may be offline, or Snapshot Capture is off in the Ring app)."
            return (None, msg) if raw else msg
        note = "" if fresh else f" (the latest picture, taken {ago(when)}; these cameras take pictures on the schedule set in the Ring app)" if when else ""
        self._pics[dev.ref] = (img, note.strip(" ()"), time.time())
        if raw:
            return img, note.strip(" ()")
        if self.reg is not None and getattr(self.reg, "remote", False):
            # from the car: the phone shows it (the /v1/ask reply carries "picture"; it fetches the URL)
            from urllib.parse import quote

            self.reg.turn_picture = {"name": dev.name, "url": f"/v1/home/camera?name={quote(dev.name)}",
                                     "caption": f"{dev.name}{note}"}
            return (f"The picture is on the phone{note}. You cannot see it: don't describe it. Mention it's "
                    "best looked at when parked.")
        SNAP_DIR.mkdir(parents=True, exist_ok=True)
        path = SNAP_DIR / f"{re.sub(r'[^a-z0-9]+', '-', dev.name.lower()).strip('-')}.jpg"
        path.write_bytes(img)
        if self.reg is not None and not getattr(self.reg, "remote", False):
            from .. import platforms as osx

            osx.open_path(str(path))           # our own snapshot file
            return f"snapshot opened on the screen{note}. You cannot see the picture: don't describe what is in it."
        return f"snapshot saved to {path}{note}"

    def siren(self, dev, v: str) -> str:
        from . import confirm_action

        c = self.cam(dev)
        if not c.has_capability("siren"):
            return "That camera has no siren."
        off = bool(re.search(r"\b(off|stop|silence)\b", v))
        m = re.search(r"\d+", v)
        secs = 0 if off else max(5, min(int(m.group()) if m else 30, 120))

        def run():
            async def go():
                await self._session()
                await c.async_set_siren(secs)

            self.loop.run(go(), 30)
            return "siren off" if off else f"siren sounding for {secs} seconds"

        if off or self.reg is None:
            return run()
        return confirm_action(self.reg, f"Sound the siren on the {dev.name} for {secs} seconds?", run,
                              "Okay, sir, no siren.")

    # ------------------------------------------------------------ real-time motion alerts
    def on_event(self, ev) -> None:
        """A push from Ring: announce fresh motion or a ding (one per camera and kind per cooldown)."""
        if getattr(ev, "is_update", False) or ev.kind not in ("motion", "ding"):
            return
        age = time.time() - float(getattr(ev, "now", 0) or 0)
        if age > STALE_EVENT_SECONDS:
            log.info("Ring %s at %s skipped: %.0f s old", ev.kind, ev.device_name, age)
            return                       # queued while Jarvis was off: old news
        cooldown = float(self.conf.get("motion_cooldown_minutes", 5)) * 60
        key = f"{ev.doorbot_id}:{ev.kind}"
        if time.time() - self._last_said.get(key, 0) < cooldown:
            return
        self._last_said[key] = time.time()
        where = ev.device_name or "a camera"
        self.announce("Someone's at the door, sir." if ev.kind == "ding" else
                      f"Motion at the {where}{'' if re.search('cam', where, re.I) else ' camera'}, sir.")

    def listen(self) -> None:
        if not self.conf.get("announce_motion", True) or not self.announce:
            return
        on_event = self.on_event

        async def start():
            from ring_doorbell import RingEventListener

            patch_push_decrypt()
            r = await self._session()
            creds = json.loads(FCM_FILE.read_text()) if FCM_FILE.exists() else None
            self.listener = RingEventListener(r, creds, lambda c: FCM_FILE.write_text(json.dumps(c)))
            await self.listener.start()
            self.listener.add_notification_callback(on_event)
            log.warning("Ring motion alerts listening")     # (the log file keeps warnings and up)

        def connect() -> bool:
            # Google's push registration fails now and then (it did on the first start): retry with backoff
            for wait in (0, 30, 120, 600, 1800):
                time.sleep(wait)
                try:
                    self.loop.run(start(), 60)
                    return True
                except Exception as e:
                    log.warning("Ring motion alerts not started (%s); retrying in %s s", e, wait or 30)
            log.warning("Ring motion alerts unavailable; status and history still work")
            return False

        def kick():
            if not connect():
                return
            while True:                  # the push client can die while the listener still says "started"
                time.sleep(WATCHDOG_SECONDS)
                if push_alive(self.listener):
                    continue
                log.warning("Ring motion alerts stopped receiving; reconnecting")
                try:
                    self.loop.run(self.listener.stop(), 30)
                except Exception:
                    log.debug("ring listener stop", exc_info=True)
                if not connect():
                    return

        import threading

        threading.Thread(target=kick, name="ring-listen", daemon=True).start()


# ---------------------------------------------------------------- one-time sign-in (run in a terminal)
def _auth() -> None:
    import getpass

    from ring_doorbell import Auth, Requires2FAError

    email = input("Ring account email: ").strip()
    password = getpass.getpass("Ring password (not stored): ")

    async def go():
        auth = Auth(USER_AGENT, None, save_token, hardware_id())
        try:
            token = await auth.async_fetch_token(email, password)
        except Requires2FAError:
            code = input("Ring sent a verification code (text or email). Enter it: ").strip()
            token = await auth.async_fetch_token(email, password, code)
        save_token(token)
        await auth.async_close()

    asyncio.run(go())
    print("Signed in to Ring. Token saved in", TOKEN_FILE)


# ---------------------------------------------------------------- the brand (tools/home_brands.py)
def _start(ring: Ring, ctx) -> None:
    ring.reg = ctx.reg                 # the siren asks for a spoken yes
    ring.announce = ctx.say
    if ring.signed_in():
        ring.listen()                  # "motion at the backyard camera"


BRAND = HomeBrand(
    key="ring",
    title="Ring cameras and doorbells",
    summary="status, snapshots, motion alerts",
    setup="python -m jarvis.tools.ring auth",
    connect=lambda conf, ctx: Ring(conf, ctx.loop, ctx.announce),
    kinds={"camera": {"camera", "cameras", "cam", "cams", "ring"}},
    groups={"camera": "security"},
    prompt="RING CAMERAS: {names} (action status | history | motion with value on/off | snapshot | siren, which "
           "asks first).",
    commands=[("Show me the backyard camera", "Ring: the latest picture; “are the cameras online?”, “any motion outside?”")],
    alert="motion",
    start=_start,
)


if __name__ == "__main__":
    if sys.argv[1:] == ["auth"]:
        _auth()
    else:
        print(__doc__)
