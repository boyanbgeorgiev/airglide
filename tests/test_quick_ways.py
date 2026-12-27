"""The quick ways stay quick: one bad moment of KWin must not make everything slow for days, and
elements are asked for in one call."""
import sys
import threading
import types
import unittest
from unittest import mock

from airglide import a11y, atspi, desktop, history

LINUX = unittest.skipIf(sys.platform == "darwin", "KWin and AT-SPI")


@LINUX
class ScriptClashTest(unittest.TestCase):
    """KWin gives two scripts the same number: "run number 5" then runs the other one."""

    def setUp(self):
        from airglide import kwin
        self.kwin, self.answered, self.calls = kwin, threading.Event(), []
        self.started = True          # does running by number reach our script?

        def run(dbus_interface):
            self.calls.append("run")
            if self.started:
                self.answered.set()

        def start(dbus_interface):
            self.calls.append("start")
            self.answered.set()
        self.scripting = mock.Mock(start=start)
        for p in (mock.patch.object(kwin, "_bus", mock.Mock(get_object=lambda *a, **k: mock.Mock(run=run))),
                  mock.patch.object(kwin, "_clash_until", 0.0), mock.patch.object(kwin, "SOON", .02)):
            p.start()
            self.addCleanup(p.stop)

    def launch(self):
        self.answered.clear()
        self.calls.clear()
        self.kwin._launch(self.scripting, 5, self.answered)
        return self.calls

    def test_by_number(self):
        self.assertEqual(self.launch(), ["run"])

    def test_a_clash_is_got_round_and_remembered(self):
        self.started = False
        self.assertEqual(self.launch(), ["run", "start"])
        self.assertTrue(self.answered.is_set())
        self.assertEqual(self.launch(), ["start"])         # not a third of a second lost every time
        self.kwin._clash_until = 0.0                       # ten minutes later
        self.started = True
        self.assertEqual(self.launch(), ["run"])

    def test_nothing_has_that_number(self):
        with mock.patch.object(self.kwin, "_bus") as bus:
            bus.get_object.return_value.run.side_effect = self.kwin.dbus.DBusException("no such object")
            self.assertEqual(self.launch(), ["start"])


    def test_a_missing_kwin_leaves_nothing_behind(self):
        """KWin restarts (an update, a crash): nothing may pile up with every question."""
        with mock.patch.object(self.kwin, "start"), mock.patch.object(self.kwin.tempfile, "mkstemp") as file, \
                mock.patch.object(self.kwin, "_bus") as bus, mock.patch.dict(self.kwin._waiters, clear=True):
            bus.get_object.side_effect = self.kwin.dbus.DBusException("no such name")
            for _ in range(3):
                with self.assertRaises(self.kwin.dbus.DBusException):
                    self.kwin._run_once("reply(1);", 0.1)
            self.assertEqual(self.kwin._waiters, {})
        file.assert_not_called()


@LINUX
class ScreenshotWayTest(unittest.TestCase):
    def setUp(self):
        self.now, self.asked, self.no = 1000.0, 0, ""

        def from_kwin(bus):
            self.asked += 1
            if self.no:
                raise RuntimeError(self.no)
            return 1, 1, 4, b"\1\2\3\4"
        for p in (mock.patch.object(desktop, "_from_kwin", from_kwin), mock.patch.object(desktop, "_kwin_later", 0.0),
                  mock.patch.object(desktop, "way", ""), mock.patch.dict(sys.modules, dbus=mock.Mock()),
                  mock.patch.object(desktop.time, "monotonic", lambda: self.now)):
            p.start()
            self.addCleanup(p.stop)

    def test_one_no_is_not_for_ever(self):
        self.no = "org.freedesktop.DBus.Error.UnknownMethod: no such method"
        with mock.patch.object(desktop, "helper_capture", lambda: "from the helper"), \
                mock.patch.object(desktop, "_spectacle") as spectacle:
            self.assertEqual(desktop.capture(), "from the helper")
            self.assertEqual(desktop.way, "helper")
            self.no = ""
            desktop.capture()
            self.assertEqual(self.asked, 1)              # not asked again at once
            self.now += desktop.KWIN_AGAIN + 1
            self.assertEqual(desktop.capture().size, (1, 1))
            self.assertEqual((self.asked, desktop.way), (2, "kwin"))
            spectacle.assert_not_called()

    def test_a_busy_kwin_is_asked_next_time(self):
        self.no = "org.freedesktop.DBus.Error.NoReply: timeout"
        self.assertIsNone(desktop.kwin_capture())
        self.no = ""
        self.assertIsNotNone(desktop.kwin_capture())

    def test_spectacle_is_the_last_way(self):
        self.no = "NoAuthorized"
        with mock.patch.object(desktop, "helper_capture", lambda: None), \
                mock.patch.object(desktop, "_spectacle", lambda: "slow"):
            self.assertEqual((desktop.capture(), desktop.way), ("slow", "spectacle"))


