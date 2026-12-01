"""Movies and TV through Radarr and Sonarr: look up titles, add them and start the download search
right away (after a spoken yes), and report what's downloading.

Config (config.toml, gitignored; the API key is under Settings -> General -> Security):

    [radarr]
    url = "http://movies.example.lan"
    api_key = "..."
    # quality_profile = "HD-1080p"     # optional: by name; default = the one most of the library uses
    # root_folder = "/movies"          # optional; default = the one most of the library uses

    [sonarr]
    url = "http://tv.example.lan"
    api_key = "..."

Tools: media_search (info), media_download (adds / searches, confirmed first), media_queue.
Both services speak the same v3 API (Sonarr v3 and v4, Radarr v3+).
"""

from __future__ import annotations

import logging
import re
from collections import Counter

import httpx

from . import ToolRegistry, confirm_action, params

log = logging.getLogger(__name__)

MOVIE, SHOW = "movie", "show"


class Arr:
    """One Radarr (kind=movie) or Sonarr (kind=show) server."""

    def __init__(self, kind: str, url: str, api_key: str, quality_profile: str = "", root_folder: str = "",
                 http: httpx.Client | None = None):
        self.kind = kind
        self.url = url.rstrip("/")
        self.http = http or httpx.Client(timeout=20)
        self.headers = {"X-Api-Key": api_key}
        self.want_profile, self.want_root = quality_profile.strip(), root_folder.strip()
        self.item = "movie" if kind == MOVIE else "series"
        self.app = "Radarr" if kind == MOVIE else "Sonarr"
        self._defaults: tuple[int, str] | None = None

    def get(self, path: str, **p):
        r = self.http.get(f"{self.url}/api/v3/{path}", params=p, headers=self.headers)
        r.raise_for_status()
        return r.json()

    def send(self, method: str, path: str, body):
        r = self.http.request(method, f"{self.url}/api/v3/{path}", json=body, headers=self.headers)
        if r.status_code >= 400:
            detail = r.text[:300]
            try:
                j = r.json()
                detail = "; ".join(e.get("errorMessage", "") for e in j) if isinstance(j, list) else \
                    j.get("message") or detail
            except ValueError:
                pass
            raise RuntimeError(f"{self.app} said {r.status_code}: {detail}")
        return r.json() if r.content else {}

    # ---- lookups
    def lookup(self, term: str) -> list[dict]:
        return self.get(f"{self.item}/lookup", term=term) or []

    def library(self) -> list[dict]:
        return self.get(self.item) or []

    def defaults(self) -> tuple[int, str]:
        """(quality profile id, root folder path) for new titles: from config, else what most of the
        library already uses, else the first one."""
        if self._defaults:
            return self._defaults
        profiles = self.get("qualityprofile")
        roots = [r["path"] for r in self.get("rootfolder")]
        if not profiles or not roots:
            raise RuntimeError(f"{self.app} has no quality profile or root folder set up")
        lib = self.library()
        pid = next((p["id"] for p in profiles if p["name"].lower() == self.want_profile.lower()), None) \
            if self.want_profile else None
        if pid is None:
            used = Counter(i.get("qualityProfileId") for i in lib)
            pid = next((p for p, _ in used.most_common() if any(q["id"] == p for q in profiles)), profiles[0]["id"])
        root = self.want_root if self.want_root in roots else None
        if root is None:
            used = Counter(next((r for r in roots if str(i.get("path", "")).startswith(r)), None) for i in lib)
            used.pop(None, None)
            root = used.most_common(1)[0][0] if used else roots[0]
        self._defaults = (pid, root)
        return self._defaults

    def _language_profile(self) -> int | None:
        """Sonarr v3 needs a language profile; v4 has none (404)."""
        try:
            lp = self.get("languageprofile")
            return lp[0]["id"] if lp else None
        except httpx.HTTPStatusError:
            return None

    # ---- actions
    def add(self, found: dict, season: int | None = None) -> dict:
        pid, root = self.defaults()
        body = {**found, "qualityProfileId": pid, "rootFolderPath": root, "monitored": True}
        body.pop("id", None)
        if self.kind == MOVIE:
            body.update(minimumAvailability="released", addOptions={"searchForMovie": True})
        else:
            lang = self._language_profile()
            if lang is not None:
                body["languageProfileId"] = lang
            body["seasonFolder"] = True
            if season is None:
                body["addOptions"] = {"monitor": "all", "searchForMissingEpisodes": True}
            else:      # only that season: add without searching, then monitor + search it
                body["addOptions"] = {"monitor": "none", "searchForMissingEpisodes": False}
        added = self.send("POST", self.item, body)
        if self.kind == SHOW and season is not None:
            self.search_season(added, season)
        return added

    def search(self, item: dict) -> None:
        if self.kind == MOVIE:
            self.send("POST", "command", {"name": "MoviesSearch", "movieIds": [item["id"]]})
        else:
            self.send("POST", "command", {"name": "SeriesSearch", "seriesId": item["id"]})

    def search_season(self, series: dict, season: int) -> None:
        """Monitor one season (the season and its episodes) and search for it."""
        sid = series["id"]
        s = self.get(f"series/{sid}")
        for x in s.get("seasons", []):
            if x["seasonNumber"] == season:
                x["monitored"] = True
        self.send("PUT", f"series/{sid}", s)
        eps = [e["id"] for e in self.get("episode", seriesId=sid) if e.get("seasonNumber") == season]
        if eps:
            self.send("PUT", "episode/monitor", {"episodeIds": eps, "monitored": True})
        self.send("POST", "command", {"name": "SeasonSearch", "seriesId": sid, "seasonNumber": season})

    def queue(self) -> list[dict]:
        extra = {"includeMovie": "true"} if self.kind == MOVIE else {"includeSeries": "true", "includeEpisode": "true"}
        data = self.get("queue", pageSize=50, **extra)
        return data.get("records", []) if isinstance(data, dict) else data


