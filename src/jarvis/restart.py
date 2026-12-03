"""Restart Jarvis from the HUD (after saving settings).

A small helper (PowerShell on Windows, Python on a Mac), started so that it isn't part of Jarvis's own
process tree, waits a moment, stops this Jarvis (with everything it started), and runs the launcher
(Start-Jarvis.cmd, or Start-Jarvis.command on a Mac) again with the same options.
"""

from __future__ import annotations

import logging
import sys

from . import platforms as osx
from .config import PROJECT_ROOT

log = logging.getLogger(__name__)
LAUNCHER = PROJECT_ROOT / osx.LAUNCHER


def available() -> bool:
    return (osx.WINDOWS or osx.MAC) and LAUNCHER.exists()


def restart() -> None:
    if not available():
        raise RuntimeError(f"restarting from the HUD needs {LAUNCHER.name}")
    osx.restart(LAUNCHER, PROJECT_ROOT / "data", sys.argv[1:])
    log.info("Restart requested from the HUD")
