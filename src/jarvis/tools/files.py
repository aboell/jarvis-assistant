"""File search: find files by name (or by contents), then open or show them.

Searches only the folders in `[filesystem] allowed`. Locations covered by the
Windows Search index (on a Mac, Spotlight) are queried through it (instant, and it
can search inside documents); other allowed locations get a file-name index that
Jarvis builds in the background (SQLite, refreshed daily). Opening is limited to
allowed folders and never runs programs or scripts.
"""

from __future__ import annotations

import logging
import os
import re
import sqlite3
import subprocess
import threading
import time
from datetime import datetime, timedelta

from .. import platforms as osx
from ..platforms.common import RUNNABLE
from ..web import fs
from . import ToolRegistry, params

log = logging.getLogger(__name__)

KINDS = {
    "document": [".doc", ".docx", ".pdf", ".txt", ".md", ".rtf", ".odt", ".xlsx", ".xls", ".csv", ".pptx", ".ppt"],
    "word": [".doc", ".docx"],
    "pdf": [".pdf"],
    "spreadsheet": [".xlsx", ".xls", ".xlsm", ".csv", ".ods"],
    "presentation": [".pptx", ".ppt", ".odp"],
    "text": [".txt", ".md", ".log", ".rtf"],
    "image": [".jpg", ".jpeg", ".png", ".gif", ".heic", ".webp", ".bmp", ".tif", ".tiff", ".raw", ".cr2", ".nef", ".dng"],
    "video": [".mp4", ".mov", ".mkv", ".avi", ".wmv", ".m4v", ".webm", ".mts"],
    "audio": [".mp3", ".m4a", ".wav", ".flac", ".aac", ".ogg", ".wma"],
    "code": [".py", ".js", ".ts", ".ps1", ".cs", ".java", ".go", ".rs", ".cpp", ".c", ".h", ".html", ".css", ".json",
             ".yaml", ".yml", ".toml", ".sql", ".sh"],
    "archive": [".zip", ".7z", ".rar", ".tar", ".gz", ".iso"],
    "email": [".msg", ".eml", ".pst"],
}
KINDS.update(photo=KINDS["image"], picture=KINDS["image"], music=KINDS["audio"], excel=KINDS["spreadsheet"],
             powerpoint=KINDS["presentation"], doc=KINDS["word"], movie=KINDS["video"])
# RUNNABLE (platforms.common): never launched by open_file (shown in the file manager instead).
SKIP_DIRS = {"$recycle.bin", "system volume information", "filehistory", "node_modules", ".git", "__pycache__",
             ".venv", "venv", ".cache", "appdata", ".tox", ".mypy_cache", ".pytest_cache", "windowsapps",
             # macOS
             ".trash", ".trashes", ".spotlight-v100", ".fseventsd", ".documentrevisions-v100", ".temporaryitems"}
# Whole folders the index skips: on a Mac, ~/Library (app data, like Windows' AppData; reading it would
# also set off macOS privacy prompts for Mail, Photos and other apps' data).
SKIP_PATHS = {os.path.join(os.path.expanduser("~"), "Library")} if osx.MAC else set()
REFRESH_HOURS = 24

_last: list[dict] = []

# The HUD listens here: when Jarvis works with files it switches to the FILESYSTEM view and
# maps the folder in question ("PC" = the whole-PC overview). Set up by the web server.
view_listeners: list = []
map_provider = None          # callable(path) -> fsmap tree result or None (the HUD's file map)


def show_in_hud(path: str) -> None:
    for fn in list(view_listeners):
        try:
            fn(path)
        except Exception:
            log.debug("HUD view listener failed", exc_info=True)


def _focus_folder(paths: list[str], prefix: str | None) -> str:
    """The folder to show on the HUD map for a set of results."""
    if prefix:
        return prefix
    dirs = [os.path.dirname(p) for p in paths]
    try:
        common = os.path.commonpath(dirs) if dirs else ""
    except ValueError:            # results on different drives
        common = ""
    return common if common and fs.is_allowed(common) else "PC"
ALIASES: dict[str, str] = {}      # spoken folder names -> paths, from [filesystem.aliases]


# ---------------------------------------------------------------- helpers
def _words(query: str) -> list[str]:
    return [w for w in re.findall(r"[\w.\-']+", query.lower()) if w not in {"the", "a", "an", "file", "files", "my"}]


