"""Restart Jarvis from the HUD (after saving settings).

A small PowerShell helper, started so that it isn't part of Jarvis's own process tree, waits a moment,
stops this Jarvis (with everything it started), and runs Start-Jarvis.cmd again with the same options.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys

import psutil

from .config import PROJECT_ROOT

log = logging.getLogger(__name__)
LAUNCHER = PROJECT_ROOT / "Start-Jarvis.cmd"

HELPER = r"""
param([int]$JarvisPid, [string]$Launcher, [string]$Options)
Start-Sleep -Seconds 1
taskkill /PID $JarvisPid /T /F | Out-Null
Start-Sleep -Seconds 2
$dir = Split-Path -Parent $Launcher
if ($Options) { Start-Process -FilePath $Launcher -ArgumentList $Options -WorkingDirectory $dir -WindowStyle Minimized }
else { Start-Process -FilePath $Launcher -WorkingDirectory $dir -WindowStyle Minimized }
"""


def _jarvis_pid() -> int:
    """jarvis.exe (the launcher that started this Python) when there is one, so the whole run stops."""
    me = psutil.Process(os.getpid())
    try:
        parent = me.parent()
        if parent and parent.name().lower() == "jarvis.exe":
            return parent.pid
    except psutil.Error:
        pass
    return me.pid


def available() -> bool:
    return sys.platform == "win32" and LAUNCHER.exists()


def restart() -> None:
    if not available():
        raise RuntimeError("restarting from the HUD needs Windows and Start-Jarvis.cmd")
    script = PROJECT_ROOT / "data" / "restart-jarvis.ps1"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(HELPER, encoding="utf-8")
    options = subprocess.list2cmdline(sys.argv[1:])
    inner = (f"Start-Process powershell -WindowStyle Hidden -ArgumentList "
             f"'-NoProfile','-ExecutionPolicy','Bypass','-File','\"{script}\"',"
             f"'-JarvisPid','{_jarvis_pid()}','-Launcher','\"{LAUNCHER}\"','-Options','\"{options}\"'")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    # this PowerShell only starts the helper and exits, so the helper isn't in the tree that gets stopped
    subprocess.Popen(["powershell", "-NoProfile", "-Command", inner], creationflags=flags, close_fds=True)
    log.info("Restart requested from the HUD")
