"""Remote Jarvis: send questions to another Jarvis's remote API and use its answers here.

With [llm.remote_jarvis], this Jarvis (say, on a laptop) can hand a question to another one (say, the desktop
at home): that Jarvis answers with everything it has (its AI, its home devices, email, calendar, memory,
routes) and the reply is shown and spoken here. Pick REMOTE JARVIS in the HUD, or put "remote_jarvis" in
[llm] order (e.g. ["remote_jarvis", "local"]: the other Jarvis first, this one's own setup when it can't be
reached).

The other Jarvis needs [remote] enabled, with this PC's network inside its `allow`, and the same key here.
Questions go to its remote conversation (it remembers the thread, and a yes/no read-back such as "send this
email?" is answered by saying "yes" here). Actions on that PC itself (opening an app, music) happen there.

Only addresses on your own network or a VPN are used, never the public internet.
"""

from __future__ import annotations

import ipaddress
import logging
import socket
import time
from urllib.parse import urlparse

import httpx

log = logging.getLogger(__name__)


def check_url(url: str) -> str:
    """http://<private or VPN address>:<port>; refuses anything that reaches the public internet."""
    u = urlparse(str(url or "").strip())
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ValueError("Remote Jarvis needs an address like http://192.168.1.20:8765 ([llm.remote_jarvis] url).")
    try:
        addrs = {ai[4][0] for ai in socket.getaddrinfo(u.hostname, u.port or 80, proto=socket.IPPROTO_TCP)}
    except OSError as e:
        raise ValueError(f"Remote Jarvis: can't find {u.hostname} ({e}).") from None
    for a in addrs:
        ip = ipaddress.ip_address(a.split("%")[0])
        if ip.is_global and ip not in ipaddress.ip_network("100.64.0.0/10"):
            raise ValueError(f"Remote Jarvis: {u.hostname} is on the public internet; use its address on your "
                             "network or VPN.")
    return f"{u.scheme}://{u.netloc}".rstrip("/")


class RemoteJarvis:
    def __init__(self, settings: dict):
        self.url = str(settings.get("url", "")).strip().rstrip("/")
        self.key = str(settings.get("key", ""))
        self.timeout = float(settings.get("timeout", 120))
        self.auto_fallback = bool(settings.get("auto_fallback", True))
        self.name = ""                          # the other Jarvis's name, once it answered
        self._status_cache: tuple[float, dict] | None = None
        self.last_turn: dict = {}

    @property
    def host(self) -> str:
        return urlparse(self.url).hostname or self.url

    @property
    def label(self) -> str:
        return f"Remote Jarvis ({self.name} at {self.host})" if self.name else f"Remote Jarvis at {self.host}"

    def _call(self, method: str, path: str, body: dict | None = None, timeout: float = 10.0) -> dict:
        base = check_url(self.url)
        r = httpx.request(method, base + path, json=body, timeout=timeout,
                          headers={"Authorization": f"Bearer {self.key}"})
        if r.status_code == 401:
            raise RuntimeError("the other Jarvis refused the key ([llm.remote_jarvis] key must match its [remote] key)")
        if r.status_code == 403:
            raise RuntimeError("the other Jarvis doesn't allow this PC (add this PC's network to its [remote] allow)")
        if r.status_code == 503:
            raise RuntimeError("the other Jarvis is still starting")
        r.raise_for_status()
        return r.json()

    def status(self) -> dict:
        """Can it be reached, and does it accept this PC and key? (cached 30 s)"""
        now = time.time()
        if self._status_cache and now - self._status_cache[0] < 30:
            return self._status_cache[1]
        if not self.url or len(self.key) < 32:
            st = {"status": "offline", "detail": "set url and key in [llm.remote_jarvis]"}
        else:
            try:
                j = self._call("GET", "/v1/ping", timeout=4)
                self.name = str(j.get("name") or "")
                st = {"status": "online", "detail": f"{self.name or 'Jarvis'} at {self.host}"}
            except (httpx.ConnectError, httpx.TimeoutException):
                st = {"status": "offline", "detail": f"can't reach {self.host} (is it on, with [remote] enabled?)"}
            except Exception as e:  # noqa: BLE001
                st = {"status": "offline", "detail": str(e)[:160]}
        self._status_cache = (now, st)
        return st

    @staticmethod
    def open_pages(pages: list) -> list[str]:
        """Open here the web pages the other Jarvis's answer opened (http / https only, at most 5)."""
        import webbrowser

        from .browser import hand_over

        opened = []
        for p in pages[:5]:
            url = str((p or {}).get("url", "")).strip() if isinstance(p, dict) else ""
            u = urlparse(url)
            if u.scheme not in ("http", "https") or not u.netloc:
                log.warning("Remote Jarvis sent a page that isn't a web address; not opened")
                continue
            if not hand_over(url):            # (asked in turn by another device: it goes on to that one)
                webbrowser.open(url)
            opened.append(url)
        return opened

    def ask(self, text: str, on_text=None) -> str:
        """Ask the other Jarvis (its remote conversation) and return its reply."""
        t0 = time.time()
        try:
            # open_here: web pages the answer opens come back to open on this PC, not on the other one
            j = self._call("POST", "/v1/ask", {"text": text, "voice": False, "open_here": True}, timeout=self.timeout)
        except (httpx.ConnectError, httpx.TimeoutException) as e:
            self._status_cache = None
            raise RuntimeError(f"can't reach the other Jarvis at {self.host} ({type(e).__name__})") from None
        reply = str(j.get("reply") or "").strip()
        if not reply:
            raise RuntimeError("the other Jarvis sent no answer")
        self.open_pages(j.get("open") or [])
        self.last_turn = {"seconds": round(time.time() - t0, 1), "backend": j.get("backend")}
        log.info("Remote Jarvis turn: %.1fs (its %s)", time.time() - t0, j.get("backend"))
        if on_text:
            on_text(reply)
        return reply
