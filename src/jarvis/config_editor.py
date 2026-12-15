"""Edit config.toml from the web HUD's SETTINGS screen, keeping its comments and layout.

The page works on plain data (sections, keys, values). Saving turns that back into config.toml by
changing only the lines whose values changed: comments, blank lines, key order and untouched values
stay exactly as they were. Every save is checked by reading the result back (it must equal what the
page sent) and by loading it as Jarvis would, and the previous file is kept in data/config_backups.

Secrets (keys, tokens, passwords, secret calendar addresses) never go to the page: it gets only
whether each one is set, and sends {"$keep": true} for one it didn't change.

The help shown under each setting comes from config.example.toml: the comments above a key (or after
it), and commented-out sections ("# [home.lg]") become sections the page can add.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import threading
import tomllib
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

from .config import DEFAULT_CONFIG, EXAMPLE_CONFIG, PROJECT_ROOT, ConfigError, load_config
from .persona import name as _name

log = logging.getLogger(__name__)
BACKUPS = PROJECT_ROOT / "data" / "config_backups"
KEEP_BACKUPS = 20
_lock = threading.Lock()

SECRET_KEY = re.compile(r"(?i)(?:^|_)(?:key|token|password|passwd|secret|pat)$")
SECRET_PATHS = {("calendar", "ics", "url")}        # a secret iCal address works like a password


class Inline(dict):
    """A table written inline (names = { ... }): a value, not a [section]."""


# ---------------------------------------------------------------------------------------------- writing values
BARE = re.compile(r"^[A-Za-z0-9_-]+$")


def dump_key(k: str) -> str:
    return k if BARE.match(k) else json.dumps(k, ensure_ascii=False)


def dump_value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if math.isnan(v):
            return "nan"
        if math.isinf(v):
            return "inf" if v > 0 else "-inf"
        s = repr(v)
        return s if any(c in s for c in ".eE") else s + ".0"
    if isinstance(v, str):
        # Windows paths read better as 'C:\Users' than "C:\\Users"
        if "\\" in v and "'" not in v and "\n" not in v and not any(ord(c) < 32 for c in v):
            return f"'{v}'"
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{dump_key(k)} = {dump_value(x)}" for k, x in v.items()) + " }" if v else "{}"
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(dump_value(x) for x in v) + "]"
    if hasattr(v, "isoformat"):
        return v.isoformat()
    raise ValueError(f"can't write {type(v).__name__} to config.toml")


def key_parts(dotted: str) -> tuple[str, ...]:
    """'home.devices' / '"file explorer"' -> its key names, by letting tomllib read 'KEY = 0'."""
    d = tomllib.loads(f"{dotted} = 0")
    out = []
    while isinstance(d, dict):
        (k, d), = d.items()
        out.append(k)
    return tuple(out)


# ---------------------------------------------------------------------------------------------- reading the layout
_KEY = r'(?:[A-Za-z0-9_-]+|"(?:[^"\\\n]|\\.)*"|\'[^\'\n]*\')'
_DOTTED = rf"{_KEY}(?:\s*\.\s*{_KEY})*"
HEADER = re.compile(rf"^\s*(\[\[|\[)\s*({_DOTTED})\s*\]\]?\s*(?:#.*)?$")
KEYLINE = re.compile(rf"^(\s*)({_DOTTED})(\s*=\s*)")


def _value_end(lines: list[str], i: int, col: int) -> tuple[int, int]:
    """Where the value starting at lines[i][col] ends: (line, column just past it)."""
    depth, j, c = 0, i, col
    while j < len(lines):
        s = lines[j]
        while c < len(s):
            ch = s[c]
            if s.startswith('"""', c) or s.startswith("'''", c):
                q = s[c:c + 3]
                c += 3
                while True:                        # multi-line string: find the closing quotes
                    k = lines[j].find(q, c)
                    while k != -1 and q == '"""' and _escaped(lines[j], k):
                        k = lines[j].find(q, k + 1)
                    if k != -1:
                        c = k + 3
                        while c < len(lines[j]) and lines[j][c] == q[0]:
                            c += 1
                        break
                    j, c = j + 1, 0
                    if j >= len(lines):
                        raise ValueError("unterminated string")
                s = lines[j]
                continue
            if ch in "\"'":
                k = c + 1
                while k < len(s) and s[k] != ch:
                    k += 2 if (ch == '"' and s[k] == "\\") else 1
                c = k + 1
                continue
            if ch == "#":
                break
            if ch in "[{":
                depth += 1
            elif ch in "]}":
                depth -= 1
            c += 1
        if depth <= 0:
            # the value ends before trailing spaces and any comment outside strings
            return j, _code_end(s, col if j == i else 0)
        j, c = j + 1, 0
    raise ValueError("unterminated value")


