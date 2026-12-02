"""Blueair air purifiers through Blueair's cloud (the community `blueair-api` library, newer "AWS" models).

Sign in once in a terminal. Only the account session (data/home/blueair_session.json) is kept, never the
password:

    .venv\\Scripts\\python -m jarvis.tools.blueair auth

config.toml:
    [home.blueair]
    enabled = true
    region = "us"            # us | eu | au | cn  (the Blueair cloud your account lives in)

Then "how's the air?", "turn on the air purifier", "set the purifier to auto", "purifier night mode",
"purifier fan to high", "does the purifier filter need changing?". Devices use the names from the Blueair app.
"""

from __future__ import annotations

import asyncio
import getpass
import json
import logging
import re
import sys
import time

from ..config import PROJECT_ROOT
from .home_brands import HomeBrand

log = logging.getLogger(__name__)
SESSION_FILE = PROJECT_ROOT / "data" / "home" / "blueair_session.json"
logging.getLogger("blueair_api").setLevel(logging.ERROR)
SPEED_WORDS = {"low": 1, "medium": 2, "mid": 2, "high": 3, "max": 3, "maximum": 3, "turbo": 3}


class NeedsSignIn(Exception):
    pass


def _api_class():
    from blueair_api.http_aws_blueair import HttpAwsBlueair

    class SessionBlueair(HttpAwsBlueair):
        """Re-uses the saved account session instead of logging in with a password every time the short-lived
        access token is renewed (the library's default)."""

        def __init__(self, saved: dict, password: str = ""):
            super().__init__(username=saved.get("username", ""), password=password,
                             region=saved.get("region", "us"))
            self._saved = saved

        async def refresh_session(self) -> None:
            if self.password:                                   # the one-time sign-in
                await super().refresh_session()
                return
            if not self._saved.get("session_token"):
                raise NeedsSignIn("not signed in")
            self.session_token = self._saved["session_token"]
            self.session_secret = self._saved["session_secret"]

    return SessionBlueair


def pm25_words(v) -> str:
    if not isinstance(v, (int, float)):
        return ""
    label = "good" if v <= 12 else "moderate" if v <= 35 else "unhealthy for sensitive groups" if v <= 55 \
        else "unhealthy"
    return f"air {label} (PM2.5 {v:g})"


def _known(v) -> bool:
    return v is not None and v is not NotImplemented


