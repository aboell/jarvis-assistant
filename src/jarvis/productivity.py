"""Background jobs for the productivity tools, started once by the session (voice or text):

* focus mode's end-of-focus summary is announced
* meeting prep is announced a few minutes before each meeting with other people in it
* replies being watched for: "Dave hasn't replied" when due, a quiet HUD note when one arrives
"""

from __future__ import annotations

import logging
import threading

log = logging.getLogger(__name__)
FOLLOW_UP_EVERY = 600      # seconds between looks for watched replies
_started = False


def start_background(reg, announce, notice) -> None:
    """announce(text): say it (voice) or show it; notice(text): HUD only."""
    global _started
    if _started:
        return
    _started = True
    reg.announce = announce
    focus = getattr(reg, "focus", None)
    if focus is not None:
        focus.on_end = announce
    meetings = getattr(reg, "meetings", None)
    if meetings is not None:
        threading.Thread(target=meetings.watch, args=(announce,), daemon=True, name="meeting-prep").start()
    watcher = getattr(reg, "text_watcher", None)
    if watcher is not None:                      # new texts from the phone (Phone Link)
        threading.Thread(target=watcher.run, args=(announce,), daemon=True, name="texts").start()
    inbox = getattr(reg, "inbox", None)
    if inbox is not None:
        def follow():
            stop = threading.Event()
            while not stop.wait(FOLLOW_UP_EVERY):
                try:
                    inbox.check_follow_ups(announce, notice)
                except Exception:
                    log.exception("follow-up check failed")
        threading.Thread(target=follow, daemon=True, name="follow-ups").start()
