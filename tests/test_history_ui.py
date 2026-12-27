import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from airglide import config, history, runs
from airglide.ui import history_win as hw
from airglide.ui.theme import T

app = QApplication.instance() or QApplication([])
T.start("dark", calm=True)
NOW = time.mktime((2026, 12, 27, 17, 18, 0, 0, 0, -1))
LIMIT = "Лимитът на абонамента е изчерпан засега: You've hit your limit · resets 6pm (Europe/Sofia)"


def item(ago=0.0, ask="нещо", reply="Готово.", **more):
    return hw.Item({"t": NOW - ago, "ask": ask, "reply": reply, "did": [], **more})


class Words(unittest.TestCase):
    def test_every_word_has_to_be_there_in_any_order_and_case(self):
        i = item(ask="Провери Тестовете", reply="Минаха", steps=[{"k": "result", "text": "All CHECKS passed"}])
        for q, hit in (("тестовете", 1), ("ПРОВЕРИ", 1), ("checks провери", 1), ("минаха тест", 1), ("", 1),
                       ("провери влак", 0)):
            self.assertEqual(hw.fits(i, hw.words(q)), bool(hit), q)

    def test_the_text_to_search_is_made_once(self):
        i = item(ask="а", steps=[{"k": "say", "text": "Б" * 5000}] * 300)
        self.assertIs(i.blob, i.blob)

    def test_filters(self):
        mine, agent, need = item(), item(ask="🤖 провери", level="run", run="x"), item(status="need")
        for which, want in (("all", (1, 1, 1)), ("mine", (1, 0, 1)), ("agents", (0, 1, 0)), ("open", (0, 0, 1))):
            self.assertEqual([hw.fits(i, (), which) for i in (mine, agent, need)], [bool(x) for x in want], which)

    def test_marks(self):
        self.assertEqual(hw.marks("Тест за тестове", ("тест",)), [(0, 4), (8, 4)])
        self.assertEqual(hw.marks("абаба", ("аба", "баба")), [(0, 5)])
        self.assertEqual(hw.marks("няма", ("друго",)), [])
        self.assertEqual(hw.marks("a+b (c)", ("(c)", "+")), [(1, 1), (4, 3)])

    def test_the_words_around_a_match(self):
        i = item(ask="питане", reply="дълъг увод " * 20 + "и накрая **важното** нещо " + "край " * 60)
        s = i.snip(("важното",))
        self.assertTrue(s.startswith("…") and "важното" in s[:30] and len(s) < 170, s)
        self.assertNotIn("**", s)
        self.assertEqual(i.snip(("питане",)), "питане")

    def test_day_notes(self):
        self.assertEqual(hw.day_note([item(secs=48)]), "1 заявка · 48 s")
        self.assertEqual(hw.day_note([item(secs=300), item(secs=360)]), "2 заявки · 11 мин")
        self.assertEqual(hw.day_note([item()]), "1 заявка")
        self.assertEqual((hw.total(5160), hw.total(3600), hw.total(3599)), ("1 ч 26 мин", "1 ч", "1 ч"))

    def test_meta(self):
        i = item(120, secs=72, app="Zen", level="deep", steps=[{"k": "tool", "text": "a"}, {"k": "think", "text": "b"}])
        self.assertEqual([x.replace("\u00a0", " ") for x in hw.meta(i, NOW)],
                         ["Днес, 27 декември в 17:14", "1 мин 12 s", "1 стъпка", "Zen", "мислих задълбочено"])
        i = item(3 * 86400, ask="🤖 провери", secs=2, level="run", app="T3 Code → Airglide")
        self.assertEqual([x.replace("\u00a0", " ") for x in hw.meta(i, NOW)],
                         ["Четвъртък, 24 декември в 17:17", "2 s", "задача от T3 Code"])
        self.assertIn("задача от терминала".replace(" ", "\u00a0"), hw.meta(item(level="run", app="airglide run"), NOW))

    def test_old_steps_in_words(self):
        self.assertEqual(hw.did_words("open_app(Zen)"), "Отварям „Zen“")
        self.assertEqual(hw.did_words("scroll"), "Превъртам")
        self.assertEqual(hw.did_words("нещо друго!"), "нещо друго!")
        steps, t0 = hw.trail(item(did=["open_app(Zen)", "key(ctrl+t)"]))
        self.assertEqual((len(steps), t0), (2, 0.0))


