import datetime as dt
import io
import json
import time
from types import SimpleNamespace

import pytest

from jarvis.tools import ToolRegistry, home, home_history as hh, home_view

CONF = {"devices": [
    {"name": "Living Room TV", "kind": "roku", "host": "10.0.0.1"},
    {"name": "Bedroom TV", "kind": "roku", "host": "10.0.0.2"},
    {"name": "Kitchen speaker", "kind": "cast", "host": "10.0.0.5"},
]}
T0 = dt.datetime(2026, 11, 20, 8, 0).timestamp()        # a Friday, 8 AM local


def item(name, kind, text, state, **kw):
    return {"name": name, "kind": kind, "text": text, "state": state, "level": kw.pop("level", None),
            "temp": kw.pop("temp", None), **kw}


def snap(at, items, network=None):
    return {"groups": [{"id": "x", "title": "X", "items": items}], "network": network, "at": at}


@pytest.fixture
def hist(tmp_path):
    h = hh.History(tmp_path / "h.db")
    yield h
    h.close()


def test_metrics_from_status_text():
    th = item("Hallway thermostat", "thermostat", "67°F inside, 40% humidity, heat set to 66°F, heating now",
              "on", temp=67.0)
    assert hh.item_metrics(th) == {"temp": 67.0, "humidity": 40.0, "setpoint": 66.0}
    assert hh.span_state(th) == "heating"
    pu = item("Basement Purifier", "purifier", "on, auto, fan 12%, air good (PM2.5 3), 64°F, 39% humidity, "
              "filter 15% used", "on", temp=64.0, level=12)
    assert hh.item_metrics(pu) == {"temp": 64.0, "humidity": 39.0, "pm25": 3.0, "filter": 15.0, "fan": 12.0}
    pr = item("Printer", "printer", "idle", "idle", supplies=[{"name": "Black", "pct": 40}])
    assert hh.item_metrics(pr) == {"ink:black": 40.0}
    cam = item("Backyard camera", "camera", "online, battery 76%, wifi poor, motion detection on", "off")
    assert hh.item_metrics(cam) == {"battery": 76.0, "wifi": 1.0}
    ch = item("Car charger", "charger", "charging; this session added 2.7 kWh", "on")
    assert hh.item_metrics(ch) == {"kwh": 2.7} and hh.span_state(ch) == "charging"
    assert hh.item_metrics(item("Freezer", "sensor", "didn't answer", "offline", temp=5.0)) == {}
    sp = item("Sprinklers", "sprinkler", "watering Front Yard Main, 8 minutes left", "on")
    assert hh.span_state(sp) == "watering" and hh.media_of(sp) == "Front Yard Main"
    cast = item("Kitchen speaker", "cast", "YouTube Music playing: Song - Artist, volume 30", "on")
    assert hh.media_of(cast) == "YouTube Music playing: Song - Artist"


def test_spans_sessions_and_gaps(hist):
    tv = lambda st: item("Living Room TV", "roku", "on" if st == "on" else "off (standby)", st)  # noqa: E731
    t = T0
    for st in ["off"] * 3 + ["on"] * 31 + ["off"] * 5:          # on for an hour, every 2 minutes
        hist.record(snap(t, [tv(st)]), now=t)
        t += 120
    sp = hist.spans("Living Room TV", T0, t)
    on = [s for s in sp if s["state"] == "on"]
    assert len(on) == 1 and on[0]["end"] - on[0]["start"] == pytest.approx(3600 + 120, abs=1)
    # Jarvis off for 3 hours while the TV was on: the span ends when last seen, not 3 hours later
    hist.record(snap(t, [tv("on")]), now=t)
    hist.record(snap(t + 120, [tv("on")]), now=t + 120)
    hist.record(snap(t + 3 * 3600, [tv("on")]), now=t + 3 * 3600)
    sp = hist.spans("Living Room TV", T0, t + 3 * 3600 + 60)
    on = [s for s in sp if s["state"] == "on"]
    assert on[1]["end"] == pytest.approx(t + 120)
    assert hh.per_state(sp)["on"] < 2 * 3600


