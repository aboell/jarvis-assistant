"""Meross smart plugs through Meross's cloud (the community `meross-iot` library).

Sign in once in a terminal; only the session token is kept (data/home/meross_creds.json), never the password:

    .venv\\Scripts\\python -m jarvis.tools.meross auth

config.toml:
    [home.meross]
    enabled = true
    region = "us"            # us | eu | ap  (the Meross cloud your account lives in)

Then "turn on the <plug name>", "is the <plug> on?", "how much power is the <plug> using?".
Plugs use the names given in the Meross app.
"""

from __future__ import annotations

import asyncio
import getpass
import logging
import sys

from ..config import PROJECT_ROOT
from .home_brands import HomeBrand

log = logging.getLogger(__name__)
CREDS_FILE = PROJECT_ROOT / "data" / "home" / "meross_creds.json"
# the library logs every discovery (and offline devices) at INFO/WARNING; keep Jarvis's log readable
logging.getLogger("meross_iot").setLevel(logging.ERROR)
API = {"us": "https://iotx-us.meross.com", "eu": "https://iotx-eu.meross.com", "ap": "https://iotx-ap.meross.com"}


class Meross:
    def __init__(self, conf: dict, loop):
        self.conf, self.loop = conf, loop
        self.manager = None
        self.devices = []            # home.Device(kind "plug", ref = (uuid, channel))
        self._raw: dict[str, object] = {}
        self._lock = None

    def signed_in(self) -> bool:
        return CREDS_FILE.exists()

    async def _manager(self):
        from meross_iot.http_api import MerossHttpClient
        from meross_iot.manager import MerossManager
        from meross_iot.model.credentials import MerossCloudCreds

        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            if self.manager is None:
                creds = MerossCloudCreds.from_json(CREDS_FILE.read_text())
                http = await MerossHttpClient.async_from_cloud_creds(creds)
                m = MerossManager(http_client=http)
                await m.async_init()
                await m.async_device_discovery()
                self.manager = m
        return self.manager

    def load(self):
        from .home import Device

        async def go():
            m = await self._manager()
            await m.async_device_discovery()
            return [d for d in m.find_devices() if hasattr(d, "async_turn_on")]

        out, raw = [], {}
        for d in self.loop.run(go(), 60):
            raw[d.uuid] = d
            out.append(Device(d.name, "plug", "", [f"{d.name} plug"], (d.uuid, 0)))
        self._raw, self.devices = raw, out
        return out

    def act(self, dev, action: str, value: str) -> str:
        d = self._raw[dev.ref[0]]
        ch = dev.ref[1]

        async def go():
            await self._manager()
            if str(getattr(d, "online_status", "")).upper().endswith("OFFLINE"):
                return "offline (unplugged, or not on the Wi-Fi)"
            await d.async_update()
            if action in ("on", "off"):
                if d.is_on(channel=ch) == (action == "on"):
                    return f"already {action}"
                await (d.async_turn_on(channel=ch) if action == "on" else d.async_turn_off(channel=ch))
                return f"turned {action}"
            if action in ("toggle",):
                await d.async_toggle(channel=ch)
                return "toggled"
            if action in ("status", "power", "usage", "energy"):
                state = "on" if d.is_on(channel=ch) else "off"
                if hasattr(d, "async_get_instant_metrics"):
                    try:
                        mt = await d.async_get_instant_metrics(channel=ch)
                        return f"{state}, using {mt.power:.0f} W"
                    except Exception as e:                  # older plugs have no meter
                        log.debug("meross metrics: %s", e)
                return state
            return "Plugs support: status, on, off, toggle (and power use on plugs that measure it)."

        return self.loop.run(go(), 30)


def _auth() -> None:
    from meross_iot.http_api import MerossHttpClient

    from ..config import load_config

    region = (load_config().raw.get("home", {}).get("meross", {}).get("region") or "us").lower()
    email = input("Meross account email: ").strip()
    password = getpass.getpass("Meross password (not stored): ")

    async def go():
        try:
            http = await MerossHttpClient.async_from_user_password(API[region], email, password)
        except Exception as e:
            if "mfa" not in (type(e).__name__ + str(e)).lower():
                raise
            code = input("Meross asked for your 2-step (MFA) code: ").strip()
            http = await MerossHttpClient.async_from_user_password(API[region], email, password, mfa_code=code)
        CREDS_FILE.parent.mkdir(parents=True, exist_ok=True)
        CREDS_FILE.write_text(http.cloud_credentials.to_json())
        # (no logout: that would end the session Jarvis keeps using)

    asyncio.run(go())
    print("Signed in to Meross. Session saved in", CREDS_FILE)


# ---------------------------------------------------------------- the brand (tools/home_brands.py)
BRAND = HomeBrand(
    key="meross",
    title="Meross smart plugs",
    summary="on/off, power use",
    setup="python -m jarvis.tools.meross auth",
    connect=lambda conf, ctx: Meross(conf, ctx.loop),
    kinds={"plug": {"plug", "plugs", "outlet", "outlets", "socket", "meross"}},
    groups={"plug": "plugs"},
    prompt="SMART PLUGS: {names} (status incl. watts | on | off).",
    commands=[("Turn on the bug zapper", "Meross plugs by name: “turn off the porch lights plug”")],
)


if __name__ == "__main__":
    if sys.argv[1:] == ["auth"]:
        _auth()
    else:
        print(__doc__)