class Entries(unittest.TestCase):
    def test_missing_and_strange_fields(self):
        for e in ({}, {"ask": None, "t": None}, {"ask": "а", "t": "вчера", "secs": "x", "steps": 5, "did": "y", "reply": 7},
                  {"ask": "а", "t": float("nan"), "steps": [None, 3, {"k": 1, "text": None, "t": "z"}]}):
            i = hw.Item(e)
            hw.meta(i), hw.note(i), hw.trail(i), hw.as_copy(i), hw.tip(i), i.blob, i.hour
            self.assertEqual(i.day, 0)
        self.assertEqual(hw.by_day([hw.Item({"ask": "а"})])[0].name, "Без дата")

    def test_how_they_ended(self):
        for e, status, icon in (({}, "done", ""), ({"status": "need"}, "need", "bubble"),
                                ({"status": "stopped"}, "stopped", "stop"),
                                ({"reply": LIMIT}, "failed", "warn"), ({"reply": "Спрях."}, "stopped", "stop"),
                                ({"status": "failed", "reply": "странно"}, "failed", "warn"),
                                ({"secs": .4}, "done", "bolt"), ({"secs": 4, "level": "quick"}, "done", ""),
                                ({"level": "run", "app": "airglide run"}, "done", "hand")):
            i = item(**{"reply": "Готово.", **e})
            self.assertEqual((i.status, hw.note(i)[0]), (status, icon), e)

    def test_the_mark_of_agents_and_tags_are_not_shown(self):
        i = item(ask="🤖 Провери", reply="Кой номер? [NEED_INPUT]")
        self.assertEqual((i.ask, i.reply, i.agent), ("Провери", "Кой номер?", True))
        self.assertEqual(item(reply="виж [DONE.txt] и [1]").reply, "виж [DONE.txt] и [1]")

    def test_a_limit_that_is_over(self):
        i = item(86400, reply=LIMIT)
        self.assertIn("подновил", hw.problem_text(i, NOW))
        self.assertIn("в 18:00", hw.problem_text(item(600, reply=LIMIT), NOW))

    def test_copy_has_everything(self):
        i = item(ask="Провери", reply="Готово **е**.", secs=20,
                 steps=[{"k": "tool", "text": "Натискам «Save»", "t": NOW - 15},
                        {"k": "result", "text": "дълго " * 200, "t": NOW - 5}])
        text = hw.as_copy(i)
        for part in ("неделя, 27 декември 2026, 17:17:40", "Провери", "Готово **е**.", "0:05  Действие: Натискам „Save“",
                     ("дълго " * 200).strip()):
            self.assertIn(part, text)

    def test_days(self):
        rows = hw.by_day([item(60, secs=10), item(120), item(86400)], NOW)
        self.assertEqual([r.name if isinstance(r, hw.Day) else "" for r in rows], ["Днес", "", "", "Вчера", ""])


class Line(unittest.TestCase):
    def test_longer_work_is_higher_and_wider_up_to_a_limit(self):
        sizes = [hw.rise(s) for s in (0, 12, 72, 400, 1e6)]
        self.assertEqual(sizes, sorted(sizes))
        self.assertEqual(sizes[0], (5, 4.5))
        self.assertEqual(sizes[-1], (46, 26))

    def test_overlapping_rises_add_up_but_stay_in_the_window(self):
        one, two = hw.sky([(100, 20, 10)], 200), hw.sky([(100, 20, 10), (102, 20, 10)], 200)
        self.assertAlmostEqual(max(one), 20, delta=.2)
        self.assertGreater(max(two), 28)
        self.assertLessEqual(max(hw.sky([(100, 46, 20)] * 30, 200)), 54)
        self.assertEqual(hw.sky([], 100)[0], 0)
        self.assertTrue(hw.sky([(-5, 40, 26), (105, 40, 26)], 100))

    def test_hours(self):
        self.assertEqual(hw.day_hours([9, 17]), (7.5, 23.5))
        self.assertEqual(hw.day_hours([.2, 23.9]), (0, 24))

    def test_stretches(self):
        self.assertEqual(hw.runs_of([0, 0, 3, 5, 3, 0, 0, 2, 2]), [(1, 6), (6, 9)])


class Host:
    def __init__(self):
        self.settings, self.calls = config.Settings(), []

    def __getattr__(self, name):
        return lambda *a: self.calls.append((name, *a))


