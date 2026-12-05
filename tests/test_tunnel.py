"""tunnel.LinkWatch and SSHTunnel.take_over / kick, with every probe faked (no network, no VPN, no ssh)."""
import threading

from jarvis import tunnel


class FakeProc:
    def __init__(self):
        self.done = threading.Event()
        self.returncode = None
        self.stderr = None

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        self.done.wait(timeout)
        return self.returncode

    def terminate(self):
        self.returncode = 1
        self.done.set()

    kill = terminate


class FakeTunnel(tunnel.SSHTunnel):
    def __init__(self):
        super().__init__("box", 11435, 11434)
        self.spawned = 0

    def _spawn(self):
        self.spawned += 1
        self.proc = FakeProc()


def make_watch(monkeypatch, *, server=False, vpn_up=True, internet=True, vpn=None, tun=None):
    w = tunnel.LinkWatch("http://127.0.0.1:11435/v1", tun, vpn if vpn is not None else
                         {"check_host": "jump.vpn.example", "restart_command": ["restart-vpn"]})
    w.probe = {"server": server, "vpn": vpn_up, "internet": internet, "net": frozenset({("Wi-Fi", "192.168.1.20")})}
    w._network = lambda: w.probe["net"]
    w.ran = []
    w._server_ok = lambda: w.probe["server"]
    w._reach = lambda target, port: w.probe["vpn" if target.startswith("jump") else "internet"]

    def run(cmd):
        w.ran.append(cmd)
        return 0, ""
    w._run = run
    return w


def test_all_well(monkeypatch):
    w = make_watch(monkeypatch, server=True)
    assert w.check() == "ok" and w.note == "" and w.ran == []


def test_vpn_restarted_after_three_failed_checks_and_limited_per_hour(monkeypatch):
    w = make_watch(monkeypatch, vpn_up=False)
    assert [w.check() for _ in range(3)] == ["vpn_down", "vpn_down", "vpn_restart"]
    assert w.ran == [["restart-vpn"]] and "restarting" in w.note
    for _ in range(9):                         # three more tries in the hour at most
        w.check()
    assert len(w.ran) == 3
    assert "3 times this hour" in w.note
    w.restarts = [t - 3601 for t in w.restarts]   # an hour later it may try again
    for _ in range(3):
        w.check()
    assert len(w.ran) == 4
    w.probe.update(server=True, vpn=True)
    assert w.check() == "ok" and w.note == ""


def test_no_restart_without_internet_or_command(monkeypatch):
    w = make_watch(monkeypatch, vpn_up=False, internet=False)
    for _ in range(5):
        assert w.check() == "internet"
    assert w.ran == [] and w.note == "No internet connection"
    w = make_watch(monkeypatch, vpn_up=False, vpn={"check_host": "jump.vpn.example"})
    for _ in range(3):
        w.check()
    assert w.state == "vpn_down" and "no [llm.vpn] restart_command" in w.note


def test_failed_restart_command_is_reported(monkeypatch):
    w = make_watch(monkeypatch, vpn_up=False)
    w._run = lambda cmd: (1, "Access is denied.")
    for _ in range(3):
        w.check()
    assert w.note == "VPN is down; its restart command failed"


def test_vpn_up_but_server_down_is_not_a_vpn_problem(monkeypatch):
    w = make_watch(monkeypatch)
    for _ in range(5):
        assert w.check() == "server_down"
    assert w.ran == [] and w.note == "The AI server isn't answering"


def test_reused_tunnel_that_closed_is_replaced(monkeypatch):
    """The case of 2026-12-04: the port was open at start (reused), the AI server rebooted, the tunnel went."""
    monkeypatch.setattr(tunnel, "port_open", lambda *a, **k: True)
    tun = FakeTunnel()
    assert tun.start() is True and tun.external and tun.spawned == 0
    monkeypatch.setattr(tunnel, "port_open", lambda *a, **k: False)
    w = make_watch(monkeypatch, tun=tun, vpn={})
    assert w.check() == "tunnel" and tun.spawned == 1 and not tun.external
    assert tun._thread is not None and tun._thread.is_alive()       # watched (restarted) from now on
    assert w.check() == "server_down"                                 # not taken over twice
    tun.stop()


def test_stuck_ssh_is_reconnected_at_most_every_five_minutes(monkeypatch):
    tun = FakeTunnel()
    tun._spawn()
    w = make_watch(monkeypatch, tun=tun, vpn={})
    assert [w.check() for _ in range(3)] == ["server_down", "server_down", "kick"]
    assert tun.proc.poll() == 1                 # ended; its supervisor would start a fresh one
    tun._spawn()
    for _ in range(5):
        assert w.check() == "server_down"
    w.last_kick -= 301
    assert w.check() == "kick"


