"""+ ADD DEVICES: what was found becomes [[home.devices]] entries; nothing on the network is touched here."""

import tomllib

import pytest

from jarvis import config_editor as ce
from jarvis import home_scan as hs


def item(host, kind, name="", model="", label=""):
    return hs._item(host, kind, name, model, "test", label)


def test_merge_offers_a_google_tv_once_and_marks_what_is_added():
    found = [item("192.168.1.21", "cast", "Living Room TV", "Chromecast"), item("192.168.1.21", "androidtv"),
             item("192.168.1.8", "cast", "Kitchen speaker"), item("192.168.1.30", None, label="Sonos speaker"),
             item("192.168.1.49", "roku", "Garage TV")]
    out = hs._merge(found, configured=[{"name": "Garage TV", "kind": "roku", "host": "192.168.1.49"}])
    tv = [x for x in out if x["host"] == "192.168.1.21"]
    assert len(tv) == 1 and tv[0]["kind"] == "androidtv" and tv[0]["name"] == "Living Room TV"
    assert next(x for x in out if x["host"] == "192.168.1.49")["configured"] is True
    assert out[-1]["label"] == "Sonos speaker" and out[-1]["supported"] is False     # not addable: listed last
    assert [x["kind"] for x in out if x["supported"] and not x["configured"]] == ["androidtv", "cast"]


@pytest.fixture()
def cfg(tmp_path, monkeypatch):
    target = tmp_path / "config.toml"
    target.write_text('[home]\n# my house\n[[home.devices]]\nname = "Garage TV"\nkind = "roku"\nhost = "192.168.1.49"\n',
                      encoding="utf-8")
    monkeypatch.setattr(ce, "DEFAULT_CONFIG", target)
    monkeypatch.setattr(ce, "BACKUPS", tmp_path / "backups")
    monkeypatch.setattr(ce, "load_config", lambda path: None)
    return target


def test_add_appends_skips_duplicates_and_keeps_names_unique(cfg):
    res = hs.add([{"name": "Kitchen speaker", "kind": "cast", "host": "192.168.1.8"},
                  {"name": "Garage TV", "kind": "roku", "host": "192.168.1.49"},           # already there
                  {"name": "garage tv", "kind": "androidtv", "host": "192.168.1.50"}])      # same name, new device
    assert res["added"] == ["Kitchen speaker", "garage tv 2"] and res["skipped"] == ["192.168.1.49"]
    text = cfg.read_text(encoding="utf-8")
    devs = tomllib.loads(text)["home"]["devices"]
    assert [d["host"] for d in devs] == ["192.168.1.49", "192.168.1.8", "192.168.1.50"]
    assert "# my house" in text                                                           # comments kept
    assert hs.add([{"name": "Again", "kind": "cast", "host": "192.168.1.8"}])["added"] == []


def test_add_refuses_unknown_kinds_and_public_addresses(cfg):
    with pytest.raises(ValueError):
        hs.add([{"name": "X", "kind": "toaster", "host": "192.168.1.9"}])
    with pytest.raises(ValueError):
        hs.add([{"name": "X", "kind": "cast", "host": "8.8.8.8"}])


def test_range_must_be_private_and_small():
    with pytest.raises(ValueError):
        hs.scan_range("8.8.8.0/24")
    with pytest.raises(ValueError):
        hs.scan_range("10.0.0.0/16")


def test_probe_and_range_use_the_device_ports(monkeypatch):
    open_ports = {("192.168.1.21", 6466), ("192.168.1.21", 8008), ("192.168.1.8", 8008)}
    monkeypatch.setattr(hs, "_open", lambda h, p, timeout=0.5: (h, p) in open_ports)
    monkeypatch.setattr(hs, "identify", lambda it: {**it, "name": it["name"] or f"dev {it['host'][-2:]}"})
    assert sorted(x["kind"] for x in hs.probe("192.168.1.21")) == ["androidtv", "cast"]
    got = hs.scan_range("192.168.1.0/24")
    assert sorted((x["host"], x["kind"]) for x in got) == [("192.168.1.21", "androidtv"), ("192.168.1.21", "cast"),
                                                           ("192.168.1.8", "cast")]


def test_accounts_say_what_is_set_up():
    acc = {a["key"]: a for a in hs.accounts({"lg": {"token": "x"}, "ring": {"enabled": False}, "nest": {}})}
    assert acc["lg"]["configured"] and not acc["ring"]["configured"] and not acc["nest"]["configured"]
    assert not acc["govee"]["configured"] and "API key" in acc["govee"]["how"]


def test_local_networks_skip_vpns_and_virtual_adapters(monkeypatch):
    import socket
    import types

    import psutil

    A = lambda ip, mask: types.SimpleNamespace(family=socket.AF_INET, address=ip, netmask=mask)  # noqa: E731
    addrs = {"Ethernet": [A("192.168.1.107", "255.255.255.0")], "Wi-Fi": [A("10.1.4.20", "255.255.0.0")],
             "vEthernet (WSL)": [A("172.25.128.1", "255.255.240.0")], "NordLynx": [A("10.5.0.2", "255.255.0.0")],
             "WireGuard Home": [A("100.99.98.2", "255.255.255.0")], "Down": [A("192.168.9.5", "255.255.255.0")]}
    up = types.SimpleNamespace(isup=True)
    monkeypatch.setattr(psutil, "net_if_addrs", lambda: addrs)
    monkeypatch.setattr(psutil, "net_if_stats", lambda: {**{k: up for k in addrs}, "Down": types.SimpleNamespace(isup=False)})
    assert hs.local_networks() == ["192.168.1.0/24", "10.1.4.0/24"]        # a /16 is narrowed to this PC's /24


def test_empty_scan_hint_names_public_networks():
    h = hs.empty_scan_hint({"Ethernet": "Public", "Wi-Fi": "Private"}, "Friday")
    assert "Ethernet set to Public" in h and "Wi-Fi" not in h and "when Friday started" in h and "SCAN RANGE" in h
    assert "set to Public" not in hs.empty_scan_hint({"Ethernet": "Private"})
