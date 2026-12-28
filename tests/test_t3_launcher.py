"""T3 Code's launcher: started readable, whatever T3 Code writes into it."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from airglide import plat, t3app

ENTRY = """[Desktop Entry]
Type=Application
Name=T3 Code (Beta)
Exec={exec} %U
Icon=/x/com.t3tools.T3Code.desktop.png
Terminal=false
NoDisplay=true
StartupNotify=false
MimeType=x-scheme-handler/t3code;
"""
# Stands in for T3 Code: writes its launcher as the real one does, and tells how it was started.
FAKE = """#!/bin/sh
printf '%s\\n' "$T3CODE_DESKTOP_LAUNCHER_PATH" "$@" > "$HOME/started"
"""


@unittest.skipIf(plat.MAC, "an AppImage is for Linux")
class Launcher(unittest.TestCase):
    folder = "Downloads"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.entry = self.home / "share/applications/com.t3tools.T3Code.desktop"
        self.script = self.home / "bin/airglide-t3code"
        self.entry.parent.mkdir(parents=True)
        self.app = self.appimage("T3-Code-x86_64.AppImage")
        for p in (mock.patch.object(t3app, "ENTRY", self.entry), mock.patch.object(t3app, "SCRIPT", self.script),
                  mock.patch.object(t3app.shutil, "which", lambda _: None)):
            p.start()
            self.addCleanup(p.stop)
        self.t3_writes(self.app)

    def appimage(self, name):
        path = self.home / self.folder / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(FAKE)
        path.chmod(0o755)
        return path

    def t3_writes(self, target):
        self.entry.write_text(ENTRY.format(exec=t3app._quoted(str(target))))

    def program(self):
        return t3app._program(self.entry.read_text())

    def start(self, *args):
        subprocess.run([self.program(), *args], env={**os.environ, "HOME": str(self.home)}, check=True)
        return (self.home / "started").read_text().split("\n")[:-1]

    def test_started_readable_and_named_for_the_next_launcher(self):
        self.assertTrue(t3app.prepare())
        self.assertEqual(self.program(), str(self.script))
        named, *args = self.start("t3code://open?x=a b")
        self.assertEqual(named, str(self.script))
        self.assertEqual(args, ["--force-renderer-accessibility", "t3code://open?x=a b"])

    def test_only_the_exec_line_changes(self):
        before = self.entry.read_text().splitlines()
        t3app.prepare()
        after = self.entry.read_text().splitlines()
        self.assertEqual([a for a, b in zip(after, before) if a != b], [after[3]])
        self.assertEqual(len(after), len(before))

    def test_nothing_to_do_the_second_time(self):
        t3app.prepare()
        was = (self.entry.stat().st_mtime_ns, self.script.stat().st_mtime_ns)
        self.assertFalse(t3app.prepare())
        self.assertEqual((self.entry.stat().st_mtime_ns, self.script.stat().st_mtime_ns), was)

    def test_another_appimage_started_by_hand(self):
        t3app.prepare()
        new = self.appimage("T3-Code-9.0.0-x86_64.AppImage")
        self.t3_writes(new)
        self.assertTrue(t3app.prepare())
        self.assertIn(f"app={t3app.shlex.quote(str(new))}\n", self.script.read_text())

    def test_an_update_that_renames_the_file(self):
        old = self.appimage("T3-Code-1.0.0-x86_64.AppImage")
        self.t3_writes(old)
        t3app.prepare()
        old.unlink()
        self.app.unlink()
        new = self.appimage("T3-Code-1.0.1-x86_64.AppImage")
        self.assertIn("--force-renderer-accessibility", self.start())
        t3app.prepare()
        self.assertIn(f"app={t3app.shlex.quote(str(new))}\n", self.script.read_text())

    def test_undone(self):
        before = self.entry.read_text()
        t3app.prepare()
        self.assertTrue(t3app.prepare(False))
        self.assertEqual(self.entry.read_text(), before)
        self.assertFalse(t3app.prepare(False))

    def test_left_alone(self):
        for target in ("/usr/bin/t3code", self.home / "gone.AppImage"):
            self.t3_writes(target)
            was = self.entry.read_text()
            self.assertFalse(t3app.prepare())
            self.assertEqual(self.entry.read_text(), was)
        self.entry.unlink()
        self.assertFalse(t3app.prepare())
        self.assertFalse(self.script.exists())


class OddFolder(Launcher):
    folder = "Моите \"$програми\" 100% `x` 'y' \\z"


class Format(unittest.TestCase):
    def test_as_t3_code_writes_it(self):
        self.assertEqual(t3app._quoted("/a/b.AppImage"), "/a/b.AppImage")
        self.assertEqual(t3app._quoted("/a b/100%$.AppImage"), '"/a b/100%%\\\\$.AppImage"')


if __name__ == "__main__":
    unittest.main()
