"""What differs between Windows and macOS, in one place.

Everything else in Jarvis calls these functions and never checks the operating system itself:

    from jarvis import platforms as osx
    osx.open_path(path)
    osx.write_clipboard(text)

`windows.py` and `mac.py` each define the same names. To improve the Mac side, change `mac.py`; nothing
else needs to know. A function a platform can't do returns None or raises `Unsupported`, and the caller
says so in plain words.
"""

from __future__ import annotations

import sys

from .common import Unsupported  # noqa: F401  (re-exported)

WINDOWS = sys.platform == "win32"
MAC = sys.platform == "darwin"
LINUX = sys.platform.startswith("linux")

if MAC:
    from .mac import *  # noqa: F401,F403
    from .mac import __all__  # noqa: F401
elif LINUX:
    from .linux import *  # noqa: F401,F403
    from .linux import __all__  # noqa: F401
else:                       # Windows (and, untested, anything else: the Windows names fail softly)
    from .windows import *  # noqa: F401,F403
    from .windows import __all__  # noqa: F401