class BlueairHome:
    def __init__(self, conf: dict, loop):
        self.conf, self.loop = conf, loop
        self.api = None
        self.devices = []          # home.Device(kind "purifier", ref = uuid)
        self._raw: dict[str, object] = {}
        self._fresh: dict[str, float] = {}
        self._lock = None

    def signed_in(self) -> bool:
        return SESSION_FILE.exists()

    async def _get_api(self):
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            if self.api is None:
                self.api = _api_class()(json.loads(SESSION_FILE.read_text()))
        return self.api

    def load(self):
        from blueair_api.device_aws import DeviceAws

        from .home import Device

        async def go():
            api = await self._get_api()
            out = []
            for d in await api.devices():
                # refresh=True reads the device's own info: its name from the Blueair app and its state
                out.append(await DeviceAws.create_device(api=api, uuid=d["uuid"], name=d["name"], mac=d["mac"],
                                                         type_name=d["type"], refresh=True))
            return out

        raw, out, seen = {}, [], {}
        for d in self.loop.run(go(), 90):
            raw[d.uuid] = d
            self._fresh[d.uuid] = time.time()
            name = d.name if d.name and d.name != d.name_api else "Air purifier"
            seen[name] = seen.get(name, 0) + 1
            if seen[name] > 1:                       # two purifiers with the same name: "Air purifier 2"
                name = f"{name} {seen[name]}"
            app_name = name
            if not re.search(r"\b(purifier|air|blueair)\b", name, re.I):   # "Basement" -> "Basement Purifier"
                name = f"{name} Purifier"
            out.append(Device(name, "purifier", "", [f"{app_name} air purifier", f"{app_name} blueair"], d.uuid))
        self._raw, self.devices = raw, out
        return out

    def _refresh(self, d) -> None:
        if time.time() - self._fresh.get(d.uuid, 0) < 15:
            return

        async def go():
            await d.refresh()

        self.loop.run(go(), 30)
        self._fresh[d.uuid] = time.time()

    def describe(self, d) -> str:
        if _known(d.wifi_working) and d.wifi_working is False:
            return "offline (unplugged, or not on the Wi-Fi)"
        if d.standby is True:
            parts = ["off (standby)"]
        else:
            mode = "night mode" if d.night_mode is True else "auto" if d.fan_auto_mode is True else None
            speed = d.fan_speed if _known(d.fan_speed) else None
            top = d.fan_speed_count if _known(getattr(d, "fan_speed_count", None)) else 100
            fan = f"fan {round(100 * speed / top)}%" if isinstance(speed, (int, float)) and top else ""
            parts = ["on" + (f", {mode}" if mode else "") + (f", {fan}" if fan else "")]
        aq = pm25_words(d.pm2_5 if _known(d.pm2_5) else None)
        if aq:
            parts.append(aq)
        if _known(d.voc) and d.voc is not None:
            parts.append(f"VOC {d.voc}")
        if _known(d.temperature) and isinstance(d.temperature, (int, float)):
            parts.append(f"{d.temperature * 9 / 5 + 32:.0f}°F")
        if _known(d.humidity) and isinstance(d.humidity, (int, float)):
            parts.append(f"{d.humidity:.0f}% humidity")
        if _known(d.filter_usage_percentage) and isinstance(d.filter_usage_percentage, (int, float)):
            used = round(d.filter_usage_percentage)
            parts.append(f"filter {used}% used" + (" - filter needs replacing" if used >= 95 else ""))
        return ", ".join(parts)

    def act(self, dev, action: str, value: str) -> str:
        d = self._raw.get(dev.ref)
        if d is None:
            return "that purifier isn't loaded yet"
        v = (value or "").strip().lower()

        async def go(coro):
            await coro

        try:
            self._refresh(d)
            if action in ("status", "state", "air", "filter"):
                return self.describe(d)
            if action in ("on", "off"):
                if (d.standby is True) == (action == "off"):
                    return f"already {action}"
                self.loop.run(go(d.set_standby(action == "off")), 30)
                return f"turned {action}"
            if action in ("mode", "auto", "night", "manual"):
                mode = v if action == "mode" else action
                if "night" in mode:
                    if not _known(d.night_mode):
                        return "this purifier has no night mode"
                    self.loop.run(go(d.set_night_mode(not ("off" in mode))), 30)
                    return "night mode " + ("off" if "off" in mode else "on")
                if "auto" in mode:
                    self.loop.run(go(d.set_fan_auto_mode(not ("off" in mode))), 30)
                    return "auto mode " + ("off" if "off" in mode else "on")
                if "manual" in mode:
                    self.loop.run(go(d.set_fan_auto_mode(False)), 30)
                    return "manual fan"
                return "modes: auto, night, manual"
            if action in ("level", "fan", "speed"):
                top = d.fan_speed_count if _known(getattr(d, "fan_speed_count", None)) else 100
                cur = d.fan_speed if isinstance(d.fan_speed, (int, float)) else 0
                word = next((w for w in SPEED_WORDS if w in v.split()), None)
                digits = "".join(ch for ch in v if ch.isdigit())
                if word:
                    pct = {1: 30, 2: 65, 3: 100}[SPEED_WORDS[word]]
                elif "up" in v or "down" in v:
                    pct = round(100 * cur / top) + (25 if "up" in v else -25)
                elif digits:
                    pct = int(digits)
                else:
                    return "say a fan speed: low, medium, high, or 0-100%"
                pct = max(0, min(100, pct))
                if pct == 0:
                    self.loop.run(go(d.set_standby(True)), 30)
                    return "turned off"
                speed = max(1, round(top * pct / 100))
                if top == 3:                                   # humidifiers: gears 1-3
                    speed = max(1, min(3, round(3 * pct / 100)))
                if d.standby is True:
                    self.loop.run(go(d.set_standby(False)), 30)
                if d.fan_auto_mode is True:
                    self.loop.run(go(d.set_fan_auto_mode(False)), 30)
                self.loop.run(go(d.set_fan_speed(speed)), 30)
                return f"fan set to {pct}%"
        except NeedsSignIn:
            return "Blueair isn't signed in; run: python -m jarvis.tools.blueair auth"
        except Exception as e:
            log.warning("blueair %s: %s", action, e)
            return f"Blueair didn't answer ({type(e).__name__})"
        finally:
            if action not in ("status", "state", "air", "filter"):
                self._fresh.pop(d.uuid, None)
        return "Purifiers support: status (air quality, filter), on, off, mode auto/night/manual, fan low/medium/high or 0-100."


