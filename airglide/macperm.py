"""macOS permissions Airglide needs, in words the person can act on."""
from __future__ import annotations

import subprocess

SETTINGS = {
    "accessibility": "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
    "screen": "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
    "mic": "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone",
}


def accessibility(prompt: bool = False) -> bool:
    from .mac import ax
    return ax.trusted(prompt)


def screen_recording(prompt: bool = False) -> bool:
    import Quartz
    try:
        if Quartz.CGPreflightScreenCaptureAccess():
            return True
        return bool(Quartz.CGRequestScreenCaptureAccess()) if prompt else False
    except Exception:
        return True   # older macOS: no way to ask; screenshots will show if it is missing


def microphone() -> bool | None:
    """True / False when macOS has decided, None before the first recording asks."""
    try:
        from AVFoundation import AVCaptureDevice, AVMediaTypeAudio
        status = AVCaptureDevice.authorizationStatusForMediaType_(AVMediaTypeAudio)
        return {3: True, 2: False, 1: False}.get(int(status))
    except Exception:
        return None


def open_settings(which: str) -> None:
    subprocess.Popen(["open", SETTINGS[which]])


def ask_first_time() -> None:
    """At start: macOS shows its own dialogs for what is missing (once per permission)."""
    if not accessibility(prompt=True):
        open_settings("accessibility")
    if not screen_recording(prompt=True):
        pass   # macOS opened its own dialog


def report() -> list[tuple[bool, str]]:
    from .claude_code import claude_path
    rows = [(accessibility(), "Достъпност (Accessibility): клик, клавиши, бутони по име, ⌥Space — "
                              "System Settings → Privacy & Security → Accessibility → Airglide"),
            (screen_recording(), "Запис на екрана (Screen Recording): снимки на екрана — "
                                 "Privacy & Security → Screen & System Audio Recording → Airglide")]
    mic = microphone()
    rows.append((mic is not False, "Микрофон" + (" — Privacy & Security → Microphone → Airglide" if mic is False
                                                 else " (macOS пита при първото говорене)" if mic is None else "")))
    rows.append((claude_path() is not None, "Claude Code (claude)" + ("" if claude_path() else
                                                                    " — инсталирай го и пусни `claude` веднъж")))
    return rows
