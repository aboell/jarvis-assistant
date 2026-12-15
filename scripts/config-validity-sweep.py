#!/usr/bin/env python3
"""Point every Jarvis config section at something valid on this box (2026-12-15)."""
import re, shutil, sys, time

P = "/home/kurf/.hermes/cache/scratch/jarvis-probe/config.toml"
shutil.copy(P, P.replace(".toml", f"-{time.strftime('%Y%m%d-%H%M%S')}.toml"))
lines = open(P).read().splitlines(keepends=True)

# section-scoped replacements: {section: [(old-substr, new-substr), ...]}
SEC = {
    "[llm.tunnel]": [('ssh_host = "gpu-box"', 'ssh_host = ""')],
    "[llm.vpn]": [('check_host = "jump.vpn.example"', 'check_host = ""'),
                  ("restart_command =", 'restart_command = ""  # was:'),
                  ("watch_network = true", "watch_network = false"),
                  ('adapter = "MyTunnel"', 'adapter = ""')],
    "[llm.fallback]": [('base_url = "http://localhost:1234/v1"', 'base_url = ""'),
                       ('model = "gemma-4-e4b-it"', 'model = ""')],
    "[llm.claude]": [("enabled = true", "enabled = false")],
    "[llm.chatgpt]": [("enabled = true", "enabled = false")],
    "[llm.remote_jarvis]": [("enabled = true", "enabled = false")],
    "[filesystem.aliases]": [("media = 'M:\\'", "media = '/home/kurf/Videos/'")],
    "[meetings]": [('apps = ["zoom", "teams"]', 'apps = ["slack"]')],
    "[email]": [("enabled = true", "enabled = false")],
    "[productivity]": [('deadline_calendar = "Work"', 'deadline_calendar = ""')],
    "[home.fortigate.people]": [('Sam = ["192.168.1.20"]', "Sam = []")],
    "[home.mocreo]": [('mqtt_host = "192.168.1.10"', 'mqtt_host = ""')],
    "[home.dogwatch]": [('host = "192.168.1.3"', 'host = ""'),
                        ('pihole_url = "http://192.168.1.10:8088"', 'pihole_url = ""')],
    "[home.ge]": [("enabled = true", "enabled = false")],
    "[home.chargepoint]": [("enabled = true", "enabled = false")],
    "[home.history]": [("enabled = true", "enabled = false")],
    "[home.bhyve]": [("enabled = true", "enabled = false")],
    "[home.blueair]": [("enabled = true", "enabled = false")],
    "[home.meross]": [("enabled = true", "enabled = false")],
    "[home.ring]": [("enabled = true", "enabled = false")],
    "[link]": [('url = ["http://10.0.0.2:8765", "http://192.168.1.20:8765"]', "url = []")],
    "[remote.places]": [('home = "123 Main St, Springfield, IL"', 'home = ""'),
                        ('work = "1 Corporate Dr, Springfield, IL"', 'work = ""')],
    "[news.feeds]": [('local = ["https://<your local station>/rss"]', "local = []")],
    "[assistant]": [('user_name = ""', 'user_name = "Kurf"')],
    "[qbittorrent]": [('url = ""', 'url = "https://q.shakagrindz.com"'),
                      ("username = ", "username = "),  # filled below from creds file
                      ("password = ", "password = ")],
}

out, sec, skip_until = [], None, None
for ln in lines:
    s = ln.strip()
    if s.startswith("[") and s.endswith("]"):
        sec = s
    # drop the unreachable home device block entirely
    if s == "[[home.devices]]" or s == "[home.devices.names]":
        skip_until = sec
        continue
    if skip_until and sec == skip_until:
        if s.startswith("["):
            skip_until = None
        else:
            continue
    if sec in SEC:
        for old, new in SEC[sec]:
            if old in ln:
                if sec == "[qbittorrent]" and old.startswith(("username", "password")):
                    creds = open("/tmp/qbitcreds.tmp").read().strip()
                    field = old.strip().split()[0]
                    val = "kurf" if field == "username" else creds
                    ln = re.sub(rf"{field} = .*", f'{field} = "{val}"', ln)
                else:
                    ln = ln.replace(old, new)
                break
    out.append(ln)

open(P, "w").writelines(out)
sys.path.insert(0, "/home/kurf/.hermes/cache/scratch/jarvis-probe/src")
from jarvis.config import load_config
cfg = load_config()
attrs = {k: v for k, v in vars(cfg).items() if "bit" in k or "mail" in k}
print("load OK | model:", cfg.llm.model, "|", attrs)