class Node:
    """An element of another app, as pyatspi shows it."""
    def __init__(self, role, name, kids=(), do=None):
        self.name, self.role, self.kids, self.asked, self.do, self.parent = name, role, kids, 0, do, None

    childCount = property(lambda self: len(self.kids))

    def getChildAtIndex(self, i):
        return self.kids[i]

    def getRoleName(self):
        return self.role

    def queryComponent(self):
        self.asked += 1
        return mock.Mock(getExtents=lambda *_: types.SimpleNamespace(x=1, y=self.asked, width=9, height=9))

    def queryAction(self):
        if self.do is None:
            raise NotImplementedError
        return mock.Mock(nActions=1, getName=lambda i: "Press", doAction=self.do)


@LINUX
class ElementsTest(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(sys.modules, pyatspi=mock.Mock())
        p.start()
        self.addCleanup(p.stop)

    def test_the_quick_question_is_asked_right(self):
        """It used to raise a TypeError each time, and the whole tree was walked instead."""
        rule = mock.Mock(MATCH_ALL=1, MATCH_ANY=2, MATCH_NONE=3, SORT_ORDER_CANONICAL=1)
        asked = []

        def create(states, how, attributes, how2, roles, how3, interfaces, how4, invert):
            self.assertIsInstance(attributes, dict)
            self.assertIsInstance(interfaces, list)
            asked.append((roles, how3))
            return "rule"
        rule.createMatchRule = create
        rule.getMatches.return_value = ["a", "b"]
        with mock.patch.object(atspi, "_roles", lambda which: which):
            frame = mock.Mock(queryCollection=lambda: rule)
            self.assertEqual(atspi._matches(frame), ["a", "b"])
            atspi._matches(frame, "controls")
        self.assertEqual(asked, [("all but others", 3), ("controls", 2)])

    def test_the_kinds_have_numbers_the_question_can_hold(self):
        try:
            import gi
            gi.require_version("Atspi", "2.0")
            from gi.repository import Atspi
        except (ImportError, ValueError):
            self.skipTest("no AT-SPI here")
        with mock.patch.dict(atspi._role_ids, clear=True):
            others, controls = atspi._roles("all but others"), atspi._roles("controls")
            items, lists = atspi._roles("items"), atspi._roles("lists")
        self.assertLess(max(others + controls), 128)     # past that the library writes over its own memory
        self.assertFalse({Atspi.role_get_name(Atspi.Role(i)) for i in others} & a11y.ROLES)
        self.assertNotIn(int(Atspi.Role.LIST_ITEM), controls)
        self.assertIn(int(Atspi.Role.PUSH_BUTTON), controls)
        self.assertIn(int(Atspi.Role.LIST_ITEM), items)
        self.assertIn(int(Atspi.Role.LIST), lists)

    def test_only_what_is_looked_for_is_asked_where_it_is(self):
        save, other = Node("button", "Save"), Node("button", "Cancel")
        want = lambda role, name: name == "Save"
        self.assertEqual(atspi._elem(save, 0, 0, want).name, "Save")
        self.assertIsNone(atspi._elem(other, 0, 0, want))
        self.assertEqual((save.asked, other.asked), (1, 0))

    def test_the_buttons_come_before_a_thousand_files(self):
        files = [Node("list item", f"f{i}") for i in range(atspi.CROWD + 400)]
        back, late = Node("button", "Back"), Node("button", "Late")
        nodes = [*files[:900], back, *files[900:]]
        clock = iter(range(10 ** 6))
        with mock.patch.object(atspi, "_app_for"), mock.patch.object(atspi, "_frame"), \
                mock.patch.object(atspi, "_matches", lambda f, which="": [back, late] if which == "controls" else list(nodes)), \
                mock.patch.object(atspi, "time", mock.Mock(monotonic=lambda: next(clock) / 10)):   # 35 fit in the time
            got = [e.name for e in atspi.elements({})]
        self.assertLess(len(got), 60)
        self.assertEqual((got[0], got[-2:]), ("f0", ["Back", "Late"]))      # and the order stays

    def test_entries_of_a_closed_list_are_not_there(self):
        """Qt says that they are showing: „Delete“ in a closed list was pressed instead of the button."""
        sys.modules["pyatspi"].STATE_SHOWING = "showing"

        def node(role, name, up, showing=True):
            n = Node(role, name)
            n.parent, n.getState = up, lambda: {"showing"} if showing else set()
            n.getState = lambda s=showing: mock.Mock(contains=lambda _: s)
            return n
        frame = node("frame", "", None)
        hidden_tab, tab = node("filler", "", frame, False), node("filler", "", frame)
        closed, folder, files = node("list", "", frame, False), node("list", "", hidden_tab), node("list", "", tab)
        button = node("button", "Delete", tab)
        inside = {closed: [node("list item", "Delete", closed)], folder: [node("list item", "old.txt", folder)],
                  files: [node("list item", "new.txt", files)]}
        asked = []

        def matches(top, which="all but others"):
            asked.append(top)
            return {"all but items": [button, node("menu item", "Hidden", hidden_tab)], "lists": [folder, files]}.get(
                which) or inside[top]
        with mock.patch.object(atspi, "_app_for"), mock.patch.object(atspi, "_frame", lambda *_: frame), \
                mock.patch.object(atspi, "_toolkit", lambda app: "qt"), mock.patch.object(atspi, "_matches", matches):
            self.assertEqual([e.name for e in atspi.elements({})], ["Delete", "new.txt"])
        self.assertNotIn(folder, asked)                  # its thousands of files cost nothing

    def test_a_busy_app_is_asked_again(self):
        window, now = Node("frame", "Inbox"), [0.0]

        class App:
            asked = 0

            @property
            def childCount(self):
                self.asked += 1
                if self.asked == 1:
                    raise RuntimeError("timeout")
                return -1 if self.asked < 5 else 1

            def getChildAtIndex(self, i):
                return window
        clock = mock.Mock(monotonic=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s))
        with mock.patch.object(atspi, "time", clock):
            self.assertIs(atspi._frame(App(), {"title": "Inbox"}), window)
            empty = Node("application", "x")
            now[0] = 0.0
            self.assertEqual(atspi._frames(empty, 5), [])
            self.assertLess(now[0], 0.5)            # it did answer: it has no window

    def test_busy_apps_are_not_asked_their_name(self):
        class App:
            def __init__(self, pid):
                self.pid = pid

            def get_process_id(self):
                return self.pid

            @property
            def name(self):
                raise AssertionError("asked")
        apps = [App(1), App(2), App(3)]
        sys.modules["pyatspi"].Registry.getDesktop.return_value = apps
        self.assertIs(atspi._app_for({"pid": 3, "app": "org.kde.dolphin"}), apps[2])

    def test_a_press_that_opened_a_dialog_is_not_made_twice(self):
        def stuck(i):
            raise RuntimeError("Did not receive a reply. Possible causes include: …")

        def gone(i):
            raise RuntimeError("atspi_error: Remote peer disconnected (1)")

        def broken(i):
            raise RuntimeError("No such action")
        self.assertTrue(atspi.press(Node("button", "Delete", do=stuck)))
        self.assertTrue(atspi.press(Node("button", "Quit", do=gone)))
        self.assertFalse(atspi.press(Node("button", "Delete", do=broken)))


