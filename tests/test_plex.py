import httpx

from jarvis.tools import plex

LIBS = [{"key": "1", "title": "Movies", "type": "movie"}, {"key": "2", "title": "TV Shows", "type": "show"},
        {"key": "3", "title": "Music", "type": "artist"}, {"key": "4", "title": "Kids Movies", "type": "movie"},
        {"key": "5", "title": "Family Videos", "type": "movie"}]


def _plex(acts=()):
    calls = []

    def handler(req):
        assert req.headers["X-Plex-Token"] == "tok"
        calls.append(req.url.path)
        if req.url.path == "/library/sections":
            return httpx.Response(200, json={"MediaContainer": {"Directory": LIBS}})
        if req.url.path.endswith("/refresh"):
            return httpx.Response(200)
        if req.url.path == "/activities":
            return httpx.Response(200, json={"MediaContainer": {"Activity": list(acts)}})
        raise AssertionError(req.url)

    return plex.Plex("http://plex.lan:32400/", "tok", http=httpx.Client(transport=httpx.MockTransport(handler))), calls


def test_match_libraries():
    p, _ = _plex()
    t = lambda q: [x["title"] for x in p.match(LIBS, q)]           # noqa: E731
    assert t("Movies") == ["Movies"]                                 # exact name wins
    assert t("TV") == ["TV Shows"] and t("the TV shows library") == ["TV Shows"] and t("television") == ["TV Shows"]
    assert t("kids movies") == ["Kids Movies"]
    assert t("music and family videos") == ["Music", "Family Videos"]
    assert len(t("all")) == 5 and t("photos") == []


def test_scan_and_status():
    p, calls = _plex(acts=[{"type": "library.update.section", "title": "Scanning Movies", "progress": 40}])
    out = p.plex_scan("movies")
    assert out.startswith("Plex is scanning Movies for new files.") and "/library/sections/1/refresh" in calls
    assert "No Plex library matches 'photos'" in p.plex_scan("photos") and "TV Shows" in p.plex_scan("photos")
    assert p.plex_status().startswith("Scanning now: Scanning Movies (40%).")


def test_bad_token():
    p = plex.Plex("http://plex.lan", "x", http=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(401))))
    assert "refused the token" in p.plex_scan("movies")


REAL = ["Church Movies", "Disney", "Dreamworks", "Family Videos", "Hallmark Movies", "Movies", "Pixar Movies",
        "Sophie's Shows", "Church (TV)", "Courses", "TV Shows", "Wedding", "Family Audio", "Music",
        "Alaska 2021", "Disney 2024", "Hawaii 2021", "Mexico 2022"]


def test_match_real_library_names():
    libs = [{"key": str(i), "title": t, "type": "show" if "TV" in t or "Show" in t else "movie"}
            for i, t in enumerate(REAL)]
    p, _ = _plex()
    t = lambda q: [x["title"] for x in p.match(libs, q)]           # noqa: E731
    assert t("TV") == ["TV Shows"] and t("tv shows") == ["TV Shows"] and t("the TV library") == ["TV Shows"]
    assert t("movies") == ["Movies"] and t("music") == ["Music"]
    assert t("disney") == ["Disney"] and t("pixar") == ["Pixar Movies"] and t("hallmark") == ["Hallmark Movies"]
    assert t("church tv") == ["Church (TV)"] and t("sophie") == ["Sophie's Shows"]
    assert t("church") == ["Church Movies", "Church (TV)"]          # really two: both
    assert t("pixar and dreamworks") == ["Pixar Movies", "Dreamworks"]
    assert t("kids movies") == [] and t("pixar movies") == ["Pixar Movies"]
