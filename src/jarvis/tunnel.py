"""Keeps an SSH port-forward open to the model server (e.g. Ollama on the AI box).

Equivalent to:  ssh -N -L 127.0.0.1:<local_port>:127.0.0.1:<remote_port> <ssh_host>
The ssh host alias (user, ProxyJump, key) comes from ~/.ssh/config.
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
            log.info("Port %d already open; reusing existing tunnel.", self.local_port)
            return True
        self._spawn()
        self._thread = threading.Thread(target=self._supervise, daemon=True, name="ssh-tunnel")
        self._thread.start()
        deadline = time.time() + wait
        while time.time() < deadline:
            if port_open(self.local_port):
                log.info("SSH tunnel to %s up on 127.0.0.1:%d", self.ssh_host, self.local_port)
                return True
            if self.proc and self.proc.poll() is not None:
                break
            time.sleep(0.25)
        return port_open(self.local_port)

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