def _human(n: int) -> str:
    for unit in ("bytes", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


def _location_prefix(location: str, roots: list[str]) -> str | None:
    """'G drive' / 'downloads' / 'D:\\Photos' (on a Mac: 'the Photos drive' / '/Volumes/Photos') -> a path
    prefix inside the allowed roots."""
    loc = (location or "").strip().strip('"')
    if not loc:
        return None
    key = loc.lower().removeprefix("my ").removeprefix("the ").strip()
    alias_key = re.sub(r"\s+(drive|folder|disk)$", "", key)
    if osx.WINDOWS:
        m = re.fullmatch(r"(?i)([a-z])(?::\\?|\s*drive)?", loc)
        if m:
            return m.group(1).upper() + ":\\"
        if re.match(r"(?i)^[a-z]:\\", loc):
            return loc
    else:
        if loc.startswith(("/", "~")):
            return os.path.expanduser(loc)
        if alias_key in ("macintosh hd", "mac", "this mac", "computer", "main", "startup"):
            return "/"
        try:                                 # another disk: /Volumes/<name>
            for v in os.listdir("/Volumes"):
                if v.lower() == alias_key:
                    return os.path.join("/Volumes", v)
        except OSError:
            pass
    home = os.path.expanduser("~")
    known = {"documents": "Documents", "downloads": "Downloads", "desktop": "Desktop", "pictures": "Pictures",
             "music": "Music", "videos": "Movies" if osx.MAC else "Videos", "movies": "Movies",
             "onedrive": "OneDrive", "icloud": os.path.join("Library", "Mobile Documents", "com~apple~CloudDocs")}
    known["icloud drive"] = known["icloud"]
    for k in (key, alias_key):           # [filesystem.aliases], e.g. media = 'M:\'
        if k in ALIASES:
            return ALIASES[k]
    if key in known:
        p = os.path.join(home, known[key])
        if key in ("documents", "pictures", "desktop") and not os.path.isdir(p):
            p = os.path.join(home, "OneDrive", known[key])
        return p
    for r in roots:                      # a top-level folder name, e.g. "Git" or "Family Photos"
        p = os.path.join(r, loc)
        if os.path.isdir(p):
            return p
    return None


def _within(path: str, prefix: str) -> bool:
    base = prefix.rstrip("\\/") or os.sep
    if base == os.sep:
        return os.path.normcase(path).startswith(os.sep)
    return os.path.normcase(path).startswith(os.path.normcase(base + os.sep)) or \
        os.path.normcase(path) == os.path.normcase(base)


# ---------------------------------------------------------------- Windows Search
class WindowsSearch:
    def __init__(self):
        self._local = threading.local()

    def _conn(self):
        c = getattr(self._local, "conn", None)
        if c is None:
            import pythoncom
            import win32com.client

            pythoncom.CoInitialize()
            c = win32com.client.Dispatch("ADODB.Connection")
            c.Open("Provider=Search.CollatorDSO;Extended Properties='Application=Windows';")
            self._local.conn = c
        return c

    def _rows(self, sql: str, limit: int) -> list[list]:
        rs, _ = self._conn().Execute(sql)
        out = []
        while not rs.EOF and len(out) < limit:
            out.append([rs.Fields.Item(i).Value for i in range(rs.Fields.Count)])
            rs.MoveNext()
        return out

    def covers(self, root: str) -> bool:
        try:
            return bool(self._rows(f"SELECT TOP 1 System.ItemPathDisplay FROM SystemIndex "
                                   f"WHERE SCOPE='{_scope(root)}'", 1))
        except Exception:
            log.info("Windows Search unavailable for %s", root, exc_info=True)
            return False

    def search(self, roots, words, exts, since, folders, content, limit) -> list[dict]:
        if not roots:
            return []
        q = lambda s: s.replace("'", "''")
        where = ["(" + " OR ".join(f"SCOPE='{_scope(r)}'" for r in roots) + ")"]
        if content:
            terms = " AND ".join('"' + q(w).replace('"', "") + '"' for w in words)
            where.append(f"CONTAINS(*, '{terms}')")
        else:
            # every word somewhere in the path, at least one in the file name
            where += [f"System.ItemPathDisplay LIKE '%{q(w)}%'" for w in words]
            if words:
                where.append("(" + " OR ".join(f"System.FileName LIKE '%{q(w)}%'" for w in words) + ")")
        if exts:
            where.append("(" + " OR ".join(f"System.FileExtension = '{q(e)}'" for e in exts) + ")")
        if folders:
            where.append("System.ItemType = 'Directory'")
        if since:
            where.append(f"System.DateModified >= '{since:%Y-%m-%d %H:%M:%S}'")
        sql = ("SELECT TOP 200 System.ItemPathDisplay, System.Size, System.DateModified, System.ItemType "
               "FROM SystemIndex WHERE " + " AND ".join(where) + " ORDER BY System.DateModified DESC")
        out = []
        for path, size, mtime, itype in self._rows(sql, 200):
            # skip OneDrive version history and app data
            if not path or not re.match(r"^[A-Za-z]:\\", path) or "\\appdata\\" in path.lower():
                continue
            out.append({"path": path, "size": int(size or 0), "is_dir": itype == "Directory",
                        "mtime": mtime.timestamp() if mtime else 0.0})
            if len(out) >= limit:
                break
        return out


def _scope(root: str) -> str:
    return "file:" + root.replace("\\", "/").rstrip("/") + ("/" if re.fullmatch(r"[A-Za-z]:\\?", root) else "")


# ---------------------------------------------------------------- Spotlight (macOS)
class SpotlightSearch:
    """macOS: Spotlight (mdfind) in place of Windows Search, with the same two jobs: names in folders
    Jarvis hasn't indexed yet, and words inside documents."""

    def covers(self, root: str) -> bool:
        try:
            r = subprocess.run(["mdutil", "-s", root], capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return False
        out = r.stdout.lower()
        return "enabled" in out and "disabled" not in out

    @staticmethod
    def query(words, exts, since, folders, content) -> str:
        q = lambda w: w.replace("\\", "").replace('"', "").replace("*", "")
        parts = []
        if content:
            parts += [f'kMDItemTextContent == "*{q(w)}*"cd' for w in words]
        elif words:                          # at least one word in the name (all words in the path: below)
            parts.append("(" + " || ".join(f'kMDItemFSName == "*{q(w)}*"cd' for w in words) + ")")
        if exts:
            parts.append("(" + " || ".join(f'kMDItemFSName == "*{q(e)}"c' for e in exts) + ")")
        if folders:
            parts.append('kMDItemContentType == "public.folder"')
        if since:
            from datetime import timezone

            parts.append(f"kMDItemFSContentChangeDate >= $time.iso("
                         f"{since.astimezone(timezone.utc):%Y-%m-%dT%H:%M:%SZ})")
        return " && ".join(parts) or 'kMDItemFSName == "*"'

    def search(self, roots, words, exts, since, folders, content, limit) -> list[dict]:
        if not roots:
            return []
        expr = self.query(words, exts, since, folders, content)
        paths: list[str] = []
        for root in roots:
            try:
                r = subprocess.run(["mdfind", "-onlyin", root, expr], capture_output=True, text=True,
                                   encoding="utf-8", errors="replace", timeout=15)
            except (OSError, subprocess.SubprocessError) as e:
                log.info("Spotlight search failed in %s: %s", root, e)
                continue
            paths += r.stdout.splitlines()[:2000]
        out = []
        lower_words = [w.lower() for w in words]
        for path in paths:
            low = path.lower()
            if any(s in low for s in ("/library/", "/.trash/")):
                continue
            if not content and not all(w in low for w in lower_words):
                continue
            try:
                st = os.stat(path)
            except OSError:
                continue
            out.append({"path": path, "size": st.st_size, "is_dir": os.path.isdir(path), "mtime": st.st_mtime})
        out.sort(key=lambda h: -h["mtime"])
        return out[:200]


# ---------------------------------------------------------------- own name index
class NameIndex:
    """File-name index for allowed folders that Windows Search (Spotlight) doesn't cover."""

    def __init__(self, db_path: str):
        self.db_path = db_path
        self.building: set[str] = set()
        with self._db() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS files(root TEXT, path TEXT, name TEXT, ext TEXT,
                                                 size INTEGER, mtime REAL, is_dir INTEGER);
                CREATE INDEX IF NOT EXISTS files_root ON files(root);
                CREATE INDEX IF NOT EXISTS files_mtime ON files(mtime);
                CREATE INDEX IF NOT EXISTS files_ext_mtime ON files(ext, mtime);
                CREATE INDEX IF NOT EXISTS files_name ON files(name);
                CREATE TABLE IF NOT EXISTS meta(root TEXT PRIMARY KEY, built REAL, count INTEGER);
            """)
            # Trigram text index over paths: any 3+ letter fragment is found in milliseconds.
            has_fts = db.execute("SELECT 1 FROM sqlite_master WHERE name='fts'").fetchone()
            if not has_fts:
                db.execute("CREATE VIRTUAL TABLE fts USING fts5(path, content='files', content_rowid='rowid', "
                           "tokenize='trigram case_sensitive 0', detail='none')")
                db.execute("INSERT INTO fts(fts) VALUES('rebuild')")   # index anything already listed

    def _db(self):
        return sqlite3.connect(self.db_path, timeout=30)

    def counts(self) -> dict[str, int]:
        with self._db() as db:
            return dict(db.execute("SELECT root, count FROM meta").fetchall())

    def age_hours(self, root: str) -> float | None:
        with self._db() as db:
            row = db.execute("SELECT built FROM meta WHERE root=?", (root,)).fetchone()
        return None if row is None else (time.time() - row[0]) / 3600

    def build(self, root: str) -> None:
        if root in self.building:
            return
        self.building.add(root)
        t0, n, batch = time.time(), 0, []
        tmp = root + "\x00new"            # build beside the old copy, then swap
        try:
            db = self._db()
            db.execute("DELETE FROM files WHERE root=?", (tmp,))
            stack = [root]
            while stack:
                d = stack.pop()
                try:
                    with os.scandir(d) as it:
                        for e in it:
                            try:
                                is_dir = e.is_dir(follow_symlinks=False)
                                if e.is_symlink():
                                    continue
                                if is_dir:
                                    if e.name.lower() in SKIP_DIRS or e.name.startswith("$") or e.path in SKIP_PATHS:
                                        continue
                                    stack.append(e.path)
                                    st_size, st_mtime = 0, e.stat(follow_symlinks=False).st_mtime
                                else:
                                    st = e.stat(follow_symlinks=False)
                                    st_size, st_mtime = st.st_size, st.st_mtime
                            except OSError:
                                continue
                            batch.append((tmp, e.path, e.name.lower(), os.path.splitext(e.name)[1].lower(),
                                          st_size, st_mtime, int(is_dir)))
                            if len(batch) >= 5000:
                                db.executemany("INSERT INTO files VALUES (?,?,?,?,?,?,?)", batch)
                                db.commit()
                                n += len(batch)
                                batch.clear()
                                time.sleep(0.01)          # stay in the background
                except OSError:
                    continue
            db.executemany("INSERT INTO files VALUES (?,?,?,?,?,?,?)", batch)
            n += len(batch)
            # swap: drop the old listing (and its text index entries), index the new one
            db.execute("INSERT INTO fts(fts, rowid, path) SELECT 'delete', rowid, path FROM files WHERE root=?",
                       (root,))
            db.execute("DELETE FROM files WHERE root=?", (root,))
            db.execute("UPDATE files SET root=? WHERE root=?", (root, tmp))
            db.execute("INSERT INTO fts(rowid, path) SELECT rowid, path FROM files WHERE root=?", (root,))
            db.execute("INSERT OR REPLACE INTO meta VALUES (?,?,?)", (root, time.time(), n))
            db.commit()
            db.close()
            log.info("file index: %s, %d entries in %.0fs", root, n, time.time() - t0)
        except Exception:
            log.exception("file index build failed for %s", root)
        finally:
            self.building.discard(root)

    def search(self, roots, words, exts, since, folders, prefix, limit) -> list[dict]:
        if not roots:
            return []
        def esc(w: str) -> str:
            return "%" + w.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"

        # words of 3+ letters go through the trigram index; shorter ones filter the matches
        long_words = [w for w in words if len(w) >= 3]
        if long_words:
            frm = "fts JOIN files ON files.rowid = fts.rowid"
            where = [f"fts.path LIKE ?" for _ in long_words]
            args: list = [f"%{w}%" for w in long_words]
        else:
            frm, where, args = "files", [], []
        where.append("files.root IN (%s)" % ",".join("?" * len(roots)))
        args += list(roots)
        for w in words:
            if len(w) < 3:               # every word somewhere in the path...
                where.append("files.path LIKE ? ESCAPE '\\'")
                args.append(esc(w))
        if words:                        # ...and at least one in the file name
            where.append("(" + " OR ".join("files.name LIKE ? ESCAPE '\\'" for _ in words) + ")")
            args += [esc(w) for w in words]
        if exts:
            where.append("files.ext IN (%s)" % ",".join("?" * len(exts)))
            args += exts
        if folders:
            where.append("files.is_dir = 1")
        if since:
            where.append("files.mtime >= ?")
            args.append(since.timestamp())
        if prefix and (prefix.rstrip("\\/") or os.sep) != os.sep:
            where.append("files.path LIKE ?")
            args.append(prefix.rstrip("\\/") + os.sep + "%")
        sql = (f"SELECT files.path, files.size, files.mtime, files.is_dir FROM {frm} "
               f"WHERE {' AND '.join(where)} ORDER BY files.mtime DESC LIMIT ?")
        with self._db() as db:
            rows = db.execute(sql, args + [limit]).fetchall()
        return [{"path": p, "size": s, "mtime": m, "is_dir": bool(d)} for p, s, m, d in rows]


# ---------------------------------------------------------------- find as you type (FILESYSTEM search box)
FIND_LIMIT = 60          # results shown
FIND_CAP = 3000          # exact matches read before ranking (the newest first)
CLOSE_NAMES = 80         # distinct close spellings looked up


def _osa(a: str, b: str, cap: int) -> int:
    """Edits between a and b (insert, delete, change, swap two neighbours); cap + 1 once it's more than cap."""
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    prev2: list[int] = []
    prev = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        cur = [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            v = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] != b[j - 1]))
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                v = min(v, prev2[j - 2] + 1)
            cur[j] = v
        if min(cur) > cap:
            return cap + 1
        prev2, prev = prev, cur
    return prev[-1]


