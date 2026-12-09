"""Google Nest thermostats through Google's Smart Device Management (SDM) API.

Setup (one time; see README "Home devices"):
  1. Google Cloud: an OAuth client (type "Web application") with redirect URI http://localhost:8089/ and the
     Smart Device Management API enabled.
  2. https://console.nest.google.com/device-access: a project (Google charges a one-time $5) using that client.
  3. config.toml:   [home.nest]  project_id = "...", client_id = "...", client_secret = "...", units = "F"
  4. Sign in:       RE-AUTHORIZE NEST in SETTINGS > home > nest (in a browser on this PC), or
                    .venv\\Scripts\\python -m jarvis.tools.nest auth
     (opens Google's consent page, catches the answer on localhost:8089, keeps the refresh token in
     data/home/nest_token.json)

While the Google Cloud OAuth consent screen is in "Testing", Google ends the sign-in after 7 days; publishing
it ("In production") stops that. Signing in again is the same button.

Then: "what's the temperature inside?", "set the heat to 70", "turn the thermostat down 2 degrees",
"switch to eco", "run the fan for 15 minutes", "turn the heat off".
"""

from __future__ import annotations

import json
import logging
import html
import re
import secrets
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from ..config import PROJECT_ROOT
from ..persona import name as _name
from .home_brands import HomeBrand

log = logging.getLogger(__name__)
TOKEN_FILE = PROJECT_ROOT / "data" / "home" / "nest_token.json"
API = "https://smartdevicemanagement.googleapis.com/v1"
SCOPE = "https://www.googleapis.com/auth/sdm.service"
REDIRECT = "http://localhost:8089/"
SIGNIN_SECONDS = 600                        # how long a sign-in waits for Google's answer
PORT = 8089                                 # REDIRECT's port
T = "sdm.devices.traits."


def c_to_f(c: float) -> float:
    return c * 9 / 5 + 32


def f_to_c(f: float) -> float:
    return (f - 32) * 5 / 9


class NestError(Exception):
    pass


