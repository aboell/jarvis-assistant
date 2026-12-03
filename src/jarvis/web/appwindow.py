"""Open the HUD in its own app window (Edge with no tabs or address bar), so it gets its own taskbar button.

Edge's app mode (`--app=<url>`) gives the page a window of its own with its own taskbar button and the
HUD's icon, separate from your normal browser windows. You can pin that button to the taskbar (on a Mac,
keep it in the Dock; Chrome is used there when Edge isn't installed). Turn this off with
`[hud] app_window = false` to open the HUD as an ordinary browser tab instead. Without Edge it falls back
to the default browser.
"""

from __future__ import annotations

import logging
import subprocess
import webbrowser

log = logging.getLogger(__name__)


def _edge() -> str | None:
    from ..tools.music import _edge_exe

    return _edge_exe()


def command(url: str, exe: str) -> list[str]:
    return [exe, f"--app={url}", "--window-size=1500,950"]


def open_hud(url: str, app_window: bool = True) -> str:
    """Open the HUD; returns how it was opened ("app" or "browser")."""
    if app_window:
        exe = _edge()
        if exe:
            try:
                subprocess.Popen(command(url, exe), creationflags=getattr(subprocess, "DETACHED_PROCESS", 0),
                                 start_new_session=not hasattr(subprocess, "DETACHED_PROCESS"),
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return "app"
            except OSError as e:
                log.warning("couldn't open the HUD app window (%s); using the browser", e)
        else:
            log.warning("Edge not found; opening the HUD in the default browser")
    webbrowser.open(url)
    return "browser"


def wanted(cfg) -> bool:
    return bool(cfg.raw.get("hud", {}).get("app_window", True))
