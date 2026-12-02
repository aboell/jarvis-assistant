"""Find home devices on the network and add them to [[home.devices]] (HOME > + ADD DEVICES).

* scan(): listens for devices announcing themselves on this network (mDNS / DNS-SD, as Google Home and
  phones do, and SSDP, as Roku does) for a few seconds, then asks each one its name. Read-only.
* scan_range("192.168.20.0/24"): for devices on another network segment (an IoT network: announcements
  don't cross routers), checks each address of a private range on the few ports these devices use.
* probe(host): what's at one address.
* add(devices): appends the chosen ones to [[home.devices]] in config.toml (backup kept, comments kept).
* accounts(cfg): the cloud integrations (LG, Nest, Ring...), whether each is set up, and what it needs.

Kinds Jarvis controls: roku, androidtv (Google TV / Android TV), cast (Google / Nest speakers and displays),
bose (SoundTouch), printer (IPP), lutron (Caseta / RA2 Select bridge). Other things it finds (HomeKit, Hue,
Sonos, smart TVs...) are listed as found, not addable.
"""

from __future__ import annotations

import concurrent.futures as cf
import ipaddress
import logging
import re
import socket
import time
import xml.etree.ElementTree as ET

import httpx

log = logging.getLogger(__name__)

SUPPORTED = {
    "roku": "Roku TV or streaming stick",
    "androidtv": "Google TV / Android TV (pair once: say \"pair the <name>\")",
    "cast": "Google / Nest speaker or display",
    "bose": "Bose SoundTouch speaker",
    "printer": "Printer (ink and paper status)",
    "lutron": "Lutron Caseta bridge (its lights, shades and fans appear after pairing: \"pair the Lutron bridge\")",
}
# mDNS service -> (kind or None for "found, not supported", label)
MDNS = {
    "_googlecast._tcp.local.": ("cast", "Google Cast"),
    "_androidtvremote2._tcp.local.": ("androidtv", "Android TV remote"),
    "_soundtouch._tcp.local.": ("bose", "Bose SoundTouch"),
    "_ipp._tcp.local.": ("printer", "Printer"),
    "_ipps._tcp.local.": ("printer", "Printer"),
    "_lutron._tcp.local.": ("lutron", "Lutron bridge"),
    "_leap._tcp.local.": ("lutron", "Lutron bridge"),
    "_hap._tcp.local.": (None, "HomeKit accessory"),
    "_hue._tcp.local.": (None, "Philips Hue bridge"),
    "_sonos._tcp.local.": (None, "Sonos speaker"),
    "_airplay._tcp.local.": (None, "AirPlay device"),
    "_spotify-connect._tcp.local.": (None, "Spotify Connect speaker"),
    "_matter._tcp.local.": (None, "Matter device"),
    "_shelly._tcp.local.": (None, "Shelly device"),
}
# what a device answers on, for address scans: port -> kind
PORTS = {8060: "roku", 6466: "androidtv", 8008: "cast", 8090: "bose", 631: "printer", 8081: "lutron"}
SSDP_INFO = (("webos", "LG smart TV"), ("samsung", "Samsung smart TV"), ("sonos", "Sonos speaker"),
             ("philips-hue", "Philips Hue bridge"), ("ipbridge", "Philips Hue bridge"))
# preference when one address shows up as several kinds (a Google TV also casts)
RANK = ["lutron", "androidtv", "roku", "bose", "printer", "cast"]


def _item(host, kind, name="", model="", source="", label=""):
    return {"host": host, "kind": kind, "name": (name or "").strip(), "model": (model or "").strip(),
            "source": source, "label": label or SUPPORTED.get(kind or "", ""), "supported": bool(kind)}


# ---------------------------------------------------------------- discovery
def discover_mdns(seconds: float = 4.0) -> list[dict]:
    from zeroconf import ServiceBrowser, Zeroconf

    zc = Zeroconf()
    seen: dict[tuple[str, str], None] = {}

    class Listener:
        def add_service(self, zc_, type_, name):
            seen[(type_, name)] = None

        def update_service(self, zc_, type_, name):
            seen[(type_, name)] = None

        def remove_service(self, zc_, type_, name):
            pass

    try:
        browsers = [ServiceBrowser(zc, t, Listener()) for t in MDNS]
        time.sleep(seconds)
        out = []
        for type_, name in list(seen):
            info = zc.get_service_info(type_, name, timeout=1500)
            if not info:
                continue
            addrs = [a for a in info.parsed_addresses() if ":" not in a]
            if not addrs:
                continue
            props = {k.decode(errors="ignore"): (v or b"").decode(errors="ignore")
                     for k, v in (info.properties or {}).items()}
            kind, label = MDNS[type_]
            nice = props.get("fn") or props.get("ty") or props.get("md") or name.split("." + type_)[0]
            if type_ == "_googlecast._tcp.local." and props.get("md", "").lower().startswith("google cast group"):
                continue                                         # speaker groups aren't devices
            out.append(_item(addrs[0], kind, nice, props.get("md") or props.get("ty") or "", "mdns", label))
        for b in browsers:
            b.cancel()
        return out
    finally:
        zc.close()