def _allow(word: str) -> int:
    """Typos forgiven in a word: none up to 3 letters, 1 up to 5, else 2."""
    return 0 if len(word) <= 3 else 1 if len(word) <= 5 else 2


def _closeness(words: list[str], name: str) -> int | None:
    """Total typos for every word to be found in the name (a word inside it costs 0), or None if one isn't."""
    toks = None
    total = 0
    for w in words:
        if w in name:
            continue
        cap = _allow(w)
        if not cap:
            return None
        if toks is None:
            toks = re.findall(r"[^\W_]+", name)
        best = cap + 1
        for t in toks:
            if t[0] != w[0]:              # a typo is rarely the first letter: compare only names starting alike
                continue
            best = min(best, _osa(w, t, cap), _osa(w, t[:len(w)], cap) if len(t) > len(w) else cap + 1)
            if best == 0:
                break
        if best > cap:
            return None
        total += best
    return total


class NameFinder:
    """Files and folders by name for the HUD's search box, from the file index: names holding every word come
    first (straight from the trigram index, milliseconds); then, while there's room, close spellings
    ("invocie" finds invoice.pdf), from the index's distinct names kept in memory and re-read after a rebuild."""

    def __init__(self, db_path: str):
        self.db_path = db_path
        self._names: list[str] = []
        self._built: tuple = ()
        self._lock = threading.Lock()

    def _db(self):
        return sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True, timeout=30)

    @staticmethod
    def _allowed(path: str) -> bool:
        return any(_within(path, a) for a in fs._allowed)

    def _roots(self, db) -> list[str]:
        return [r for (r,) in db.execute("SELECT root FROM meta") if "\x00" not in r
                and (self._allowed(r) or any(_within(a, r) for a in fs._allowed))]

    def _distinct(self, db) -> list[str]:
        built = tuple(db.execute("SELECT root, built FROM meta ORDER BY root").fetchall())
        with self._lock:
            if built != self._built:
                t0 = time.time()
                self._names = [n for (n,) in db.execute("SELECT DISTINCT name FROM files") if n]
                self._built = built
                log.info("file finder: %d names read in %.1fs", len(self._names), time.time() - t0)
            return self._names

    @staticmethod
    def _items(db, frm: str, where: list[str], args: list, roots: list[str], cap: int) -> list[dict]:
        where = where + ["files.root IN (%s)" % ",".join("?" * len(roots))]
        sql = (f"SELECT files.path, files.size, files.mtime, files.is_dir FROM {frm} WHERE {' AND '.join(where)} "
               "ORDER BY files.mtime DESC LIMIT ?")
        return [{"name": os.path.basename(p), "path": p, "dir": bool(d), "size": None if d else s, "mtime": m}
                for p, s, m, d in db.execute(sql, args + list(roots) + [cap])]

    def _exact(self, db, words: list[str], roots: list[str]) -> list[dict]:
        def esc(w: str) -> str:
            return "%" + w.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"

        long_words = [w for w in words if len(w) >= 3]       # 3+ letters go through the trigram index
        if long_words:
            frm, where, args = ("fts JOIN files ON files.rowid = fts.rowid",
                                ["fts.path LIKE ?" for _ in long_words], [f"%{w}%" for w in long_words])
        else:
            frm, where, args = "files", [], []
        where += ["files.name LIKE ? ESCAPE '\\'" for _ in words]
        args += [esc(w) for w in words]
        return self._items(db, frm, where, args, roots, FIND_CAP)

    def _close(self, db, words: list[str], roots: list[str], limit: int) -> list[dict]:
        if not any(_allow(w) for w in words):
            return []
        grams = []
        for w in words:
            gs = {w[i:i + 2] for i in range(len(w) - 1)}
            grams.append((gs, _allow(w), max(1, (len(gs) + 1) // 2)))
        scored = []
        for nm in self._distinct(db):
            # quick filter: at least half of each word's letter pairs are in the name
            if all(w in nm or (cap and sum(g in nm for g in gs) >= need) for w, (gs, cap, need) in zip(words, grams)):
                d = _closeness(words, nm)
                if d is not None and d > 0:
                    scored.append((d, len(nm), nm))
        if not scored:
            return []
        scored.sort()
        best = {nm: d for d, _, nm in scored[:CLOSE_NAMES]}
        items = self._items(db, "files", ["files.name IN (%s)" % ",".join("?" * len(best))], list(best), roots,
                            limit * 3)
        for i in items:
            i["close"] = best.get(i["name"].lower(), 9)
        items.sort(key=lambda i: (i["close"], -(i["mtime"] or 0)))
        return items

    def find(self, query: str, limit: int = FIND_LIMIT) -> dict:
        words = [w for w in re.split(r"\s+", (query or "").strip().lower()) if w][:6]
        out = {"query": query, "items": [], "found": 0, "close": 0}
        if len("".join(words)) < 2:
            return out
        db = self._db()
        try:
            roots = self._roots(db)
            if not roots:
                return {**out, "building": True}
            phrase = " ".join(words)

            def tier(i):
                nm = i["name"].lower()
                stem = os.path.splitext(nm)[0]
                return (0 if phrase in (nm, stem) else 1 if nm.startswith(phrase) else 2 if phrase in nm else 3,
                        -(i["mtime"] or 0))

            exact = sorted((i for i in self._exact(db, words, roots) if self._allowed(i["path"])), key=tier)
            out["found"] = len(exact)
            out["capped"] = len(exact) >= FIND_CAP
            items = exact[:limit]
            if len(items) < limit:
                seen = {os.path.normcase(i["path"]) for i in items}
                close = [i for i in self._close(db, words, roots, limit)
                         if os.path.normcase(i["path"]) not in seen and self._allowed(i["path"])]
                out["close"] = len(close)
                items += close[:limit - len(items)]
        finally:
            db.close()
        out["items"] = items
        return out


# ---------------------------------------------------------------- tools
class _NullSearch:
    """No desktop-search index off Windows and macOS: the name index stands on its own."""

    def covers(self, root: str) -> bool:
        return False

    def search(self, *a, **k):
        return []


class FileSearch:
    """Name searches come from Jarvis's own index of every allowed folder (rebuilt in the
    background at startup and every `rescan_hours`); Windows Search (Spotlight on a Mac) adds matches
    inside documents, and stands in for any folder whose first index build hasn't finished."""

    def __init__(self, allowed: list[str], db_path: str, rescan_on_start: bool = True,
                 rescan_hours: float = REFRESH_HOURS, start: bool = True):
        self.roots = [os.path.abspath(os.path.expandvars(os.path.expanduser(r))) for r in allowed]
        self.ws = SpotlightSearch() if osx.MAC else (WindowsSearch() if osx.WINDOWS else _NullSearch())
        self.index = NameIndex(db_path)
        self.ws_roots: list[str] = []          # covered by Windows Search
        self.reg = None                        # the tool registry (to know about remote requests)
        self.rescan_on_start = rescan_on_start
        self.rescan_hours = rescan_hours
        self.ready = threading.Event()
        if start:
            threading.Thread(target=self._maintain, daemon=True, name="file-index").start()

    @property
    def own_roots(self) -> list[str]:
        """Roots whose index has been built at least once (searched via the index)."""
        return [r for r in self.roots if self.index.age_hours(r) is not None]

    def _build_order(self) -> list[str]:
        # smallest first so most of the index is fresh within seconds; never-built roots first of all
        counts = self.index.counts()
        return sorted(self.roots, key=lambda r: (r in counts, counts.get(r, 0)))

    def _maintain(self) -> None:
        self.ws_roots = [r for r in self.roots if self.ws.covers(r)]
        log.info("file search: roots %s (%s covers %s)", self.roots,
                 "Spotlight" if osx.MAC else ("Windows Search" if osx.WINDOWS else "no desktop search"),
                 self.ws_roots)
        self.ready.set()
        first = True
        while True:
            for r in self._build_order():
                age = self.index.age_hours(r)
                if (first and self.rescan_on_start) or age is None or age >= self.rescan_hours:
                    self.index.build(r)
            first = False
            time.sleep(600)

    def search_files(self, query: str = "", kind: str = "", location: str = "", modified_within_days: int = 0,
                     search_inside: bool = False, limit: int = 8) -> str:
        global _last
        if not self.roots:
            return "File search is off: no folders are allowed in [filesystem] allowed."
        self.ready.wait(10)
        words = _words(query)
        exts = KINDS.get(kind.lower().rstrip("s"), KINDS.get(kind.lower(), [])) if kind else []
        folders = kind.lower() in ("folder", "folders", "directory")
        if not words and not exts and not modified_within_days and not folders:
            return "What should I search for? Give a name, words from the file, a type, or a date range."
        since = datetime.now() - timedelta(days=modified_within_days) if modified_within_days else None
        prefix = _location_prefix(location, self.roots)
        if location and not prefix:
            return f"I don't know a folder called {location!r} in the searchable locations."
        if prefix and not fs.is_allowed(prefix):
            return f"{prefix} isn't in the folders I'm allowed to search."
        limit = max(1, min(int(limit or 8), 20))

        def overlapping(group):
            """Roots in `group` that the location touches, narrowed to the location for Windows Search."""
            if not prefix:
                return list(group), list(group)
            touched = [r for r in group if _within(prefix, r) or _within(r, prefix)]
            return touched, [prefix if _within(prefix, r) else r for r in touched]

        indexed = self.own_roots
        idx_roots, _ = overlapping(indexed)
        ws_all, ws_scopes_all = overlapping(self.ws_roots)
        # Windows Search for names only where our own index isn't built yet
        ws_name_scopes = [s for r, s in zip(ws_all, ws_scopes_all) if r not in indexed]
        hits = self.index.search(idx_roots, words, exts, since, folders, prefix, limit * 3) if idx_roots else []
        try:
            if ws_name_scopes and not search_inside:
                hits += self.ws.search(ws_name_scopes, words, exts, since, folders, False, limit * 3)
            if ws_scopes_all and words and not folders and (search_inside or len(hits) < limit):
                # matches inside documents (asked for, or few name matches)
                inside = self.ws.search(ws_scopes_all, words, exts, since, folders, True, limit * 3)
                for h in inside:
                    h["inside"] = True
                hits += inside
        except Exception as e:
            log.warning("%s query failed: %s", "Spotlight" if osx.MAC else "Windows Search", e)

        phrase = " ".join(words)

        def rank(h):
            name = os.path.basename(h["path"]).lower()
            return (h.get("inside", False), phrase not in name, -sum(w in name for w in words), -h["mtime"])

        seen, results = set(), []
        for h in sorted(hits, key=rank):
            k = os.path.normcase(h["path"])
            if k not in seen and fs.is_allowed(h["path"]):
                seen.add(k)
                results.append(h)
        _last = results[:limit]
        # only a first-ever build leaves gaps (a rescan keeps serving the previous index)
        building = [r for r in self.roots if r not in indexed and r not in self.ws_roots
                    and (not prefix or _within(prefix, r) or _within(r, prefix))]
        note = (f"\n(The file list for {', '.join(building)} is still being built, so results there may be "
                "incomplete.)") if building else ""
        if not self._remote():
            show_in_hud(_focus_folder([h["path"] for h in _last], prefix))
        if not _last:
            return f"No files found for {query or kind!r}" + (f" in {prefix}" if prefix else "") + "." + note
        lines = []
        for i, h in enumerate(_last, 1):
            when = datetime.fromtimestamp(h["mtime"]).strftime("%b %d, %Y") if h["mtime"] else "?"
            what = "folder" if h["is_dir"] else _human(h["size"])
            how = ", words found inside" if h.get("inside") else ""
            lines.append(f"{i}. {os.path.basename(h['path'])} — in {os.path.dirname(h['path'])} "
                         f"({what}, modified {when}{how})")
        head = f"Found {len(_last)}:\n"
        return (head + "\n".join(lines) + note +
                "\n\nTell the user the best few by name and folder (shorten long paths), most likely first; "
                + ("offer details (file_info) on one." if self.reg is not None and self.reg.remote else
                   f"offer to open one or show it in {osx.FILE_MANAGER}."))

    def _remote(self) -> bool:
        return self.reg is not None and getattr(self.reg, "remote", False)

    def show_file_map(self, location: str = "") -> str:
        """Put the folder-size map on the HUD and summarize what's biggest."""
        if not location or location.lower() in ("pc", "this pc", "computer", "all", "everything", "all drives"):
            path = "PC"
        else:
            path = _location_prefix(location, self.roots)
            if not path:
                return f"I don't know a folder called {location!r} in the mapped locations."
            if not fs.is_allowed(path):
                return f"{path} isn't in the folders I'm allowed to map."
        remote = self._remote()
        if not remote:
            show_in_hud(path)
        where = "the whole PC" if path == "PC" else path
        lead = f"Sizes for {where}" if remote else f"Showing the map of {where} on the screen"
        tree = map_provider(path) if map_provider else None
        if not tree:
            return f"{lead} (sizes are still being measured)."
        root = tree["root"]
        kids = [c for c in root.get("children", []) if c.get("size")][:6]
        parts = [f"{c['name']} {_human(c['size'])}" for c in kids]
        return (f"{lead}. Total {_human(root['size'])}; largest: "
                + "; ".join(parts) + ". Mention the top two or three briefly.")

    def open_file(self, number: int = 0, path: str = "", action: str = "open") -> str:
        if number:
            if not 1 <= number <= len(_last):
                return "That number isn't in the last search results."
            path = _last[number - 1]["path"]
        if not path:
            return "Which file? Give its number from the last search or its path."
        if osx.WINDOWS and re.fullmatch(r"\s*[A-Za-z]:?\s*", path):   # "D" / "D:" -> the drive itself
            path = path.strip()[0].upper() + ":\\"
        elif not os.path.isabs(path):                         # "downloads", "media", "G drive"
            path = _location_prefix(path, self.roots) or path
        path = os.path.abspath(path)
        if not fs.is_allowed(path):
            return "That file isn't in the folders I'm allowed to access."
        if not os.path.exists(path):
            return f"{path} no longer exists."
        name = os.path.basename(path.rstrip("\\/")) or path
        fm = osx.FILE_MANAGER
        runnable = os.path.splitext(path.rstrip("\\/"))[1].lower() in RUNNABLE    # a Mac .app is a folder
        if os.path.isdir(path) and not runnable:
            if action == "explorer":
                osx.open_path(path)  # a folder in an allowed location
                return f"Opened {name} in {fm}."
            if action != "show":
                # drives and folders open in the HUD's FILESYSTEM map, not the file manager
                return self.show_file_map(path)
        if action in ("show", "explorer") or runnable:
            osx.reveal(path)
            if action not in ("show", "explorer"):
                return f"{name} is a program or script, so I won't run it; I've shown it in {fm} instead."
            return f"Showing {name} in {fm}."
        osx.open_path(path)  # document in an allowed location, not a program
        return f"Opened {name}."

    def file_info(self, number: int = 0, path: str = "") -> str:
        """Details of one file or folder (metadata only; contents are never read)."""
        if number:
            if not 1 <= number <= len(_last):
                return "That number isn't in the last search results."
            path = _last[number - 1]["path"]
        if not path:
            return "Which file or folder? Give its number from the last search or its path."
        path = os.path.abspath(path)
        if not fs.is_allowed(path):
            return "That isn't in the folders I'm allowed to access."
        try:
            st = os.stat(path)
        except OSError:
            return f"{path} doesn't exist (any more)."
        if not self._remote():
            show_in_hud(path if os.path.isdir(path) else os.path.dirname(path))
        fmt = lambda t: datetime.fromtimestamp(t).strftime("%A, %B %d, %Y at %I:%M %p").replace(" 0", " ")
        lines = [f"Path: {path}", f"Modified: {fmt(st.st_mtime)}", f"Created: {fmt(st.st_ctime)}"]
        if os.path.isdir(path):
            kids = []
            try:
                with os.scandir(path) as it:
                    for e in it:
                        try:
                            kids.append((e.name, e.is_dir(follow_symlinks=False), e.stat(follow_symlinks=False).st_mtime))
                        except OSError:
                            pass
            except OSError:
                pass
            dirs = sorted(n for n, d, _ in kids if d)
            files_ = [k for k in kids if not k[1]]
            lines.insert(0, f"Folder with {len(dirs)} subfolders and {len(files_)} files directly inside")
            if kids:
                newest = max(kids, key=lambda k: k[2])
                lines.append(f"Most recently changed item inside: {newest[0]} ({fmt(newest[2])})")
            if dirs:
                lines.append("Subfolders: " + ", ".join(dirs[:25]) + (" …" if len(dirs) > 25 else ""))
            if files_ and len(files_) <= 25:
                lines.append("Files: " + ", ".join(sorted(n for n, _, _ in files_)))
        else:
            lines.insert(0, f"File, {_human(st.st_size)}")
        return "\n".join(lines)


def register(reg: ToolRegistry, cfg) -> None:
    if not cfg.filesystem_allowed:
        return
    fs.set_allowed(cfg.filesystem_allowed)
    ALIASES.update({k.lower(): str(v) for k, v in cfg.raw.get("filesystem", {}).get("aliases", {}).items()})
    db_path = str(cfg.db_path.parent / "file_index.db")
    cfg.db_path.parent.mkdir(parents=True, exist_ok=True)
    opts = cfg.raw.get("filesystem", {})
    fsr = FileSearch(cfg.filesystem_allowed, db_path,
                     rescan_on_start=bool(opts.get("rescan_on_start", True)),
                     rescan_hours=float(opts.get("rescan_hours", REFRESH_HOURS)))
    fsr.reg = reg
    reg.add(
        "search_files",
        f"Search the user's files and folders on this {osx.COMPUTER} and list matches (numbered). Use for 'find my ...', "
        "'where is ...', 'search my files for ...'. query = words from the file name (or from inside the file "
        "with search_inside=true; name search automatically falls back to searching inside documents). "
        "kind: " + ", ".join(sorted(set(KINDS) | {"folder"})) + ". location: "
        + ("a drive ('G'), " if osx.WINDOWS else "a disk ('Photos' for /Volumes/Photos), ")
        + "a known folder ('downloads', 'documents', 'desktop', 'pictures') or a top-level folder name"
        + ("; also " + ", ".join(f"'{k}' = {v}" for k, v in ALIASES.items()) if ALIASES else "")
        + ". Searchable: " + ", ".join(fsr.roots) + ".",
        params({
            "query": {"type": "string"},
            "kind": {"type": "string"},
            "location": {"type": "string"},
            "modified_within_days": {"type": "integer"},
            "search_inside": {"type": "boolean"},
            "limit": {"type": "integer"},
        }),
        fsr.search_files,
    )
    reg.add(
        "open_file",
        f"Open a file or folder from the last search_files results (by number) or by path, or show it in "
        f"{osx.FILE_MANAGER} (action 'show'). Programs and scripts are never run, only shown. Drives and folders "
        f"open in the HUD's FILESYSTEM map; action 'explorer' opens a folder in {osx.FILE_MANAGER} instead (only "
        f"when the user says {osx.FILE_MANAGER}).",
        params({
            "number": {"type": "integer"},
            "path": {"type": "string"},
            "action": {"type": "string", "enum": ["open", "show", "explorer"]},
        }),
        fsr.open_file,
    )
    reg.add(
        "file_info",
        "Details about one file or folder (from the last search_files results by number, or by path): size, "
        "when it was created and last modified; for a folder, what's inside it (e.g. the seasons of a TV show). "
        "Use for 'when did I last update ...', 'how big is ...', 'what's in ...'.",
        params({"number": {"type": "integer"}, "path": {"type": "string"}}),
        fsr.file_info,
    )
    reg.add(
        "show_file_map",
        "Open a drive or folder on the HUD screen (its FILESYSTEM map) and get its largest items. This is how "
        "drives and folders are opened: use it for 'open drive D', 'open my downloads folder', 'show me my "
        f"files', 'what's taking up space', 'show the media drive', 'how full are my drives'. Only use "
        f"{osx.FILE_MANAGER} when the user explicitly says {osx.FILE_MANAGER}. location: "
        + ("a drive ('D')" if osx.WINDOWS else "a disk ('Photos')")
        + f", a known folder ('downloads'), an alias, a full path, or empty for the whole {osx.COMPUTER}.",
        params({"location": {"type": "string"}}),
        fsr.show_file_map,
    )