def _escaped(s: str, k: int) -> bool:
    n = 0
    while k - 1 - n >= 0 and s[k - 1 - n] == "\\":
        n += 1
    return n % 2 == 1


def _code_end(s: str, start: int) -> int:
    """Column where the code on this line ends (before a comment and trailing spaces)."""
    c, inq = start, ""
    while c < len(s):
        ch = s[c]
        if inq:
            if ch == "\\" and inq == '"':
                c += 2
                continue
            if s.startswith(inq, c):
                c += len(inq)
                inq = ""
                continue
        elif s.startswith('"""', c) or s.startswith("'''", c):
            inq = s[c:c + 3]
            c += 3
            continue
        elif ch in "\"'":
            inq = ch
        elif ch == "#":
            break
        c += 1
    return len(s[:c].rstrip())


class Entry:
    def __init__(self, path, start, end, vline, vcol, eline, ecol):
        self.path, self.start, self.end = path, start, end          # lines [start, end)
        self.vline, self.vcol, self.eline, self.ecol = vline, vcol, eline, ecol


class Block:
    def __init__(self, path, array, header):
        self.path, self.array, self.header = path, array, header    # header line index (None: top of file)
        self.entries: list[Entry] = []
        self.end = 0                                                 # first line after its body


def layout(text: str) -> tuple[list[str], list[Block]]:
    lines = text.split("\n")
    blocks = [Block((), False, None)]
    aot_count: dict[tuple, int] = {}
    i = 0
    while i < len(lines):
        s = lines[i]
        h = HEADER.match(s)
        if h:
            parts = key_parts(h.group(2))
            path = _resolve(parts, aot_count)
            if h.group(1) == "[[":
                n = aot_count.get(path, 0)
                aot_count[path] = n + 1
                # deeper arrays restart under each new item
                for p in [p for p in aot_count if len(p) > len(path) and p[:len(path)] == path]:
                    del aot_count[p]
                path = path + (n,)
            blocks.append(Block(path, h.group(1) == "[[", i))
            i += 1
            continue
        m = KEYLINE.match(s)
        if m and not s.lstrip().startswith("#"):
            vcol = m.end()
            eline, ecol = _value_end(lines, i, vcol)
            b = blocks[-1]
            b.entries.append(Entry(b.path + key_parts(m.group(2)), i, eline + 1, i, vcol, eline, ecol))
            i = eline + 1
            continue
        i += 1
    for n, b in enumerate(blocks):
        nxt = blocks[n + 1].header if n + 1 < len(blocks) else len(lines)
        b.end = nxt
    return lines, blocks


def _resolve(parts: tuple, aot_count: dict) -> tuple:
    """A header's key path with the current item number after each array of tables in it."""
    out: tuple = ()
    for p in parts:
        out = out + (p,)
        if out in aot_count and out != tuple(parts):
            out = out + (aot_count[out] - 1,)
    return out


# ---------------------------------------------------------------------------------------------- the new data
def _flatten(data: dict, inline_paths: set, path: tuple = ()) -> tuple[dict, dict]:
    """(tables: path -> its dict, leaves: path -> value). Arrays of tables give item paths (..., n)."""
    tables: dict = {path: data}
    leaves: dict = {}
    for k, v in data.items():
        p = path + (k,)
        if isinstance(v, dict) and not isinstance(v, Inline) and p not in inline_paths:
            t, l = _flatten(v, inline_paths, p)
            tables.update(t)
            leaves.update(l)
        elif (isinstance(v, list) and v and all(isinstance(x, dict) and not isinstance(x, Inline) for x in v)
              and p not in inline_paths):
            tables[p] = v                         # the array itself (list), its items below
            for n, item in enumerate(v):
                t, l = _flatten(item, inline_paths, p + (n,))
                tables.update(t)
                leaves.update(l)
        else:
            leaves[p] = v
    return tables, leaves


def _plain(v):
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_plain(x) for x in v]
    return v