@LINUX
class HelperTest(unittest.TestCase):
    """a11y.py's side of the process that asks the apps."""
    ANSWER = """
import json, os, sys, time
for line in sys.stdin:
    q = json.loads(line)
    name = q.get("win", {}).get("app")
    if name == "crash" and not os.path.exists(sys.argv[1]):
        open(sys.argv[1], "w").close(); os.kill(os.getpid(), 9)
    if name == "idle" and not os.path.exists(sys.argv[1]):
        open(sys.argv[1], "w").close(); os._exit(0)
    if name == "hang" or q.get("number") == 9:
        time.sleep(30)
    if q.get("number") == 8:
        os._exit(3)
    ok = [["button", "Save", 1, 2, 3, 4, os.getpid(), 7]] if q["do"] == "elements" else q.get("number") == 7
    print(json.dumps({"ok": ok}), flush=True)
"""

    def setUp(self):
        import subprocess
        import tempfile
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.h, self.started = a11y._Helper(), 0

        def start():
            self.started += 1
            self.h._p = subprocess.Popen([sys.executable, "-c", self.ANSWER, d.name + "/was"], bufsize=0,
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        for p in (mock.patch.object(self.h, "_start", start), mock.patch.object(a11y, "_helper", self.h),
                  mock.patch("builtins.print")):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.h._stop)

    def test_find_and_press(self):
        e, = a11y.find({"app": "x"}, "save")
        self.assertTrue(a11y.press(e))
        self.assertEqual((e.x, self.started), (1, 1))

    def test_it_starts_again(self):
        for how in ("crash", "idle"):
            self.assertEqual(len(a11y.elements({"app": how})), 1)
        self.assertEqual(self.started, 2)           # the file says it happened already, the second time

    def test_what_a_gone_process_found_is_clicked_instead(self):
        e, = a11y.elements({"app": "x"})
        self.h._stop()
        self.assertFalse(a11y.press(e))
        a11y.elements({"app": "x"})                 # another process: its numbers are not the same ones
        self.assertFalse(a11y.press(e))

    def test_a_hang_does_not_last(self):
        self.h.PATIENCE = 0.4
        e, = a11y.elements({"app": "x"})
        self.assertEqual(a11y.elements({"app": "hang"}), [])
        self.assertEqual(a11y.find({"app": "x"}, "save")[0].name, "Save")

    def test_an_unsure_press_is_said(self):
        e, = a11y.elements({"app": "x"})
        with self.assertRaises(RuntimeError):       # not False, which would press it again with the mouse
            a11y.press(a11y.Elem("button", "Send", 0, 0, 1, 1, acc=(e.acc[0], 8)))

    def test_the_app_itself_never_loads_at_spi(self):
        """Its library is not safe next to our GLib loop: it brought Airglide down on 26 Dec."""
        import subprocess
        code = ("import sys, airglide.actions, airglide.app, airglide.a11y as a; a.available(); a.enable(); "
                "print([m for m in sys.modules if 'atspi' in m])")
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.stdout.strip().splitlines()[-1:], ["[]"], r.stderr[-500:])


