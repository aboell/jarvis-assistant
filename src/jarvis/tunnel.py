"""Keeps an SSH port-forward open to the model server (e.g. Ollama on the AI box).

Equivalent to:  ssh -N -L 127.0.0.1:<local_port>:127.0.0.1:<remote_port> <ssh_host>
The ssh host alias (user, ProxyJump, key) comes from ~/.ssh/config.

LinkWatch checks the way to the model server every 30 s and mends what it can: the tunnel, and (with
[llm.vpn]) a VPN that has dropped.
"""

from __future__ import annotations

import logging
import shutil
import socket
import subprocess
import threading
import time

log = logging.getLogger(__name__)


def port_open(port: int, host: str = "127.0.0.1", timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


class SSHTunnel:
    def __init__(self, ssh_host: str, local_port: int, remote_port: int, remote_host: str = "127.0.0.1"):
        self.ssh_host = ssh_host
        self.local_port = local_port
        self.remote = f"{remote_host}:{remote_port}"
        self.proc: subprocess.Popen | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.external = False  # True if someone else already provides the port

    def _cmd(self) -> list[str]:
        ssh = shutil.which("ssh") or "ssh"
        return [ssh, "-N", "-T",
                "-o", "BatchMode=yes",
                "-o", "ExitOnForwardFailure=yes",
                "-o", "ServerAliveInterval=15",
                "-o", "ServerAliveCountMax=3",
                "-o", "ConnectTimeout=15",
                "-L", f"127.0.0.1:{self.local_port}:{self.remote}",
                self.ssh_host]

    def _spawn(self) -> None:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.proc = subprocess.Popen(self._cmd(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.PIPE, creationflags=flags)

    def start(self, wait: float = 20.0) -> bool:
        """Open the tunnel; returns True once the local port accepts connections."""
        if port_open(self.local_port):
            self.external = True
            log.warning("Port %d already open; reusing that tunnel (Jarvis opens its own if it closes).",
                        self.local_port)
            return True
        self._spawn()
        self._watch_ssh()
        deadline = time.time() + wait
        while time.time() < deadline:
            if port_open(self.local_port):
                log.info("SSH tunnel to %s up on 127.0.0.1:%d", self.ssh_host, self.local_port)
                return True
            if self.proc and self.proc.poll() is not None:
                break
            time.sleep(0.25)
        return port_open(self.local_port)

    def _watch_ssh(self) -> None:
        self._thread = threading.Thread(target=self._supervise, daemon=True, name="ssh-tunnel")
        self._thread.start()

    def take_over(self) -> bool:
        """The tunnel someone else had open (reused at start) has closed: run Jarvis's own, watched one."""
        if not self.external or self._stop.is_set() or port_open(self.local_port):
            return False
        log.warning("The tunnel on port %d that Jarvis was reusing has closed; opening its own to %s",
                    self.local_port, self.ssh_host)
        self.external = False
        self._spawn()
        self._watch_ssh()
        return True

    def kick(self) -> bool:
        """ssh is running but nothing answers through it: end it so _supervise connects afresh."""
        if self.external or self.proc is None or self.proc.poll() is not None:
            return False
        log.warning("Nothing answers through the SSH tunnel to %s; reconnecting it", self.ssh_host)
        self.proc.terminate()
        return True

    def _supervise(self) -> None:
        backoff = 2.0
        while not self._stop.is_set():
            proc = self.proc
            if proc is None:
                return
            proc.wait()
            if self._stop.is_set():
                return
            err = (proc.stderr.read() or b"").decode(errors="replace").strip() if proc.stderr else ""
            log.warning("SSH tunnel exited (%s); restarting in %.0fs. %s", proc.returncode, backoff, err[-300:])
            if self._stop.wait(backoff):
                return
            backoff = min(backoff * 2, 60)
            self._spawn()
            # reset backoff once it has stayed up for a while
            t0 = time.time()
            while not self._stop.is_set() and self.proc.poll() is None and time.time() - t0 < 60:
                time.sleep(1)
            if self.proc.poll() is None:
                backoff = 2.0

    def stop(self) -> None:
        self._stop.set()
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def reachable(target: str, default_port: int = 22, timeout: float = 3.0) -> bool:
    """Whether a TCP connection to "host" or "host:port" opens."""
    host, _, port = target.rpartition(":") if target.count(":") == 1 else (target, "", "")
    return port_open(int(port) if port else default_port, host or target, timeout)


VPN_ADAPTER_HINTS = ("wireguard", "wintun", "tailscale", "zerotier", "utun", "tun", "tap", "wg", "vpn")


def network_fingerprint(ignore: tuple[str, ...] = ()) -> frozenset:
    """The computer's own network addresses (adapters that are up; not loopback, link-local or VPN adapters).
    It changes when a laptop moves to another network, which is when a VPN set up by host name may be stuck
    on the address it looked up on the old one."""
    try:
        import psutil

        stats, addrs = psutil.net_if_stats(), psutil.net_if_addrs()
    except Exception:  # noqa: BLE001
        return frozenset()
    skip = tuple(h.lower() for h in (*VPN_ADAPTER_HINTS, *ignore) if h)
    out = set()
    for name, lst in addrs.items():
        st = stats.get(name)
        if st is None or not st.isup or any(h in name.lower() for h in skip):
            continue
        for a in lst:
            if a.family == socket.AF_INET and not a.address.startswith(("127.", "169.254.")):
                out.add((name, a.address))
    return frozenset(out)


class LinkWatch:
    """Watches the way to the model server and mends the link that broke ([llm.tunnel], [llm.vpn]).

    Every `interval` seconds: does the model server answer? If not, which link is down?
      * the SSH tunnel Jarvis was reusing has closed  -> open Jarvis's own (SSHTunnel.take_over)
      * the VPN check host doesn't answer, the internet does, `fail_checks` times running
                                                      -> run [llm.vpn] restart_command (a few times an hour)
      * no internet                                    -> wait
      * the path is fine but nothing answers through ssh -> reconnect ssh (at most every 5 minutes)
      * otherwise the server itself is down            -> say so (`note`, shown in the HUD)

    After a network change (a laptop moving between networks) or waking from sleep it looks closely for
    SETTLE_S: a check every SETTLE_INTERVAL seconds, and the VPN restarted on the first failed check rather
    than after `fail_checks`, once per change even past the hourly limit. A WireGuard tunnel set up by host
    name keeps the address it looked up (an inside one at home, the public one elsewhere) and just goes
    quiet on the other network; restarting it looks the name up again.
    """

    KICK_EVERY = 300.0
    SETTLE_S = 300.0
    SETTLE_INTERVAL = 10.0

    def __init__(self, base_url: str, tunnel: SSHTunnel | None = None, vpn: dict | None = None,
                 interval: float = 30.0):
        vpn = vpn or {}
        self.models_url = base_url.rstrip("/") + "/models"
        self.tunnel = tunnel
        self.check_host = str(vpn.get("check_host") or "")
        self.check_port = int(vpn.get("check_port", 22))
        self.internet = str(vpn.get("internet_check") or "1.1.1.1:443")
        self.restart = vpn.get("restart_command") or None        # a command line, or a list of arguments
        self.fail_checks = max(1, int(vpn.get("fail_checks", 3)))
        self.max_per_hour = max(0, int(vpn.get("max_restarts_per_hour", 3)))
        self.interval = max(5.0, float(vpn.get("interval_s", interval)))
        self.watch_network = bool(vpn.get("watch_network", True))
        adapter = vpn.get("adapter") or ()
        self.ignore_adapters = (adapter,) if isinstance(adapter, str) else tuple(str(a) for a in adapter)
        self.net: frozenset | None = None   # the network addresses last seen
        self.last_check = 0.0
        self.settle_until = 0.0
        self.change_restart = False         # one restart owed to a network change, outside the hourly limit
        self.note = ""                  # what's wrong right now, for the HUD ("" = nothing)
        self.state = "ok"
        self.vpn_fails = self.ai_fails = 0
        self.restarts: list[float] = []
        self.last_kick = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # the probes (tests replace these)
    def _server_ok(self) -> bool:
        import httpx

        try:
            return httpx.get(self.models_url, timeout=5).status_code == 200
        except Exception:
            return False

    def _reach(self, target: str, default_port: int) -> bool:
        return reachable(target, default_port)

    def _network(self) -> frozenset:
        return network_fingerprint(self.ignore_adapters)

    def _run(self, cmd) -> tuple[int, str]:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        r = subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True, text=True, timeout=90,
                           stdin=subprocess.DEVNULL, creationflags=flags)
        return r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()

    def _set(self, state: str, note: str) -> str:
        if (state, note) != (self.state, self.note):
            if state == "ok":
                log.warning("AI link: working again")
            else:
                log.warning("AI link: %s", note)
        self.state, self.note = state, note
        return state

    def check(self) -> str:
        """One round; returns the state (ok, tunnel, internet, vpn_down, vpn_restart, kick, server_down)."""
        now = time.time()
        self._watch_network(now)
        if self._server_ok():
            self.vpn_fails = self.ai_fails = 0
            return self._set("ok", "")
        self.ai_fails += 1
        if self.tunnel is not None and self.tunnel.take_over():
            return self._set("tunnel", "Reopening the SSH tunnel")
        if self.check_host:
            if self._reach(self.check_host, self.check_port):
                self.vpn_fails = 0
            elif not self._reach(self.internet, 443):
                self.vpn_fails = 0
                return self._set("internet", "No internet connection")
            else:
                self.vpn_fails += 1
                # just moved networks: the first restart without waiting; after it, give it time to come up
                need = 1 if self.change_restart and self.settling(now) else self.fail_checks
                if self.vpn_fails < need:
                    return self._set("vpn_down", f"VPN not answering ({self.vpn_fails} of {need} checks)")
                return self._restart_vpn(now)
        if (self.tunnel is not None and self.ai_fails >= self.fail_checks
                and now - self.last_kick >= self.KICK_EVERY and self.tunnel.kick()):
            self.last_kick = now
            return self._set("kick", "Reconnecting the SSH tunnel")
        return self._set("server_down", "The AI server isn't answering")

    def settling(self, now: float | None = None) -> bool:
        """Just after a network change or a wake from sleep."""
        return (now or time.time()) < self.settle_until

    def _watch_network(self, now: float) -> None:
        """Notice a move to another network (the computer's addresses changed) or a wake from sleep (a long
        gap between checks), and look closely for a while."""
        gap = now - self.last_check if self.last_check else 0.0
        self.last_check = now
        if not self.watch_network:
            return
        fp = self._network()
        if self.net is None:
            self.net = fp
            return
        woke = gap > max(120.0, 3 * self.interval)
        moved = fp != self.net
        self.net = fp
        if not (moved or woke):
            return
        if moved and not woke and self.restarts and now - self.restarts[-1] < 90:
            return                              # our own VPN restart took its adapter down and up again
        log.warning("AI link: %s; checking the VPN every %g s for %g minutes", "woke from sleep" if woke
                    else "the network changed", self.SETTLE_INTERVAL, self.SETTLE_S / 60)
        self.settle_until = now + self.SETTLE_S
        self.change_restart = True
        self.vpn_fails = 0

    def _restart_vpn(self, now: float) -> str:
        self.vpn_fails = 0                      # the next try waits another fail_checks rounds
        if not self.restart:
            return self._set("vpn_down", "VPN is down (no [llm.vpn] restart_command to fix it)")
        self.restarts = [t for t in self.restarts if now - t < 3600]
        if self.change_restart and self.settling(now):
            self.change_restart = False         # the network changed: this one doesn't count against the hour
        elif len(self.restarts) >= self.max_per_hour:
            return self._set("vpn_down", f"VPN is down; already restarted it {len(self.restarts)} times this hour")
        self.restarts.append(now)
        self._set("vpn_restart", "The network changed and the VPN stopped answering; restarting it"
                  if self.settling(now) else "VPN is down; restarting it")
        try:
            rc, out = self._run(self.restart)
        except Exception as e:  # noqa: BLE001
            rc, out = -1, str(e)
        if rc == 0:
            log.warning("AI link: VPN restart command ran")
        else:
            log.warning("AI link: VPN restart command failed (%s): %s", rc, out[-300:])
            self.note = "VPN is down; its restart command failed"
        return self.state

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, daemon=True, name="ai-link-watch")
            self._thread.start()

    def _loop(self) -> None:
        while not self._stop.wait(self.SETTLE_INTERVAL if self.settling() else self.interval):
            try:
                self.check()
            except Exception:  # noqa: BLE001
                log.exception("AI link check failed")

    def stop(self) -> None:
        self._stop.set()


WATCH: LinkWatch | None = None          # the running watch (cli.start_tunnel), for the HUD's backend list