class Nest:
    def __init__(self, conf: dict):
        self.project = conf.get("project_id", "")
        self.client_id, self.secret = conf.get("client_id", ""), conf.get("client_secret", "")
        self.fahrenheit = (conf.get("units") or "F").upper().startswith("F")
        self.devices = []
        self._token, self._expires = "", 0.0
        self._lock = threading.Lock()

    # ------------------------------------------------------------ auth
    def signed_in(self) -> bool:
        return TOKEN_FILE.exists()

    def _post_form(self, url: str, data: dict) -> dict:
        req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode(), method="POST")
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            raise NestError(f"Google sign-in failed ({e.code}): {e.read()[:200].decode('latin1')}")

    def access_token(self) -> str:
        with self._lock:
            if self._token and time.time() < self._expires - 60:
                return self._token
            if not self.signed_in():
                raise NestError("not signed in to Google yet: run  python -m jarvis.tools.nest auth")
            refresh = json.loads(TOKEN_FILE.read_text())["refresh_token"]
            r = self._post_form("https://oauth2.googleapis.com/token", {
                "client_id": self.client_id, "client_secret": self.secret,
                "refresh_token": refresh, "grant_type": "refresh_token"})
            self._token, self._expires = r["access_token"], time.time() + int(r.get("expires_in", 3600))
            return self._token

    def forget(self) -> None:
        """A new sign-in was saved: drop the access token made from the old one."""
        with self._lock:
            self._token, self._expires = "", 0.0

    def auth_url(self, state: str = "") -> str:
        q = {"redirect_uri": REDIRECT, "access_type": "offline", "prompt": "consent", "client_id": self.client_id,
             "response_type": "code", "scope": SCOPE}
        if state:
            q["state"] = state
        return f"https://nestservices.google.com/partnerconnections/{self.project}/auth?" + urllib.parse.urlencode(q)

    def exchange(self, code: str) -> None:
        r = self._post_form("https://oauth2.googleapis.com/token", {
            "client_id": self.client_id, "client_secret": self.secret, "code": code,
            "grant_type": "authorization_code", "redirect_uri": REDIRECT})
        if "refresh_token" not in r:
            raise NestError("Google didn't return a refresh token; run the sign-in again.")
        TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
        TOKEN_FILE.write_text(json.dumps({"refresh_token": r["refresh_token"], "created": time.strftime("%Y-%m-%d")}))

    # ------------------------------------------------------------ API
    def _api(self, method: str, path: str, body: dict | None = None) -> dict:
        req = urllib.request.Request(f"{API}/{path}", method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {self.access_token()}",
                                              "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return json.load(r) if r.length != 0 else {}
        except urllib.error.HTTPError as e:
            msg = e.read()[:300].decode("latin1")
            m = re.search(r'"message":\s*"([^"]+)"', msg)
            raise NestError(m.group(1) if m else f"HTTP {e.code}")

    def load(self):
        from .home import Device

        rows = self._api("GET", f"enterprises/{self.project}/devices").get("devices", [])
        out = []
        for r in rows:
            if not r.get("type", "").endswith("THERMOSTAT"):
                continue
            info = r.get("traits", {}).get(T + "Info", {})
            room = next((p.get("displayName") for p in r.get("parentRelations", []) if p.get("displayName")), "")
            name = info.get("customName") or (f"{room} thermostat" if room else "Thermostat")
            if "thermostat" not in name.lower():
                name += " thermostat"
            out.append(Device(name, "thermostat", "", ["thermostat", "nest", "nest thermostat"], r["name"]))
        self.devices = out
        return out

    def traits(self, dev) -> dict:
        return self._api("GET", dev.ref).get("traits", {})

    def deg(self, c: float | None) -> str:
        if c is None:
            return "?"
        return f"{round(c_to_f(c))}°F" if self.fahrenheit else f"{c:.1f}°C"

    def status(self, dev) -> str:
        t = self.traits(dev)
        if t.get(T + "Connectivity", {}).get("status") == "OFFLINE":
            return "offline"
        inside = t.get(T + "Temperature", {}).get("ambientTemperatureCelsius")
        hum = t.get(T + "Humidity", {}).get("ambientHumidityPercent")
        mode = t.get(T + "ThermostatMode", {}).get("mode", "?")
        hvac = t.get(T + "ThermostatHvac", {}).get("status", "OFF")
        eco = t.get(T + "ThermostatEco", {})
        sp = t.get(T + "ThermostatTemperatureSetpoint", {})
        bits = [f"{self.deg(inside)} inside" + (f", {hum}% humidity" if hum is not None else "")]
        if eco.get("mode") == "MANUAL_ECO":
            bits.append(f"eco mode ({self.deg(eco.get('heatCelsius'))} to {self.deg(eco.get('coolCelsius'))})")
        elif mode == "HEAT":
            bits.append(f"heat set to {self.deg(sp.get('heatCelsius'))}")
        elif mode == "COOL":
            bits.append(f"cooling set to {self.deg(sp.get('coolCelsius'))}")
        elif mode == "HEATCOOL":
            bits.append(f"heat-cool range {self.deg(sp.get('heatCelsius'))} to {self.deg(sp.get('coolCelsius'))}")
        else:
            bits.append("system off")
        bits.append({"HEATING": "heating now", "COOLING": "cooling now"}.get(hvac, "idle"))
        if t.get(T + "Fan", {}).get("timerMode") == "ON":
            bits.append("fan running")
        return ", ".join(bits)

    def command(self, dev, cmd: str, params: dict) -> None:
        self._api("POST", f"{dev.ref}:executeCommand", {"command": f"sdm.devices.commands.{cmd}", "params": params})

    def to_c(self, v: float) -> float:
        return round(f_to_c(v), 2) if self.fahrenheit else v

    def act(self, dev, action: str, value: str) -> str:
        if action in ("heat", "cool", "heat-cool", "heatcool", "auto"):     # "home(thermostat, heat)"
            action, value = "mode", action
        v = (value or "").lower()
        if action == "status":
            return self.status(dev)
        if action in ("off",):
            self.command(dev, "ThermostatMode.SetMode", {"mode": "OFF"})
            return "system turned off"
        if action in ("mode", "on") or (action == "key" and v):
            mode = ("HEATCOOL" if re.search(r"heat.?cool|auto|range", v) else "HEAT" if "heat" in v else
                    "COOL" if re.search(r"cool|\bac\b|air", v) else "OFF" if "off" in v else None)
            if v.startswith("eco") or "eco" in v:
                return self.act(dev, "eco", "on")
            if not mode:
                return "Which mode: heat, cool, heat-cool or off?"
            self.command(dev, "ThermostatMode.SetMode", {"mode": mode})
            return f"mode set to {mode.lower().replace('heatcool', 'heat-cool')}"
        if action == "eco":
            on = "off" not in v
            self.command(dev, "ThermostatEco.SetMode", {"mode": "MANUAL_ECO" if on else "OFF"})
            return "eco mode on" if on else "eco mode off"
        if action == "fan":
            if "off" in v:
                self.command(dev, "Fan.SetTimer", {"timerMode": "OFF"})
                return "fan off"
            m = re.search(r"\d+", v)
            mins = int(m.group()) if m else 15
            secs = max(60, min(mins * 60 if "hour" not in v else mins * 3600, 43200))
            self.command(dev, "Fan.SetTimer", {"timerMode": "ON", "duration": f"{secs}s"})
            return f"fan on for {secs // 60} minutes"
        if action in ("level", "temperature", "temp", "setpoint", "volume"):
            t = self.traits(dev)
            mode = t.get(T + "ThermostatMode", {}).get("mode", "OFF")
            if t.get(T + "ThermostatEco", {}).get("mode") == "MANUAL_ECO":
                return "NOT DONE: the thermostat is in eco mode. Turn eco off first (action eco, value off)."
            sp = t.get(T + "ThermostatTemperatureSetpoint", {})
            nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", v)]
            relative = re.search(r"\b(up|down|warmer|cooler|higher|lower|raise|by)\b", v)
            sign = -1 if re.search(r"\b(down|cooler|lower)\b", v) else 1
            step = (nums[0] if nums else 1.0) * sign

            def target(cur_c):
                cur = round(c_to_f(cur_c)) if self.fahrenheit else cur_c
                return self.to_c(cur + step) if relative or not nums else self.to_c(nums[0])

            if mode == "HEAT":
                c = target(sp["heatCelsius"])
                self.command(dev, "ThermostatTemperatureSetpoint.SetHeat", {"heatCelsius": c})
                return f"heat set to {self.deg(c)}"
            if mode == "COOL":
                c = target(sp["coolCelsius"])
                self.command(dev, "ThermostatTemperatureSetpoint.SetCool", {"coolCelsius": c})
                return f"cooling set to {self.deg(c)}"
            if mode == "HEATCOOL":
                if relative or len(nums) < 2:
                    h, c = target(sp["heatCelsius"]), target(sp["coolCelsius"])
                else:
                    h, c = self.to_c(min(nums[:2])), self.to_c(max(nums[:2]))
                self.command(dev, "ThermostatTemperatureSetpoint.SetRange", {"heatCelsius": h, "coolCelsius": c})
                return f"range set to {self.deg(h)} to {self.deg(c)}"
            return "NOT DONE: the system is off. Set a mode first (heat or cool)."
        return ("Thermostats support: status; level (value: a temperature like 70, or 'up 2' / 'down'); mode (heat, "
                "cool, heat-cool, off); off; eco (on/off); fan (minutes, or off).")


# ---------------------------------------------------------------- signing in
def signed_in_since() -> str:
    """The day the saved sign-in was made ("" when there's none)."""
    try:
        return json.loads(TOKEN_FILE.read_text()).get("created", "")
    except (OSError, ValueError):
        return ""


def _missing(conf: dict) -> list[str]:
    return [k for k in ("project_id", "client_id", "client_secret") if not conf.get(k)]


def _listener(state: str, got: dict):
    """localhost:8089, where Google sends the browser back after the sign-in page. Only an answer carrying this
    sign-in's state is taken. OSError when the port is in use."""
    import http.server

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).items()}
            if "code" not in q and "error" not in q:          # e.g. the browser asking for a favicon
                self.send_response(404)
                self.end_headers()
                return
            ours = q.get("state") == state
            if ours:
                got.update(q)
            msg = ("Signed in. You can close this tab." if ours and "code" in q else
                   "Sign-in didn't complete: " + q.get("error", "no code") if ours else
                   "This answer isn't from the sign-in that's waiting; start it again.")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(f"<h2>{html.escape(_name())}: {html.escape(msg)}</h2>".encode())

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", PORT), Handler)
    srv.timeout = 2
    return srv