class HideTest(unittest.TestCase):
    def test_secrets_stay_out_of_the_steps(self):
        for text, hidden in (("Пиша «482913»", "Пиша «•••»"), ("Пиша «Tajna123!»", "Пиша «•••»"),
                             ("Пиша «Tajna(1)23!»", "Пиша «•••»"), ("Пиша «P@ss/w0rd1»", "Пиша «•••»"),
                             ("Пиша «Tajna!parola»", "Пиша «•••»"), ("Пиша «Tajna@123»", "Пиша «•••»"),
                             ("Клипборд «Tajna123!»", "Клипборд «•••»"), ("clipboard(Tajna123!)", "clipboard(•••)"),
                             ("type_text(Tajna(1)23!)", "type_text(•••)"),
                             ("Няколко стъпки: Клик (1, 2); Пиша «Tajna123!»; Клавиш «Enter»",
                              "Няколко стъпки: Клик (1, 2); Пиша «•••»; Клавиш «Enter»"),
                             ("Няколко стъпки: Пиша «Tajna12", "Няколко стъпки: Пиша «•••"),   # cut off there
                             ("Паролата е Abc12345", "Паролата е •••"), ("password: hunter2", "password: •••"),
                             ("Паролата ти е Abc12345.", "Паролата ти е •••"), ("ПИН кодът е 4821", "ПИН кодът е •••"),
                             ("паролата за Gmail е Abc12345", "паролата за Gmail е •••"),
                             ("key gsk_abcdefghijklmnop1234 ok", "key gsk_••• ok")):
            self.assertEqual(history.hide_all([("tool", text)])[0], [hidden])
        for text in ("Пиша «https://a.bg/x1»", "Пиша «report2.pdf»", "Пиша «здравей»", "Пиша «Среща в 10»",
                     "password: required", "Пиша «ivan@abv.bg»", "Натискам «Save»", "Пиша «2026»", "Пиша «+359 2 123»",
                     "ще ти кажа паролата по-късно", "Забравена парола? ivan1@abv.bg", "Пиша «~/dir1/file2.txt»",
                     "Пиша «play.google.com/a1»", "Пиша «Благодаря!»", "Отварям «a1.example.com/login?x=1»",
                     "Пиша «src/app2/main.py»"):
            self.assertEqual(history.hide_all([("tool", text)])[0], [text])

    def test_what_goes_into_a_password_field_is_never_kept(self):
        hide = lambda *steps: history.hide_all([("tool", s) if isinstance(s, str) else s for s in steps])[0]
        self.assertEqual(hide("Натискам «Парола»", "Пиша «зелено куче»", "Пиша «здравей»"),
                         ["Натискам «Парола»", "Пиша «•••»", "Пиша «здравей»"])
        self.assertEqual(hide("click_element(Password)", "type_text(greendog)"),
                         ["click_element(Password)", "type_text(•••)"])
        self.assertEqual(hide("Няколко стъпки: Пиша «ivan@abv.bg»; Клавиш «Tab»; Пиша «greendog»; Клавиш «Enter»"),
                         ["Няколко стъпки: Пиша «ivan@abv.bg»; Клавиш «Tab»; Пиша «•••»; Клавиш «Enter»"])
        self.assertEqual(hide(("think", "Now the password: greendog."), ("tool", "Клик (10, 20)"), "Пиша «greendog»"),
                         ["Now the password: •••.", "Клик (10, 20)", "Пиша «•••»"])
        self.assertEqual(hide("Натискам «Забравена парола?»", "Пиша «ivan@abv.bg»", "Натискам «Търсене»", "Пиша «обувки»"),
                         ["Натискам «Забравена парола?»", "Пиша «ivan@abv.bg»", "Натискам «Търсене»", "Пиша «обувки»"])

    def test_the_short_list_hides_what_the_steps_hide(self):
        """It goes to the next conversation; the thought that names the field is only in the steps."""
        steps = [("think", "The login form is open. Now the password field."), ("tool", "Клик (400, 300)"),
                 ("tool", "Превъртам «down»"), ("tool", "Пиша «slivovakafe»"), ("tool", "Клавиш «Return»")]
        texts, did = history.hide_all(steps, ["click", "scroll(down)", "type_text(slivovakafe)", "key(Return)"])
        self.assertEqual(texts[3], "Пиша «•••»")
        self.assertEqual(did, ["click", "scroll(down)", "type_text(•••)", "key(Return)"])

    def test_ordinary_words_stay_in_the_history(self):
        steps = [("think", "They want to reset the password of the shop. Search for the settings page first."),
                 ("tool", "Клик (1, 2)"), ("tool", "Пиша «настройки»"), ("result", "read_text: Общи настройки / настройки за доставка")]
        self.assertEqual(history.hide_all(steps)[0][3], steps[3][1])
        steps = [("think", "The wifi password is on the router."), ("tool", "Пиша «Здравей, Иване! Ще ти звънна в 5.»")]
        self.assertEqual(history.hide_all(steps)[0][1], steps[1][1])
        self.assertEqual(history.hide_all([("tool", "Пиша «iphone15»"), ("result", "iphone15 Pro, 1iphone15")])[0][1],
                         "iphone15 Pro, 1iphone15")
        self.assertEqual(history.hide_all([("tool", "Пиша «150000»"), ("result", "общо 1500000 лв")])[0][1], "общо 1500000 лв")

    def test_the_answer_stays_whole(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d, mock.patch.object(history, "FILE", Path(d) / "h.jsonl"), \
                mock.patch.object(history, "DATA_DIR", Path(d)):
            history.add("Кой е кодът?", "Кодът е 482913.", ["type_text(482913)"], steps=[{"k": "tool", "text": "Пиша «482913»"}])
            e = history.entries()[-1]
        self.assertEqual((e["reply"], e["did"], e["steps"][0]["text"]), ("Кодът е 482913.", ["type_text(•••)"], "Пиша «•••»"))


if __name__ == "__main__":
    unittest.main()
