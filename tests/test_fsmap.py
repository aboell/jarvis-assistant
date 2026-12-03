import os

from jarvis.tools.files import NameIndex
from jarvis.web.fsmap import PC, FsMap


def _tree(tmp_path):
    root = tmp_path / "root"
    (root / "big").mkdir(parents=True)
    (root / "big" / "deep").mkdir()
    (root / "small").mkdir()
    (root / "big" / "a.bin").write_bytes(b"x" * 5000)
    (root / "big" / "deep" / "b.bin").write_bytes(b"x" * 3000)
    (root / "small" / "c.txt").write_bytes(b"x" * 100)
    (root / "top.txt").write_bytes(b"x" * 10)
    return str(root)


def test_sizes_are_summed_from_the_index(tmp_path):
    root = _tree(tmp_path)
    db = str(tmp_path / "idx.db")
    NameIndex(db).build(root)
    m = FsMap(db, [root])
    m.refresh()

    r = m.tree(root)["root"]
    assert r["size"] == 8110 and r["files"] == 4 and r["dirs"] == 3
    kids = {c["name"]: c for c in r["children"]}
    assert kids["big"]["size"] == 8000 and kids["small"]["size"] == 100
    assert kids["top.txt"]["file"] and kids["top.txt"]["path"] == os.path.join(root, "top.txt")
    assert r["children"][0]["name"] == "big"                     # largest first

    sub = m.tree(os.path.join(root, "big"))["root"]               # any folder, instantly
    assert sub["size"] == 8000
    assert m.tree(os.path.join(root, "nope")) is None             # unknown: fall back to a disk scan

    pc = m.tree(PC)["root"]                                       # whole-PC overview
    from jarvis import platforms as osx

    assert pc["name"] == f"This {osx.COMPUTER}"
    drive = pc["children"][0]
    assert drive["size"] >= 8110                                  # includes the rest of the drive
    assert any(c.get("name") == root for c in drive["children"])


def test_collapsed_beyond_depth(tmp_path):
    root = _tree(tmp_path)
    db = str(tmp_path / "idx.db")
    NameIndex(db).build(root)
    m = FsMap(db, [root])
    m.refresh()
    r = m.tree(root, keep_depth=1)["root"]
    big = next(c for c in r["children"] if c["name"] == "big")
    assert big["collapsed"] and big["children"] == []


def test_pc_view_waits_until_summed(tmp_path):
    root = _tree(tmp_path)
    db = str(tmp_path / "idx.db")
    NameIndex(db).build(root)
    m = FsMap(db, [root])
    assert m.tree(PC) is None          # not summed yet: "not ready", never an empty PC
    m.refresh()
    assert m.tree(PC)["root"]["size"] > 0