def _wait(srv, got: dict, seconds: int = SIGNIN_SECONDS) -> None:
    deadline = time.time() + seconds
    try:
        while "code" not in got and "error" not in got and time.time() < deadline:
            srv.handle_request()
    finally:
        srv.server_close()


class SignIn:
    """RE-AUTHORIZE NEST (SETTINGS > home > nest): Google's sign-in page in a browser on this PC, its answer
    caught on localhost:8089, the new sign-in saved. One at a time; status is what the page shows."""

    def __init__(self):
        self._lock = threading.Lock()
        self.status: dict = {"state": "idle"}

    def begin(self, conf: dict, on_done=None) -> str:
        """Start waiting for Google's answer; the sign-in page's address. One already waiting is reused.
        NestError for missing settings, OSError when localhost:8089 is taken."""
        missing = _missing(conf)
        if missing:
            raise NestError(f"Fill in {', '.join(missing)} in [home.nest] and SAVE first.")
        with self._lock:
            if self.status.get("state") == "waiting":
                return self.status["url"]
            nest, state, got = Nest(conf), secrets.token_urlsafe(16), {}
            srv = _listener(state, got)
            url = nest.auth_url(state)
            self.status = {"state": "waiting", "url": url, "started": time.time()}
        threading.Thread(target=self._run, args=(nest, srv, got, on_done), daemon=True, name="nest-signin").start()
        return url

    def _run(self, nest, srv, got, on_done) -> None:
        ok = False
        try:
            _wait(srv, got)
            if "code" not in got:
                raise NestError(f"Google's sign-in was cancelled ({got['error']})." if "error" in got else
                                f"Google's sign-in wasn't finished within {SIGNIN_SECONDS // 60} minutes.")
            nest.exchange(got["code"])
            ok = True
            names = [d.name for d in nest.load()]
            msg = (f"Signed in. Thermostats: {', '.join(names)}." if names else
                   "Signed in, but this Google account has no thermostats in the Device Access project.")
        except Exception as e:  # noqa: BLE001
            log.warning("nest sign-in: %s", e)
            msg = (f"Signed in, but reading the thermostats failed: {e}" if ok else str(e))[:300]
        with self._lock:
            self.status = {"state": "done" if ok else "failed", "ok": ok, "message": msg, "finished": time.time()}
        if ok and on_done:
            try:
                on_done()
            except Exception:  # noqa: BLE001
                log.exception("nest sign-in: reconnecting")


