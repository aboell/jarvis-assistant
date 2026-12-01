"""The FortiGate: who's home, internet status and bandwidth, and new devices on the network. Read-only.

config.toml (the token is a REST API admin with a read-only profile, trusted host = this PC):

    [home.fortigate]
    host = "192.168.1.1"
    token = "..."
    announce_new_devices = true
    [home.fortigate.people]          # phones (or any device) by MAC or IP; reserved addresses work best
    Sam = ["192.168.1.20"]

"Is the internet up?", "how's the bandwidth?", "who's home?", "is Sam home?", "what's new on the network?"
"""

from __future__ import annotations

import json
import logging
import re
import ssl
import threading
import time
import urllib.error
import urllib.request

from ..config import PROJECT_ROOT
from . import ToolRegistry, params

log = logging.getLogger(__name__)
KNOWN_FILE = PROJECT_ROOT / "data" / "home" / "known_devices.json"
SEEN_MINUTES = 10           # a phone seen this recently counts as home (phones nap their Wi-Fi)
NEW_DEVICE_CHECK = 300      # seconds


def mbps(bytes_per_s: float) -> str:
    v = bytes_per_s * 8 / 1e6
    return f"{v:.1f} Mbps" if v < 100 else f"{v:.0f} Mbps"


class FortiGate:
    def __init__(self, conf: dict):
        self.host, self.token = conf.get("host", ""), conf.get("token", "")
        self.people: dict[str, list[str]] = {k: [x.lower() for x in (v if isinstance(v, list) else [v])]
                                             for k, v in (conf.get("people") or {}).items()}
        self.announce_new = conf.get("announce_new_devices", True)
        self.ctx = ssl._create_unverified_context()       # the FortiGate's own self-signed certificate

    def get(self, path: str):
        req = urllib.request.Request(f"https://{self.host}/api/v2/{path}",
                                     headers={"Authorization": f"Bearer {self.token}"})
        try:
            with urllib.request.urlopen(req, context=self.ctx, timeout=12) as r:
                return json.load(r).get("results")
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"FortiGate refused {path.split('?')[0]} ({e.code})")

    # ------------------------------------------------------------ switches and access points
    def infrastructure(self) -> dict:
        """The FortiGate-managed FortiSwitches and FortiAPs. Needs 'WiFi & Switch: Read' on the API admin's
        profile; raises RuntimeError (401/403) without it."""
        switches = []
        for s in self.get("monitor/switch-controller/managed-switch/status") or []:
            ports = s.get("ports") or []
            switches.append({
                "name": s.get("name") or s.get("serial"), "up": str(s.get("status", "")).lower() == "connected",
                "model": str(s.get("os_version", "")).split("-")[0],
                "ports_up": sum(1 for p in ports if p.get("status") == "up"), "ports": len(ports),
                "poe_w": round(sum(float(p.get("port_power") or 0) for p in ports), 1),
                "poe_budget": s.get("max_poe_budget")})
        aps = []
        for a in self.get("monitor/wifi/managed_ap") or []:
            radios = [{"band": "5 GHz" if (r.get("oper_chan") or 0) > 14 else "2.4 GHz", "channel": r.get("oper_chan"),
                       "util": r.get("channel_utilization_percent"), "clients": r.get("client_count") or 0}
                      for r in a.get("radio") or [] if r.get("oper_chan")]
            mem = None
            if a.get("mem_total"):
                mem = round(100 * (1 - (a.get("mem_free") or 0) / a["mem_total"]))
            aps.append({"name": a.get("name") or a.get("serial"), "up": str(a.get("status", "")).lower() == "connected",
                        "model": str(a.get("os_version", "")).split("-")[0], "clients": a.get("clients") or 0,
                        "radios": radios, "cpu": a.get("cpu_usage"), "mem": mem})
        return {"switches": switches, "aps": aps}

    def infrastructure_text(self) -> str:
        try:
            inf = self.infrastructure()
        except RuntimeError as e:
            return (f"I can't read the switches and access points ({e}): the Jarvis API admin's profile needs "
                    "'WiFi & Switch' read access on the FortiGate.")
        out = []
        for s in inf["switches"]:
            out.append(f"Switch {s['name']} ({s['model']}): " + (
                f"connected, {s['ports_up']} of {s['ports']} ports up" + (f", PoE {s['poe_w']:g} W" if s["poe_w"] else "")
                if s["up"] else "NOT connected"))
        for a in inf["aps"]:
            if not a["up"]:
                out.append(f"Access point {a['name']}: NOT connected")
                continue
            bands = "; ".join(f"{r['band']} channel {r['channel']}, {r['clients']} clients, {r['util']}% busy"
                              for r in a["radios"])
            out.append(f"Access point {a['name']} ({a['model']}): {a['clients']} clients ({bands})")
        return "\n".join(out) or "The FortiGate manages no switches or access points."

    # ------------------------------------------------------------ internet
    def wan_names(self) -> list[str]:
        return sorted({r["interface"] for r in self.get("monitor/router/ipv4") if r.get("ip_mask") == "0.0.0.0/0"})

    def wan(self, name: str) -> dict:
        return self.get(f"monitor/system/interface?interface_name={name}")[name]

    @staticmethod
    def reachable() -> bool:
        try:
            with urllib.request.urlopen("https://www.google.com/generate_204", timeout=5) as r:
                return r.status in (200, 204)
        except Exception:
            return False

    def internet(self, sample: float = 2.0) -> str:
        names = self.wan_names()
        if not names:
            return "The internet is DOWN: the FortiGate has no default route."
        a = {n: self.wan(n) for n in names}
        time.sleep(sample)
        b = {n: self.wan(n) for n in names}
        parts = []
        for n in names:
            x, y = a[n], b[n]
            link = "up" if y.get("link") else "DOWN"
            down = mbps((y["rx_bytes"] - x["rx_bytes"]) / sample)
            up = mbps((y["tx_bytes"] - x["tx_bytes"]) / sample)
            errs = (y.get("rx_errors") or 0) + (y.get("tx_errors") or 0)
            parts.append(f"{(y.get('alias') or n).strip('()')} link {link}"
                         + (f", {int(y['speed'])} Mbps port" if y.get("speed") else "")
                         + f"; using {down} down / {up} up right now" + (f"; {errs} errors" if errs else ""))
        ok = self.reachable()
        u = self.get("monitor/system/resource/usage")
        cur = lambda k: (u.get(k) or [{}])[0].get("current")       # noqa: E731
        return (("Internet is UP (Google answers). " if ok else "Internet looks DOWN: Google doesn't answer. ")
                + " | ".join(parts) + f". Firewall: CPU {cur('cpu')}%, memory {cur('mem')}%, {cur('session')} sessions.")

    # ------------------------------------------------------------ people and devices
    def clients(self) -> list[dict]:
        """Every device the FortiGate knows: Wi-Fi associations plus its device inventory."""
        rows = []
        for c in self.get("monitor/wifi/client") or []:
            rows.append({"ip": c.get("ip", ""), "mac": (c.get("mac") or "").lower(), "online": True, "seen": time.time(),
                         "name": c.get("host") or c.get("hostname") or "", "where": c.get("ssid", "")})
        for d in self.get("monitor/user/device/query") or []:
            rows.append({"ip": d.get("ipv4_address", ""), "mac": (d.get("mac") or "").lower(),
                         "online": bool(d.get("is_online")), "seen": d.get("last_seen") or 0,
                         "name": d.get("hostname") or "", "where": d.get("detected_interface", "")})
        return rows

    def presence(self) -> dict[str, tuple[bool, float]]:
        """{person: (home, last seen epoch)}"""
        rows = self.clients()
        out = {}
        for person, ids in self.people.items():
            hits = [r for r in rows if r["mac"] in ids or r["ip"] in ids]
            seen = max((r["seen"] for r in hits), default=0)
            home = any(r["online"] for r in hits) or time.time() - seen < SEEN_MINUTES * 60
            out[person] = (home, seen)
        return out

    def who(self, person: str = "") -> str:
        if not self.people:
            return "No people are set up yet ([home.fortigate.people] in config.toml maps names to their phones)."
        p = self.presence()
        if person:
            name = next((k for k in p if k.lower() in person.lower() or person.lower() in k.lower()), None)
            if not name:
                return f"I don't track {person}'s phone. Tracked: {', '.join(p)}."
            home, seen = p[name]
            return f"{name} is home (phone on the Wi-Fi)." if home else (
                f"{name}'s phone isn't on the home network" + (f" (last seen {ago(seen)})." if seen else "."))
        homes = [k for k, (h, _) in p.items() if h]
        away = [k for k, (h, _) in p.items() if not h]
        return (f"Home: {', '.join(homes) or 'nobody tracked'}." + (f" Away: {', '.join(away)}." if away else "")
                + " (Based on whose phone is on the Wi-Fi.)")

    def device_list(self) -> list[dict]:
        seen = {}
        for r in self.clients():
            if r["mac"]:
                seen.setdefault(r["mac"], r)
        return list(seen.values())

    def new_devices(self) -> str:
        known = load_known()
        now = [d for d in self.device_list() if d["online"]]
        fresh = [d for d in now if d["mac"] not in known]
        if not known:
            return f"{len(now)} devices online; I haven't built a baseline yet, so none count as new."
        if not fresh:
            return f"{len(now)} devices online, nothing new."
        return f"{len(now)} devices online; new: " + "; ".join(
            f"{d['name'] or 'unnamed'} ({d['ip'] or 'no IP'}, {d['where'] or '?'})" for d in fresh)

    def watch_new(self, announce) -> None:
        """Announce a device the network has never seen before (a baseline is taken the first time)."""
        if not self.announce_new or not announce:
            return

        def run():
            time.sleep(60)
            while True:
                try:
                    known = load_known()
                    devs = self.device_list()
                    if not known:
                        save_known({d["mac"]: d["name"] for d in devs})
                    else:
                        fresh = [d for d in devs if d["online"] and d["mac"] not in known]
                        for d in fresh[:3]:
                            announce(f"Sir, a new device joined the network: {d['name'] or 'an unnamed device'}"
                                     f"{' on ' + d['where'] if d['where'] else ''}.")
                        if fresh:
                            known.update({d["mac"]: d["name"] for d in fresh})
                            save_known(known)
                except Exception as e:
                    log.warning("new-device check failed: %s", e)
                time.sleep(NEW_DEVICE_CHECK)

        threading.Thread(target=run, name="fgt-new-devices", daemon=True).start()