def _label(x: dict) -> str:
    return f"{x.get('title', '?')}" + (f" ({x['year']})" if x.get("year") else "")


def _size(b: float) -> str:
    return f"{b / 1e9:.1f} GB" if b >= 1e9 else f"{round(b / 1e6)} MB"


def _timeleft(t: str) -> str:
    """Radarr/Sonarr 'D.HH:MM:SS' or 'HH:MM:SS' -> '2 days 18 hours' / '9 hours 36 minutes' / '12 minutes'."""
    m = re.fullmatch(r"(?:(\d+)\.)?(\d+):(\d+):(\d+)", (t or "").strip())
    if not m:
        return t or ""
    d, h, mi = int(m.group(1) or 0), int(m.group(2)), int(m.group(3))
    unit = lambda n, w: f"{n} {w}{'s' if n != 1 else ''}"           # noqa: E731
    if d:
        return unit(d, "day") + (f" {unit(h, 'hour')}" if h else "")
    if h:
        return unit(h, "hour") + (f" {unit(mi, 'minute')}" if mi else "")
    return unit(max(1, mi), "minute")


STATES = {"importBlocked": "finished, but the import is blocked (needs a look in the app)",
          "importPending": "finished, importing", "importing": "importing", "failedPending": "failed",
          "failed": "failed", "delay": "waiting (delay profile)", "queued": "queued", "paused": "paused"}


def _seasons(x: dict) -> list[int]:
    return sorted(s["seasonNumber"] for s in x.get("seasons", []) if s.get("seasonNumber", 0) > 0)