def render(old_text: str, new: dict) -> str:
    """old_text with its values changed to `new`, keeping comments and layout. Checked by reading it back."""
    lines, blocks = layout(old_text)
    old = tomllib.loads(old_text)
    inline_paths = {e.path for b in blocks for e in b.entries if isinstance(_get(old, e.path), (dict, list))}
    tables, leaves = _flatten(new, inline_paths)
    old_table_paths = {b.path for b in blocks}
    out: list[str] = []
    inserted: set = set()

    def new_blocks_after(b_index: int) -> list[str]:
        """New tables that belong right after blocks[b_index] (the last block of their parent family)."""
        res: list[str] = []
        for tp in _new_table_order(tables, leaves, old_table_paths, blocks):
            if tp in inserted:
                continue
            if _anchor(tp, blocks) == b_index:
                inserted.add(tp)
                res += _table_text(tp, tables, leaves)
        return res

    for bi, b in enumerate(blocks):
        keep = b.path == () or b.path in tables
        if b.header is not None and keep:
            out.append(lines[b.header])
        elif b.header is not None:
            _drop_lead_comments(out)                 # a removed section takes its comment lines with it
        start = b.header + 1 if b.header is not None else 0
        i = start
        entries = {e.start: e for e in b.entries}
        last_entry_out = len(out) if b.header is not None else len(out)
        seen = set()
        while i < b.end:
            e = entries.get(i)
            if e is None:
                if keep:
                    out.append(lines[i])
                i += 1
                continue
            seen.add(e.path)
            if not keep or e.path not in leaves:
                if keep:
                    _drop_lead_comments(out)
                i = e.end
                continue
            old_v = _get(old, e.path)
            nv = leaves[e.path]
            if _same(old_v, nv):
                out.extend(lines[e.start:e.end])
            else:
                head = lines[e.vline][:e.vcol]
                tail = lines[e.eline][e.ecol:]
                out.append(head + dump_value(_plain(nv)) + tail)
            last_entry_out = len(out)
            i = e.end
        if keep:
            added = [f"{dump_key(p[-1])} = {dump_value(_plain(v))}" for p, v in leaves.items()
                     if p[:-1] == b.path and p not in seen]
            if added:
                out[last_entry_out:last_entry_out] = added
        _insert_blocks(out, new_blocks_after(bi))
    for tp in _new_table_order(tables, leaves, old_table_paths, blocks):
        if tp not in inserted:
            _insert_blocks(out, _table_text(tp, tables, leaves))
    text = "\n".join(out)
    got = tomllib.loads(text)
    if got != _plain(new):
        raise ConfigError("the change couldn't be written safely (config.toml left as it was)")
    return text


def _get(d, path):
    for p in path:
        try:
            d = d[p]
        except (KeyError, IndexError, TypeError):
            return None
    return d


def _same(a, b) -> bool:
    return type(a) is type(_plain(b)) and a == _plain(b)


def _drop_lead_comments(out: list[str]) -> None:
    """A removed setting takes its own comment lines (directly above it) with it."""
    while out and out[-1].lstrip().startswith("#"):
        out.pop()


def _needs_header(tp: tuple, tables: dict, leaves: dict) -> bool:
    t = tables[tp]
    if isinstance(t, list):
        return False
    if isinstance(tp[-1], int):
        return True
    direct = [p for p in leaves if p[:-1] == tp]
    return bool(direct) or not t


def _new_table_order(tables, leaves, old_paths, blocks) -> list:
    return [tp for tp in tables if tp != () and tp not in old_paths and _needs_header(tp, tables, leaves)]


def _anchor(tp: tuple, blocks: list[Block]) -> int:
    """Index of the block a new table goes after: the last one inside its parent (or the array it joins)."""
    parent = tp[:-1]
    while parent:
        best = None
        for n, b in enumerate(blocks):
            if b.path[:len(parent)] == parent:
                best = n
        if best is not None:
            return best
        parent = parent[:-1]
    return len(blocks) - 1


def _insert_blocks(out: list[str], new: list[str]) -> None:
    """New sections go after the last content line, one blank line around them."""
    if not new:
        return
    p = len(out)
    while p > 0 and not out[p - 1].strip():
        p -= 1
    trailing = len(out) > p
    out[p:p] = ([""] if p else []) + new + ([] if trailing else [""])


def _table_text(tp: tuple, tables: dict, leaves: dict) -> list[str]:
    names = [p for p in tp if not isinstance(p, int)]
    head = ".".join(dump_key(p) for p in names)
    res = [f"[[{head}]]" if isinstance(tp[-1], int) else f"[{head}]"]
    res += [f"{dump_key(p[-1])} = {dump_value(_plain(v))}" for p, v in leaves.items() if p[:-1] == tp]
    return res


