import os
import sys
import threading

import pytest

from jarvis.tools import files
from jarvis.web import fs


def make_search(tmp_path):
    root = tmp_path / "root"
    (root / "Projects" / "jarvis").mkdir(parents=True)
    (root / "Projects" / "jarvis" / "config.toml").write_text("x")
    (root / "Letters").mkdir()
    (root / "Letters" / "Donation Letter.docx").write_text("x")
    (root / "Letters" / "setup.exe").write_text("x")
    (root / "node_modules").mkdir()
    (root / "node_modules" / "donation.js").write_text("x")
    fs.set_allowed([str(root)])
    idx = files.NameIndex(str(tmp_path / "idx.db"))
    idx.build(str(root))
    s = files.FileSearch([str(root)], str(tmp_path / "idx.db"), start=False)
    s.ws = type("NoWS", (), {"search": lambda self, *a: []})()
    s.ready.set()
    return s, root


def test_name_index_search_and_skips(tmp_path):
    s, root = make_search(tmp_path)
    out = s.search_files(query="donation letter")
    assert "1. Donation Letter.docx" in out
    assert "donation.js" not in out                        # node_modules skipped
    assert "config.toml" in s.search_files(query="jarvis config")   # words across folder + name
    assert "No files found" in s.search_files(query="nothing-like-this")


def test_open_file_rules(tmp_path, monkeypatch):
    s, root = make_search(tmp_path)
    opened, shown = [], []
    monkeypatch.setattr(files.osx, "open_path", opened.append)
    monkeypatch.setattr(files.osx, "reveal", shown.append)
    s.search_files(query="setup")
    assert "won't run it" in s.open_file(number=1) and opened == [] and shown[-1].endswith("setup.exe")
    s.search_files(query="donation")
    assert s.open_file(number=1) == "Opened Donation Letter.docx." and len(opened) == 1
    outside = tmp_path / "secret.txt"
    outside.write_text("x")
    assert "isn't in the folders" in s.open_file(path=str(outside))
    assert s.open_file(path=str(root / "Letters" / "Donation Letter.docx"), action="show").startswith("Showing")


@pytest.mark.skipif(sys.platform != "win32", reason="drive letters are Windows")
def test_location_prefix_drives():
    assert files._location_prefix("G drive", []) == "G:\\"
    assert files._location_prefix("g", []) == "G:\\"


def test_location_prefix_mac_disks(monkeypatch):
    monkeypatch.setattr(files.osx, "WINDOWS", False)
    monkeypatch.setattr(files.os, "listdir", lambda p: ["Macintosh HD", "Photos"] if p == "/Volumes" else [])
    assert files._location_prefix("the Photos drive", []) == os.path.join("/Volumes", "Photos")
    assert files._location_prefix("Macintosh HD", []) == "/"
    assert files._location_prefix("/Users/sam/Music", []) == "/Users/sam/Music"


def test_location_prefix(tmp_path):
    (tmp_path / "Git").mkdir()
    assert files._location_prefix("Git", [str(tmp_path)]) == os.path.join(str(tmp_path), "Git")
    assert files._location_prefix("downloads", []).endswith("Downloads")
    assert files._location_prefix("nowhere-folder", [str(tmp_path)]) is None


def test_file_tools_switch_the_hud(tmp_path, monkeypatch):
    s, root = make_search(tmp_path)
    shown = []
    monkeypatch.setattr(files, "view_listeners", [shown.append])
    s.search_files(query="donation letter")
    assert shown[-1] == str(root / "Letters")              # the folder holding the results
    s.file_info(path=str(root / "Projects"))
    assert shown[-1] == str(root / "Projects")
    monkeypatch.setattr(files, "map_provider", lambda p: {"root": {"size": 2048, "children": [
        {"name": "Letters", "size": 1024}]}})
    out = s.show_file_map("")
    assert shown[-1] == "PC" and "Letters" in out
    # a request from the car app doesn't touch the desk HUD
    s.reg = type("R", (), {"remote": True})()
    n = len(shown)
    s.search_files(query="donation letter")
    s.show_file_map("")
    assert len(shown) == n


def test_open_folder_goes_to_the_hud(tmp_path, monkeypatch):
    s, root = make_search(tmp_path)
    shown, opened = [], []
    monkeypatch.setattr(files, "view_listeners", [shown.append])
    monkeypatch.setattr(files.osx, "open_path", opened.append)
    out = s.open_file(path=str(root / "Letters"))
    assert shown[-1] == str(root / "Letters") and not opened and "screen" in out
    s.open_file(path=str(root / "Letters"), action="explorer")
    assert opened == [str(root / "Letters")]                # only when File Explorer is asked for


