"""The interface: tray icon, the floating bar, the pointer, settings."""
from __future__ import annotations

import os
import shlex
import subprocess
import sys
import threading
import time
import traceback

from PySide6.QtCore import QObject, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (QAction, QBrush, QColor, QFont, QGuiApplication, QIcon, QLinearGradient,
                           QPainter, QPainterPath, QPen, QPixmap)
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QFormLayout, QHBoxLayout, QLabel, QLineEdit, QMenu, QMessageBox,
                               QPushButton, QSystemTrayIcon, QToolButton, QVBoxLayout, QWidget)

from . import commands, config, desktop, kwin
from .inputdev import VirtualInput
from .speech import GroqTranscriber, Listener, Speaker

BAR_CAPTION = "Airglide"
POINTER_CAPTION = "Airglide pointer"
BAR_WIDTH = 680
QT_META, QT_ALT = 0x10000000, 0x08000000
SHORTCUTS = {"toggle": ("Show or hide Airglide", QT_META | QT_ALT | ord("G")),
             "talk": ("Talk to Airglide", QT_META | QT_ALT | ord("V"))}

ACCENT = QColor("#7c9cff")


def make_icon(size: int = 64) -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    g = QLinearGradient(0, 0, size, size)
    g.setColorAt(0, QColor("#8fb0ff"))
    g.setColorAt(1, QColor("#5b5bd6"))
    p.setBrush(QBrush(g))
    p.setPen(Qt.NoPen)
    p.drawEllipse(QRectF(2, 2, size - 4, size - 4))
    path = QPainterPath()
    s = size / 64
    path.moveTo(16 * s, 40 * s)
    path.cubicTo(26 * s, 22 * s, 38 * s, 18 * s, 50 * s, 20 * s)
    path.lineTo(40 * s, 30 * s)
    path.cubicTo(32 * s, 32 * s, 24 * s, 36 * s, 16 * s, 40 * s)
    p.setBrush(QColor("white"))
    p.drawPath(path)
    p.setPen(QPen(QColor(255, 255, 255, 170), 3 * s, Qt.SolidLine, Qt.RoundCap))
    p.drawLine(QPointF(20 * s, 47 * s), QPointF(36 * s, 41 * s))
    p.end()
    return QIcon(pm)


class Bridge(QObject):
    """Signals that carry work from other threads to the interface thread."""
    reply = Signal(str)
    status = Signal(str)
    level = Signal(float)
    heard = Signal(str)
    partial = Signal(str)
    ask = Signal(str)
    point = Signal(float, float, str)
    shortcut = Signal(str)
    busy = Signal(bool)
    command = Signal(str)


# --------------------------------------------------------------------------- bar