# ---------------------------------------------------------------------------------------------- secrets
def is_secret(path: tuple) -> bool:
    names = tuple(p for p in path if not isinstance(p, int))
    return bool(SECRET_KEY.search(str(names[-1]))) or names in SECRET_PATHS


def mask(data, path: tuple = ()):
    """The config for the page: secrets replaced by {"$secret": true, "set": bool}, inline values as TOML text."""
    if isinstance(data, dict):
        return {k: mask(v, path + (k,)) for k, v in data.items()}
    if isinstance(data, list) and data and all(isinstance(x, dict) for x in data):
        return [mask(x, path + (n,)) for n, x in enumerate(data)]
    if path and is_secret(path) and isinstance(data, str):
        return {"$secret": True, "set": bool(data)}
    return data


def unmask(sent, old, path: tuple = (), inline_paths: frozenset = frozenset()):
    """The page's data back to config values: {"$keep"} -> the saved secret, {"$toml": text} -> the value."""
    if isinstance(sent, dict):
        if "$keep" in sent or sent.get("$secret"):
            return _get(old, path)  # unchanged marker: the saved secret survives the save
        if "$toml" in sent:
            v = tomllib.loads("v = " + str(sent["$toml"]))["v"]
            return Inline(v) if isinstance(v, dict) else v
        if path in inline_paths:
            return Inline({k: unmask(v, old, path + (k,), inline_paths) for k, v in sent.items()})
        src = sent.get("$index")
        out = {}
        for k, v in sent.items():
            if k == "$index":
                continue
            # an item of an array of tables carries the number it had, so secrets follow it when items move
            base = path[:-1] + (src,) if isinstance(src, int) and path and isinstance(path[-1], int) else path
            v = unmask(v, old, base + (k,), inline_paths) if not _is_keep(v) else _get(old, base + (k,))
            if v is not None:                       # a kept secret that was never saved stays unset
                out[k] = v
        return out
    if isinstance(sent, list):
        return [unmask(x, old, path + (n,), inline_paths) for n, x in enumerate(sent)]
    return sent


def _is_keep(v) -> bool:
    return isinstance(v, dict) and "$keep" in v


def coerce(new, old):
    """Numbers keep their kind: 6 typed into a field that held 6.0 is saved as 6.0."""
    if isinstance(new, dict) and isinstance(old, dict):
        cls = type(new)
        return cls({k: coerce(v, old.get(k)) for k, v in new.items()})
    if isinstance(new, list) and isinstance(old, list):
        return [coerce(v, old[n] if n < len(old) else (old[0] if old else None)) for n, v in enumerate(new)]
    if isinstance(old, float) and isinstance(new, int) and not isinstance(new, bool):
        return float(new)
    return new


# raw editing: secrets show as a marker naming where they live, and are put back on save
KEEP_MARK = re.compile(r"""(["'])__KEEP:([^"'\s]+)__\1""")


def masked_text(text: str, data: dict) -> str:
    marks = {}

    def walk(d, path):
        if isinstance(d, dict):
            for k, v in d.items():
                walk(v, path + (k,))
        elif isinstance(d, list) and d and all(isinstance(x, dict) for x in d):
            for n, x in enumerate(d):
                walk(x, path + (n,))
        elif path and is_secret(path) and isinstance(d, str) and d:
            marks[path] = "__KEEP:" + ".".join(quote(str(p), safe="") for p in path) + "__"

    walk(data, ())
    if not marks:
        return text
    lines, blocks = layout(text)
    for b in blocks:
        for e in b.entries:
            if e.path in marks and e.vline == e.eline:
                s = lines[e.vline]
                lines[e.vline] = s[:e.vcol] + json.dumps(marks[e.path]) + s[e.ecol:]
    return "\n".join(lines)


def unmask_text(text: str, old: dict) -> str:
    def put(m):
        path = tuple(int(p) if p.isdigit() else unquote(p) for p in m.group(2).split("."))
        v = _get(old, path)
        if not isinstance(v, str):
            raise ConfigError(f"a kept secret's place ({m.group(2)}) isn't in the saved config")
        return dump_value(v)

    return KEEP_MARK.sub(put, text)


# ---------------------------------------------------------------------------------------------- help from the example
COMMENTED = re.compile(r"^\s*#\s?(.*)$")


