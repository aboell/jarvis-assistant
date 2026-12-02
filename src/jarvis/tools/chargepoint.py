"""ChargePoint home charger (Home Flex) through the community `python-chargepoint` library.

Sign in once in a terminal; only the session token is kept (data/home/chargepoint.json):

    .venv\\Scripts\\python -m jarvis.tools.chargepoint auth

If ChargePoint's bot check blocks the password sign-in, the same command accepts the `auth-session` cookie
from a browser that's signed in at driver.chargepoint.com instead.

config.toml:
    [home.chargepoint]
    enabled = true
    announce_done = true        # "the car has finished charging"

"Is the car charging?", "how much has the car charged?", "is the car plugged in?", "start charging the car",
"stop charging".
"""

from __future__ import annotations

import asyncio
import getpass
import json
import logging
import sys
import threading
import time

from ..config import PROJECT_ROOT
import re
from .home_brands import HomeBrand

log = logging.getLogger(__name__)
CREDS_FILE = PROJECT_ROOT / "data" / "home" / "chargepoint.json"


def hm(seconds: int) -> str:
    h, m = divmod(int(seconds or 0) // 60, 60)
    return f"{h} hr {m} min" if h else f"{m} min"


class ChargePointHome:
    def __init__(self, conf: dict, loop):
        self.conf, self.loop = conf, loop
        self.devices = []

    def signed_in(self) -> bool:
        return CREDS_FILE.exists()

    async def _with_client(self, fn):
        from python_chargepoint.client import ChargePoint

        c = json.loads(CREDS_FILE.read_text())
        client = await ChargePoint.create(c["username"], coulomb_token=c["coulomb_token"])
        try:
            return await fn(client)
        finally:
            if client.coulomb_token and client.coulomb_token != c["coulomb_token"]:
                c["coulomb_token"] = client.coulomb_token         # keep a refreshed token
                CREDS_FILE.write_text(json.dumps(c))
            await client.close()

    def load(self):
        from .home import Device

        ids = self.loop.run(self._with_client(lambda cl: cl.get_home_chargers()), 40) or []
        self.devices = [Device("Car charger" if len(ids) == 1 else f"Car charger {i + 1}", "charger", "",
                               ["ev charger", "chargepoint", "car"], cid) for i, cid in enumerate(ids)]
        return self.devices

    async def _state(self, cl, cid) -> dict:
        st = await cl.get_home_charger_status(cid)
        out = {"status": (st.charging_status or "").upper(), "plugged": bool(st.is_plugged_in),
               "connected": bool(st.is_connected), "amps": st.amperage_limit, "session": None}
        user = await cl.get_user_charging_status()
        if user and user.session_id:
            s = await cl.get_charging_session(user.session_id)
            out["session"] = {"state": (s.charging_state or "").lower(), "kw": s.power_kw, "kwh": s.energy_kwh,
                              "miles": s.miles_added, "secs": s.charging_time, "obj": s}
        return out

    @staticmethod
    def describe(st: dict) -> str:
        if not st["connected"]:
            return "the charger is offline (not reaching ChargePoint)"
        if not st["plugged"]:
            return "the car isn't plugged in"
        s = st["session"]
        if st["status"] == "CHARGING" or (s and s["state"] in ("in_use", "charging") and s["kw"]):
            bits = [f"charging at {s['kw']:.1f} kW" if s else "charging"]
            if s:
                bits.append(f"{s['kwh']:.1f} kWh added (about {s['miles']:.0f} miles) in {hm(s['secs'])}")
            return ", ".join(bits)
        if s and s["kwh"]:
            return f"plugged in, not charging now; this session added {s['kwh']:.1f} kWh (about {s['miles']:.0f} miles)"
        return "plugged in, not charging" + (" (waiting for its schedule)" if st["status"] in ("", "AVAILABLE") else "")

    def act(self, dev, action: str, value: str) -> str:
        cid = dev.ref

        async def go(cl):
            st = await self._state(cl, cid)
            if action in ("status", "", "charging"):
                return self.describe(st) + f" (limit {st['amps']} A)" if st["amps"] else self.describe(st)
            if action in ("on", "start", "play", "charge"):
                if not st["plugged"]:
                    return "NOT DONE: the car isn't plugged in."
                await cl.start_charging_session(cid)
                return "charging started"
            if action in ("off", "stop", "pause"):
                if not st["session"]:
                    return "it isn't charging"
                await st["session"]["obj"].stop()
                return "charging stopped"
            return "The charger supports: status, start, stop."

        return self.loop.run(self._with_client(go), 60)

    def watch(self, announce) -> None:
        """'The car has finished charging': checks every 3 minutes while charging, else every 15."""
        if not self.conf.get("announce_done", True) or not announce:
            return

        def run():
            prev: dict = {}
            time.sleep(45)
            while True:
                busy = False
                try:
                    if not self.devices:
                        self.load()
                    for d in self.devices:
                        st = self.loop.run(self._with_client(lambda cl, cid=d.ref: self._state(cl, cid)), 60)
                        charging = st["status"] == "CHARGING"
                        busy = busy or charging
                        if prev.get(d.ref) and not charging and st["plugged"]:
                            s = st["session"]
                            announce("Sir, the car has finished charging" +
                                     (f": {s['kwh']:.0f} kilowatt-hours, about {s['miles']:.0f} miles." if s and s["kwh"]
                                      else "."))
                        prev[d.ref] = charging
                except Exception as e:
                    log.warning("ChargePoint check failed: %s", e)
                time.sleep(180 if busy else 900)

        threading.Thread(target=run, name="chargepoint-watch", daemon=True).start()


def _auth() -> None:
    from python_chargepoint.client import ChargePoint
    from python_chargepoint.exceptions import DatadomeCaptcha, LoginError

    username = input("ChargePoint username or email: ").strip()
    password = getpass.getpass("ChargePoint password (not stored; leave blank to paste a browser cookie): ")

    async def go():
        client = await ChargePoint.create(username)
        try:
            if password:
                try:
                    await client.login_with_password(password)
                except (DatadomeCaptcha, LoginError) as e:
                    print(f"\nPassword sign-in was refused ({type(e).__name__}).")
                    await cookie(client)
            else:
                await cookie(client)
            return client.coulomb_token
        finally:
            await client.close()

    async def cookie(client):
        print("Sign in at https://driver.chargepoint.com in your browser, then open the developer tools (F12) >")
        print("Application > Cookies > https://driver.chargepoint.com and copy the value of 'auth-session'.")
        jwt = getpass.getpass("Paste the auth-session value (hidden): ").strip()
        await client.login_with_sso_session(jwt)

    token = asyncio.run(go())
    CREDS_FILE.parent.mkdir(parents=True, exist_ok=True)
    CREDS_FILE.write_text(json.dumps({"username": username, "coulomb_token": token}))
    print("Signed in to ChargePoint. Session saved in", CREDS_FILE)


# ---------------------------------------------------------------- the brand (tools/home_brands.py)
CHARGE_RX = re.compile(r"\b(?:is|are|has|how)\b.*\b(?:car|ev|tesla|vehicle)\b.*\b(?:charg\w*|plugged)\b|"
                       r"\b(?:charger|chargepoint)\b", re.I)

BRAND = HomeBrand(
    key="chargepoint",
    title="ChargePoint home charger",
    summary="charging status, start/stop",
    setup="python -m jarvis.tools.chargepoint auth",
    connect=lambda conf, ctx: ChargePointHome(conf, ctx.loop),
    kinds={"charger": {"charger", "charging", "chargepoint", "ev"}},
    groups={"charger": "car"},
    prompt="EV CHARGER: {names} (status = plugged in / charging / kWh and miles added | start | stop).",
    commands=[("Is the car charging?", "ChargePoint: kWh and miles added; “start charging the car”, “stop charging”")],
    read_first=lambda text: "car charger" if CHARGE_RX.search(text) and not re.search(r"\b(start|stop)\b", text, re.I)
    else None,
    alert="car",
)


if __name__ == "__main__":
    if sys.argv[1:] == ["auth"]:
        _auth()
    else:
        print(__doc__)