def test_media_motion_alert_events(hist):
    cast = lambda what: item("Kitchen speaker", "cast", f"Spotify playing: {what}, volume 20", "on")  # noqa: E731
    hist.record(snap(T0, [cast("A")]), now=T0)
    hist.record(snap(T0 + 120, [cast("A")]), now=T0 + 120)
    hist.record(snap(T0 + 240, [cast("B")]), now=T0 + 240)
    played = hist.events("Kitchen speaker", 0, T0 + 999, "playing")
    assert [e["detail"] for e in played] == ["Spotify playing: A", "Spotify playing: B"]
    assert hist.spans("Kitchen speaker", 0, T0 + 999)[0]["detail"] == "Spotify playing: A"
    cam = item("Backyard camera", "camera", "online", "off", motion=[T0 - 60, T0 - 600])
    hist.record(snap(T0, [cam]), now=T0)
    hist.record(snap(T0 + 120, [cam]), now=T0 + 120)          # the same motion again: stored once
    assert len(hist.events("Backyard camera", 0, T0 + 999, "motion")) == 2


def test_network_people_and_samples(hist):
    net = {"up": True, "down": 38.6, "upload": 2.6, "internet": "Firewall: CPU 4%, memory 36%, 1,076 sessions.",
           "people": [{"name": "Alex", "home": False}],
           "infra": {"switches": [{"name": "Basement", "up": True, "ports_up": 6, "poe_w": 0.0}],
                     "aps": [{"name": "Office", "up": True, "clients": 30,
                              "radios": [{"band": "5 GHz", "util": 4, "clients": 9}]}]}}
    hist.record(snap(T0, [], net), now=T0)
    net2 = dict(net, people=[{"name": "Alex", "home": True}])
    hist.record(snap(T0 + 30, [], net2), now=T0 + 30)       # sample throttled, span changes
    hist.record(snap(T0 + 120, [], net2), now=T0 + 120)
    assert hist.points("Internet|down", T0 - 1, T0 + 999) == [[T0, 38.6, 38.6, 38.6], [T0 + 120, 38.6, 38.6, 38.6]]
    assert [s["state"] for s in hist.spans("Alex", 0, T0 + 999)] == ["away", "home"]
    assert "AP Office|util:5 GHz" in hist.series("AP Office")
    assert hist.points("Internet|sessions", 0, T0 + 999)[0][1] == 1076
    assert set(hh.network_subjects(hist)) == {"Internet", "AP Office", "Switch Basement", "Alex"}


def test_sensor_reported_time_and_rollup(hist):
    for i in range(6):                                         # the sensor reported at its own times
        f = item("Garage Freezer", "sensor", "-4°F", "idle", temp=-4.0 + i, reported=T0 + i * 600)
        hist.record(snap(T0 + i * 600 + 30, [f]), now=T0 + i * 600 + 30)
    pts = hist.points("Garage Freezer|temp", T0 - 1, T0 + 3600)
    assert [p[0] for p in pts] == [T0 + i * 600 for i in range(6)]
    hist.rollup(T0 + 5 * 86400)
    row = hist.db.execute("SELECT n, avg, lo, hi FROM hourly WHERE s = 'Garage Freezer|temp'").fetchone()
    assert row == (6, pytest.approx(-1.5), -4.0, 1.0)
    pts = hist.points("Garage Freezer|temp", T0 - 86400, T0 + 4 * 86400)     # > 2 days: hourly
    assert len(pts) == 1 and pts[0][2:] == [-4.0, 1.0]
    hist.rollup(T0 + 40 * 86400)                               # raw readings go after RAW_DAYS; hourly stays
    assert hist.db.execute("SELECT COUNT(*) FROM samples").fetchone()[0] == 0
    assert len(hist.points("Garage Freezer|temp", T0 - 86400, T0 + 4 * 86400)) == 1