class Bar(QWidget):
    submitted = Signal(str)
    mic_clicked = Signal()
    stop_clicked = Signal()
    menu_clicked = Signal()
    answered = Signal(bool)

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setWindowTitle(BAR_CAPTION)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFixedWidth(BAR_WIDTH)
        self.level = 0.0
        self.listening = False
        self.busy = False

        self.reply = QLabel()
        self.reply.setWordWrap(True)
        self.reply.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.reply.setStyleSheet("color:#eef1ff; font-size:15px; padding:2px 6px;")
        self.reply.hide()

        self.question = QLabel()
        self.question.setWordWrap(True)
        self.question.setStyleSheet("color:#ffd88a; font-size:15px; padding:2px 6px;")
        self.yes = QPushButton("Да, позволи")
        self.no = QPushButton("Не")
        for b, color in ((self.yes, "#4c7dff"), (self.no, "#3a3d4a")):
            b.setCursor(Qt.PointingHandCursor)
            b.setStyleSheet(f"QPushButton{{background:{color};color:white;border:none;border-radius:10px;"
                            "padding:6px 14px;font-size:14px}} QPushButton:hover{{background:#5d8bff}}")
        self.yes.clicked.connect(lambda: self.answered.emit(True))
        self.no.clicked.connect(lambda: self.answered.emit(False))
        qrow = QHBoxLayout()
        qrow.addWidget(self.question, 1)
        qrow.addWidget(self.yes)
        qrow.addWidget(self.no)
        self.question_box = QWidget()
        self.question_box.setLayout(qrow)
        self.question_box.hide()

        self.mic = QToolButton()
        self.mic.setText("🎤")
        self.mic.setToolTip("Говори; натисни пак, когато си готов (Meta+Alt+V)")
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("Попитай или кажи какво да направя…  (Esc скрива)")
        self.edit.returnPressed.connect(self._submit)
        self.stop = QToolButton()
        self.stop.setText("■")
        self.stop.setToolTip("Спри / откажи (Esc)")
        self.stop.hide()
        self.gear = QToolButton()
        self.gear.setText("⋯")
        self.gear.setToolTip("Меню")
        for b in (self.mic, self.stop, self.gear):
            b.setCursor(Qt.PointingHandCursor)
            b.setFixedSize(36, 36)
            b.setStyleSheet("QToolButton{background:#2b2e3b;color:#dfe4ff;border:none;border-radius:18px;"
                            "font-size:16px} QToolButton:hover{background:#3b3f52}")
        self.edit.setStyleSheet("QLineEdit{background:transparent;color:white;border:none;font-size:16px;"
                                "padding:6px} QLineEdit::placeholder{color:#8d93ad}")
        self.mic.clicked.connect(self.mic_clicked)
        self.stop.clicked.connect(self.stop_clicked)
        self.gear.clicked.connect(self.menu_clicked)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.mic)
        row.addWidget(self.edit, 1)
        row.addWidget(self.stop)
        row.addWidget(self.gear)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(8)
        lay.addWidget(self.reply)
        lay.addWidget(self.question_box)
        lay.addLayout(row)
        self.setFont(QFont("Noto Sans", 11))

    def _submit(self):
        text = self.edit.text().strip()
        if text:
            self.edit.clear()
            self.submitted.emit(text)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            if self.busy or self.listening:
                self.stop_clicked.emit()
            else:
                self.hide()
            return
        super().keyPressEvent(e)

    def set_reply(self, text: str, color: str = "#eef1ff"):
        self.reply.setStyleSheet(f"color:{color}; font-size:15px; padding:2px 6px;")
        self.reply.setText(text)
        self.reply.setVisible(bool(text))
        self.adjustSize()

    def set_busy(self, busy: bool):
        self.busy = busy
        self.stop.setVisible(busy or self.listening)
        self.update()

    def set_listening(self, on: bool):
        self.listening = on
        self.mic.setText("●" if on else "🎤")
        self.mic.setStyleSheet(
            "QToolButton{background:%s;color:white;border:none;border-radius:18px;font-size:16px}"
            % ("#d64b5b" if on else "#2b2e3b"))
        self.stop.setVisible(self.busy or on)
        self.update()

    def ask(self, question: str):
        self.question.setText(question)
        self.question_box.show()
        self.adjustSize()
        self.yes.setFocus()

    def clear_question(self):
        self.question_box.hide()
        self.adjustSize()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        p.setPen(QPen(QColor(255, 255, 255, 30), 1))
        p.setBrush(QColor(22, 24, 33, 238))
        p.drawRoundedRect(r, 22, 22)
        if self.listening:
            w = r.width() * max(0.05, min(1.0, self.level))
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(214, 75, 91, 200))
            p.drawRoundedRect(QRectF(r.center().x() - w / 2, r.bottom() - 4, w, 3), 1.5, 1.5)
        elif self.busy:
            t = (time.time() * 0.8) % 1.0
            x = r.left() + 20 + (r.width() - 140) * t
            g = QLinearGradient(x, 0, x + 100, 0)
            g.setColorAt(0, QColor(124, 156, 255, 0))
            g.setColorAt(0.5, QColor(124, 156, 255, 220))
            g.setColorAt(1, QColor(124, 156, 255, 0))
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(g))
            p.drawRect(QRectF(x, r.bottom() - 4, 100, 3))


# --------------------------------------------------------------------------- pointer

