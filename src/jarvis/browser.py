"""Web pages Jarvis opens: here, or handed back to the device that asked.

Tools that open a web page (open_url, web searches, news articles, music, Gmail and Google Calendar pages)
call hand_over(url) first. Normally nothing is capturing and the page opens on this PC as before. While a
question from a Remote Jarvis is answered (another Jarvis that asked through this one's remote API, see
web/remote.py), capturing() collects the pages instead, and they go back with the answer to open there:
the page should appear where the user is, not on this PC.

Turns are answered one at a time (the desk / remote agent lock), so whatever is opened during a captured
turn belongs to it.
"""

from __future__ import annotations

import logging
import threading
from contextlib import contextmanager

log = logging.getLogger(__name__)

_lock = threading.Lock()
_capture: list[dict] | None = None


@contextmanager
def capturing():
    """Collect the pages opened inside the block (a list of {"url"}) instead of opening them here."""
    global _capture
    with _lock:
        prev, _capture = _capture, []
        pages = _capture
    try:
        yield pages
    finally:
        with _lock:
            _capture = prev


def hand_over(url: str) -> bool:
    """True if the page was taken for the device that asked (don't open it here)."""
    with _lock:
        if _capture is None:
            return False
        if url and all(p["url"] != url for p in _capture):
            _capture.append({"url": url})
    log.info("web page handed to the asking device: %s", url[:120])
    return True
