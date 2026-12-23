"""Airglide: a desktop assistant for Linux (KDE Plasma on Wayland) and macOS."""
import sys

__version__ = "0.2.0"
MAC = sys.platform == "darwin"

if MAC:
    # The rest of the code talks to "kwin" (windows, hotkeys, the app's own IPC) and
    # "inputdev" (keyboard and pointer); on a Mac those are the modules in airglide.mac.
    from .mac import inputdev as _inputdev, wm as _wm
    sys.modules[__name__ + ".kwin"] = _wm
    sys.modules[__name__ + ".inputdev"] = _inputdev
    kwin, inputdev = _wm, _inputdev
