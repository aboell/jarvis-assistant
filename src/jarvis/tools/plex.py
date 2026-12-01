"""Plex: scan a library for new files ("scan the Movies library", "refresh Plex TV").

Config:
    [plex]
    url = "http://192.168.1.20:32400"
    token = "..."        # X-Plex-Token (Plex Web: a title's ... > Get Info > View XML, the token= in the URL)

Uses the server's own API: GET /library/sections (libraries), GET /library/sections/<id>/refresh
(scan for new / changed files; the same as "Scan Library Files"), GET /activities (scans running).
"""

from __future__ import annotations

import logging
import re
import time

import httpx

from . import ToolRegistry, params

log = logging.getLogger(__name__)

KINDS = {"movie": "movies", "show": "TV shows", "artist": "music", "photo": "photos"}
GENERIC = {"tv", "show", "television", "series", "movie", "film", "music", "video", "audio"}


def describe_session(m: dict) -> str:
    """One Plex session in words, from Plex's own fields only."""
    kind, title = m.get("type"), m.get("title") or "something"
    if kind == "episode":
        what = f"{m.get('grandparentTitle') or 'a show'}, season {m.get('parentIndex')} episode {m.get('index')} “{title}”"
    elif kind == "movie":
        what = title + (f" ({m['year']})" if m.get("year") else "")
    elif kind == "track":
        what = f"{title} by {m.get('grandparentTitle') or m.get('originalTitle') or 'an unknown artist'}"
    else:
        what = title
    state = ((m.get("Player") or {}).get("state") or "playing").lower()
    pos, length = m.get("viewOffset"), m.get("duration")
    at = f" ({round(pos / 60000)} of {round(length / 60000)} min)" if pos is not None and length else ""
    return f"{'paused on' if state == 'paused' else 'playing'} {what}{at}"


def _words(s: str) -> set[str]:
    return {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in re.findall(r"[a-z0-9]+", s.lower())}