class Pointer(QWidget):
    W, H = 320, 90

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.WindowTransparentForInput
                         | Qt.WindowDoesNotAcceptFocus)
        self.setWindowTitle(POINTER_CAPTION)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setFixedSize(self.W, self.H)
        self.label = ""
        self.started = 0.0
        self.anim = QTimer(self)
        self.anim.timeout.connect(self.update)
        self.hide_timer = QTimer(self)
        self.hide_timer.setSingleShot(True)
        self.hide_timer.timeout.connect(self.hide)

    def show_at(self, x: float, y: float, label: str):
        self.label = label
        self.started = time.time()
        self.show()
        self.anim.start(16)
        self.hide_timer.start(5000)
        x0, y0 = int(x) - 24, int(y) - 24
        threading.Thread(target=lambda: _safe(kwin.place_own, POINTER_CAPTION, "at", self.W, self.H, x0, y0),
                         daemon=True).start()

    def hideEvent(self, e):
        self.anim.stop()
        super().hideEvent(e)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        c = QPointF(24, 24)
        t = (time.time() - self.started) % 1.4 / 1.4
        p.setPen(QPen(QColor(124, 156, 255, int(255 * (1 - t))), 3))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(c, 6 + 16 * t, 6 + 16 * t)
        p.setPen(QPen(QColor("white"), 2))
        p.setBrush(ACCENT)
        p.drawEllipse(c, 8, 8)
        if self.label:
            f = QFont("Noto Sans", 11)
            f.setBold(True)
            p.setFont(f)
            fm = p.fontMetrics()
            tw = min(fm.horizontalAdvance(self.label) + 32, self.W - 44)
            box = QRectF(40, 30, tw, 30)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(22, 24, 33, 235))
            p.drawRoundedRect(box, 12, 12)
            p.setPen(QColor("white"))
            p.drawText(box.adjusted(12, 0, -8, 0), Qt.AlignVCenter | Qt.AlignLeft,
                       fm.elidedText(self.label, Qt.ElideRight, int(tw - 16)))


def _safe(fn, *a, **k):
    try:
        return fn(*a, **k)
    except Exception:
        traceback.print_exc()
        return None


# --------------------------------------------------------------------------- settings

class SettingsDialog(QDialog):
    def __init__(self, settings: config.Settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Airglide — настройки")
        self.settings = settings
        form = QFormLayout()
        from .claude_code import logged_in
        self.backend = QComboBox()
        self.backend.addItem("Claude абонамент (през Claude Code)", "subscription")
        self.backend.addItem("Anthropic API ключ (кредити)", "api")
        self.backend.setCurrentIndex(max(0, self.backend.findData(settings.effective_backend())))
        form.addRow("Модел от", self.backend)
        if not logged_in():
            form.addRow("", QLabel("Claude Code не е логнат — пусни `claude` в терминал и влез."))
        self.code_model = QComboBox()
        self.code_model.setEditable(True)
        self.code_model.addItem("по подразбиране за плана", "")
        for m in ("opus", "sonnet", "haiku"):
            self.code_model.addItem(m, m)
        i = self.code_model.findData(settings.code_model)
        if i >= 0:
            self.code_model.setCurrentIndex(i)
        else:
            self.code_model.setEditText(settings.code_model)
        form.addRow("Модел (абонамент)", self.code_model)
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.Password)
        has = bool(config.get_api_key())
        self.key.setPlaceholderText("запазен е" if has else "sk-ant-…")
        form.addRow("Anthropic API ключ", self.key)
        self.model = QComboBox()
        self.model.setEditable(True)
        self.model.addItems(["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"])
        self.model.setCurrentText(settings.model)
        form.addRow("Модел (API ключ)", self.model)
        self.effort = QComboBox()
        self.effort.addItems(["low", "medium", "high"])
        self.effort.setCurrentText(settings.effort)
        form.addRow("Усилие (по-ниско = по-бързо)", self.effort)
        self.speak = QCheckBox("Отговаряй на глас")
        self.speak.setChecked(settings.speak_replies)
        form.addRow("", self.speak)
        self.confirm = QCheckBox("Питай преди затваряне, изтриване, изпращане")
        self.confirm.setChecked(settings.confirm_risky)
        form.addRow("", self.confirm)
        self.stt = QComboBox()
        self.stt.addItem("Groq (точно, гласът се праща към Groq)", "groq")
        self.stt.addItem("само на този компютър", "local")
        self.stt.setCurrentIndex(max(0, self.stt.findData(settings.speech_service)))
        form.addRow("Разпознаване на говор", self.stt)
        self.groq_key = QLineEdit()
        self.groq_key.setEchoMode(QLineEdit.Password)
        self.groq_key.setPlaceholderText("запазен е" if config.get_groq_key() else "gsk_… (console.groq.com/keys)")
        form.addRow("Groq API ключ", self.groq_key)
        self.whisper = QComboBox()
        self.whisper.addItems(["tiny", "base", "small", "medium"])
        self.whisper.setCurrentText(settings.whisper_model)
        form.addRow("Локален модел (живо / офлайн)", self.whisper)
        self.lang = QComboBox()
        self.lang.addItem("автоматично", "")
        self.lang.addItem("български", "bg")
        self.lang.addItem("English", "en")
        self.lang.setCurrentIndex(max(0, self.lang.findData(settings.voice_language)))
        form.addRow("Език на говора", self.lang)
        note = QLabel("Абонаментът ползва лимита ти в claude.ai (общ с Claude Code).\n"
                      "API ключът ползва кредитите в console.anthropic.com; пази се в KWallet.\n"
                      "Клавиши: Meta+Alt+G — лентата, Meta+Alt+V — говори. Сменят се в\n"
                      "Системни настройки → Клавишни комбинации → Airglide.")
        note.setStyleSheet("color:gray")
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(note)
        lay.addWidget(buttons)

    def apply(self) -> str | None:
        s = self.settings
        s.backend = self.backend.currentData()
        cm = self.code_model.currentData()
        s.code_model = cm if cm is not None and self.code_model.currentText() == self.code_model.itemText(
            self.code_model.currentIndex()) else self.code_model.currentText().strip()
        s.model = self.model.currentText().strip() or s.model
        s.effort = self.effort.currentText()
        s.speak_replies = self.speak.isChecked()
        s.confirm_risky = self.confirm.isChecked()
        s.whisper_model = self.whisper.currentText()
        s.speech_service = self.stt.currentData()
        s.voice_language = self.lang.currentData()
        s.save()
        if self.groq_key.text().strip():
            config.set_groq_key(self.groq_key.text())
        if self.key.text().strip():
            return config.set_api_key(self.key.text())
        return None


