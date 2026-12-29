"""What differs between Linux (KDE) and macOS in words: key names, the browser, app examples.

The prompts and tool descriptions are written for the Linux desktop; fit() turns them into the
Mac ones, ui() does the same for the Bulgarian status lines.
"""
from __future__ import annotations

import sys

MAC = sys.platform == "darwin"

TALK_KEY = "⌥Space" if MAC else "Meta+Space"
TOGGLE_KEY = "⌥⌘G" if MAC else "Meta+Alt+G"
KEYRING = "Keychain" if MAC else "KWallet"      # where the keys are

MAC_NOTE = ("\n\nThis is a Mac: shortcuts use cmd (⌘) where Linux uses ctrl (cmd+t new tab, cmd+w close tab, "
            "cmd+l address bar, cmd+c / cmd+v, cmd+[ back, cmd+r reload, cmd+q quit an app, cmd+space Spotlight); "
            "in key names 'cmd' is ⌘ and 'alt' is ⌥ option.")

_browser: list[str] = []


def browser_name() -> str:
    """The person's browser as they would call it: Zen on Linux, the default one on a Mac."""
    if not MAC:
        return "Zen"
    if not _browser:
        name = "Safari"
        try:
            from AppKit import NSURL, NSWorkspace
            url = NSWorkspace.sharedWorkspace().URLForApplicationToOpenURL_(NSURL.URLWithString_("https://"))
            if url is not None:
                name = str(url.lastPathComponent()).removesuffix(".app") or name
        except Exception:
            pass
        _browser.append(name)
    return _browser[0]


def ui(text: str) -> str:
    return text.replace("Zen", browser_name()) if MAC and text else text


def fit(text: str, note: bool = False) -> str:
    """A prompt or tool description written for Linux, for this computer."""
    if not MAC or not text:
        return text
    for a, b in (("the person's Fedora laptop (KDE Plasma 6, Wayland)", "the person's Mac (macOS)"),
                 ("'kcalc', 'Dolphin'", "'Calculator', 'Finder'"),
                 ("'ctrl+t', 'alt+Left', 'super'", "'cmd+t', 'cmd+l', 'cmd+['"),
                 ("key(ctrl+t)", "key(cmd+t)")):
        text = text.replace(a, b)
    text = text.replace("Zen", browser_name())
    return text + (MAC_NOTE if note else "")


# Linux shortcuts from the command list -> the Mac ones.
MAC_COMBOS = {
    "alt+left": "cmd+[", "alt+right": "cmd+]", "f5": "cmd+r", "ctrl+home": "cmd+up", "ctrl+end": "cmd+down",
    "alt+tab": "cmd+tab", "f11": "ctrl+cmd+f", "ctrl+tab": "ctrl+tab", "ctrl+shift+tab": "ctrl+shift+tab",
    "ctrl+shift+v": "cmd+v", "page_down": "page_down", "page_up": "page_up",
}


def keys(combo: str) -> str:
    """A shortcut from the command list, as this computer wants it."""
    if not MAC:
        return combo
    c = combo.lower().replace(" ", "")
    if c in MAC_COMBOS:
        return MAC_COMBOS[c]
    if c.startswith("alt+") and c[4:].isdigit():
        return "cmd+" + c[4:]          # tab N
    if c.startswith("ctrl+"):
        return "cmd+" + c[5:]
    return combo