def example_schema(path: Path | None = None) -> dict:
    """{"sections": [{"path", "array", "help", "optional", "fields": [{"key", "help", "default", "optional"}]}]}"""
    path = path or EXAMPLE_CONFIG
    if not path.exists():
        return {"sections": []}
    sections: dict[tuple, dict] = {}
    order: list[tuple] = []
    pending: list[str] = []
    cur: tuple = ()
    cur_optional = False
    last_field: dict | None = None
    lines = path.read_text(encoding="utf-8").split("\n")

    def section(p: tuple, array: bool, optional: bool, help_: str):
        if p not in sections:
            sections[p] = {"path": ".".join(p), "parts": list(p), "array": array, "help": help_,
                           "optional": optional, "fields": {}}
            order.append(p)
        else:
            sections[p]["optional"] = sections[p]["optional"] and optional
            if help_ and not sections[p]["help"]:
                sections[p]["help"] = help_
        return sections[p]

    section((), False, False, "")
    i = 0
    while i < len(lines):
        raw = lines[i]
        s = raw.strip()
        commented = bool(s.startswith("#"))
        body = COMMENTED.match(raw).group(1) if commented else raw
        h = HEADER.match(body)
        if h:
            try:
                parts = key_parts(h.group(2))
            except tomllib.TOMLDecodeError:
                parts = None
            if parts:
                cur, cur_optional = parts, commented
                trail = body.split("#", 1)[1].strip() if "#" in body.split("]", 1)[-1] else ""
                section(parts, h.group(1) == "[[", commented, " ".join(pending + ([trail] if trail else [])))
                pending, last_field = [], None
                i += 1
                continue
        m = KEYLINE.match(body)
        if m and (not commented or not body.startswith(" ")):
            text, j = body, i
            # a multi-line array: gather lines until it closes
            val, ok = None, False
            while j < len(lines):
                try:
                    val = tomllib.loads(text)
                    ok = True
                    break
                except tomllib.TOMLDecodeError:
                    j += 1
                    if j >= len(lines) or j - i > 30:
                        break
                    nxt = lines[j]
                    text += "\n" + (COMMENTED.match(nxt).group(1) if commented and nxt.strip().startswith("#") else nxt)
            if ok:
                kp = key_parts(m.group(2))
                v = val
                for k in kp:
                    v = v[k]
                trail = body[_code_end(body, m.end()):].strip().lstrip("#").strip()
                sec = section(cur, sections.get(cur, {}).get("array", False), cur_optional, "")
                f = sec["fields"].get(".".join(kp)) or {"key": ".".join(kp), "help": "", "default": v,
                                                  "optional": commented}
                hl = " ".join(pending + ([trail] if trail else []))
                if hl and not f["help"]:
                    f["help"] = hl
                sec["fields"][".".join(kp)] = f
                last_field, pending = f, []
                i = j + 1
                continue
        if commented:
            # an indented comment right under a setting continues that setting's note
            if last_field is not None and re.match(r"^\s*#\s{3,}", raw) and not pending:
                last_field["help"] = (last_field["help"] + " " + body.strip().lstrip("#").strip()).strip()
            elif body.strip() and not set(body.strip()) <= {"#"}:
                pending.append(body.strip().lstrip("#").strip())
        else:
            last_field = None
            if not s:
                pending = []                        # a blank line ends a comment block that led nowhere
        i += 1
    out = []
    for p in order:
        sec = sections[p]
        sec["fields"] = list(sec["fields"].values())
        if p == () and not sec["fields"]:
            continue
        out.append(sec)
    return {"sections": out}


# ---------------------------------------------------------------------------------------------- the API
def _current_text() -> tuple[str, bool]:
    if DEFAULT_CONFIG.exists():
        return DEFAULT_CONFIG.read_text(encoding="utf-8"), True
    if EXAMPLE_CONFIG.exists():
        return EXAMPLE_CONFIG.read_text(encoding="utf-8"), False
    return "", False


def _inline_paths(text: str) -> frozenset:
    data = tomllib.loads(text)
    _, blocks = layout(text)
    return frozenset(e.path for b in blocks for e in b.entries if isinstance(_get(data, e.path), dict))


def snapshot() -> dict:
    """What the SETTINGS screen shows."""
    text, exists = _current_text()
    data = tomllib.loads(text) if text else {}
    inline = _inline_paths(text) if text else frozenset()
    return {"exists": exists, "path": str(DEFAULT_CONFIG), "data": _for_page(mask(data), inline),
            "schema": example_schema(), "raw": masked_text(text, data) if text else "",
            "overrides": _overrides()}