class Window(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        root = Path(self.dir.name)
        for m in (mock.patch.object(history, "FILE", root / "h.jsonl"), mock.patch.object(runs, "RUNS", root / "runs"),
                  mock.patch.object(config.Settings, "save", lambda s: None)):
            m.start()
            self.addCleanup(m.stop)
        self.addCleanup(self.dir.cleanup)
        now = time.time()
        self.rows = [{"t": now - 3600 * h, "ask": f"заявка {h}", "reply": f"отговор {h}", "did": [], "app": "Zen", "secs": 9,
                      "level": "quick"} for h in range(60, 0, -1)]
        self.rows[-2].update(ask="🤖 провери статуса", level="run", run="r1", app="T3 Code → Airglide")
        self.rows[-5].update(status="need", steps=[{"k": "result", "text": "Скритото е тук " + "x " * 400 + "съкровище"}])
        self.write(self.rows)
        self.host = Host()
        self.win = hw.HistoryWindow(self.host)
        self.win.open()
        app.processEvents()

    def tearDown(self):
        self.win.close()
        self.win.deleteLater()
        app.sendPostedEvents(None, QEvent.DeferredDelete)       # or later themes restyle it too

    def write(self, rows):
        history.FILE.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))

    def on_disk(self):
        return [e["ask"] for e in history.entries()]

    def test_opens_on_the_newest(self):
        self.assertEqual(self.win.current.ask, "заявка 1")
        self.assertEqual(self.win.detail.ask.raw, "заявка 1")
        self.assertTrue(self.win.search.hasFocus())

    def test_search_filter_and_back(self):
        w = self.win
        w.search.setText("съкровище")
        self.assertEqual([i.ask for i in w.shown], ["заявка 5"])
        self.assertIn("съкровище", w.detail.steps.toPlainText())        # it was in the part that is cut
        w.search.clear()
        self.assertEqual((len(w.shown), w.current.ask), (60, "заявка 5"))
        w.which._pick(2)
        self.assertEqual([i.ask for i in w.shown], ["провери статуса"])
        w.search.setText("няма такова")
        self.assertEqual((w.shown, w.current, w.under.currentIndex()), ([], None, 1))
        w.nothing.button.click()
        w.nothing.button.click()
        self.assertEqual((len(w.shown), w.under.currentIndex()), (60, 0))

    def test_a_new_request_keeps_everything_in_place(self):
        w = self.win
        w._pick(w.items[30])
        w.detail.ask.setFocus()
        app.processEvents()
        bar = w.list.verticalScrollBar()
        before = w.list.visualRect(w.list.model_.index(w.list.model_.place[w.current])).top()
        self.assertGreater(bar.value(), 0)
        self.write(self.rows + [{"t": time.time(), "ask": "нова", "reply": "да", "did": []}])
        w.reload()
        self.assertEqual((w.items[0].ask, w.current.ask, w.detail.ask.raw), ("нова", "заявка 31", "заявка 31"))
        self.assertEqual(w.list.visualRect(w.list.model_.index(w.list.model_.place[w.current])).top(), before)

    def test_show_entry_clears_what_hides_it(self):
        w = self.win
        w.search.setText("заявка 7")
        w.show_entry(self.rows[-2])
        self.assertEqual((w.current.ask, w.search.text(), w.detail.item), ("провери статуса", "", w.current))
        w.close()
        w.show_entry(self.rows[3])
        w.open()
        self.assertEqual(w.current.e["ask"], self.rows[3]["ask"])
        w.close()
        w.open()
        self.assertEqual(w.current.ask, "заявка 1")

    def test_delete_and_bring_back(self):
        w = self.win
        w.list.setFocus()
        QTest.keyClick(w.list, Qt.Key_Down)
        QTest.keyClick(w.list, Qt.Key_Delete)
        QTest.keyClick(w.list, Qt.Key_Delete)
        self.assertEqual((len(w.shown), len(self.on_disk()), w.current.ask), (58, 58, "заявка 4"))
        self.assertTrue(w.strip.isVisible())
        w.undo()
        self.assertEqual(self.on_disk(), [r["ask"] for r in self.rows])
        self.assertFalse(w.strip.isVisible())
        self.assertEqual(len(w.shown), 60)

    def test_keys(self):
        w = self.win
        QTest.keyClick(w.search, Qt.Key_Down)
        self.assertEqual(w.current.ask, "провери статуса")
        QTest.keyClick(w.search, Qt.Key_Return)
        QTest.keyClick(w.search, Qt.Key_Delete)
        self.assertEqual((self.host.calls, len(self.on_disk())), ([], 60))
        w.list.setFocus()
        QTest.keyClick(w.list, Qt.Key_Return)
        self.assertEqual(self.host.calls, [("repeat", "провери статуса")])
        QTest.keyClick(w.list, Qt.Key_End)
        self.assertEqual(w.current.ask, "заявка 60")
        QTest.keyClick(w.list, Qt.Key_Home)
        QTest.keyClicks(w.list, "x")
        self.assertEqual((w.search.text(), w.search.hasFocus()), ("x", True))
        QTest.keyClick(w.search, Qt.Key_Escape)
        self.assertEqual((w.search.text(), w.isVisible()), ("", True))
        QTest.keyClick(w.search, Qt.Key_Escape)
        self.assertFalse(w.isVisible())

    def test_the_delete_key_of_each_system(self):
        w = self.win
        w.list.setFocus()
        with mock.patch.object(hw.plat, "MAC", False):
            QTest.keyClick(w.list, Qt.Key_Backspace, Qt.ControlModifier)
            self.assertEqual(len(self.on_disk()), 60)
            QTest.keyClick(w.list, Qt.Key_Delete)
            self.assertEqual(len(w.shown), 59)
            w.undo()
        with mock.patch.object(hw.plat, "MAC", True):
            QTest.keyClicks(w.list, " ")                              # any key: none may break it
            QTest.keyClick(w.list, Qt.Key_Backspace, Qt.ControlModifier)
        self.assertEqual(len(w.shown), 59)

    def test_copy(self):
        w, board = self.win, QGuiApplication.clipboard()
        QTest.keyClick(w.search, Qt.Key_C, Qt.ControlModifier)
        self.assertEqual(board.text(), "отговор 1")
        w.detail.ask.selectAll()
        QTest.keyClick(w.search, Qt.Key_C, Qt.ControlModifier)
        self.assertEqual(board.text(), "заявка 1")
        w.copy_all()
        self.assertIn("Отговор:\nотговор 1", board.text())

    def test_what_the_buttons_ask_for(self):
        w = self.win
        w._pick(w.items[1])
        w.detail.actions.go.click()
        w.detail.actions.again.click()
        self.assertEqual(self.host.calls, [("resume", self.rows[-2]), ("repeat", "провери статуса")])
        self.assertEqual(w.run_files(w.current), [])
        self.assertEqual(w.run_files(hw.Item({"ask": "a", "run": "../.."})), [])
        runs.folder("r1").mkdir(parents=True)
        (runs.folder("r1") / "report.md").write_text("x")
        self.assertEqual(w.run_files(w.current), ["report.md"])
        self.assertIn("Отвори доклада", [a.text() for a in w._menu(False).actions()])

    def test_days_with_the_arrows(self):
        w = self.win
        first = w.day.day
        w.turn(-1)
        self.assertLess(w.day.day, first)
        self.assertEqual(w.current.day, w.day.day)
        w.turn(1)
        self.assertEqual((w.day.day, w.current.ask), (first, "заявка 1"))

    def test_big_files_are_read_in_a_thread(self):
        w = self.win
        with mock.patch.object(hw, "BIG", 10):
            w.reload()
            self.assertEqual(w._jobs, 1)
            w.delete()
            self.assertEqual(len(w.shown), 59)
            end = time.time() + 5
            while w._jobs and time.time() < end:
                app.processEvents()
                time.sleep(.005)
        self.assertEqual((w._jobs, len(self.on_disk())), (0, 59))

    def test_broken_file(self):
        with mock.patch.object(history, "entries", side_effect=OSError("не може")), mock.patch("builtins.print"):
            self.win.reload()
        self.assertEqual(self.win.nothing.title.text(), "Историята не се отвори")
        self.win.nothing.button.click()
        self.assertEqual(len(self.win.shown), 60)

    def test_the_selected_one_stays_in_sight(self):
        w = self.win
        w._pick(w.items[8])
        w.resize(820, 520)
        app.processEvents()
        rect = w.list.visualRect(w.list.model_.index(w.list.model_.place[w.current]))
        self.assertTrue(0 <= rect.top() and rect.bottom() <= w.list.viewport().height())

    def test_theme_and_size_changes(self):
        w = self.win
        for scale, mode in ((1.3, "light"), (1.0, "dark")):
            T.set(mode=mode, scale=scale)
            w.resize(820, 520)
            app.processEvents()
            w.grab()
            a = w.detail.actions
            self.assertLessEqual(a.more.geometry().right(), a.width())


if __name__ == "__main__":
    unittest.main()