def _auth() -> None:
    from blueair_api.errors import LoginError

    from ..config import load_config

    configured = (load_config().raw.get("home", {}).get("blueair", {}).get("region") or "us").lower()
    email = input("Blueair account email: ").strip()
    password = getpass.getpass("Blueair password (not stored): ")
    # the account may live in another Blueair region than the one configured: try them in turn
    regions = [configured] + [r for r in ("us", "eu", "au") if r != configured]

    async def attempt(region):
        api = _api_class()({"username": email, "region": region}, password=password)
        try:
            await api.refresh_session()
            saved = {"username": email, "region": region, "session_token": api.session_token,
                     "session_secret": api.session_secret}
        finally:
            await api.cleanup_client_session()
        check = _api_class()(saved)                    # prove the saved session works without the password
        try:
            devices = await check.devices()
        finally:
            await check.cleanup_client_session()
        return saved, devices

    async def go():
        last = None
        for region in regions:
            try:
                return await attempt(region)
            except LoginError as e:
                last = e
                text = str(e)
                if "403042" not in text and "Invalid LoginID" not in text:
                    raise
                print(f"  not found in the Blueair '{region}' region")
        raise last

    try:
        saved, devices = asyncio.run(go())
    except LoginError as e:
        text = str(e)
        if "403042" in text or "Invalid LoginID" in text:
            print("\nBlueair didn't accept that email and password in any region. Check:\n"
                  "  - the password (try signing out and back in to the Blueair app with it)\n"
                  "  - whether the Blueair app account was made with 'Sign in with Google/Apple': then it has no\n"
                  "    Blueair password. In the app's sign-in screen use 'Forgot password' with this email to set\n"
                  "    one (the Google/Apple sign-in keeps working).")
        else:
            print("\nBlueair sign-in failed:", text[:300])
        raise SystemExit(1) from None
    SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
    SESSION_FILE.write_text(json.dumps(saved))
    print(f"Signed in to Blueair (region {saved['region']}). Session saved in", SESSION_FILE)
    if saved["region"] != configured:
        print(f"  Set region = \"{saved['region']}\" under [home.blueair] in config.toml.")
    for d in devices:
        print(f"  {d.get('name')}  ({d.get('type')})")
    if not devices:
        print("  No devices on this account in the newer (AWS) Blueair cloud. Older Classic / Sense models use a",
              "different API; tell the developer the model name.")


# ---------------------------------------------------------------- the brand (tools/home_brands.py)
BRAND = HomeBrand(
    key="blueair",
    title="Blueair air purifiers",
    summary="air quality, filter, fan speed",
    setup="python -m jarvis.tools.blueair auth",
    connect=lambda conf, ctx: BlueairHome(conf, ctx.loop),
    kinds={"purifier": {"purifier", "purifiers", "blueair", "air"}},
    groups={"purifier": "climate"},
    prompt="AIR PURIFIERS (Blueair): {names} (status = on/off, mode, air quality PM2.5, filter used | on | off | "
           "mode with value auto/night/manual | fan with value low/medium/high, 0-100 or up/down).",
    commands=[("How's the air?", "Blueair purifiers: air quality and filter; “turn on the air purifier”, "
                                 "“purifier night mode”, “purifier fan to high”")],
)


if __name__ == "__main__":
    if sys.argv[1:] == ["auth"]:
        _auth()
    else:
        print(__doc__)
