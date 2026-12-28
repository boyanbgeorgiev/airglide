"""T3 Code's window, readable by name (Linux).

T3 Code is an Electron app: its page shows up in the accessibility tree only when it is started
with --force-renderer-accessibility (the session's own switches do not reach it). It also writes
its launcher file anew on every start, so a switch added there is gone after one use. It does
write the program named in T3CODE_DESKTOP_LAUNCHER_PATH, though: so the launcher runs a small
script of ours, which names itself there and starts T3 Code with the switch.
"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path

ENTRY = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "applications/com.t3tools.T3Code.desktop"
SCRIPT = Path.home() / ".local/bin/airglide-t3code"   # not in our data folder: it must outlive Airglide

_EXEC = re.compile(r"^Exec=(.*) %U$", re.M)
_APP = re.compile(r"^app=(.*)$", re.M)

TEXT = """#!/bin/sh
# Written by Airglide: starts T3 Code so that its buttons and text can be read by name.
# T3 Code puts this script into its launcher by itself (T3CODE_DESKTOP_LAUNCHER_PATH).
# To undo it: "t3_readable": false under "extra" in ~/.config/airglide/settings.json,
# restart Airglide, then start T3 Code once.
app={app}
# After an update the file may have a new version in its name.
[ -x "$app" ] || app=$(ls -t {folder}/T3-Code*.AppImage 2>/dev/null | head -n 1)
export T3CODE_DESKTOP_LAUNCHER_PATH={script}
exec "$app" --force-renderer-accessibility "$@"
"""


def _program(entry: str) -> str:
    """The program a launcher written by T3 Code starts."""
    hit = _EXEC.search(entry)
    if not hit:
        return ""
    raw = hit[1].replace("\\\\", "\\")
    if len(raw) > 1 and raw[0] == raw[-1] == '"':
        raw = re.sub(r'\\([\\`$"])', r"\1", raw[1:-1])
    return raw.replace("%%", "%")


def _quoted(path: str) -> str:
    """A program for the Exec line, written the way T3 Code writes it."""
    if re.search(r"[ \t\n\"'\\><~|&;$*?#()`]", path):
        path = '"' + re.sub(r'([\\`$"])', r"\\\1", path) + '"'
    return path.replace("%", "%%").replace("\\", "\\\\")


def _still(app: str) -> str:
    """The same program, or the newest one next to it: an update may have changed its name."""
    if os.path.exists(app):
        return app
    others = sorted(Path(app).parent.glob("T3-Code*.AppImage"), key=lambda p: p.stat().st_mtime)
    return str(others[-1]) if others else app


def _write(path: Path, text: str, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".airglide-new")
    tmp.write_text(text)
    tmp.chmod(mode)
    tmp.replace(path)


def _launch(program: str, entry: str) -> None:
    _write(ENTRY, _EXEC.sub(lambda _: f"Exec={_quoted(program)} %U", entry, count=1), 0o644)
    if shutil.which("kbuildsycoca6"):   # Plasma starts programs from its own copy of these files
        subprocess.run(["kbuildsycoca6"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)


def prepare(wanted: bool = True) -> bool:
    """Make T3 Code's launcher start it readable, or as it was. True: the launcher was changed,
    which counts from the next start of T3 Code. Only the AppImage: a packaged T3 Code has a
    launcher that belongs to the system."""
    try:
        entry = ENTRY.read_text()
    except OSError:
        return False
    program = _program(entry)
    ours = program == str(SCRIPT)
    if ours:
        try:
            app = _still(shlex.split(_APP.search(SCRIPT.read_text())[1])[0])
        except (OSError, TypeError, ValueError, IndexError):
            return False
    else:
        app = program
    if not wanted:
        if ours:
            _launch(app, entry)
        return ours
    if not (app.endswith(".AppImage") and os.access(app, os.X_OK)):
        return False
    text = TEXT.format(app=shlex.quote(app), folder=shlex.quote(os.path.dirname(app)), script=shlex.quote(str(SCRIPT)))
    if not SCRIPT.exists() or SCRIPT.read_text() != text:
        _write(SCRIPT, text, 0o755)
    if not ours:
        _launch(str(SCRIPT), entry)
    return not ours