def load_known() -> dict:
    try:
        return json.loads(KNOWN_FILE.read_text())
    except (OSError, ValueError):
        return {}


def save_known(d: dict) -> None:
    KNOWN_FILE.parent.mkdir(parents=True, exist_ok=True)
    KNOWN_FILE.write_text(json.dumps(d, indent=1))


def ago(epoch: float) -> str:
    mins = int((time.time() - epoch) // 60)
    if mins < 60:
        return f"{mins} min ago"
    if mins < 48 * 60:
        return f"{mins // 60} hr ago"
    return time.strftime("%b %d", time.localtime(epoch))


def wanted(text: str) -> dict | None:
    """The read-only look-up a network question needs (prefetched so the model answers from real data)."""
    t = text or ""
    if re.search(r"\bwho(?:'s| is) (home|here|in the house)\b", t, re.I):
        return {"action": "who"}
    m = re.search(r"\b(?i:is|are)\s+([A-Z][a-z]+)\s+(?i:home|here|back)\b", t)
    if m:
        return {"action": "who", "person": m.group(1)}
    if re.search(r"\b(internet|wi-?fi|bandwidth|connection)\b", t, re.I) and re.search(
            r"\b(up|down|working|slow|out|status|speed|ok|okay|how)\b", t, re.I):
        return {"action": "internet"}
    if re.search(r"\bnew devices?\b", t, re.I):
        return {"action": "new_devices"}
    if re.search(r"\b(switch|switches|access points?|aps|wi-?fi clients|fortiswitch|fortiap)\b", t, re.I):
        return {"action": "infrastructure"}
    return None


def register(reg: ToolRegistry, cfg) -> None:
    conf = cfg.raw.get("home", {}).get("fortigate") or {}
    if not conf.get("token"):
        return
    fg = FortiGate(conf)
    reg.fortigate = fg

    def network(action: str = "internet", person: str = "", **_) -> str:
        a = (action or "internet").lower()
        if a in ("who", "who_home", "presence", "home"):
            return fg.who(person)
        if a in ("new", "new_devices", "devices"):
            return fg.new_devices()
        if a in ("infrastructure", "switches", "access_points", "aps", "wifi"):
            return fg.infrastructure_text()
        return fg.internet()

    reg.add("network",
            "The home network (FortiGate firewall), read-only. action=internet: is the internet up, link status, "
            "bandwidth in use right now. action=who (optional person): who's home, judged by whose phone is on the "
            "Wi-Fi. action=new_devices: devices that never joined before. action=infrastructure: the switches "
            "(connected, ports up, PoE) and Wi-Fi access points (clients, channels, how busy).",
            params({"action": {"type": "string"}, "person": {"type": "string"}}), network)
    from .home import notify_for

    fg.watch_new(notify_for(reg, "network"))
