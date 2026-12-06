"""Instant folder-size map for the HUD, built from Jarvis's own file index.

The file index (tools/files.py, data/file_index.db) already lists every file
and folder in the allowed roots with its size. Here those rows are summed per
folder once, in memory (a few seconds for ~1M entries), so any folder's map,
and a whole-PC overview, is answered in milliseconds instead of re-walking the
disk. The sums are rebuilt whenever a root's index is rebuilt.

Folders the index skips (AppData, node_modules, .git, recycle bin, ...) aren't
listed; on a whole drive their space shows up as "system & unindexed".
"""

from __future__ import annotations

import heapq
import logging
import os
import sqlite3
import threading
import time

import psutil

from .. import platforms as osx

log = logging.getLogger(__name__)

PC = "PC"                      # path of the whole-PC overview
TOP_FILES = 16                 # largest files remembered per folder


SEP = os.sep


def _key(p: str) -> str:
    return os.path.normcase(p).rstrip("\\/") or os.sep     # "/" (a Mac's whole disk) stays "/"


class _Dir:
    __slots__ = ("name", "path", "size", "files", "dirs", "kids", "top")

    def __init__(self, name: str, path: str):
        self.name, self.path = name, path
        self.size = self.files = self.dirs = 0
        self.kids: list[_Dir] = []
        self.top: list[tuple[int, str]] = []      # min-heap of (size, file name)