def discover_ssdp(seconds: float = 3.0) -> list[dict]:
    """M-SEARCH for Rokus (roku:ecp) and everything else that answers (for the "found" list)."""
    found: dict[str, dict] = {}
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
    s.settimeout(0.5)
    try:
        for st in ("roku:ecp", "ssdp:all"):
            msg = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\n"
                   f"MX: 2\r\nST: {st}\r\n\r\n").encode()
            s.sendto(msg, ("239.255.255.250", 1900))
        end = time.time() + seconds
        while time.time() < end:
            try:
                data, (ip, _) = s.recvfrom(4096)
            except socket.timeout:
                continue
            text = data.decode(errors="ignore")
            head = {k.strip().lower(): v.strip() for k, _, v in
                    (line.partition(":") for line in text.split("\r\n")[1:]) if k}
            server, st = head.get("server", "").lower(), head.get("st", "").lower()
            if st == "roku:ecp" or "roku" in server:
                found[ip] = _item(ip, "roku", source="ssdp")
            elif ip not in found:
                label = next((lab for key, lab in SSDP_INFO if key in server or key in head.get("location", "").lower()), "")
                if label:
                    found[ip] = _item(ip, None, label=label, source="ssdp")
    finally:
        s.close()
    return list(found.values())


# ---------------------------------------------------------------- asking a device its name
def _roku(host):
    r = httpx.get(f"http://{host}:8060/query/device-info", timeout=2)
    x = ET.fromstring(r.text)
    t = lambda k: (x.findtext(k) or "").strip()  # noqa: E731
    return t("user-device-name") or t("friendly-device-name") or t("default-device-name"), t("model-name")


def _cast(host):
    r = httpx.get(f"http://{host}:8008/setup/eureka_info?params=name,device_info", timeout=2)
    j = r.json()
    return j.get("name", ""), (j.get("device_info") or {}).get("model_name", "")


def _bose(host):
    x = ET.fromstring(httpx.get(f"http://{host}:8090/info", timeout=2).text)
    return (x.findtext("name") or "").strip(), (x.findtext("type") or "").strip()


NAMERS = {"roku": _roku, "cast": _cast, "bose": _bose}


def identify(item: dict) -> dict:
    """Fill in the device's own name and model where it says (read-only)."""
    fn = NAMERS.get(item.get("kind") or "")
    if fn:
        try:
            name, model = fn(item["host"])
            item["name"] = name or item["name"]
            item["model"] = model or item["model"]
        except Exception as e:  # noqa: BLE001
            log.debug("couldn't ask %s its name: %s", item["host"], e)
    return item


