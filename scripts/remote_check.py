"""Check a Jarvis remote API from another device (another PC, a laptop, a server), one step at a time.

Run it on the device that will send requests, pointing at the PC that runs Jarvis with [remote] enabled:

    python scripts/remote_check.py --url http://192.168.1.20:8765 --key <the [remote] key>
    python scripts/remote_check.py --url http://192.168.1.20:8765 --key <key> --ask "what time is it?" --speak

It needs only Python 3 (no packages). Steps: can it connect at all; does Jarvis accept this device and key
(ping); does it answer a question (ask, a real question to the assistant); can it make the spoken reply
(speak, saved as remote_check.wav). Each failure says the likely cause. Nothing is changed on the other PC:
the question is answered in the remote conversation, shown in its HUD log.
"""

from __future__ import annotations

import argparse
import json
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

TIPS = {
    "connect": ("Couldn't connect. On the Jarvis PC check: [remote] enabled = true and Jarvis restarted; host is "
                "that PC's address on this network and the URL uses the same address and port; Windows Firewall lets "
                "Python accept connections on that network (the network is set to Private, and Python is allowed in "
                "Windows Security > Firewall & network protection > Allow an app); both devices are on the same "
                "network, or a VPN joins them."),
    403: ("Refused (403): this device's address isn't inside [remote] allow on the Jarvis PC. Add this "
          "device's network there, e.g. \"192.168.1.0/24\", and restart Jarvis."),
    401: "Wrong key (401): --key must be exactly the [remote] key on the Jarvis PC.",
    503: "Jarvis is still starting (503): try again in half a minute.",
}


def call(base, key, method, path, body=None, timeout=60):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method,
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.headers.get("Content-Type", ""), r.read(), time.time() - t0


def step(name, fn):
    print(f"- {name} ... ", end="", flush=True)
    try:
        out = fn()
        print("OK" + (f"  {out}" if out else ""))
        return True
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:200]
        print(f"FAILED ({e.code})\n  {TIPS.get(e.code, detail)}")
    except (urllib.error.URLError, socket.timeout, ConnectionError, OSError) as e:
        print(f"FAILED ({getattr(e, 'reason', e)})\n  {TIPS['connect']}")
    return False


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--url", required=True, help="http://<Jarvis PC address>:<[remote] port>, e.g. http://192.168.1.20:8765")
    ap.add_argument("--key", required=True, help="the [remote] key from the Jarvis PC's config.toml")
    ap.add_argument("--ask", default="What time is it?", help="a question to ask (default: %(default)s)")
    ap.add_argument("--no-ask", action="store_true", help="only check the connection, don't ask anything")
    ap.add_argument("--speak", action="store_true", help="also fetch the spoken reply as remote_check.wav")
    a = ap.parse_args()
    base = a.url.rstrip("/")
    host = urllib.parse.urlparse(base)

    print(f"Checking the Jarvis remote API at {base}")

    def connect():
        with socket.create_connection((host.hostname, host.port or 80), timeout=5):
            return ""
    if not step("connect", connect):
        return 1

    def ping():
        _, _, body, s = call(base, a.key, "GET", "/v1/ping", timeout=10)
        j = json.loads(body)
        return f"{j.get('name', 'Jarvis')} answered in {s * 1000:.0f} ms"
    if not step("ping (this device and key accepted)", ping):
        return 1
    if a.no_ask:
        print("Connection works.")
        return 0

    reply = {}

    def ask():
        _, _, body, s = call(base, a.key, "POST", "/v1/ask", {"text": a.ask, "voice": False}, timeout=180)
        j = json.loads(body)
        reply.update(j)
        return f"in {s:.1f} s via {j.get('backend', '?')}: {str(j.get('reply', ''))[:160]}"
    if not step(f"ask \"{a.ask}\"", ask):
        return 1

    if a.speak:
        def speak():
            _, ctype, body, s = call(base, a.key, "POST", "/v1/speak", {"text": reply.get("reply") or "Hello."}, timeout=120)
            with open("remote_check.wav", "wb") as f:
                f.write(body)
            return f"{len(body) // 1024} KB of {ctype} in {s:.1f} s, saved as remote_check.wav"
        if not step("speak (the spoken reply)", speak):
            return 1
    print("All good: this device can use Jarvis remotely.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
