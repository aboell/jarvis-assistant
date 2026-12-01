"""The HUD opens in its own Edge app window, or the default browser when that's off or Edge is missing."""

from jarvis.web import appwindow


def test_app_window_uses_edge_app_mode(monkeypatch):
    launched, opened = [], []
    monkeypatch.setattr(appwindow, "_edge", lambda: "msedge.exe")
    monkeypatch.setattr(appwindow.subprocess, "Popen", lambda cmd, **k: launched.append(cmd))
    monkeypatch.setattr(appwindow.webbrowser, "open", opened.append)
    assert appwindow.open_hud("http://127.0.0.1:8765/") == "app"
    assert launched[0][:2] == ["msedge.exe", "--app=http://127.0.0.1:8765/"] and opened == []


def test_falls_back_to_the_browser(monkeypatch):
    launched, opened = [], []
    monkeypatch.setattr(appwindow.subprocess, "Popen", lambda cmd, **k: launched.append(cmd))
    monkeypatch.setattr(appwindow.webbrowser, "open", opened.append)
    monkeypatch.setattr(appwindow, "_edge", lambda: None)
    assert appwindow.open_hud("http://x/") == "browser"
    monkeypatch.setattr(appwindow, "_edge", lambda: "msedge.exe")
    assert appwindow.open_hud("http://x/", app_window=False) == "browser"
    assert launched == [] and opened == ["http://x/", "http://x/"]