def test_per_day_splits_midnight_and_sessions_merge():
    late = dt.datetime(2026, 11, 20, 23, 0).timestamp()
    sp = [{"state": "on", "detail": None, "start": late, "end": late + 7200},
          {"state": "offline", "detail": None, "start": late + 7200, "end": late + 7260},
          {"state": "on", "detail": "Netflix", "start": late + 7260, "end": late + 7800}]
    assert hh.per_day(sp) == {"2026-11-20": 3600, "2026-11-21": 3600 + 540}
    ses = hh.sessions(sp)
    assert len(ses) == 1 and ses[0]["end"] == late + 7800 and ses[0]["detail"] == "Netflix"


def test_parse_period():
    now = dt.datetime(2026, 11, 25, 15, 0).timestamp()        # a Wednesday afternoon
    mid = dt.datetime(2026, 11, 25).timestamp()
    assert hh.parse_period("today", now)[:2] == (mid, now)
    assert hh.parse_period("yesterday", now)[:2] == (mid - 86400, mid)
    s, e, _ = hh.parse_period("last night", now)
    assert dt.datetime.fromtimestamp(s).hour == 18 and e - s == 14 * 3600
    assert hh.parse_period("this week", now)[0] == dt.datetime(2026, 11, 23).timestamp()
    assert hh.parse_period("past 3 days", now)[:2] == (now - 3 * 86400, now)
    assert hh.parse_period("last two hours", now)[2] == "the last 2 hours"
    assert hh.parse_period("", now)[2] == "the last 24 hours"


def test_history_question_routing(hist):
    h = home.Home(CONF)
    hist.record(snap(T0, [item("Living Room TV", "roku", "on", "on")],
                     {"people": [{"name": "Alex", "home": True}]}), now=T0)
    q = hh.history_question
    assert q("How long was the living room TV on today?", hist, h) == {"device": "Living Room TV", "period": "today"}
    assert q("when did Alex get home yesterday", hist, h) == {"device": "Alex", "period": "yesterday"}
    assert q("how long were the TVs on this week", hist, h) == {"device": "tvs", "period": "this week"}
    assert q("turn on the living room tv", hist, h) is None
    assert q("is the living room tv on", hist, h) is None
    assert q("how long does the dryer have left", hist, h) is None
    assert q("what's on my calendar this week", hist, h) is None


def test_summary_and_tool(monkeypatch):
    rec = hh.start()
    t = T0
    for st in ["off"] * 2 + ["on"] * 16 + ["off"] * 2:
        rec.record(snap(t, [item("Living Room TV", "roku", "on, Netflix" if st == "on" else "off", st)]), now=t)
        t += 120
    rec.event("Sprinklers", "watered", T0, "Front Yard Main", dur=600, value=42)
    text = hh.summarize(rec, "Living Room TV", T0 - 3600, t, "this morning")
    assert "on 32 min" in text and "1 session on" in text and "(on, Netflix)" in text
    w = hh.summarize(rec, "Sprinklers", T0 - 3600, t, "today")
    assert "watered on 1 day" in w and "1 zone runs, 10 min total, 42 gallons" in w

    reg = ToolRegistry()
    reg.turn_at = 1.0
    home.register(reg, SimpleNamespace(raw={"home": CONF}))
    monkeypatch.setattr(hh.time, "time", lambda: t + 60)
    out = reg.run("home_history", {"device": "living room tv", "period": "past 2 hours"})
    assert "Living Room TV, the last 2 hours" in out and "on 32 min" in out
    assert "Living Room TV: 32 min" in reg.run("home_history", {"period": "past 2 hours"})
    assert "No history for" in reg.run("home_history", {"device": "hot tub"})