class Media:
    def __init__(self, reg: ToolRegistry, movies: Arr | None, shows: Arr | None):
        self.reg, self.movies, self.shows = reg, movies, shows

    def _servers(self, kind: str) -> list[Arr]:
        k = (kind or "").lower()
        if k.startswith(("movie", "film")):
            return [a for a in (self.movies,) if a]
        if k.startswith(("show", "tv", "series", "season", "episode")):
            return [a for a in (self.shows,) if a]
        return [a for a in (self.movies, self.shows) if a]

    def _find(self, title: str, kind: str, year: int | None) -> tuple[Arr, dict, list[dict]] | str:
        """Best match: (server, item, other candidates), or an error message."""
        servers = self._servers(kind)
        if not servers:
            return f"NOT AVAILABLE: {'Radarr' if kind.startswith('movie') else 'Sonarr'} isn't set up."
        best = []
        for a in servers:
            try:
                res = a.lookup(title)
            except Exception as e:
                log.warning("%s lookup failed: %s", a.app, e)
                return f"Error: {a.app} didn't answer ({type(e).__name__}). Tell the user to try again."
            if year:
                res = [r for r in res if abs(int(r.get("year") or 0) - int(year)) <= 1] or res
            best += [(a, r) for r in res[:5]]
        if not best:
            return f"Nothing called {title!r} found in {' or '.join(a.app for a in servers)}."
        norm = lambda s: re.sub(r"[^a-z0-9]", "", s.lower())           # noqa: E731
        exact = [b for b in best if norm(b[1].get("title", "")) == norm(title)]
        a, item = (exact or best)[0]
        others = [r for x, r in best if r is not item][:3]
        if item.get("id"):
            # a lookup result doesn't say what's on disk (hasFile / episode counts): the library record does
            try:
                item = {**item, **a.get(f"{a.item}/{item['id']}")}
            except Exception as e:
                log.warning("%s library record failed: %s", a.app, e)
        return a, item, others

    def _state(self, a: Arr, item: dict) -> str:
        """What the library knows: not added / downloaded / missing (+ episode counts for shows)."""
        if not item.get("id"):
            return "not in the library yet"
        if a.kind == MOVIE:
            return "already downloaded" if item.get("hasFile") else "in the library but not downloaded yet"
        st = item.get("statistics") or {}
        have, total = st.get("episodeFileCount", 0), st.get("totalEpisodeCount") or st.get("episodeCount", 0)
        return f"in the library, {have} of {total} episodes downloaded" if total else "in the library"

    # ---- tools
    def media_search(self, title: str, kind: str = "", year: int | None = None, **_) -> str:
        found = self._find((title or "").strip(), kind, year)
        if isinstance(found, str):
            return found
        a, item, others = found
        what = "movie" if a.kind == MOVIE else "TV show"
        out = f"Best match ({what}): {_label(item)}: {self._state(a, item)}."
        if a.kind == SHOW and _seasons(item):
            out += f" {len(_seasons(item))} seasons."
        if item.get("overview"):
            out += f" About: {item['overview'][:220]}"
        if others:
            out += " Other matches: " + "; ".join(_label(o) for o in others) + "."
        state = self._state(a, item)
        if state == "already downloaded":
            return out + " Nothing to download."
        return out + (" If the user wants it, call media_download (it does the read-back and asks yes/no "
                      "itself, so don't ask first).")

    def media_download(self, title: str, kind: str = "", year: int | None = None, season: int | None = None) -> str:
        title = (title or "").strip()
        if not title:
            return "Error: say which movie or show."
        if season is not None and not kind:
            kind = SHOW
        found = self._find(title, kind, year)
        if isinstance(found, str):
            return found
        a, item, others = found
        label = _label(item)
        alt = (" (Other matches: " + "; ".join(_label(o) for o in others) + ". If the user meant one of those, "
               "call again with the year.)") if others else ""
        if a.kind == MOVIE:
            if item.get("id") and item.get("hasFile"):
                return f"{label} is already downloaded in Radarr; nothing to do."
            if item.get("id"):
                question = f"{label} is already in Radarr but not downloaded. Search for it again now?"
                run = lambda: self._run(lambda: a.search(item), f"Searching for {label} now.")   # noqa: E731
            else:
                question = f"Add the movie {label} to Radarr and start downloading it now?"
                run = lambda: self._run(lambda: a.add(item), f"Added {label}; Radarr is searching for it now.")  # noqa: E731
        else:
            seasons = _seasons(item)
            if season is not None and seasons and season not in seasons:
                return f"{label} has seasons {seasons[0]} to {seasons[-1]}; there's no season {season}."
            part = f"season {season} of " if season is not None else (
                f"all {len(seasons)} seasons of " if len(seasons) > 1 else "")
            if item.get("id"):
                question = f"{label} is already in Sonarr. Search for {part or 'missing episodes of '}it now?"
                do = (lambda: a.search_season(item, season)) if season is not None else (lambda: a.search(item))
            else:
                question = f"Add {part}the show {label} to Sonarr and start downloading now?"
                do = lambda: a.add(item, season)                                   # noqa: E731
            run = lambda: self._run(do, f"Done: Sonarr is searching for {part}{label} now.")  # noqa: E731
        return confirm_action(self.reg, question, run, "Okay, sir, I won't download it.") + alt

    @staticmethod
    def _run(fn, ok: str) -> str:
        try:
            fn()
        except Exception as e:
            log.warning("media action failed: %s", e)
            return f"Error: it didn't work: {e}"
        log.warning("media: %s", ok)
        return ok

    def media_queue(self) -> str:
        # sorted into plain groups, so the summary can't call a stalled or 3-days-left download "nearly done"
        buckets: dict[str, list[str]] = {"active": [], "stalled": [], "done": [], "other": []}
        errors = []
        for a in (self.movies, self.shows):
            if not a:
                continue
            try:
                recs = a.queue()
            except Exception as e:
                errors.append(f"{a.app} didn't answer ({type(e).__name__})")
                continue
            groups: dict[str, list[dict]] = {}
            for r in recs:
                name = _label(r.get("movie") or {}) if a.kind == MOVIE else (r.get("series") or {}).get("title", "")
                groups.setdefault(name or r.get("title", "?"), []).append(r)
            for name, rs in groups.items():
                size = sum(float(r.get("size") or 0) for r in rs)
                left = sum(float(r.get("sizeleft") or 0) for r in rs)
                pct = round(100 * (1 - left / size)) if size else 0
                eps = f" ({len(rs)} episodes)" if a.kind == SHOW and len(rs) > 1 else ""
                state = rs[0].get("trackedDownloadState") or rs[0].get("status") or ""
                warn = next((m for r in rs for m in [r.get("errorMessage")] if m), "")
                txt = f"{name}{eps}" + (f" ({pct}% of {_size(size)})" if size else "")
                if state.startswith("import") or (size and not left):
                    buckets["done"].append(f"{txt}: {STATES.get(state, 'finished, importing')}")
                elif warn and "stall" in warn.lower():
                    buckets["stalled"].append(txt)
                elif warn or state in ("failed", "failedPending"):
                    buckets["other"].append(f"{txt}: {warn[:80] or 'failed'}")
                elif rs[0].get("timeleft") and left:
                    buckets["active"].append(f"{txt}, about {_timeleft(rs[0]['timeleft'])} left")
                else:
                    buckets["other"].append(f"{txt}: {STATES.get(state, state or 'queued')}")
        total = sum(len(v) for v in buckets.values())
        err = (" " + "; ".join(errors) + ".") if errors else ""
        if not total:
            return "Nothing is downloading right now." + err
        parts = [f"{total} in the download queue."]
        heads = {"active": "Downloading", "stalled": "Stalled (no connections, not progressing)",
                 "done": "Finished", "other": "Problems"}
        for k, head in heads.items():
            if buckets[k]:
                parts.append(f"{head} ({len(buckets[k])}): " + "; ".join(buckets[k]) + ".")
        return " ".join(parts) + err + " Summarize in two or three short sentences using these groups."


