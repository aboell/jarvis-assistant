"""Read-only folder size scanner for the filesystem view (names and sizes only).

Never opens files. Skips symlinks/junctions (avoids loops), and stops after a
time limit, marking the result as partial.
"""

from __future__ import annotations

import os
import stat
import threading
import time
from pathlib import Path

import psutil
from .. import platforms as osx
from ..persona import name as _name

_cache: dict[str, tuple[float, dict]] = {}
_lock = threading.Lock()
CACHE_SECONDS = 600

# Folders the scanner may map (set from config [filesystem].allowed). Empty = nothing.
_allowed: list[str] = []
# Inside a map, these are left out (a map of the folder itself still works). On a Mac, ~/Library: app data
# whose reading sets off macOS privacy prompts for Mail, Photos and the rest.
SKIP_INSIDE = {os.path.join(os.path.expanduser("~"), "Library")} if osx.MAC else set()


def set_allowed(paths: list[str]) -> None:
    global _allowed
    _allowed = [os.path.abspath(os.path.expandvars(os.path.expanduser(p))) for p in paths if str(p).strip()]


def _norm(p: str) -> str:
    return os.path.normcase(os.path.abspath(p)).rstrip("\\/") + os.sep


def _within(path: str, root: str) -> bool:
    return _norm(path).startswith(_norm(root))


def is_allowed(path: str) -> bool:
    """True if `path` is inside an allowed root, both as written and after
    resolving links/junctions (so a link can't point outside the allowlist)."""
    if not _allowed:
        return False
    ap = os.path.abspath(path)
    try:
        rp = os.path.realpath(path)
    except OSError:
        return False
    in_abs = any(_within(ap, r) for r in _allowed)
    in_real = any(_within(rp, os.path.realpath(r)) or _within(rp, r) for r in _allowed)
    return in_abs and in_real


def _is_link_or_junction(entry: os.DirEntry) -> bool:
    try:
        if entry.is_symlink():
            return True
        st = entry.stat(follow_symlinks=False)
        attrs = getattr(st, "st_file_attributes", 0)
        return bool(attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT) and entry.is_dir(follow_symlinks=False)
    except OSError:
        return True


MAX_DEPTH = 10      # deepest level a map may keep (the orb view shows up to 8 below where you are)


def top_at(depth: int, top: int) -> int:
    """How many items to keep per folder at a depth: all `top` for the first 4 levels (as always),
    then fewer (16 -> 4, 2, 2...) so a deep map stays small; the orb view only shows the largest few."""
    return top if depth < 4 else max(2, top >> (depth - 2))


class _Scan:
    def __init__(self, time_limit: float, keep_depth: int, top: int):
        self.deadline = time.monotonic() + time_limit
        self.keep_depth = keep_depth
        self.top = top
        self.partial = False
        self.entries = 0
        self.errors = 0

    def walk(self, path: str, name: str, depth: int) -> dict:
        node = {"name": name, "path": path, "size": 0, "files": 0, "dirs": 0, "children": []}
        kids: list[dict] = []
        try:
            it = os.scandir(path)
        except OSError:
            self.errors += 1
            node["denied"] = True
            return node
        with it:
            for e in it:
                self.entries += 1
                if self.entries % 2000 == 0 and time.monotonic() > self.deadline:
                    self.partial = True
                    break
                try:
                    if e.is_dir(follow_symlinks=False):
                        if _is_link_or_junction(e) or e.path in SKIP_INSIDE:
                            continue
                        child = self.walk(e.path, e.name, depth + 1)
                        node["size"] += child["size"]
                        node["files"] += child["files"]
                        node["dirs"] += 1 + child["dirs"]
                        kids.append(child)
                    else:
                        sz = e.stat(follow_symlinks=False).st_size
                        node["size"] += sz
                        node["files"] += 1
                        if depth < self.keep_depth:
                            kids.append({"name": e.name, "path": e.path, "size": sz, "file": True})
                except OSError:
                    self.errors += 1
                if self.partial:
                    break
        kids.sort(key=lambda k: k["size"], reverse=True)
        if depth >= self.keep_depth:
            node["children"] = []
            node["collapsed"] = len(kids) > 0
        else:
            n = top_at(depth, self.top)
            shown, rest = kids[:n], kids[n:]
            node["children"] = shown
            if rest:
                node["children"].append({
                    "name": f"{len(rest)} smaller items", "path": path, "other": True,
                    "size": sum(k["size"] for k in rest), "file": True,
                })
        return node