class Plex:
    def __init__(self, url: str, token: str, http: httpx.Client | None = None):
        self.url = url.rstrip("/")
        self.http = http or httpx.Client(timeout=15, verify=False)
        self.headers = {"X-Plex-Token": token, "Accept": "application/json"}

    def _get(self, path: str, **p):
        r = self.http.get(self.url + path, params=p, headers=self.headers)
        if r.status_code == 401:
            raise PermissionError("Plex refused the token ([plex] token in config.toml)")
        r.raise_for_status()
        return r.json() if r.content and "json" in r.headers.get("content-type", "") else {}

    def sessions(self) -> list[dict]:
        """What Plex is playing right now, on every player (cached 10 s: a HOME refresh asks for each TV)."""
        hit = getattr(self, "_sessions", None)
        if hit and time.time() - hit[0] < 10:
            return hit[1]
        rows = (self._get("/status/sessions").get("MediaContainer") or {}).get("Metadata") or []
        self._sessions = (time.time(), rows)
        return rows

    def now_playing(self, name: str = "", host: str = "") -> str:
        """What one player (a TV, by its IP address or Plex player name) is playing:
        'playing Nobody Wants This, season 2 episode 6 "Anything Can Happen" (16 of 28 min)', or ''."""
        norm = lambda s: re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()  # noqa: E731
        for m in self.sessions():
            pl = m.get("Player") or {}
            if not ((host and pl.get("address") == host) or (name and norm(pl.get("title")) == norm(name))):
                continue
            return describe_session(m)
        return ""

    def libraries(self) -> list[dict]:
        return [{"key": d["key"], "title": d["title"], "type": d.get("type", "")}
                for d in self._get("/library/sections").get("MediaContainer", {}).get("Directory", [])]

    def match(self, libs: list[dict], asked: str) -> list[dict]:
        low = (asked or "").strip().lower()
        if not low or re.fullmatch(r"(all|every(thing| library)?|all (the |my )?librar(y|ies))", low):
            return libs
        exact = [x for x in libs if x["title"].lower() == low]
        if exact:
            return exact
        out = []
        for part in re.split(r",|\band\b|&", low):
            part = part.strip()
            hit = [x for x in libs if x["title"].lower() == part]       # "disney" -> Disney, not Disney 2024
            if not hit:
                want = _words(part) - {"the", "library", "librarie", "plex", "my", "scan", "refresh"}
                want |= {"tv"} if want & {"show", "series", "television"} else set()
                want |= {"movie"} if "film" in want else set()
                if not want:
                    continue
                # best by title words; the library type ("movies", "TV shows") only if no title matches
                # a specific word ("kids", "pixar") must match; "kids movies" isn't any library with "movies"
                key_words = (want - GENERIC) or want
                # specific words count most; generic ones ("TV" in "church TV") break ties
                score = {x["key"]: 10 * len(key_words & _words(x["title"])) + len(want & _words(x["title"]))
                         for x in libs}
                if want - GENERIC and not any(key_words & _words(x["title"]) for x in libs):
                    continue
                top = max(score.values(), default=0)
                hit = [x for x in libs if top and score[x["key"]] == top] or [
                    x for x in libs if want & _words(KINDS.get(x["type"], ""))]
                # "TV" / "movies" / "music" mean the plain library (TV Shows), not Church (TV)
                if want <= GENERIC:
                    hit = [x for x in hit if _words(x["title"]) <= GENERIC] or hit
            out += [x for x in hit if x not in out]
        return out

    def scanning(self) -> list[str]:
        acts = self._get("/activities").get("MediaContainer", {}).get("Activity", [])
        return [f"{a.get('title', 'scan')} ({a.get('progress', 0)}%)" for a in acts
                if str(a.get("type", "")).startswith("library")]

    # ---- tools
    def plex_scan(self, library: str = "") -> str:
        try:
            libs = self.libraries()
        except Exception as e:
            log.warning("Plex failed: %s", e)
            return f"Error: Plex didn't answer ({e if isinstance(e, PermissionError) else type(e).__name__})."
        picked = self.match(libs, library)
        if not picked:
            return (f"No Plex library matches {library!r}. The libraries are: "
                    + ", ".join(x["title"] for x in libs) + ". Ask which one.")
        done, failed = [], []
        for x in picked:
            try:
                self._get(f"/library/sections/{x['key']}/refresh")
                done.append(x["title"])
            except Exception as e:
                log.warning("Plex scan of %s failed: %s", x["title"], e)
                failed.append(x["title"])
        if done:
            log.warning("Plex scan started: %s", ", ".join(done))
        out = (f"Plex is scanning {', '.join(done)} for new files." if done else "") + (
            f" Couldn't start a scan of {', '.join(failed)}." if failed else "")
        return out.strip() + " Confirm in a few words."

    def plex_status(self) -> str:
        try:
            libs = self.libraries()
            busy = self.scanning()
        except Exception as e:
            return f"Error: Plex didn't answer ({e if isinstance(e, PermissionError) else type(e).__name__})."
        return ((f"Scanning now: {'; '.join(busy)}." if busy else "No library scan is running.") +
                " Libraries: " + ", ".join(f"{x['title']} ({KINDS.get(x['type'], x['type'])})" for x in libs) + ".")


def register(reg: ToolRegistry, cfg) -> Plex | None:
    c = cfg.raw.get("plex", {})
    url, token = str(c.get("url", "")).strip(), str(c.get("token", "")).strip()
    if not url or not token:
        return None
    p = Plex(url, token)
    reg.add("plex_scan",
            "Tell Plex to scan a library for new or changed files ('scan the Movies library', 'refresh Plex "
            "TV', 'update Plex'). library: its name (or 'movies', 'TV', 'music'), several joined with 'and', "
            "or 'all'.",
            params({"library": {"type": "string"}}, ["library"]), p.plex_scan)
    reg.add("plex_status", "Plex: is a library scan running, and what libraries there are.", params({}),
            p.plex_status)
    return p