SIGNIN = SignIn()


def _auth() -> None:
    import webbrowser

    from ..config import load_config

    conf = load_config().raw.get("home", {}).get("nest", {})
    missing = _missing(conf)
    if missing:
        sys.exit(f"Fill in [home.nest] {', '.join(missing)} in config.toml first.")
    nest = Nest(conf)
    state, got = secrets.token_urlsafe(16), {}
    try:
        srv = _listener(state, got)
    except OSError:
        sys.exit("localhost:8089 is in use (a sign-in from SETTINGS may be waiting). Finish or close it first.")
    url = nest.auth_url(state)
    print("Opening Google's sign-in page. Choose the Google account that owns the Nest thermostat,")
    print("allow access to the thermostat, and approve. If no browser opens, visit:\n" + url)
    webbrowser.open(url)
    _wait(srv, got)
    if "code" not in got:
        sys.exit("No sign-in received: " + got.get("error", "timed out"))
    nest.exchange(got["code"])
    print("Signed in. Thermostats found:")
    for d in nest.load():
        print(" -", d.name, ":", nest.status(d))


# ---------------------------------------------------------------- the brand (tools/home_brands.py)
THERMO_RX = re.compile(r"\b(thermostat|(?:temperature|temp|humidity)\s+(?:is it\s+)?(?:inside|indoors|in (?:the|my|our) "
                       r"(?:house|home|hallway))|(?:inside|indoor|house|home) (?:temperature|temp|humidity)|how (?:warm|cold|"
                       r"hot|humid) is it (?:inside|in here|in the house|at home)|(?:is|are) the (?:heat|heater|furnace|ac|air "
                       r"conditioning|air conditioner) (?:on|running|going)|heat(?:ing)? (?:set|on)\b)", re.I)

BRAND = HomeBrand(
    key="nest",
    title="Google Nest thermostat",
    summary="temperature, setpoint, mode",
    setup="a Device Access project (one-time $5) in SETTINGS > home > nest, then python -m jarvis.tools.nest auth",
    reauth="SETTINGS > home > nest",
    needs="project_id",
    connect=lambda conf, ctx: Nest(conf),
    kinds={"thermostat": {"thermostat", "temperature", "heat", "heating", "furnace", "cooling", "ac", "hvac"}},
    groups={"thermostat": "climate"},
    prompt="THERMOSTAT: {names} (action status; level with value = a temperature or 'up 2'/'down'; mode "
           "heat/cool/heat-cool/off; eco on/off; fan with minutes or off).",
    commands=[("What's the temperature inside?",
               "The Nest: “set the heat to 70”, “turn it down 2 degrees”, “eco mode”, “run the fan for 15 minutes”")],
    read_first=lambda text: "thermostat" if THERMO_RX.search(text) else None,
)


if __name__ == "__main__":
    if sys.argv[1:] == ["auth"]:
        _auth()
    else:
        print(__doc__)
