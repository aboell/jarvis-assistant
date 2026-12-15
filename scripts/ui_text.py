"""List the HUD's on-screen English text, for translating it (src/jarvis/languages/ui/<code>.json).

Run: .venv\\Scripts\\python.exe scripts\\ui_text.py [code]
  without a code: prints every piece of text found (exact strings, then templates with {} for the parts
  that change);
  with a code: prints only what languages/ui/<code>.json doesn't translate yet.

It reads index.html and the scripts in src/jarvis/web/static: text between tags, title / placeholder /
aria-label attributes, and the scripts' quoted strings that look like words a person reads. It's a helper,
not a judge: it finds some code-looking strings and misses text built from pieces.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src" / "jarvis" / "web" / "static"
UI = ROOT / "src" / "jarvis" / "languages" / "ui"

ATTR = re.compile(r'\b(?:title|placeholder|aria-label|data-tip)="([^"$]*?)"')
TAGTEXT = re.compile(r">([^<>]+)<")
STR = re.compile(r'"((?:[^"\\\n]|\\.)*)"|\'((?:[^\'\\\n]|\\.)*)\'|`((?:[^`\\]|\\.)*)`', re.S)


def looks_like_words(s: str) -> bool:
    s = s.strip()
    if len(s) < 2 or not re.search(r"[A-Za-z]{2}", s):
        return False
    if re.fullmatch(r"[a-z0-9_.:/#-]+", s):                      # ids, classes, keys, paths
        return False
    if re.search(r"^(?:https?:|/api/|/static/|data:|#|\.|--)|[{};]\s*$|=>|\bfunction\b|\$\{|^\w+\(", s):
        return False
    if re.fullmatch(r"[a-z-]+(?:\s+[a-z-]+)*", s) and "-" in s:  # "btn primary", "cfg-in mi-pick"
        return False
    if re.fullmatch(r"(?:[\w-]+\s*:\s*[^;]+;?\s*)+", s) and ":" in s and not re.search(r"\s[a-z]+\s", s):
        return False                                             # inline CSS
    return True


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("\\n", " ").replace("\\'", "'").replace('\\"', '"')).strip()


def from_html(text: str, exact: set, templ: set) -> None:
    for m in ATTR.finditer(text):
        add(m.group(1), exact, templ)
    for m in TAGTEXT.finditer(text):
        add(m.group(1), exact, templ)


def add(s: str, exact: set, templ: set) -> None:
    s = norm(s)
    if not s or s.startswith("<"):
        return
    if "${" in s:
        t = re.sub(r"\$\{[^}]*\}", "{}", s)
        stat = re.sub(r"\{\}", "", t)
        if looks_like_words(stat) and not re.search(r"[<>=]", t):
            templ.add(t)
        return
    if looks_like_words(s) and not re.search(r"[<>]|\bclass=|=\"", s):
        exact.add(s)


REGEX_BEFORE = set("(,=:[!&|?{};+-*%<>~^") | {""}
REGEX_WORDS = {"return", "typeof", "case", "do", "else", "in", "of", "void", "yield", "await"}


def js_strings(code: str, i: int = 0, end_brace: bool = False):
    """The string literals in JavaScript code, in order: '...', "..." and `...` (with each ${...} written
    as "${}", and the strings inside it yielded too). Skips comments and regex literals, so an apostrophe
    in a comment or a quote in a /regex/ doesn't throw the rest of the file out of step.
    Yields (text, index after it); with end_brace, stops at the } closing a ${...}."""
    n, depth, prev = len(code), 0, ""
    while i < n:
        c = code[i]
        if c in " \t\r\n":
            i += 1
            continue
        if code.startswith("//", i):
            i = code.find("\n", i)
            i = n if i < 0 else i
            continue
        if code.startswith("/*", i):
            j = code.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        if c in "'\"":
            j, buf = i + 1, []
            while j < n and code[j] != c and code[j] != "\n":
                if code[j] == "\\" and j + 1 < n:
                    buf.append(code[j:j + 2])
                    j += 2
                    continue
                buf.append(code[j])
                j += 1
            yield "".join(buf), j
            i, prev = j + 1, "str"
            continue
        if c == "`":
            j, buf = i + 1, []
            while j < n and code[j] != "`":
                if code[j] == "\\" and j + 1 < n:
                    buf.append(code[j:j + 2])
                    j += 2
                elif code.startswith("${", j):
                    after = j + 2
                    for s, after in js_strings(code, j + 2, end_brace=True):
                        if s is None:
                            break
                        yield s, after
                    buf.append("${}")
                    j = after + 1
                else:
                    buf.append(code[j])
                    j += 1
            yield "".join(buf), j
            i, prev = j + 1, "str"
            continue
        if c == "/" and (prev in REGEX_BEFORE or prev in REGEX_WORDS):
            j, in_class = i + 1, False
            while j < n and code[j] != "\n":
                if code[j] == "\\":
                    j += 2
                    continue
                if code[j] == "[":
                    in_class = True
                elif code[j] == "]":
                    in_class = False
                elif code[j] == "/" and not in_class:
                    break
                j += 1
            i, prev = j + 1, "regex"
            continue
        if c.isalnum() or c in "_$":
            j = i
            while j < n and (code[j].isalnum() or code[j] in "_$"):
                j += 1
            prev, i = code[i:j], j
            continue
        if end_brace:
            if c == "{":
                depth += 1
            elif c == "}":
                if depth == 0:
                    yield None, i
                    return
                depth -= 1
        prev, i = c, i + 1


def scan() -> tuple[set, set]:
    exact, templ = set(), set()
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    html = re.sub(r"<script.*?</script>|<style.*?</style>", "", html, flags=re.S)
    from_html(html, exact, templ)
    # SETTINGS' help notes: the comments in config.example.toml, shown under each setting
    sys.path.insert(0, str(ROOT / "src"))
    from jarvis.config_editor import example_schema

    for sec in example_schema(ROOT / "config.example.toml")["sections"]:
        fields = sec["fields"].values() if isinstance(sec["fields"], dict) else sec["fields"]
        for h in [sec.get("help")] + [f.get("help") for f in fields]:
            if h and looks_like_words(h):
                exact.add(h)
    for f in sorted(STATIC.glob("*.js")):
        code = f.read_text(encoding="utf-8")
        for s, _ in js_strings(code):
            if s is None:
                continue
            if "<" in s and ">" in s:                             # an HTML snippet: its text and attributes
                from_html(re.sub(r"\$\{[^}]*\}", lambda x: x.group(0).replace("<", "").replace(">", ""), s),
                          exact, templ)
            else:
                add(s, exact, templ)
    return exact, templ


def main() -> None:
    exact, templ = scan()
    code = sys.argv[1] if len(sys.argv) > 1 else None
    if code:
        have = json.loads((UI / f"{code}.json").read_text(encoding="utf-8"))
        done = set(have.get("text", {}))
        pats = [re.compile(p) for p, _ in have.get("patterns", [])]
        exact = {s for s in exact if s not in done and not any(p.fullmatch(s) for p in pats)}
        templ = {t for t in templ if t not in have.get("templates", {})}
    print(json.dumps({"exact": sorted(exact), "templates": sorted(templ)}, ensure_ascii=False, indent=1))
    print(f"{len(exact)} strings, {len(templ)} templates", file=sys.stderr)


if __name__ == "__main__":
    main()
