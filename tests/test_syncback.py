import time
from datetime import datetime, timedelta
from pathlib import Path

from jarvis.tools import syncback

NAMES = ["Copy Google Family Videos to Media Server", "Copy Scanned Movie Torrents to Media Server",
         "Copy Scanned TV Torrents to Media Server", "Copy Scanned Pixar Torrents to Media Server",
         "Scanned Disney Torrents to Media Server", "Copy Scanned Music Torrents to Media Server"]


def _stamp(t: datetime) -> str:
    return t.strftime("%Y%m%d%H%M%S") + "00150"


def _history(folder: Path, name: str, last: datetime, ok: bool) -> None:
    good = last if ok else last - timedelta(days=3)
    (folder / f"{name}_RHistory.ini").write_text(
        f"\n[Config]\nLastRun=14\nLastRunDT={_stamp(last)}\nLastSucRunDt={_stamp(good)}\n[X]\nTZBias=-360\n",
        encoding="utf-16")             # like SyncBack writes them


def _sb(tmp_path, running=()):
    for n in NAMES:
        (tmp_path / f"{n}_Settings.ini").write_text("[Profile]\n", encoding="utf-8")
    launched = []
    procs = list(running)
    sb = syncback.SyncBack(tmp_path / "SyncBackFree.exe", tmp_path,
                           runner=lambda args, **kw: launched.append(args), procs=lambda: procs)
    return sb, launched, procs


def test_short_names_and_matching(tmp_path):
    sb, *_ = _sb(tmp_path)
    assert syncback.short_name("Copy Scanned Movie Torrents to Media Server") == "Movie"
    assert syncback.short_name("Copy Google Family Videos to Media Server") == "Google Family Videos"
    assert sb.match("movies") == ["Copy Scanned Movie Torrents to Media Server"]
    assert sb.match("the TV sync") == ["Copy Scanned TV Torrents to Media Server"]
    assert sb.match("Pixar and Disney") == ["Copy Scanned Pixar Torrents to Media Server",
                                            "Scanned Disney Torrents to Media Server"]
    assert sb.match("family videos") == ["Copy Google Family Videos to Media Server"]
    assert sb.match("all") == sorted(NAMES) and sb.match("everything") == sorted(NAMES)
    assert sb.match("photos") == []


def test_run_sync_launches_minimized_and_skips_running(tmp_path):
    busy = f'"C:\\SyncBackFree.exe" -m "{NAMES[2]}"'
    sb, launched, _ = _sb(tmp_path, running=[busy])
    out = sb.run_sync("movies and tv")
    assert launched == [[str(tmp_path / "SyncBackFree.exe"), "-m", NAMES[1]]]
    assert "Started SyncBack for Movie" in out and "TV is already running" in out
    assert "No SyncBack profile matches 'photos'" in sb.run_sync("photos")
    assert "Movie" in sb.run_sync("photos") and len(launched) == 1


def test_status_from_history(tmp_path):
    sb, *_ = _sb(tmp_path, running=[f'SyncBackFree.exe -m "{NAMES[3]}"'])
    now = datetime.now()
    _history(tmp_path, NAMES[1], now - timedelta(minutes=30), ok=True)
    _history(tmp_path, NAMES[4], now - timedelta(days=1, minutes=5), ok=False)
    out = sb.sync_status()
    assert "Movie: last ran 30 minutes ago, succeeded" in out
    assert "Disney: last ran yesterday at" in out and "FAILED" in out
    assert "Pixar: running now" in out and "Music: never run" in out
    one = sb.sync_status("movies")
    assert "Movie: last ran" in one and "Pixar" not in one and "Disney" not in one


def test_finished_run_notice(tmp_path):
    sb, launched, procs = _sb(tmp_path)
    seen = []
    sb.listeners = [lambda text, ok: seen.append((text, ok))]
    sb._watch([NAMES[1]], poll=0.05)
    procs.append(f'SyncBackFree.exe -m "{NAMES[1]}"')                 # running ...
    time.sleep(0.2)
    assert seen == []
    procs.clear()
    _history(tmp_path, NAMES[1], datetime.now(), ok=True)            # ... done
    for _ in range(40):
        if seen:
            break
        time.sleep(0.05)
    assert seen == [("SyncBack: Movie sync finished.", True)]