def test_mac_app_bundle_is_shown_not_opened(tmp_path, monkeypatch):
    s, root = make_search(tmp_path)
    (root / "Letters" / "Tool.app" / "Contents").mkdir(parents=True)   # a Mac app is a folder
    opened, shown = [], []
    monkeypatch.setattr(files.osx, "open_path", opened.append)
    monkeypatch.setattr(files.osx, "reveal", shown.append)
    for action in ("open", "explorer"):
        out = s.open_file(path=str(root / "Letters" / "Tool.app"), action=action)
        assert not opened and shown[-1].endswith("Tool.app")
    assert "won't run it" in s.open_file(path=str(root / "Letters" / "Tool.app"))


def test_spotlight_query_and_filter(tmp_path, monkeypatch):
    from datetime import datetime

    q = files.SpotlightSearch.query(["budget", "2026"], [".xlsx"], datetime(2026, 1, 2, 3, 4, 5), False, False)
    assert 'kMDItemFSName == "*budget*"cd || kMDItemFSName == "*2026*"cd' in q
    assert 'kMDItemFSName == "*.xlsx"c' in q and "kMDItemFSContentChangeDate >= $time.iso(2026-01-" in q
    assert 'kMDItemTextContent == "*rent*"cd' in files.SpotlightSearch.query(["rent"], [], None, False, True)
    assert 'public.folder' in files.SpotlightSearch.query([], [], None, True, False)
    (tmp_path / "Work").mkdir()
    hit = tmp_path / "Work" / "Budget 2026.xlsx"
    hit.write_text("x")
    other = tmp_path / "Budget.xlsx"          # "2026" isn't in its path
    other.write_text("x")
    lib = tmp_path / "Library" / "Budget 2026.xlsx"
    lib.parent.mkdir()
    lib.write_text("x")
    ran = []

    def fake_run(cmd, **kw):
        ran.append(cmd)
        return type("R", (), {"stdout": "\n".join(str(p).replace("\\", "/") for p in (hit, other, lib))})()

    monkeypatch.setattr(files.subprocess, "run", fake_run)
    out = files.SpotlightSearch().search([str(tmp_path)], ["budget", "2026"], [], None, False, False, 10)
    assert [os.path.basename(h["path"]) for h in out] == ["Budget 2026.xlsx"]
    assert "/Library/" not in out[0]["path"] and ran[0][:3] == ["mdfind", "-onlyin", str(tmp_path)]


def test_file_explorer_only_when_asked_for():
    from jarvis.tools import ToolRegistry
    ran = []
    reg = ToolRegistry()
    reg.add("open_app", "", {"type": "object", "properties": {}}, lambda name: ran.append(name) or "Opened.")
    reg.turn_text = "Open my downloads folder."
    assert "NOT DONE" in reg.run("open_app", {"name": "file explorer"}) and not ran
    reg.turn_actions, reg.turn_text = [], "Open File Explorer."
    reg.run("open_app", {"name": "file explorer"})
    assert ran == ["file explorer"]


def test_name_finder_exact_names_first_then_close_spellings(tmp_path):
    root = tmp_path / "root"
    (root / "Taxes").mkdir(parents=True)
    for n in ["Invoice 2025.pdf", "invoice-old.pdf", "My Invoice.txt", "Budget.xlsx", "photos-2024.zip", "notes.txt"]:
        (root / "Taxes" / n).write_text("x")
    (root / "Invoices").mkdir()
    fs.set_allowed([str(root)])
    db = str(tmp_path / "idx.db")
    files.NameIndex(db).build(str(root))
    f = files.NameFinder(db)

    out = f.find("invoice")
    names = [i["name"] for i in out["items"]]
    assert set(names[:3]) == {"Invoice 2025.pdf", "invoice-old.pdf", "Invoices"}   # names starting with it
    assert names[3] == "My Invoice.txt" and len(names) == 4 and out["close"] == 0
    folder = next(i for i in out["items"] if i["name"] == "Invoices")
    assert folder["dir"] and folder["size"] is None

    assert [i["name"] for i in f.find("invoice 2025")["items"]] == ["Invoice 2025.pdf"]   # every word in the name

    typo = f.find("invocie")                              # swapped letters: close spellings
    assert typo["found"] == 0 and typo["close"] >= 3
    assert "Invoice 2025.pdf" in [i["name"] for i in typo["items"]] and all(i["close"] for i in typo["items"])
    assert [i["name"] for i in f.find("budgte")["items"]] == ["Budget.xlsx"]
    assert [i["name"] for i in f.find("phto")["items"]] == ["photos-2024.zip"]
    assert f.find("zzqxw")["items"] == [] and f.find("x")["items"] == []

    fs.set_allowed([str(root / "Taxes")])                 # only what's still allowed
    assert "Invoices" not in [i["name"] for i in f.find("invoice")["items"]]

    empty = str(tmp_path / "empty.db")
    files.NameIndex(empty)
    assert files.NameFinder(empty).find("invoice")["building"] is True


def test_close_spelling_rules():
    assert files._osa("invocie", "invoice", 2) == 1      # a swap is one typo
    assert files._closeness(["recipt"], "receipt.pdf") == 1
    assert files._closeness(["cat"], "car.txt") is None   # short words must match exactly
    assert files._closeness(["xudget"], "budget.xlsx") is None   # the first letter must match