def register(reg: ToolRegistry, cfg) -> Media | None:
    def server(section: str, kind: str) -> Arr | None:
        c = cfg.raw.get(section, {})
        url, key = str(c.get("url", "")).strip(), str(c.get("api_key", "")).strip()
        if not url or not key:
            return None
        return Arr(kind, url, key, str(c.get("quality_profile", "")), str(c.get("root_folder", "")))

    movies, shows = server("radarr", MOVIE), server("sonarr", SHOW)
    if not movies and not shows:
        return None
    m = Media(reg, movies, shows)
    have = " and ".join(x for x, a in (("movies (Radarr)", movies), ("TV shows (Sonarr)", shows)) if a)
    kind = {"type": "string", "enum": ["movie", "show", ""],
            "description": "movie or show; empty if the user didn't say"}
    reg.add("media_search",
            f"Look up a title in the user's media server for {have}: is it in the library, downloaded, "
            "how many seasons. Only for questions ('do we have ...?', 'is ... downloaded?'); when the user "
            "asks to download / get / add something, call media_download directly instead.",
            params({"title": {"type": "string"}, "kind": kind, "year": {"type": "integer"}}, ["title"]),
            m.media_search)
    reg.add("media_download",
            f"Download a movie or TV show ({have}): 'download ...', 'get ...', 'add ...'. Adds it and starts "
            "the search right away, after its own read-back and yes/no (don't ask the user first, and don't "
            "call media_search first). season: only that season of a show. year: to pick between remakes.",
            params({"title": {"type": "string"}, "kind": kind, "year": {"type": "integer"},
                    "season": {"type": "integer"}}, ["title"]),
            m.media_download)
    reg.add("media_queue", "What's downloading right now in Radarr / Sonarr, with progress and time left.",
            params({}), m.media_queue)
    return m
