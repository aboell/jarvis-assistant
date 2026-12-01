import json

import httpx

from jarvis.tools import ToolRegistry
from jarvis.tools import media

DUNE = {"title": "Dune: Part Two", "year": 2024, "tmdbId": 693134, "overview": "Paul unites with the Fremen."}
DUNE84 = {"title": "Dune", "year": 1984, "tmdbId": 841}
SLOW = {"title": "Slow Horses", "year": 2022, "tvdbId": 1, "seasons": [{"seasonNumber": n} for n in range(0, 6)]}


class FakeArr:
    """A tiny Radarr/Sonarr: lookup, library, profiles, add, commands, queue."""

    def __init__(self, kind, lookup, library=(), queue=(), v4=True):
        self.kind, self.lookup, self.library, self.queue, self.v4 = kind, list(lookup), list(library), list(queue), v4
        self.posts, self.puts = [], []
        self.records = {}          # library records by id (what's on disk)

    def __call__(self, req: httpx.Request):
        assert req.headers["X-Api-Key"] == "k" * 32
        p, item = req.url.path, ("movie" if self.kind == "movie" else "series")
        if req.method == "GET":
            if p.endswith("/lookup"):
                return httpx.Response(200, json=self.lookup)
            if p == f"/api/v3/{item}":
                return httpx.Response(200, json=self.library)
            if p.endswith("/qualityprofile"):
                return httpx.Response(200, json=[{"id": 1, "name": "Any"}, {"id": 4, "name": "HD-1080p"}])
            if p.endswith("/rootfolder"):
                return httpx.Response(200, json=[{"path": "/data/a"}, {"path": "/data/media"}])
            if p.endswith("/languageprofile"):
                return httpx.Response(404) if self.v4 else httpx.Response(200, json=[{"id": 7}])
            if p.endswith("/queue"):
                return httpx.Response(200, json={"records": self.queue})
            if p.startswith("/api/v3/movie/"):
                return httpx.Response(200, json=self.records.get(int(p.rsplit("/", 1)[1]), {}))
            if p.startswith("/api/v3/series/"):
                return httpx.Response(200, json={"id": 9, "seasons": [{"seasonNumber": n, "monitored": False}
                                                                      for n in range(1, 6)]})
            if p == "/api/v3/episode":
                return httpx.Response(200, json=[{"id": 100 + n, "seasonNumber": 1 + n // 10} for n in range(50)])
        body = json.loads(req.content) if req.content else None
        if req.method == "POST":
            self.posts.append((p, body))
            return httpx.Response(201, json={**(body or {}), "id": 9})
        if req.method == "PUT":
            self.puts.append((p, body))
            return httpx.Response(202, json=body)
        raise AssertionError(req)


def _media(movies=None, shows=None, remote=False, said_yes=True):
    asked = []
    reg = ToolRegistry(confirm=lambda q: asked.append(q) or said_yes)
    reg.remote = remote

    def arr(kind, fake):
        if fake is None:
            return None
        return media.Arr(kind, "http://arr.lan/", "k" * 32, http=httpx.Client(transport=httpx.MockTransport(fake)))

    return media.Media(reg, arr("movie", movies), arr("show", shows)), reg, asked


def test_download_movie_asks_then_adds_and_searches():
    radarr = FakeArr("movie", [DUNE, DUNE84], library=[{"qualityProfileId": 4, "path": "/data/media/X (2001)"}] * 3)
    m, reg, asked = _media(movies=radarr)
    out = m.media_download("Dune Part Two", kind="movie")
    assert asked == ["Add the movie Dune: Part Two (2024) to Radarr and start downloading it now?"]
    assert out.startswith("Added Dune: Part Two (2024); Radarr is searching") and "Dune (1984)" in out
    path, body = radarr.posts[0]
    assert path == "/api/v3/movie" and body["tmdbId"] == 693134
    assert body["qualityProfileId"] == 4 and body["rootFolderPath"] == "/data/media"   # what the library uses
    assert body["addOptions"] == {"searchForMovie": True} and body["monitored"] is True


def test_download_declined_or_from_car_waits_for_yes():
    radarr = FakeArr("movie", [DUNE])
    m, reg, asked = _media(movies=radarr, said_yes=False)
    assert m.media_download("Dune Part Two").startswith("Not done")
    assert radarr.posts == []
    m, reg, asked = _media(movies=radarr, remote=True)
    out = m.media_download("Dune Part Two")
    assert out.startswith("WAITING FOR CONFIRMATION") and radarr.posts == []
    assert reg.pending_remote["run"]().startswith("Added") and radarr.posts        # the user's "yes"


def test_already_downloaded_or_missing_movie():
    m, *_ = _media(movies=FakeArr("movie", [{**DUNE, "id": 5, "hasFile": True}]))
    assert "already downloaded" in m.media_download("Dune Part Two")
    radarr = FakeArr("movie", [{**DUNE, "id": 5, "hasFile": False}])
    m, reg, asked = _media(movies=radarr)
    assert "Searching for Dune: Part Two (2024) now" in m.media_download("Dune Part Two")
    assert "already in Radarr but not downloaded" in asked[0]
    assert radarr.posts == [("/api/v3/command", {"name": "MoviesSearch", "movieIds": [5]})]


def test_year_picks_between_remakes():
    m, reg, asked = _media(movies=FakeArr("movie", [DUNE, DUNE84]))
    m.media_download("Dune", year=1984)
    assert "Dune (1984)" in asked[0]


def test_show_whole_and_one_season():
    sonarr = FakeArr("show", [SLOW], v4=False)
    m, reg, asked = _media(shows=sonarr)
    m.media_download("Slow Horses", kind="show")
    assert asked == ["Add all 5 seasons of the show Slow Horses (2022) to Sonarr and start downloading now?"]
    body = sonarr.posts[0][1]
    assert body["addOptions"] == {"monitor": "all", "searchForMissingEpisodes": True}
    assert body["languageProfileId"] == 7                     # Sonarr v3 needs one

    sonarr = FakeArr("show", [SLOW])
    m, reg, asked = _media(shows=sonarr)
    out = m.media_download("Slow Horses", season=3)
    assert "season 3 of the show Slow Horses" in asked[0] and "searching for season 3" in out
    assert sonarr.posts[0][1]["addOptions"]["monitor"] == "none" and "languageProfileId" not in sonarr.posts[0][1]
    assert sonarr.posts[-1] == ("/api/v3/command", {"name": "SeasonSearch", "seriesId": 9, "seasonNumber": 3})
    eps = [b for p, b in sonarr.puts if p == "/api/v3/episode/monitor"][0]
    assert len(eps["episodeIds"]) == 10                       # only season 3's episodes
    assert "no season 9" in m.media_download("Slow Horses", season=9)


def test_search_and_queue():
    m, *_ = _media(movies=FakeArr("movie", [{**DUNE, "id": 5, "hasFile": True}]),
                   shows=FakeArr("show", [], queue=[
                       {"series": {"title": "Slow Horses"}, "size": 2e9, "sizeleft": 5e8, "timeleft": "00:12:00",
                        "trackedDownloadState": "downloading"},
                       {"series": {"title": "Slow Horses"}, "size": 2e9, "sizeleft": 1.5e9, "timeleft": "00:40:00"}]))
    assert "Dune: Part Two (2024): already downloaded" in m.media_search("dune part two")
    q = m.media_queue()
    assert "Downloading (1): Slow Horses (2 episodes) (50% of 4.0 GB), about 12 minutes left" in q


def test_not_configured():
    m, *_ = _media(movies=FakeArr("movie", [DUNE]))
    assert m.media_download("Slow Horses", kind="show").startswith("NOT AVAILABLE")
    reg = ToolRegistry()
    cfg = type("C", (), {"raw": {"radarr": {"url": "http://x", "api_key": ""}}})()
    assert media.register(reg, cfg) is None and reg.get("media_download") is None


def test_timeleft_and_states():
    assert media._timeleft("2.17:51:13") == "2 days 17 hours"
    assert media._timeleft("09:35:56") == "9 hours 35 minutes"
    assert media._timeleft("00:00:20") == "1 minute"


def test_lookup_result_is_checked_against_the_library_record():
    # Radarr's lookup has the library id but no hasFile: it must not look "not downloaded"
    radarr = FakeArr("movie", [{**DUNE, "id": 5}])
    radarr.records[5] = {"id": 5, "hasFile": True}
    m, reg, asked = _media(movies=radarr)
    assert "already downloaded" in m.media_search("Dune Part Two")
    assert "already downloaded" in m.media_download("Dune Part Two") and asked == [] and radarr.posts == []
