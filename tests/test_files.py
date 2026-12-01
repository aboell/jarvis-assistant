import os
import threading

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
    monkeypatch.setattr(files.os, "startfile", opened.append, raising=False)
    monkeypatch.setattr(files.subprocess, "Popen", lambda args: shown.append(args[-1]))
    s.search_files(query="setup")
    assert "won't run it" in s.open_file(number=1) and opened == [] and shown[-1].endswith("setup.exe")
    s.search_files(query="donation")
    assert s.open_file(number=1) == "Opened Donation Letter.docx." and len(opened) == 1
    outside = tmp_path / "secret.txt"
    outside.write_text("x")
    assert "isn't in the folders" in s.open_file(path=str(outside))
    assert s.open_file(path=str(root / "Letters" / "Donation Letter.docx"), action="show").startswith("Showing")


def test_location_prefix(tmp_path):
    (tmp_path / "Git").mkdir()
    assert files._location_prefix("G drive", []) == "G:\\"
    assert files._location_prefix("g", []) == "G:\\"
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
    monkeypatch.setattr(files.os, "startfile", opened.append, raising=False)
    out = s.open_file(path=str(root / "Letters"))
    assert shown[-1] == str(root / "Letters") and not opened and "screen" in out
    s.open_file(path=str(root / "Letters"), action="explorer")
    assert opened == [str(root / "Letters")]                # only when File Explorer is asked for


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