class FsMap:
    def __init__(self, db_path: str, roots: list[str]):
        self.db_path = db_path
        self.roots = [os.path.abspath(r) for r in roots]
        self.trees: dict[str, dict[str, _Dir]] = {}   # root -> {folder key: _Dir}
        self.built: dict[str, float] = {}             # root -> index build time used
        self.ready = False                            # every indexed root summed at least once
        self._lock = threading.Lock()

    # ------------------------------------------------------------ building
    def start(self) -> None:
        threading.Thread(target=self._watch, daemon=True, name="fs-map").start()

    def _watch(self) -> None:
        while True:
            try:
                self.refresh()
            except Exception:
                log.exception("fs map refresh failed")
            time.sleep(60)

    def refresh(self) -> None:
        """Re-sum any root whose index was (re)built since we last looked."""
        if not os.path.exists(self.db_path):
            return
        db = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True, timeout=30)
        try:
            meta = dict(db.execute("SELECT root, built FROM meta").fetchall())
            for root in self.roots:
                b = meta.get(root)
                if b is not None and self.built.get(root) != b:
                    t0 = time.perf_counter()
                    tree = self._sum(db, root)
                    with self._lock:
                        self.trees[root], self.built[root] = tree, b
                    log.info("fs map: %s summed (%d folders) in %.1fs", root, len(tree), time.perf_counter() - t0)
            self.ready = True
        finally:
            db.close()

    @staticmethod
    def _sum(db, root: str) -> dict[str, _Dir]:
        rk = _key(root)
        dirs: dict[str, _Dir] = {rk: _Dir(os.path.basename(rk) or root, root)}

        def get(key: str, path: str) -> _Dir:
            d = dirs.get(key)
            if d is None:
                d = dirs[key] = _Dir(path.rpartition(SEP)[2], path)
            return d

        for path, size, is_dir in db.execute("SELECT path, size, is_dir FROM files WHERE root=?", (root,)):
            parent_path = path.rpartition(SEP)[0] or SEP
            pk = _key(parent_path)
            if is_dir:
                get(_key(path), path)
            else:
                p = dirs.get(pk) or get(pk, parent_path)
                size = size or 0
                p.size += size
                p.files += 1
                item = (size, path.rpartition(SEP)[2])
                if len(p.top) < TOP_FILES:
                    heapq.heappush(p.top, item)
                elif size > p.top[0][0]:
                    heapq.heapreplace(p.top, item)
        # link folders to parents, then add sizes upward, deepest first
        for k in sorted(dirs, key=lambda k: k.count(SEP), reverse=True):
            if k == rk:
                continue
            d = dirs[k]
            parent = dirs.get(_key(k.rpartition(SEP)[0] or SEP))
            if parent is None:
                continue
            parent.kids.append(d)
            parent.size += d.size
            parent.files += d.files
            parent.dirs += 1 + d.dirs
        return dirs

    # ------------------------------------------------------------ queries
    def covers(self, path: str) -> bool:
        if path == PC:
            return self.ready and bool(self.trees)
        return self._find(path) is not None

    def _find(self, path: str) -> _Dir | None:
        k = _key(os.path.abspath(path))
        with self._lock:
            for root, tree in self.trees.items():
                d = tree.get(k)
                if d is not None:
                    return d
        return None

    BUDGET = 40000      # most folders/files in one map (deep maps of huge drives stay a few MB)

    def _node(self, d: _Dir, depth: int, keep: int, top: int, budget: list | None = None) -> dict:
        from .fs import top_at

        budget = budget if budget is not None else [self.BUDGET]
        node = {"name": d.name, "path": d.path, "size": d.size, "files": d.files, "dirs": d.dirs, "children": []}
        budget[0] -= 1
        if depth >= keep or budget[0] <= 0:
            node["collapsed"] = bool(d.kids or d.top)
            return node
        items: list[tuple[int, object]] = [(k.size, k) for k in d.kids]
        items += [(s, (n, s)) for s, n in d.top]
        items.sort(key=lambda t: t[0], reverse=True)
        n = top_at(depth, top)
        shown, rest = items[:n], items[n:]
        for _, it in shown:
            if isinstance(it, _Dir):
                node["children"].append(self._node(it, depth + 1, keep, top, budget))
            else:
                n, s = it
                node["children"].append({"name": n, "path": d.path + ("" if d.path.endswith(SEP) else SEP) + n,
                                         "size": s, "file": True})
        # everything not shown (including small files not remembered individually)
        other = d.size - sum(c["size"] for c in node["children"])
        if other > 0 and (rest or d.files > len(d.top)):
            n_rest = len(rest) + max(0, d.files - len(d.top))
            node["children"].append({"name": f"{n_rest} smaller items", "path": d.path, "other": True,
                                     "size": other, "file": True})
        return node

    def folder_size(self, path: str) -> int | None:
        """A folder's size from the index, or None if it isn't indexed (yet)."""
        d = self._find(path)
        return d.size if d is not None else None

    def tree(self, path: str, keep_depth: int = 4, top: int = 16) -> dict | None:
        """Same shape as fs.scan()'s result, or None if the path isn't in the map yet."""
        t0 = time.perf_counter()
        if path == PC:
            if not self.ready or not self.trees:
                return None              # still summing after a start: the HUD shows INDEXING and retries
            root = self._pc(keep_depth, top)
            disk = None
        else:
            d = self._find(path)
            if d is None:
                return None
            root = self._node(d, 0, keep_depth, top)
            disk = _disk(d.path)
            if disk and _key(d.path) == _key(osx.volume_of(d.path)):
                _add_unindexed(root, disk["used"])
        with self._lock:
            built = min(self.built.values()) if self.built else 0
        out = {"root": root, "partial": False, "entries": root["files"] + root["dirs"], "errors": 0,
               "seconds": round(time.perf_counter() - t0, 3), "scanned_at": built, "indexed": True}
        if disk:
            out["disk"] = disk
        return out

    def _pc(self, keep: int, top: int) -> dict:
        """This PC (Mac) -> drives (disks) -> allowed folders. Drive sizes are the drive's used space."""
        with self._lock:
            roots = [r for r in self.roots if _key(r) in self.trees.get(r, {})]
            dirs = {r: self.trees[r][_key(r)] for r in roots}
        drives: dict[str, list[str]] = {}
        for r in roots:
            drives.setdefault(osx.volume_of(r), []).append(r)
        pc = {"name": f"This {osx.COMPUTER}", "path": PC, "size": 0, "files": 0, "dirs": 0, "children": []}
        share = max(2000, self.BUDGET // max(1, len(roots)))       # each mapped folder gets its share
        for drv, rs in sorted(drives.items()):
            disk = _disk(drv)
            if len(rs) == 1 and _key(rs[0]) == _key(drv):        # the whole drive is mapped
                node = self._node(dirs[rs[0]], 1, keep, top, [share])
                node["name"] = osx.volume_label(drv)
                if disk:
                    _add_unindexed(node, disk["used"])
            else:                                                 # only some folders on it
                node = {"name": osx.volume_label(drv), "path": drv, "size": 0, "files": 0, "dirs": 0, "children": []}
                for r in rs:
                    child = self._node(dirs[r], 2, keep, top, [share])
                    child["name"] = r
                    node["children"].append(child)
                for k in ("size", "files", "dirs"):
                    node[k] = sum(c[k] for c in node["children"])
                if disk and disk["used"] > node["size"]:
                    node["children"].append({"name": f"rest of {osx.volume_label(drv)} (not mapped)", "path": drv,
                                             "other": True, "file": True, "size": disk["used"] - node["size"]})
                    node["size"] = disk["used"]
                node["children"].sort(key=lambda c: c["size"], reverse=True)
            for k in ("size", "files", "dirs"):
                pc[k] += node[k]
            pc["children"].append(node)
        pc["children"].sort(key=lambda c: c["size"], reverse=True)
        return pc


def _disk(path: str) -> dict | None:
    try:
        u = psutil.disk_usage(path)
        return {"total": u.total, "used": u.used, "free": u.free}
    except OSError:
        return None


def _add_unindexed(node: dict, used: int) -> None:
    """On a whole drive, show space the index doesn't list (system files, skipped folders)."""
    gap = used - node["size"]
    if gap > used * 0.002:
        node["children"].append({"name": "system & unindexed", "path": node["path"], "other": True,
                                 "file": True, "size": gap})
        node["children"].sort(key=lambda c: c["size"], reverse=True)
        node["size"] = used
