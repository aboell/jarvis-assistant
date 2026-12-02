"""Route and places live under [remote] now; configs from before still work."""

from jarvis.tools.route import route_settings


def test_new_place_under_remote():
    raw = {"remote": {"enabled": True, "route": {"tomtom_key": "k"}, "places": {"work": "1 Main St"}}}
    assert route_settings(raw) == ({"tomtom_key": "k"}, {"work": "1 Main St"})


def test_older_configs_still_work():
    raw = {"remote": {"enabled": False}, "route": {"tomtom_key": "old"}, "places": {"home": "x"}}
    assert route_settings(raw) == ({"tomtom_key": "old"}, {"home": "x"})
    assert route_settings({}) == ({}, {})


def test_new_place_wins_over_old():
    raw = {"remote": {"route": {"tomtom_key": "new"}}, "route": {"tomtom_key": "old"}}
    assert route_settings(raw)[0] == {"tomtom_key": "new"}
