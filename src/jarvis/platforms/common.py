"""Pieces both platforms share."""

from __future__ import annotations

import os

# Opening these runs something instead of showing a document. open_file shows them in the file manager
# instead (both lists on both platforms: a Mac can hold a .exe and a PC a .app).
RUNNABLE = {
    # Windows
    ".exe", ".msi", ".bat", ".cmd", ".com", ".scr", ".ps1", ".psm1", ".vbs", ".vbe", ".js", ".jse", ".wsf",
    ".wsh", ".hta", ".lnk", ".url", ".reg", ".jar", ".py", ".pyw", ".msc", ".cpl", ".appref-ms", ".application",
    ".scf", ".inf", ".sys", ".dll",
    # macOS
    ".app", ".command", ".sh", ".zsh", ".bash", ".tool", ".pkg", ".mpkg", ".dmg", ".workflow", ".scpt",
    ".scptd", ".applescript", ".action", ".terminal", ".webloc", ".inetloc", ".fileloc", ".prefpane", ".kext",
    ".plugin", ".bundle", ".shortcut", ".dylib", ".so",
}


class Unsupported(RuntimeError):
    """This platform can't do that (yet)."""


def is_runnable(path: str) -> bool:
    return os.path.splitext(path.rstrip("/\\"))[1].lower() in RUNNABLE