def _for_page(d, inline, path=()):
    """Inline tables go to the page as TOML text, so they aren't mistaken for sections."""
    if isinstance(d, dict) and not ("$secret" in d):
        if path in inline:
            return {"$toml": dump_value(_plain(d))}
        return {k: _for_page(v, inline, path + (k,)) for k, v in d.items()}
    if isinstance(d, list) and d and all(isinstance(x, dict) and "$secret" not in x for x in d):
        return [_for_page(x, inline, path + (n,)) for n, x in enumerate(d)]
    return d


def _overrides() -> dict:
    """Settings Jarvis changed by voice (data/user_settings.json), which win over config.toml."""
    try:
        from . import settings
        raw = json.loads(settings.OVERRIDES.read_text(encoding="utf-8")) if settings.OVERRIDES.exists() else {}
        return {f"{settings.SETTINGS[k].section}.{settings.SETTINGS[k].field}": v
                for k, v in raw.items() if k in settings.SETTINGS}
    except Exception:  # noqa: BLE001
        return {}


def save(sent: dict | None = None, raw: str | None = None) -> dict:
    """Save the page's data (or its raw text); returns {"ok", "backup", "message"}."""
    with _lock:
        old_text, exists = _current_text()
        old = tomllib.loads(old_text) if old_text else {}
        if raw is not None:
            new_text = unmask_text(raw.replace("\r\n", "\n"), old)
            try:
                tomllib.loads(new_text)
            except tomllib.TOMLDecodeError as e:
                raise ConfigError(f"That isn't valid TOML: {e}") from None
        else:
            inline = _inline_paths(old_text) if old_text else frozenset()
            new = coerce(unmask(sent or {}, old, (), inline), old)
            new_text = render(old_text, new)
        return _commit(new_text, old_text, exists)


def apply_changes(changes: dict[str, Any]) -> dict:
    """Set settings by dotted name ({"assistant.name": "Jarvis", "llm.tunnel.ssh_host": "box"}); None removes
    one. Used by the setup wizard; comments and everything else in config.toml stay as they are."""
    with _lock:
        old_text, exists = _current_text()
        data = tomllib.loads(old_text) if old_text else {}
        new = json.loads(json.dumps(data, default=str))
        for dotted, value in changes.items():
            parts = dotted.split(".")
            d = new
            for p in parts[:-1]:
                if not isinstance(d.get(p), dict):
                    d[p] = {}
                d = d[p]
            if value is None:
                d.pop(parts[-1], None)
            else:
                d[parts[-1]] = value
        inline = _inline_paths(old_text) if old_text else frozenset()
        new = _reinline(new, inline)
        return _commit(render(old_text, coerce(new, data)), old_text, exists)


def _reinline(d, inline, path=()):
    if isinstance(d, dict):
        out = {k: _reinline(v, inline, path + (k,)) for k, v in d.items()}
        return Inline(out) if path in inline else out
    if isinstance(d, list):
        return [_reinline(x, inline, path + (n,)) for n, x in enumerate(d)]
    return d


def _commit(new_text: str, old_text: str, exists: bool) -> dict:
    """Check new_text loads, keep the old file in data/config_backups, then replace config.toml."""
    if new_text == old_text and exists:
        return {"ok": True, "changed": False, "message": "Nothing changed."}
    tmp = DEFAULT_CONFIG.with_suffix(".toml.new")
    tmp.write_text(new_text, encoding="utf-8", newline="\n")
    try:
        load_config(tmp)                              # Jarvis must be able to start with it
    except ConfigError:
        tmp.unlink(missing_ok=True)
        raise
    except Exception as e:  # noqa: BLE001
        tmp.unlink(missing_ok=True)
        raise ConfigError(f"{_name()} couldn't load that: {e}") from None
    backup = None
    if exists:
        BACKUPS.mkdir(parents=True, exist_ok=True)
        backup = BACKUPS / f"config-{datetime.now():%Y%m%d-%H%M%S}.toml"
        backup.write_text(old_text, encoding="utf-8", newline="\n")
        for old_b in sorted(BACKUPS.glob("config-*.toml"))[:-KEEP_BACKUPS]:
            old_b.unlink(missing_ok=True)
    os.replace(tmp, DEFAULT_CONFIG)
    log.info("config.toml saved from the HUD%s", f" (previous copy: {backup.name})" if backup else "")
    return {"ok": True, "changed": True, "backup": backup.name if backup else None,
            "message": f"Saved. Restart {_name()} to use the new settings."}