def _open(host: str, port: int, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def probe(host: str) -> list[dict]:
    """What's at this address: one entry per kind it answers as."""
    _private(host)
    out = []
    with cf.ThreadPoolExecutor(len(PORTS)) as pool:
        opened = dict(zip(PORTS, pool.map(lambda p: _open(host, p), PORTS)))
    for port, kind in PORTS.items():
        if opened[port]:
            out.append(identify(_item(host, kind, source="address")))
    return out


def _private(host: str) -> None:
    ip = ipaddress.ip_address(host)
    if not (ip.is_private and not ip.is_loopback):
        raise ValueError(f"{host} isn't an address on your own network.")


def scan_range(cidr: str, workers: int = 64) -> list[dict]:
    """Check each address of a private range (at most 256 addresses) on the devices' ports."""
    net = ipaddress.ip_network(cidr.strip(), strict=False)
    if not net.is_private or net.num_addresses > 256:
        raise ValueError("Give a private range of up to 256 addresses, e.g. 192.168.1.0/24.")
    hosts = [str(h) for h in (net.hosts() if net.num_addresses > 2 else net)]
    pairs = [(h, p) for h in hosts for p in PORTS]
    with cf.ThreadPoolExecutor(workers) as pool:
        hits = [hp for hp, ok in zip(pairs, pool.map(lambda hp: _open(*hp, timeout=0.4), pairs)) if ok]
    items = [_item(h, PORTS[p], source="range") for h, p in hits]
    with cf.ThreadPoolExecutor(16) as pool:
        return list(pool.map(identify, items))


# ---------------------------------------------------------------- this PC's own networks
# adapters that aren't the home network: VPNs, virtual switches, tunnels
VIRTUAL = re.compile(r"vethernet|wsl|hyper-v|virtualbox|vmware|vbox|nordlynx|wireguard|tailscale|zerotier|"
                     r"openvpn|tap-|tun|loopback|bluetooth|docker|npcap|hamachi|vpn", re.I)


def local_networks() -> list[str]:
    """This PC's home network(s) as ranges to scan ("192.168.1.0/24"), VPN and virtual adapters left out.
    A network bigger than 256 addresses gives the /24 this PC is in."""
    import psutil

    stats = psutil.net_if_stats()
    out = []
    for name, addrs in psutil.net_if_addrs().items():
        if VIRTUAL.search(name) or not getattr(stats.get(name), "isup", False):
            continue
        for a in addrs:
            if a.family != socket.AF_INET or not a.netmask:
                continue
            try:
                net = ipaddress.ip_network(f"{a.address}/{a.netmask}", strict=False)
                ip = ipaddress.ip_address(a.address)
            except ValueError:
                continue
            if not ip.is_private or ip.is_loopback or ip.is_link_local or ip in ipaddress.ip_network("100.64.0.0/10"):
                continue
            if net.num_addresses > 256:
                net = ipaddress.ip_network(f"{a.address}/24", strict=False)
            if str(net) not in out:
                out.append(str(net))
    return out


def network_profiles() -> dict[str, str]:
    """Windows' setting for each connected network: {"Ethernet": "Public"} (Public blocks the replies a
    network scan listens for). Empty off Windows or if it can't be read."""
    import json
    import subprocess
    import sys

    if sys.platform != "win32":
        return {}
    try:
        p = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "Get-NetConnectionProfile | Select-Object InterfaceAlias, NetworkCategory | ConvertTo-Json"],
                           capture_output=True, text=True, timeout=8,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        rows = json.loads(p.stdout or "[]")
        rows = rows if isinstance(rows, list) else [rows]
        names = {0: "Public", 1: "Private", 2: "DomainAuthenticated"}
        return {r["InterfaceAlias"]: names.get(r["NetworkCategory"], str(r["NetworkCategory"]))
                for r in rows if not VIRTUAL.search(r.get("InterfaceAlias", ""))}
    except Exception:  # noqa: BLE001
        return {}


def empty_scan_hint(profiles: dict[str, str], name: str = "Jarvis") -> str:
    """What to try when a network scan hears nothing."""
    public = [a for a, c in profiles.items() if c == "Public"]
    tips = ["Nothing announced itself."]
    if public:
        tips.append(f"Windows has {', '.join(public)} set to Public, which blocks the replies a scan listens for: "
                    "set it to Private in Settings > Network & internet > (the connection) > Network profile type.")
    tips.append(f"If Windows asked whether to allow Python network access when {name} started, allow it on "
                "private networks (or later: Windows Security > Firewall & network protection > Allow an app).")
    tips.append("Devices on a separate network (behind another router, or an IoT network) need SCAN RANGE or "
                "CHECK with their addresses.")
    return " ".join(tips)


# ---------------------------------------------------------------- putting it together
def _merge(items: list[dict], configured: list[dict]) -> list[dict]:
    """One entry per address and kind, the most specific kind first; marks what's already in config.toml."""
    have = {(d.get("host", ""), (d.get("kind") or "").lower()) for d in configured}
    have_hosts = {h for h, _ in have}
    by_host: dict[str, list[dict]] = {}
    for it in items:
        lst = by_host.setdefault(it["host"], [])
        same = next((x for x in lst if x["kind"] == it["kind"]), None)
        if same:
            same["name"] = same["name"] or it["name"]
            same["model"] = same["model"] or it["model"]
        else:
            lst.append(it)
    out = []
    for host, lst in by_host.items():
        kinds = {x["kind"] for x in lst}
        if "androidtv" in kinds:                       # a Google TV also casts: offer it once, as a TV
            tv = next(x for x in lst if x["kind"] == "androidtv")
            cast = next((x for x in lst if x["kind"] == "cast"), None)
            if cast:
                tv["name"] = cast["name"] or tv["name"]
                tv["model"] = cast["model"] or tv["model"]
                lst = [x for x in lst if x["kind"] != "cast"]
        if any(x["supported"] for x in lst):
            lst = [x for x in lst if x["supported"]]
        for x in lst:
            x["configured"] = (host, x["kind"]) in have or (x["supported"] and host in have_hosts)
            out.append(x)
    order = {k: i for i, k in enumerate(RANK)}
    out.sort(key=lambda x: (not x["supported"], x.get("configured", False), order.get(x["kind"] or "", 99),
                            (x["name"] or "").lower(), tuple(int(p) for p in x["host"].split("."))))
    return out