LIST_LIMIT = 3000


def list_folder(path: str, size_of=None, limit: int = LIST_LIMIT) -> dict:
    """One folder's own files and folders (names, sizes, modified times; never opened), largest first: what a
    map's "N smaller items" stands for. size_of(path) gives a folder's size from the file index (None when it
    isn't there; the folder is then listed without one)."""
    p = os.path.abspath(path)
    if not is_allowed(p):
        raise PermissionError(f"{path} is outside the folders Jarvis may map")
    if not os.path.isdir(p):
        raise FileNotFoundError(f"Not a folder: {path}")
    items = []
    with os.scandir(p) as it:
        for e in it:
            try:
                if e.is_dir(follow_symlinks=False):
                    if _is_link_or_junction(e):
                        continue
                    st = e.stat(follow_symlinks=False)
                    size = size_of(e.path) if size_of else None
                    items.append({"name": e.name, "path": e.path, "dir": True, "size": size, "mtime": st.st_mtime})
                else:
                    st = e.stat(follow_symlinks=False)
                    items.append({"name": e.name, "path": e.path, "dir": False, "size": st.st_size,
                                  "mtime": st.st_mtime})
            except OSError:
                continue
    items.sort(key=lambda i: (i["size"] if i["size"] is not None else -1, i["name"].lower()), reverse=True)
    return {"path": p, "name": os.path.basename(p.rstrip("\\/")) or p, "count": len(items),
            "items": items[:limit], "more": max(0, len(items) - limit)}


def scan(path: str, keep_depth: int = 4, top: int = 16, time_limit: float = 40.0,
         refresh: bool = False) -> dict:
    p = os.path.abspath(path)  # not resolve(): keep mapped drives as M:\ rather than UNC
    if not is_allowed(p):
        raise PermissionError(f"{path} is outside the folders {_name()} may map")
    if not os.path.isdir(p):
        raise FileNotFoundError(f"Not a folder: {path}")
    key = f"{p}|{keep_depth}|{top}"
    with _lock:
        hit = _cache.get(key)
    if hit and not refresh and time.time() - hit[0] < CACHE_SECONDS:
        return {**hit[1], "cached": True}
    s = _Scan(time_limit, keep_depth, top)
    t = time.perf_counter()
    name = Path(p).name or p
    tree = s.walk(p, name, 0)
    result = {
        "root": tree,
        "partial": s.partial,
        "entries": s.entries,
        "errors": s.errors,
        "seconds": round(time.perf_counter() - t, 2),
        "scanned_at": time.time(),
    }
    try:
        du = psutil.disk_usage(p)
        result["disk"] = {"total": du.total, "used": du.used, "free": du.free}
    except OSError:
        pass
    with _lock:
        _cache[key] = (time.time(), result)
    return result


def roots() -> list[dict]:
    """The allowed folders (with drive usage), plus handy shortcuts inside them."""
    remote = {p.mountpoint.lower() for p in psutil.disk_partitions(all=True) if "remote" in p.opts}
    out = []
    for r in _allowed:
        if not os.path.isdir(r):
            continue
        drive = osx.volume_of(r)
        is_drive = _norm(r) == _norm(drive)
        label = osx.volume_label(drive)
        item = {"label": label if is_drive else f"{label} · {Path(r).name}",
                "path": r, "remote": drive.lower() in remote}
        try:
            u = psutil.disk_usage(r)
            item.update(total=u.total, used=u.used, free=u.free)
        except OSError:
            pass
        out.append(item)
    home = Path.home()
    for label, p in osx.home_shortcuts(home):
        if p.is_dir() and is_allowed(str(p)):
            out.append({"label": label, "path": str(p), "shortcut": True})
    return out
