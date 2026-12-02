"""<Brand> <devices> through <the cloud API / the local network>.   <- one line: what this connects

Copy this file to src/jarvis/tools/<brand>.py, replace every <...>, add "<brand>" to MODULES in
src/jarvis/tools/home_brands.py, and add a commented-out [home.<brand>] section to config.example.toml.
docs/adding-a-home-brand.md explains each part.

config.toml:
    [home.<brand>]
    api_key = "..."          # <where the user gets it>

Then "turn on the <device name>", "is the <device> on?".
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.error
import urllib.request

from .home_brands import HomeBrand

log = logging.getLogger(__name__)
API = "https://api.example.com/v1"      # <the brand's API>
TIMEOUT = 8


class BrandError(Exception):
    pass


class ExampleHome:
    """The driver. Jarvis only ever calls: devices, load(), signed_in(), act(), and optionally watch(),
    start() and card(). Keep the brand's library imports inside the methods, so a missing library only
    turns this brand off."""

    def __init__(self, conf: dict, opener=None):
        self.conf = conf
        self.devices = []                     # home.Device(name, kind, host, aliases, ref = the brand's id)
        self._open = opener or urllib.request.urlopen    # tests pass a fake; no test touches a real account

    def signed_in(self) -> bool:
        return bool(self.conf.get("api_key"))

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        req = urllib.request.Request(f"{API}{path}", method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {self.conf['api_key']}",
                                              "Content-Type": "application/json"})
        try:
            with self._open(req, timeout=TIMEOUT) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise BrandError("<Brand> refused the API key (check [home.<brand>] api_key)") from None
            raise

    def load(self):
        """Read the device list. Names come from the brand's app, so people say what they already call them."""
        from .home import Device                 # inside the method: home.py imports this module

        out = []
        for d in self._call("GET", "/devices").get("devices") or []:
            name = d.get("name") or "<Brand> device"
            out.append(Device(name, "plug", "", [f"{name} <brand>"], d.get("id")))
        self.devices = out

    def act(self, dev, action: str, value: str) -> str:
        """Do one thing and say what happened, in a few words the model can repeat.
        "status" must only read. Unknown actions say what is possible instead of guessing."""
        if action == "status":
            st = self._call("GET", f"/devices/{dev.ref}")
            return "on" if st.get("on") else "off"
        if action in ("on", "off"):
            self._call("POST", f"/devices/{dev.ref}", {"on": action == "on"})
            return f"turned {action}"
        return f"NOT DONE: {dev.name} takes status, on or off."

    def watch(self, say) -> None:
        """Optional: alerts. Call say("The <device> is offline") when something happens; Jarvis speaks it at
        the desk and queues it for the phone. Use a daemon thread and never raise out of it."""
        def run():
            was = {}
            while True:
                try:
                    for d in list(self.devices):
                        on = self.act(d, "status", "") == "on"
                        if was.get(d.name) is False and on:
                            say(f"The {d.name} just turned on.")
                        was[d.name] = on
                except Exception as e:
                    log.debug("<brand> watch: %s", e)
                time.sleep(300)

        threading.Thread(target=run, name="<brand>-watch", daemon=True).start()


# ---------------------------------------------------------------- the brand (tools/home_brands.py)
BRAND = HomeBrand(
    key="<brand>",                                   # [home.<brand>]; lowercase, no spaces
    title="<Brand> smart plugs",                     # HOME > + ADD DEVICES
    summary="on/off",                                # what it can do, a few words
    setup="an API key from the <Brand> app in SETTINGS > home > <brand>",
    needs="api_key",                                 # the setting that turns it on
    connect=lambda conf, ctx: ExampleHome(conf),     # ctx.loop runs async code: ctx.loop.run(coro)
    kinds={"plug": {"plug", "plugs", "outlet"}},     # words that mean this kind of device
    groups={"plug": "plugs"},                        # HOME screen group
    prompt="<BRAND> PLUGS: {names} (status | on | off).",
    commands=[("Turn on the <device>", "<Brand> plugs by name: “is the <device> on?”")],
    read_first=lambda text: "<brand>" if re.search(r"\b<brand>\b", text, re.I) else None,
    alert="plug",
)