def test_reachable_parses_host_and_port(monkeypatch):
    seen = []
    monkeypatch.setattr(tunnel, "port_open", lambda port, host, timeout: seen.append((host, port)) or True)
    tunnel.reachable("jump.vpn.example")
    tunnel.reachable("1.1.1.1:443", 22)
    assert seen == [("jump.vpn.example", 22), ("1.1.1.1", 443)]


def test_watch_only_starts_for_a_tunnel_or_vpn(monkeypatch):
    from types import SimpleNamespace

    from jarvis import cli

    monkeypatch.setattr(tunnel, "WATCH", None)
    monkeypatch.setattr(cli, "_tunnel", None)
    started = []
    monkeypatch.setattr(tunnel.LinkWatch, "start", lambda self: started.append(self))
    cli.start_watch(SimpleNamespace(llm=SimpleNamespace(base_url="http://localhost:1234/v1", vpn={})))
    assert tunnel.WATCH is None
    cli.start_watch(SimpleNamespace(llm=SimpleNamespace(base_url="http://10.0.0.5:11434/v1",
                                                        vpn={"check_host": "jump.vpn.example"})))
    assert tunnel.WATCH is not None and started == [tunnel.WATCH]


def test_moving_networks_restarts_the_vpn_at_once(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(tunnel.time, "time", lambda: clock[0])
    w = make_watch(monkeypatch, server=True)
    assert w.check() == "ok" and not w.settling()
    clock[0] += 30
    w.probe.update(net=frozenset({("Wi-Fi", "10.0.0.5")}), server=False, vpn=False)   # another network
    assert w.check() == "vpn_restart" and w.ran == [["restart-vpn"]]                 # no 3-check wait
    assert w.settling() and "network changed" in w.note
    clock[0] += 10
    w.probe["net"] = frozenset({("Wi-Fi", "10.0.0.5"), ("MyTunnel", "10.9.0.2")})    # our restart: not a move
    assert w.check() == "vpn_down" and w.ran == [["restart-vpn"]]                    # given time to come up
    w.restarts = [clock[0] - 100] * 3                                                 # hourly limit used up...
    clock[0] += 30
    w.probe["net"] = frozenset({("Wi-Fi", "192.168.1.20")})                          # ...back home: still one
    n = len(w.ran)
    w.check()
    assert len(w.ran) == n + 1
    w.probe.update(server=True, vpn=True)
    clock[0] += 10
    assert w.check() == "ok"
    clock[0] += 400
    assert not w.settling()


def test_waking_from_sleep_checks_closely(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(tunnel.time, "time", lambda: clock[0])
    w = make_watch(monkeypatch, server=True)
    w.check()
    clock[0] += 3600                                                                  # asleep an hour
    w.probe.update(server=False, vpn=False)
    assert w.check() == "vpn_restart" and len(w.ran) == 1


def test_no_network_watch_when_turned_off(monkeypatch):
    w = make_watch(monkeypatch, vpn_up=False, vpn={"check_host": "jump.vpn.example", "restart_command": ["restart-vpn"],
                                     "watch_network": False})
    w.check()
    w.probe["net"] = frozenset({("Wi-Fi", "10.0.0.5")})
    assert w.check() == "vpn_down" and not w.settling() and w.ran == []


def test_network_fingerprint_skips_vpn_and_loopback(monkeypatch):
    import socket
    from types import SimpleNamespace as NS

    import psutil
    addr = lambda ip: NS(family=socket.AF_INET, address=ip)          # noqa: E731
    monkeypatch.setattr(psutil, "net_if_addrs", lambda: {
        "Wi-Fi": [addr("192.168.1.20")], "Loopback": [addr("127.0.0.1")], "WireGuard Tunnel": [addr("10.9.0.2")],
        "MyTunnel": [addr("10.9.0.3")], "Ethernet": [addr("169.254.3.3")], "Down": [addr("10.1.1.1")]})
    monkeypatch.setattr(psutil, "net_if_stats", lambda: {n: NS(isup=n != "Down") for n in
                                                         ("Wi-Fi", "Loopback", "WireGuard Tunnel", "MyTunnel",
                                                          "Ethernet", "Down")})
    assert tunnel.network_fingerprint(("MyTunnel",)) == {("Wi-Fi", "192.168.1.20")}