def test_chart_data_with_outside(hist, monkeypatch):
    now = time.time()
    hist.sample("Hallway thermostat", "temp", 67, now - 600)
    hist.sample("Hallway thermostat", "setpoint", 66, now - 600)
    hist.sample("Outside", "temp", 30, now - 600)
    d = hh.chart_data(hist, ["Hallway thermostat"], "24h")
    temp = d["charts"][0]
    assert temp["title"] == "Temperature" and [s["label"] for s in temp["series"]] == ["Heat set to", "Temperature", "Outside"]
    assert temp["series"][-1]["outside"] is True
    hist.sample("Internet", "cpu", 5, now - 600)
    hist.sample("Internet", "mem", 36, now - 600)
    hist.sample("Internet", "down", 30, now - 600)
    net = hh.chart_data(hist, ["Internet"], "24h")
    assert [c["title"] for c in net["charts"]] == ["Internet speed", "Firewall load"]
    # sprinkler runs from B-hyve's log draw on the timeline instead of the live 'watering' readings
    hist.span("Sprinklers", "watering", now - 7200)
    hist.span("Sprinklers", "idle", now - 7000)
    hist.event("Sprinklers", "watered", now - 3600, "Patio", dur=600)
    sp = hh.chart_data(hist, ["Sprinklers"], "24h")
    runs = [s for s in sp["timelines"][0]["spans"] if s["state"] == "watering"]
    assert len(runs) == 1 and runs[0]["detail"] == "Patio" and runs[0]["end"] - runs[0]["start"] == 600


def test_weather_and_bhyve_backfill(hist):
    hist.set_meta("geo", {"place": "Home Town", "lat": 1.0, "lon": 2.0})
    hist.location = "Home Town"
    seen = []

    def opener(url, timeout=0):
        seen.append(url)
        return io.BytesIO(json.dumps({"current": {"temperature_2m": 28.5, "relative_humidity_2m": 80}}).encode())

    hist._open_url = opener
    hist.record_weather(T0)
    assert "temperature_unit=fahrenheit" in seen[0] and hist.points("Outside|temp", 0, T0 + 1)[0][1] == 28.5

    dev = home.Device("Sprinklers", "sprinkler", "", [], "d1")
    bh = SimpleNamespace(signed_in=lambda: True, load=lambda: None, devices=[dev], zones=lambda did: {1: "Patio"},
                         history=lambda did: [{"irrigation": [{"start_time": "2026-11-20T12:00:00.000Z", "station": 1,
                                                               "status": "complete", "run_time": 7,
                                                               "water_volume_gal": 12.5}]}])
    hist.backfill_bhyve(SimpleNamespace(bhyve=bh))
    hist.backfill_bhyve(SimpleNamespace(bhyve=bh))             # once only
    ev = hist.events("Sprinklers", 0, 2e9, "watered")
    assert len(ev) == 1 and ev[0]["detail"] == "Patio" and ev[0]["dur"] == 420 and ev[0]["value"] == 12.5


def test_snapshot_and_alerts_recorded(monkeypatch):
    monkeypatch.setattr(home_view, "_alerts", [])            # don't leave an alert for the car app's tests
    rec = hh.start()
    home_view.push_alert("sensor", "The garage freezer is above its limit")
    assert hh.reader() is rec
    assert rec.events("Alerts", 0, 2e9)[0]["kind"] == "freezer"
    h = SimpleNamespace(all=lambda: [home.Device("Bedroom TV", "roku")],
                        control=lambda d, a, v: "on")
    home_view.snapshot(h, None, fresh=True)
    assert rec.spans("Bedroom TV", 0, 2e9)[0]["state"] == "on"
    assert hh.history_payload("Bedroom TV")["timelines"][0]["subject"] == "Bedroom TV"


def test_payload_without_history():
    assert hh.reader() is None
    assert hh.history_payload("Bedroom TV", "bogus") == {
        "title": "Bedroom TV", "range": "24h", "charts": [], "timelines": [], "daily": [], "sessions": [],
        "events": [], "empty": True}