# --------------------------------------------------------------------------- controller

class Airglide(QObject):
    def __init__(self, app: QApplication):
        super().__init__()
        self.app = app
        self.settings = config.Settings.load()
        self.bridge = Bridge()
        self.bar = Bar()
        self.pointer = Pointer()
        self.speaker = Speaker()
        self.listener = self._make_listener()
        self._cloud_warned = ""
        self.target: dict | None = None
        self.agent = None
        self.code_agent = None
        self.worker: threading.Thread | None = None
        self.cancel = threading.Event()
        self._answer: list = []
        self._answered = threading.Event()

        self.desktop_w, self.desktop_h = desktop.desktop_size()
        self.vin = VirtualInput(self.desktop_w, self.desktop_h)

        b = self.bridge
        b.reply.connect(self._on_reply)
        b.status.connect(lambda t: self.bar.set_reply(t, "#aab3d6"))
        b.level.connect(self._on_level)
        b.heard.connect(self._on_heard)
        b.partial.connect(self._on_partial)
        b.ask.connect(self._on_ask)
        b.point.connect(self.pointer.show_at)
        b.shortcut.connect(self._on_shortcut)
        b.command.connect(self._on_shortcut)
        b.busy.connect(self.bar.set_busy)
        self.bar.submitted.connect(self.submit)
        self.bar.mic_clicked.connect(self.talk)
        self.bar.stop_clicked.connect(self.stop)
        self.bar.menu_clicked.connect(lambda: self.menu.popup(self.bar.mapToGlobal(self.bar.gear.geometry().bottomLeft())))
        self.bar.answered.connect(self._on_answered)

        self.anim = QTimer(self)
        self.anim.timeout.connect(self.bar.update)
        self.anim.start(33)
        self.autohide = QTimer(self)
        self.autohide.setSingleShot(True)
        self.autohide.timeout.connect(self._maybe_hide)
        self.replace_timer = QTimer(self)
        self.replace_timer.setSingleShot(True)
        self.replace_timer.timeout.connect(lambda: self._place(activate=False))
        self.bar.installEventFilter(self)

        self.tray = QSystemTrayIcon(make_icon(), self)
        self.tray.setToolTip("Airglide — Meta+Alt+G")
        self.menu = QMenu()
        for text, fn in (("Покажи лентата  (Meta+Alt+G)", self.show_bar),
                         ("Говори  (Meta+Alt+V)", self.talk),
                         ("Нов разговор", self.new_conversation),
                         ("Провери настройката", self.check_setup),
                         ("Настройки…", self.open_settings),
                         ("Изход", self.quit)):
            a = QAction(text, self.menu)
            a.triggered.connect(fn)
            self.menu.addAction(a)
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(lambda r: self.toggle() if r == QSystemTrayIcon.Trigger else None)
        self.tray.show()

        kwin.on_command("toggle", lambda: b.command.emit("toggle"))
        kwin.on_command("talk", lambda: b.command.emit("talk"))
        kwin.on_command("show", lambda: b.command.emit("show"))
        kwin.on_command("quit", lambda: b.command.emit("quit"))
        kwin.app_handlers.update(status=b.status.emit, confirm=self._confirm, point=b.point.emit,
                                 focus_target=self._focus_target, target_info=lambda: self.target)
        kwin.export_app()
        self.shortcuts_ok = _safe(kwin.register_shortcuts, SHORTCUTS, lambda a: b.shortcut.emit(a)) or {}

        # Load the speech model in the background so the first "talk" is quick.
        self._load_listener()
        self._warm_model()

    def _make_listener(self) -> Listener:
        s = self.settings
        cloud = None
        key = config.get_groq_key() if s.speech_service == "groq" else None
        if key:
            cloud = GroqTranscriber(key, s.groq_model, s.voice_language)
        return Listener(s.whisper_model, s.voice_language, cloud=cloud)

    def _load_listener(self):
        listener = self.listener
        def load():
            if listener.cloud:
                listener.cloud.warm()
            _safe(listener.load)
        threading.Thread(target=load, daemon=True).start()

    # ----------------------------------------------------------- showing
    def eventFilter(self, obj, ev):
        if obj is self.bar and ev.type() == ev.Type.Resize and self.bar.isVisible():
            self.replace_timer.start(30)
        return False

    def _place(self, activate: bool):
        h = self.bar.sizeHint().height()
        ref = self.target["id"] if self.target else None
        threading.Thread(target=lambda: _safe(kwin.place_own, BAR_CAPTION, "bottom", BAR_WIDTH, h,
                                              activate=activate, screen_of=ref), daemon=True).start()

    def _remember_target(self):
        w = _safe(kwin.active_window)
        if w and not desktop.is_own(w):
            self.target = w

    def show_bar(self):
        self._remember_target()
        self.bar.adjustSize()
        self.bar.show()
        self.bar.raise_()
        self.bar.activateWindow()
        self._place(activate=True)
        self.bar.edit.setFocus()
        self.autohide.stop()

    def toggle(self):
        if self.bar.isVisible() and not self.bar.busy:
            self.bar.hide()
        else:
            self.show_bar()

    def _maybe_hide(self):
        if self.bar.busy or self.bar.listening or self.bar.question_box.isVisible():
            return
        if self.bar.edit.hasFocus() and self.bar.isActiveWindow():
            return
        self.bar.hide()

    def _on_shortcut(self, action: str):
        if action == "toggle":
            self.toggle()
        elif action == "talk":
            self.talk()  # starts dictation, or finishes it when already listening
        elif action == "show":
            self.show_bar()
        elif action == "quit":
            self.quit()

    # ----------------------------------------------------------- voice
    def talk(self):
        if self.bar.listening:
            self.finish_talking()
            return
        if self.bar.busy:
            self.stop()
        if not self.bar.isVisible():
            self.show_bar()
        self.speaker.stop()
        self.bar.set_listening(True)
        self.bar.set_reply("Слушам… Когато си готов: ● или Meta+Alt+V. Esc отказва.", "#ff9aa6")
        listener = self.listener

        def run():
            try:
                text = listener.listen(on_level=lambda v: self.bridge.level.emit(v),
                                       on_partial=lambda t: self.bridge.partial.emit(t))
                self.bridge.heard.emit(text)
            except Exception as e:
                traceback.print_exc()
                self.bridge.heard.emit("")
                self.bridge.reply.emit(f"Микрофонът не проработи: {e}")

        threading.Thread(target=run, daemon=True).start()

    def finish_talking(self):
        """The person is done: stop recording and send what they said."""
        self.listener.stop()
        self.bar.set_reply("Разпознавам последното…", "#aab3d6")

    def _on_partial(self, text: str):
        if self.bar.listening:
            self.bar.set_reply("„" + text + "“", "#ffd0d6")

    def _on_level(self, v: float):
        self.bar.level = v

    def _on_heard(self, text: str):
        if not self.bar.listening and not text:
            return  # cancelled with Esc / ■
        self.bar.set_listening(False)
        err = self.listener.cloud_error
        if err and err != self._cloud_warned:
            self._cloud_warned = err
            self.tray.showMessage("Airglide", f"Groq не отговори ({err}) — ползвам локалното разпознаване.")
        if not text:
            self.bar.set_reply("Не чух нищо.", "#aab3d6")
            self.autohide.start(6000)
            return
        if commands._clean(text) in ("stop", "стоп", "спри", "cancel", "отказ"):
            self.stop()
            self.bar.set_reply("Спрях.", "#aab3d6")
            return
        self.submit(text, spoken=True)

    # ----------------------------------------------------------- requests
    def submit(self, text: str, spoken: bool = False):
        if self.worker and self.worker.is_alive():
            self.bar.set_reply("Още работя по предишното — натисни ■, за да го спра.", "#ffd88a")
            return
        self.autohide.stop()
        self.speaker.stop()
        self.cancel.clear()
        self.bar.set_reply(("„" + text + "“") if spoken else "…", "#aab3d6")
        self.bridge.busy.emit(True)
        self.worker = threading.Thread(target=self._work, args=(text,), daemon=True)
        self.worker.start()

    def stop(self):
        self.cancel.set()
        if self.bar.listening:
            self.listener.stop(discard=True)
            self.bar.set_listening(False)
            self.bar.set_reply("Отказах.", "#aab3d6")
        self.speaker.stop()
        if self.agent:
            self.agent.cancel.set()
        if self.code_agent:
            self.code_agent.stop()
        if self.bar.question_box.isVisible():
            self._on_answered(False)

    def _work(self, text: str):
        try:
            reply = self._handle(text)
        except Exception as e:
            traceback.print_exc()
            reply = self._explain_error(e)
        self.bridge.busy.emit(False)
        self.bridge.reply.emit(reply)

    def _explain_error(self, e: Exception) -> str:
        try:
            import anthropic
            if "credit balance" in str(e).lower():
                return ("Ключът работи, но в Anthropic акаунта няма кредит. Зареди от "
                        "platform.claude.com → Billing и опитай пак.")
            if isinstance(e, anthropic.AuthenticationError):
                return "API ключът не е валиден. Смени го от ⋯ → Настройки."
            if isinstance(e, anthropic.PermissionDeniedError):
                return "Ключът няма достъп до този модел."
            if isinstance(e, anthropic.RateLimitError):
                return "Твърде много заявки — опитай пак след малко."
            if isinstance(e, anthropic.APIConnectionError):
                return "Няма връзка с Anthropic. Провери интернета."
            if isinstance(e, anthropic.APIStatusError):
                return f"Грешка от модела ({e.status_code}): {str(e)[:160]}"
        except ImportError:
            pass
        return f"Нещо се обърка: {e}"

    def _can_open(self, name: str) -> bool:
        return desktop.find_app(name) is not None or desktop.find_window(name) is not None

    def _handle(self, text: str) -> str:
        plan = commands.parse(text, self._can_open)
        if plan is not None:
            return self._run_plan(plan, commands.is_bg(text))
        if self.settings.effective_backend() == "subscription":
            from .claude_code import CodeAgent
            if self.code_agent is None:
                self.code_agent = CodeAgent(self.settings, lambda: self.target)
            self.code_agent.settings = self.settings
            return self.code_agent.run(text, self.bridge.status.emit)
        key = config.get_api_key()
        if not key:
            loose = commands.parse(text)
            if loose and loose.steps and loose.steps[0].do in ("open", "switch"):
                return f"Не намерих „{loose.steps[0].arg}“."
            return ("За това ми трябва модел. Избери абонамент или добави API ключ от ⋯ → Настройки. "
                    "Без модел мога: „отвори …“, „нов таб“, „превърти надолу“, сметки и др.")
        if self.agent is None or self.agent.api_key != key:
            from .agent import Agent
            from .actions import Env
            env = Env(vin=self.vin, desktop_w=self.desktop_w, desktop_h=self.desktop_h,
                      status=self.bridge.status.emit, confirm=self._confirm,
                      point=self.bridge.point.emit, focus_target=self._focus_target,
                      target_info=lambda: self.target)
            self.agent = Agent(self.settings, key, env)
        self.agent.settings = self.settings
        return self.agent.run(text)

    def _warm_model(self):
        """Start Claude Code ahead of time so the first request answers quickly."""
        if self.settings.effective_backend() == "subscription":
            from .claude_code import CodeAgent
            if self.code_agent is None:
                self.code_agent = CodeAgent(self.settings, lambda: self.target)
            threading.Thread(target=self.code_agent.warm, daemon=True).start()

    def new_conversation(self):
        if self.agent:
            self.agent.reset()
        if self.code_agent:
            self.code_agent.reset()
        self.bar.set_reply("Започваме начисто.", "#aab3d6")
        self.show_bar()

    # Called from worker threads.
    def _confirm(self, question: str) -> bool:
        self._answered.clear()
        self._answer = []
        self.bridge.ask.emit(question)
        while not self._answered.wait(0.2):
            if self.cancel.is_set():
                return False
        return bool(self._answer and self._answer[0])

    def _on_ask(self, question: str):
        if not self.bar.isVisible():
            self.bar.show()
            self._place(activate=False)
        self.bar.ask(question)
        if self.settings.speak_replies:
            self.speaker.say(question)

    def _on_answered(self, ok: bool):
        self.bar.clear_question()
        self._answer = [ok]
        self._answered.set()

    def _focus_target(self) -> dict | None:
        """Make sure keys go to the person's app, not to this bar."""
        active = _safe(kwin.active_window)
        if active and not desktop.is_own(active):
            self.target = active
            return active
        if self.target:
            _safe(kwin.activate, self.target["id"])
            time.sleep(0.15)
        return self.target

    def _run_plan(self, plan: commands.Plan, bg: bool) -> str:
        replies = [plan.reply] if plan.reply else []
        for step in plan.steps:
            if self.cancel.is_set():
                return "Спрях."
            if step.risky and self.settings.confirm_risky:
                what = {"ctrl+w": "затворя таба", "close": "затворя прозореца"}.get(step.arg, f"натисна {step.arg}")
                if not self._confirm(f"Да {what}?" if bg else f"OK to {what}?"):
                    return "Добре, не го правя." if bg else "OK, I won't."
            if step.do == "open":
                w = desktop.find_window(step.arg)
                if w:
                    kwin.activate(w["id"])
                    self.target = w
                    continue
                app = desktop.find_app(step.arg)
                if not app:
                    return f"Не намерих „{step.arg}“." if bg else f"I couldn't find {step.arg}."
                self.bridge.status.emit(f"Отварям {app.name}…")
                desktop.launch(app)
                w = desktop.wait_for_window(step.arg, timeout=8) or desktop.wait_for_window(app.name, 2)
                if w:
                    kwin.activate(w["id"])
                    self.target = w
            elif step.do == "wait_app":
                w = desktop.wait_for_window(step.arg, timeout=8)
                if w:
                    kwin.activate(w["id"])
                    self.target = w
                    time.sleep(0.6)
            elif step.do == "switch":
                w = desktop.find_window(step.arg)
                if not w:
                    app = desktop.find_app(step.arg)
                    if not app:
                        return f"„{step.arg}“ не е отворено." if bg else f"{step.arg} isn't open."
                    desktop.launch(app)
                    w = desktop.wait_for_window(step.arg, timeout=8)
                if w:
                    kwin.activate(w["id"])
                    self.target = w
            elif step.do == "key":
                self._focus_target()
                self.vin.press(step.arg)
                time.sleep(0.05)
            elif step.do == "type":
                target = self._focus_target()
                desktop.paste_text(self.vin, step.arg, target)
            elif step.do == "scroll":
                target = self._focus_target()
                x = y = None
                if target:
                    x, y = target["x"] + target["w"] / 2, target["y"] + target["h"] / 2
                self.vin.scroll(step.arg, 5, x, y)
            elif step.do == "window":
                target = self._focus_target()
                if not target:
                    return "Няма прозорец отпред." if bg else "There's no window in front."
                if step.arg == "close":
                    kwin.close_window(target["id"])
                elif step.arg == "minimize":
                    kwin.set_minimized(target["id"], True)
                elif step.arg == "maximize":
                    kwin.toggle_maximized(target["id"])
            elif step.do == "run":
                subprocess.Popen(shlex.split(step.arg), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True)
        return " ".join(r for r in replies if r) or ("Готово." if bg else "Done.")

    def _on_reply(self, text: str):
        self.bar.set_busy(False)
        self.bar.set_reply(text)
        if not self.bar.isVisible():
            self.bar.show()
            self._place(activate=False)
        if self.settings.speak_replies:
            self.speaker.say(text)
        self.autohide.start(max(8000, min(30000, len(text) * 90)))

    # ----------------------------------------------------------- menu
    def open_settings(self):
        d = SettingsDialog(self.settings)
        if d.exec():
            where = d.apply()
            old = self.listener
            self.listener = self._make_listener()
            if (old.model_size, old.language) == (self.listener.model_size, self.listener.language):
                self.listener._model = old._model   # same local model: keep it loaded
            self._cloud_warned = ""
            self._load_listener()
            self.agent = None
            if self.code_agent:
                self.code_agent.close()
            self.code_agent = None
            self._warm_model()
            if where:
                self.tray.showMessage("Airglide", "Ключът е запазен " + ("в KWallet." if where == "keyring"
                                                                        else "във файл (без KWallet)."))

    def check_setup(self):
        lines = []
        def row(ok, text):
            lines.append(("✅ " if ok else "❌ ") + text)
        row(True, f"Виртуална клавиатура и мишка ({self.desktop_w}×{self.desktop_h})")
        row(_safe(kwin.cursor) is not None, "Връзка с KWin (прозорци, курсор)")
        try:
            desktop.screenshot(self.desktop_w, self.desktop_h)
            row(True, "Снимки на екрана (spectacle)")
        except Exception as e:
            row(False, f"Снимки на екрана: {e}")
        row(bool(self.shortcuts_ok.get("toggle")), "Клавиш Meta+Alt+G")
        row(bool(self.shortcuts_ok.get("talk")), "Клавиш Meta+Alt+V")
        row(self.listener._model is not None, f"Локално разпознаване (whisper {self.listener.model_size})"
            + ("" if self.listener._model is not None else " — още се зарежда"))
        if self.settings.speech_service == "groq":
            row(self.listener.cloud is not None, "Точно разпознаване: Groq " + self.settings.groq_model
                + ("" if self.listener.cloud else " — добави Groq ключ в Настройки"))
        from .claude_code import logged_in
        backend = self.settings.effective_backend()
        if backend == "subscription":
            row(logged_in(), "Модел: Claude абонамент през Claude Code" + ("" if logged_in() else " — пусни `claude` и влез"))
        else:
            row(bool(config.get_api_key()), "Модел: Anthropic API ключ" + ("" if config.get_api_key() else " — добави го в Настройки"))
        QMessageBox.information(None, "Airglide — проверка", "\n".join(lines))

    def quit(self):
        self.stop()
        if self.code_agent:
            self.code_agent.close()
        self.tray.hide()
        self.vin.close()
        self.app.quit()


def main(argv: list[str]) -> int:
    # The D-Bus loop runs GLib's default context on its own thread; Qt must not claim it.
    os.environ["QT_NO_GLIB"] = "1"
    cmd = argv[1] if len(argv) > 1 else "show"
    if not kwin.claim_name():
        # Already running: hand the command over.
        if cmd == "background":
            return 0
        return 0 if kwin.send_command(cmd if cmd in ("toggle", "talk", "show", "quit") else "show") else 1
    if cmd == "quit":
        return 0
    QGuiApplication.setDesktopFileName("airglide")
    app = QApplication(argv)
    app.setApplicationName("Airglide")
    app.setQuitOnLastWindowClosed(False)
    app.setWindowIcon(make_icon())
    ag = Airglide(app)
    if cmd in ("toggle", "show"):
        QTimer.singleShot(300, ag.show_bar)
    elif cmd == "talk":
        QTimer.singleShot(300, ag.talk)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
