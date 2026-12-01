import httpx

from jarvis.tools import qbit

TORRENTS = [
    {"name": "About Time 2013 1080p BluRay REMUX AVC DTS-HD MA 5", "state": "downloading", "progress": 0.42,
     "dlspeed": 470000, "eta": 41386, "num_seeds": 9, "num_complete": 37},
    {"name": "REMUX.1080p.BD3D.Terminator.2.Judgment.Day.1991", "state": "stalledDL", "progress": 0.044,
     "dlspeed": 0, "eta": 8640000, "num_seeds": 0, "num_complete": 22},
    {"name": "The.Simpsons.S38E08.720p.HEVC.x265-MeGusta[EZTVx.to].mkv", "state": "stalledUP", "progress": 1.0},
]


def _q(handler, user=""):
    return qbit.QBit("http://qb.lan/", user, "pw", http=httpx.Client(transport=httpx.MockTransport(handler)))


def test_names():
    assert qbit._name(TORRENTS[0]) == "About Time 2013"
    assert qbit._name(TORRENTS[1]) == "Terminator 2 Judgment Day 1991"
    assert qbit._name(TORRENTS[2]) == "The Simpsons S38E08"


def test_status_groups():
    def handler(req):
        if req.url.path == "/api/v2/torrents/info":
            return httpx.Response(200, json=TORRENTS)
        if req.url.path == "/api/v2/transfer/info":
            return httpx.Response(200, json={"dl_info_speed": 521942, "connection_status": "connected"})
        raise AssertionError(req.url)

    out = _q(handler).torrent_status()
    assert out.startswith("qBittorrent: 3 torrents, connected, downloading at 0.5 MB/s in total.")
    assert "Downloading (1): About Time 2013: 42% at 0.5 MB/s, about 11 hours left (9 of 37 seeds connected)" in out
    assert "Stalled (no data coming in) (1): Terminator 2 Judgment Day 1991: 4% (0 of 22 seeds connected)" in out
    assert "Finished (1): The Simpsons S38E08" in out
    assert "Downloading (1)" not in _q(handler).torrent_status("simpsons")


def test_login_when_asked():
    state = {"in": False}

    def handler(req):
        if req.url.path == "/api/v2/auth/login":
            state["in"] = True
            return httpx.Response(200, text="Ok.")
        if not state["in"]:
            return httpx.Response(403)
        return httpx.Response(200, json=[] if "torrents" in req.url.path else {})

    assert _q(handler, user="admin").torrent_status() == "qBittorrent has no torrents."
    assert "wants a login" in _q(lambda r: httpx.Response(403)).torrent_status()