def scan(configured: list[dict], seconds: float = 4.0) -> list[dict]:
    items: list[dict] = []
    with cf.ThreadPoolExecutor(2) as pool:
        jobs = [pool.submit(discover_mdns, seconds), pool.submit(discover_ssdp, seconds - 1)]
        for j in jobs:
            try:
                items += j.result()
            except Exception as e:  # noqa: BLE001
                log.warning("home scan: %s", e)
    with cf.ThreadPoolExecutor(16) as pool:
        items = list(pool.map(identify, items))
    return _merge(items, configured)


def unique_name(name: str, taken: set[str]) -> str:
    base = re.sub(r"\s+", " ", name or "").strip() or "Device"
    out, n = base, 2
    while out.lower() in taken:
        out, n = f"{base} {n}", n + 1
    return out


def add(devices: list[dict]) -> dict:
    """Append the chosen devices to [[home.devices]]; ones whose address and kind are already there are skipped."""
    import tomllib

    from . import config_editor

    text, _ = config_editor._current_text()
    data = tomllib.loads(text) if text else {}
    current = list((data.get("home") or {}).get("devices") or [])
    have = {(d.get("host", ""), (d.get("kind") or "").lower()) for d in current}
    taken = {(d.get("name") or "").lower() for d in current}
    added, skipped = [], []
    for d in devices:
        kind, host = str(d.get("kind", "")).lower(), str(d.get("host", "")).strip()
        if kind not in SUPPORTED:
            raise ValueError(f"{kind!r} isn't a kind Jarvis can control.")
        _private(host)
        if (host, kind) in have:
            skipped.append(host)
            continue
        name = unique_name(str(d.get("name") or SUPPORTED[kind].split(" (")[0]), taken)
        taken.add(name.lower())
        entry = {"name": name, "kind": kind, "host": host}
        aliases = [a.strip() for a in d.get("aliases", []) if str(a).strip()]
        if aliases:
            entry["aliases"] = aliases
        current.append(entry)
        have.add((host, kind))
        added.append(name)
    if not added:
        return {"ok": True, "added": [], "skipped": skipped, "message": "Nothing new to add."}
    res = config_editor.apply_changes({"home.devices": current})
    return {**res, "added": added, "skipped": skipped}


# ---------------------------------------------------------------- cloud accounts
ACCOUNTS = [
    ("lg", "LG ThinQ appliances", "washer, dryer and more: status, time left, \"has finished\"",
     "a Personal Access Token from connect-pat.lgthinq.com in SETTINGS > home > lg", "token"),
    ("ge", "GE appliances (SmartHQ)", "dishwasher and more, read-only", "python -m jarvis.tools.ge auth", None),
    ("nest", "Google Nest thermostat", "temperature, setpoint, mode",
     "a Device Access project (one-time $5) in SETTINGS > home > nest, then python -m jarvis.tools.nest auth", "project_id"),
    ("ring", "Ring cameras and doorbells", "status, snapshots, motion alerts", "python -m jarvis.tools.ring auth", None),
    ("meross", "Meross smart plugs", "on/off, power use", "python -m jarvis.tools.meross auth", None),
    ("govee", "Govee lights and plugs", "on/off, brightness, color",
     "an API key from the Govee Home app (Profile > Settings > Apply for API Key)", "api_key"),
    ("blueair", "Blueair air purifiers", "air quality, filter, fan speed", "python -m jarvis.tools.blueair auth", None),
    ("bhyve", "Orbit B-hyve sprinklers", "schedule, rain delay, water a zone", "python -m jarvis.tools.bhyve auth", None),
    ("chargepoint", "ChargePoint home charger", "charging status, start/stop", "python -m jarvis.tools.chargepoint auth", None),
    ("mocreo", "MOCREO sensors", "temperature and leak sensors over local MQTT",
     "the hub in Hybrid Mode and an MQTT broker, in SETTINGS > home > mocreo", "mqtt_host"),
    ("fortigate", "FortiGate firewall", "internet status, who's home, new devices",
     "a read-only REST API admin token in SETTINGS > home > fortigate", "token"),
]


def accounts(home_cfg: dict) -> list[dict]:
    out = []
    for key, title, what, how, needs in ACCOUNTS:
        conf = home_cfg.get(key)
        on = isinstance(conf, dict) and conf.get("enabled", True) is not False and (not needs or bool(conf.get(needs)))
        out.append({"key": key, "title": title, "what": what, "how": how, "configured": bool(on),
                    "section": f"home.{key}"})
    return out
