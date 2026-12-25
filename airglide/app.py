"""The interface: tray icon, the floating bar, the pointer, settings."""
from __future__ import annotations

import json
import os
import re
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
                               QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMenu, QMessageBox, QPlainTextEdit, QProgressBar,
                               QPushButton, QScrollArea, QSizePolicy, QSplitter, QSystemTrayIcon,
                               QTextBrowser, QToolButton, QVBoxLayout, QWidget)

from . import commands, config, context, desktop, history, kwin, plat, runs
from .inputdev import VirtualInput
from .speech import (LONG_PAUSE, CloudChain, CloudflareTranscriber, GroqTranscriber, Listener, Speaker,
                     engine_label, record_phrase, sounds_unfinished)

BAR_CAPTION = "Airglide"
POINTER_CAPTION = "Airglide pointer"
BAR_WIDTH = 540
BAR_TOP = 60          # default distance from the top of the screen: below the title bars
FOLLOW_UP_WAIT = 8.0     # after an answer the mic listens again this long for a next request
TEXT_MAX_SHARE = 0.55   # the text area grows up to this share of the screen height, then scrolls
QT_META, QT_ALT, QT_SPACE = 0x10000000, 0x08000000, 0x20
# action -> (name, keys, earlier default keys that get moved to the new ones)
SHORTCUTS = {"toggle": ("Show or hide Airglide", [QT_META | QT_ALT | ord("G")], []),
             "talk": ("Talk to Airglide", [QT_META | QT_SPACE, QT_META | QT_ALT | ord("V")],
                      [QT_META | QT_ALT | ord("V")])}
TALK_KEY = plat.TALK_KEY
TOGGLE_KEY = plat.TOGGLE_KEY

WAITING = "WAITING"
DONE_TAG, NEED_TAG = "[DONE]", "[NEED_INPUT]"
QUICK_FIRST = 0.35   # a short first phrase is cut after this much quiet (not 0.7 s): plain commands run sooner
MAX_NUDGES = {"quick": 3, "deep": 8}   # times a task that stopped short of its goal is sent on its way again
DEEP_STICKY = 600    # s: after a deep task, follow-ups stay with it (same conversation, same care)
DETAIL_LINES = 8     # steps shown live in the bar under "▾ детайли"
# A request with a goal, not a quick command: these go to the deep (more thinking) conversation.
DEEP_WORDS = re.compile(
    r"(?i)(?<!\w)(продълж\w*|довърш\w*|докрай|не спирай|направи|попълни|качи|публикувай|настрой|оправи|"
    r"провери|намери|сравни|организирай|подготви|напиши|създай|задача\w*|всичко|целия|цялото|прочети|"
    r"обясни|анализирай|t3|т3|агент\w*|keep going|continue|finish|set up|fill|upload|publish|create|"
    r"write|check|fix|find|organi[sz]e|task|everything|read|explain|analy[sz]e)(?!\w)")
CONTINUE = ("[continue] You stopped without [DONE] or [NEED_INPUT], so the goal may not be met yet. Check "
            "where things stand (take a screenshot if needed) and keep working towards the goal: if something "
            "failed, try another way. End with [DONE] when it is finished, or [NEED_INPUT] if you really need "
            "the person.")


class NeedModel(Exception):
    """A command that looked local turned out to need the model (e.g. a button with no name)."""


def is_waiting(text: str) -> bool:
    """The model's "the thought is not finished yet": WAITING alone, or as its last line."""
    lines = [ln.strip().strip(".…").upper() for ln in (text or "").strip().splitlines() if ln.strip()]
    return bool(lines) and lines[-1] == WAITING


def strip_waiting(text: str) -> str:
    lines = (text or "").strip().splitlines()
    while lines and (not lines[-1].strip() or lines[-1].strip().strip(".…").upper() == WAITING):
        lines.pop()
    return "\n".join(lines).strip()


def strip_tags(text: str) -> str:
    return re.sub(r"\s*\[(DONE|NEED_INPUT)\]\s*", " ", text or "").strip()   # the model's answer to an unfinished spoken thought
STOP_WORDS = ("stop", "стоп", "спри", "cancel", "отказ", "откажи")
YES_WORDS = ("да", "добре", "давай", "може", "потвърждавам", "yes", "ok", "okay", "окей", "go ahead")
NO_WORDS = ("не", "недей", "no", "не го прави")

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
    phrase = Signal(str)
    done = Signal(str)
    ask = Signal(str)
    point = Signal(float, float, str)
    shortcut = Signal(str)
    busy = Signal(bool)
    command = Signal(str)
    trace = Signal(str, str)     # kind (think / say / tool / result / error), text


# --------------------------------------------------------------------------- bar

class Bar(QWidget):
    submitted = Signal(str)
    mic_clicked = Signal()
    stop_clicked = Signal()
    menu_clicked = Signal()
    answered = Signal(bool)
    dragged = Signal()
    hovered = Signal(bool)
    escaped = Signal()
    close_clicked = Signal()
    history_clicked = Signal()
    details_clicked = Signal()

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setWindowTitle(BAR_CAPTION)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFixedWidth(BAR_WIDTH)
        self.level = 0.0
        self.listening = False
        self.busy = False

        # The text (what they said, what is happening, the answer) wraps inside a scroll area:
        # the bar grows with it up to TEXT_MAX_H, then it scrolls.
        self.reply = QLabel()
        self.reply.setWordWrap(True)
        self.reply.setTextFormat(Qt.RichText)
        self.reply.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        # Wheel and drag pass through the text to the scroll area and the bar.
        self.reply.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.reply.setStyleSheet("background:transparent; padding:1px 4px;")
        self.scroll = QScrollArea()
        self.scroll.setWidget(self.reply)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet(
            "QScrollArea, QScrollArea > QWidget > QWidget {background:transparent}"
            "QScrollBar:vertical{background:rgba(255,255,255,18);width:9px;margin:0;border-radius:4px}"
            "QScrollBar::handle:vertical{background:rgba(255,255,255,120);border-radius:4px;min-height:28px}"
            "QScrollBar::handle:vertical:hover{background:rgba(255,255,255,190)}"
            "QScrollBar::add-line, QScrollBar::sub-line{height:0}"
            "QScrollBar::add-page, QScrollBar::sub-page{background:transparent}")
        self.scroll.viewport().setAutoFillBackground(False)
        self.scroll.hide()

        self.question = QLabel()
        self.question.setWordWrap(True)
        self.question.setStyleSheet("color:#ffd88a; font-size:13px; padding:1px 4px;")
        self.yes = QPushButton("Да, позволи")
        self.no = QPushButton("Не")
        for b, color in ((self.yes, "#4c7dff"), (self.no, "#3a3d4a")):
            b.setCursor(Qt.PointingHandCursor)
            b.setStyleSheet(f"QPushButton{{background:{color};color:white;border:none;border-radius:10px;"
                            "padding:4px 12px;font-size:13px}} QPushButton:hover{{background:#5d8bff}}")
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
        self.mic.setToolTip(f"Говори: пуска и спира микрофона ({TALK_KEY})")
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("Попитай или кажи какво да направя…")
        self.edit.returnPressed.connect(self._submit)
        self.stop = QToolButton()
        self.stop.setText("■")
        self.stop.setToolTip("Спри / откажи (Esc)")
        self.stop.hide()
        self.gear = QToolButton()
        self.gear.setText("⋯")
        self.gear.setToolTip("Меню")
        self.details = QToolButton()
        self.details.setText("▾")
        self.details.setToolTip("Детайли: какво мисли и прави (покажи / скрий)")
        self.hist = QToolButton()
        self.hist.setText("🕘")
        self.hist.setToolTip("История: какво съм правил, стъпка по стъпка")
        self.close_btn = QToolButton()
        self.close_btn.setText("✕")
        self.close_btn.setToolTip("Скрий лентата (работата продължава)")
        for b in (self.mic, self.stop, self.details, self.hist, self.close_btn, self.gear):
            b.setCursor(Qt.PointingHandCursor)
            b.setFixedSize(28, 28)
            b.setStyleSheet("QToolButton{background:rgba(43,46,59,200);color:#dfe4ff;border:none;"
                            "border-radius:14px;font-size:13px} QToolButton:hover{background:#3b3f52}")
        self.edit.setStyleSheet("QLineEdit{background:transparent;color:white;border:none;font-size:14px;"
                                "padding:3px} QLineEdit::placeholder{color:#8d93ad}")
        self.mic.clicked.connect(self.mic_clicked)
        self.stop.clicked.connect(self.stop_clicked)
        self.gear.clicked.connect(self.menu_clicked)
        self.details.clicked.connect(self.details_clicked)
        self.hist.clicked.connect(self.history_clicked)
        self.close_btn.clicked.connect(self.close_clicked)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.mic)
        row.addWidget(self.edit, 1)
        row.addWidget(self.stop)
        row.addWidget(self.details)
        row.addWidget(self.hist)
        row.addWidget(self.close_btn)
        row.addWidget(self.gear)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 7, 12, 7)
        lay.setSpacing(4)
        lay.addWidget(self.scroll)
        lay.addWidget(self.question_box)
        lay.addLayout(row)
        self.setFont(QFont("Noto Sans", 11))

    def _submit(self):
        text = self.edit.text().strip()
        if text:
            self.edit.clear()
            self.submitted.emit(text)

    def mousePressEvent(self, e):
        # Drag the bar by any empty part of it; KWin moves it (Wayland apps can't move themselves).
        if e.button() == Qt.LeftButton and self.windowHandle() and self.windowHandle().startSystemMove():
            self.dragged.emit()
            return
        super().mousePressEvent(e)

    def enterEvent(self, e):
        self.hovered.emit(True)
        super().enterEvent(e)

    def leaveEvent(self, e):
        self.hovered.emit(False)
        super().leaveEvent(e)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.escaped.emit()   # hides (and drops a dictation); work goes on — ■ stops it
            return
        super().keyPressEvent(e)

    def set_reply(self, text: str, color: str = "#eef1ff"):
        self.set_lines([(text, color)] if text else [], follow_end=False)

    def set_lines(self, lines: list[tuple], follow_end: bool = True):
        """Show separate lines (text, colour[, font px]), each wrapped on its own; '' hides the text area."""
        html = "".join(
            f'<div style="color:{line[1]}; font-size:{line[2] if len(line) > 2 else 13}px; '
            f'margin-bottom:3px">{_wrappable(line[0])}</div>'
            for line in lines if line[0])
        bar = self.scroll.verticalScrollBar()
        at_end = bar.value() >= bar.maximum() - 4
        self.reply.setText(html)
        self.scroll.setVisible(bool(html))
        self.fit()
        # Live text grows at the end: keep the end in view, unless they scrolled up to read.
        # A new answer starts at the top.
        if follow_end and at_end:
            QTimer.singleShot(0, lambda: bar.setValue(bar.maximum()))
        elif not follow_end:
            QTimer.singleShot(0, lambda: bar.setValue(0))

    def fit(self):
        """Size the bar to its contents for its fixed width, so nothing is squeezed together.

        Wayland windows don't size themselves well from sizeHint with wrapped text, and KWin
        places the bar at exactly this height, so it is computed here and fixed.
        """
        lay = self.layout()
        m = lay.contentsMargins()
        inner = BAR_WIDTH - m.left() - m.right()
        if self.scroll.isVisibleTo(self):
            need = self.reply.heightForWidth(inner - 10)   # 10: room for the scroll bar
            screen = self.screen() or QGuiApplication.primaryScreen()
            most = int(screen.availableGeometry().height() * TEXT_MAX_SHARE) if screen else 500
            self.scroll.setFixedHeight(max(18, min(need + 2, most)))
        lay.invalidate()
        lay.activate()
        h = lay.totalHeightForWidth(BAR_WIDTH) if lay.hasHeightForWidth() else lay.totalSizeHint().height()
        self.setFixedHeight(max(h, lay.totalMinimumSize().height()))

    def set_busy(self, busy: bool):
        self.busy = busy
        self.stop.setVisible(busy or self.listening)
        self.update()

    def set_listening(self, on: bool):
        self.listening = on
        self.mic.setText("●" if on else "🎤")
        self.mic.setStyleSheet(
            "QToolButton{background:%s;color:white;border:none;border-radius:14px;font-size:13px}"
            % ("#d64b5b" if on else "#2b2e3b"))
        self.stop.setVisible(self.busy or on)
        self.update()

    def ask(self, question: str):
        self.question.setText(question)
        self.question_box.show()
        self.fit()
        self.yes.setFocus()

    def clear_question(self):
        self.question_box.hide()
        self.fit()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        p.setPen(QPen(QColor(255, 255, 255, 35), 1))
        p.setBrush(QColor(22, 24, 33, 218))   # see-through, still readable
        p.drawRoundedRect(r, 16, 16)
        if self.listening:
            w = r.width() * max(0.05, min(1.0, self.level))
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(214, 75, 91, 200))
            p.drawRoundedRect(QRectF(r.center().x() - w / 2, r.bottom() - 4, w, 3), 1.5, 1.5)
        elif self.busy:
            # Working: a pulsing blue outline round the whole bar and a light sweeping along the
            # bottom, so it is plain that Airglide is still doing something.
            import math
            pulse = 0.5 + 0.5 * math.sin(time.time() * 4.0)
            p.setPen(QPen(QColor(124, 156, 255, int(90 + 140 * pulse)), 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r.adjusted(1, 1, -1, -1), 15, 15)
            t = (time.time() * 0.8) % 1.0
            x = r.left() + 20 + (r.width() - 180) * t
            g = QLinearGradient(x, 0, x + 140, 0)
            g.setColorAt(0, QColor(124, 156, 255, 0))
            g.setColorAt(0.5, QColor(150, 180, 255, 240))
            g.setColorAt(1, QColor(124, 156, 255, 0))
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(g))
            p.drawRoundedRect(QRectF(x, r.bottom() - 5, 140, 4), 2, 2)


def _wrappable(text: str) -> str:
    """HTML-escaped, with break chances inside very long words (links, paths) so they wrap too."""
    import html as _html
    out = []
    for word in re.split(r"(\s+)", text):
        if len(word) > 32 and not word.isspace():
            word = "\u200b".join(word[i:i + 24] for i in range(0, len(word), 24))
        out.append(word)
    return _html.escape("".join(out)).replace("\n", "<br>")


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


# --------------------------------------------------------------------------- history

STEP_STYLE = {"think": ("💭", "#8f97bd"), "say": ("💬", "#dfe4ff"), "tool": ("•", "#b9c2e8"),
              "result": ("↳", "#8fd1b0"), "error": ("⚠", "#ffb86b")}


def _esc(text: str) -> str:
    import html as _html
    return _html.escape(text or "").replace("\n", "<br>")


class HistoryWindow(QWidget):
    """Every request: when, what they said, each step (its thinking, actions, T3 Code's answers)
    and the whole answer. Searchable; an answer can be copied and a request asked again."""

    def __init__(self, repeat):
        super().__init__(None, Qt.Window)
        self.setWindowTitle("Airglide — история")
        self.resize(1000, 680)
        self.repeat = repeat
        self.items: list[dict] = []
        self.search = QLineEdit()
        self.search.setPlaceholderText("Търси в историята…")
        self.search.textChanged.connect(self._fill)
        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._show)
        self.view = QTextBrowser()
        self.view.setOpenExternalLinks(True)
        self.view.setStyleSheet("QTextBrowser{background:#161821;color:#e6e9f7;border:none;padding:8px;font-size:13px}")
        split = QSplitter()
        split.addWidget(self.list)
        split.addWidget(self.view)
        split.setSizes([330, 670])
        copy = QPushButton("Копирай отговора")
        copy.clicked.connect(self._copy)
        again = QPushButton("Попитай пак")
        again.clicked.connect(self._again)
        refresh = QPushButton("Обнови")
        refresh.clicked.connect(self.reload)
        row = QHBoxLayout()
        row.addWidget(self.search, 1)
        row.addWidget(refresh)
        row.addWidget(copy)
        row.addWidget(again)
        lay = QVBoxLayout(self)
        lay.addLayout(row)
        lay.addWidget(split, 1)
        self.reload()

    def reload(self):
        keep = self._current()
        self.items = list(reversed(history.entries()))   # newest first
        self._fill(select=keep)

    def _matches(self, e: dict, q: str) -> bool:
        if not q:
            return True
        blob = " ".join([e.get("ask", ""), e.get("reply", "")] + [st.get("text", "") for st in e.get("steps") or []])
        return q in blob.lower()

    def _fill(self, *_, select: dict | None = None):
        q = self.search.text().strip().lower()
        self.list.blockSignals(True)
        self.list.clear()
        self.shown = [e for e in self.items if self._matches(e, q)]
        for e in self.shown:
            when = time.strftime("%d.%m %H:%M", time.localtime(e.get("t", 0)))
            mark = {"deep": "🧠 ", "run": "🤖 "}.get(e.get("level"), "")
            item = QListWidgetItem(f"{when}  {mark}{' '.join(e.get('ask', '').split())[:90]}")
            item.setToolTip(e.get("ask", "")[:500])
            self.list.addItem(item)
        self.list.blockSignals(False)
        row = self.shown.index(select) if select in self.shown else 0
        if self.shown:
            self.list.setCurrentRow(row)
            self._show(row)
        else:
            self.view.setHtml("<p style='color:#8d93ad'>Няма нищо.</p>")

    def _current(self) -> dict | None:
        row = self.list.currentRow() if hasattr(self, "shown") else -1
        return self.shown[row] if 0 <= row < len(getattr(self, "shown", [])) else None

    def _show(self, row: int):
        if not (0 <= row < len(self.shown)):
            return
        e = self.shown[row]
        when = time.strftime("%A %d.%m.%Y %H:%M:%S", time.localtime(e.get("t", 0)))
        meta = [when]
        if e.get("level"):
            meta.append("дълбоко мислене" if e["level"] == "deep" else "бързо")
        if e.get("secs"):
            meta.append(f"{e['secs']:.0f} s")
        if e.get("app"):
            meta.append(e["app"])
        parts = [f"<p style='color:#8d93ad;font-size:12px'>{_esc(' · '.join(meta))}</p>",
                 f"<p><b style='color:#ffd0d6'>Ти:</b> {_esc(e.get('ask', ''))}</p>"]
        steps = e.get("steps") or []
        if steps:
            parts.append("<p style='color:#8d93ad;margin-top:10px'>Стъпки:</p>")
            for st in steps:
                icon, color = STEP_STYLE.get(st.get("k"), ("•", "#b9c2e8"))
                text = st.get("text", "")
                if st.get("k") in ("result", "think") and len(text) > 300:
                    body = f"<div style='color:{color};font-size:12px;white-space:pre-wrap;margin-left:18px'>{_esc(text)}</div>"
                    parts.append(f"<div style='color:{color};margin:4px 0'>{icon} {_esc(text[:90])}…</div>{body}")
                else:
                    parts.append(f"<div style='color:{color};margin:3px 0'>{icon} {_esc(text)}</div>")
        elif e.get("did"):
            parts.append("<p style='color:#8d93ad'>Направено: " + _esc(", ".join(e["did"])) + "</p>")
        parts.append(f"<p style='margin-top:12px'><b style='color:#9fb4ff'>Airglide:</b> {_esc(e.get('reply', ''))}</p>")
        self.view.setHtml("".join(parts))

    def _copy(self):
        e = self._current()
        if e:
            QGuiApplication.clipboard().setText(e.get("reply", ""))

    def _again(self):
        e = self._current()
        if e and e.get("ask"):
            self.repeat(e["ask"])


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
        self.think = QComboBox()
        for label, v in (("автоматично: бързо за кратки команди, задълбочено за задачи", "auto"),
                         ("винаги бързо", "quick"), ("винаги задълбочено", "deep")):
            self.think.addItem(label, v)
        self.think.setCurrentIndex(max(0, self.think.findData(settings.think_mode)))
        form.addRow("Мислене", self.think)
        self.effort = QComboBox()
        self.effort.addItems(["low", "medium", "high"])
        self.effort.setCurrentText(settings.effort)
        form.addRow("Усилие: бързо ниво", self.effort)
        self.deep_effort = QComboBox()
        self.deep_effort.addItems(["medium", "high", "xhigh", "max"])
        self.deep_effort.setCurrentText(settings.deep_effort)
        form.addRow("Усилие: задълбочено ниво", self.deep_effort)
        self.speak = QCheckBox("Отговаряй на глас")
        self.speak.setChecked(settings.speak_replies)
        form.addRow("", self.speak)
        self.confirm = QCheckBox("Питай преди затваряне, изтриване, изпращане")
        self.confirm.setChecked(settings.confirm_risky)
        form.addRow("", self.confirm)
        self.stt = QComboBox()
        self.stt.addItem("в облака (Groq, после Cloudflare; гласът се праща там)", "groq")
        self.stt.addItem("само на този компютър", "local")
        self.stt.setCurrentIndex(max(0, self.stt.findData(settings.speech_service)))
        form.addRow("Разпознаване на говор", self.stt)
        self.groq_key = QLineEdit()
        self.groq_key.setEchoMode(QLineEdit.Password)
        self.groq_key.setPlaceholderText("запазен е" if config.get_groq_key() else "gsk_… (console.groq.com/keys)")
        form.addRow("Groq API ключ", self.groq_key)
        self.cf_account = QLineEdit(settings.cloudflare_account)
        self.cf_account.setPlaceholderText("Account ID (dash.cloudflare.com → AI → Workers AI)")
        form.addRow("Cloudflare Account ID", self.cf_account)
        self.cf_token = QLineEdit()
        self.cf_token.setEchoMode(QLineEdit.Password)
        self.cf_token.setPlaceholderText("запазен е" if config.get_cloudflare_token() else "Workers AI API токен")
        form.addRow("Cloudflare токен", self.cf_token)
        self.whisper = QComboBox()
        self.whisper.addItems(["tiny", "base", "small", "medium"])
        self.whisper.setCurrentText(settings.whisper_model)
        form.addRow("Локален модел (живо / офлайн)", self.whisper)
        self.lang = QComboBox()
        self.lang.addItem("български + English (смесено)", "bg")
        self.lang.addItem("само English", "en")
        self.lang.addItem("автоматично (по-слабо за смесена реч)", "")
        self.lang.setCurrentIndex(max(0, self.lang.findData(settings.voice_language)))
        form.addRow("Език на говора", self.lang)
        self.stream = QCheckBox("Започвай още докато говоря")
        self.stream.setChecked(settings.voice_stream)
        form.addRow("", self.stream)
        self.follow = QCheckBox("След отговор слушай пак (8 s) за следващото")
        self.follow.setChecked(settings.follow_up)
        form.addRow("", self.follow)
        self.silence = QComboBox()
        for label, v in ((f"само ръчно ({TALK_KEY} пуска и спира)", 0.0), ("след 1 s тишина", 1.0),
                         ("след 1.5 s тишина", 1.5), ("след 2.5 s тишина (време да помислиш)", 2.5),
                         ("след 4 s тишина", 4.0), ("след 6 s тишина", 6.0)):
            self.silence.addItem(label, v)
        i = self.silence.findData(float(settings.silence_stop))
        if i < 0:
            self.silence.addItem(f"след {settings.silence_stop:g} s тишина", float(settings.silence_stop))
            i = self.silence.count() - 1
        self.silence.setCurrentIndex(i)
        form.addRow("Спирай записа", self.silence)
        form.addRow("", QLabel("Недовършено изречение („и…“, „после…“) чака до 5 s."))
        self.hide_after = QComboBox()
        for label, v in (("никога — стои, докато не го затвориш", 0.0), ("след 30 s", 30.0),
                         ("след 1 min", 60.0), ("след 2 min", 120.0)):
            self.hide_after.addItem(label, v)
        self.hide_after.setCurrentIndex(max(0, self.hide_after.findData(float(settings.reply_hide or 0))))
        form.addRow("Скривай отговора", self.hide_after)
        note = QLabel("Абонаментът ползва лимита ти в claude.ai (общ с Claude Code).\n"
                      "API ключът ползва кредитите в console.anthropic.com; пази се в KWallet.\n"
                      f"Клавиши: {TOGGLE_KEY} — лентата, {TALK_KEY} — говори."
                      + ("" if plat.MAC else " Сменят се в\nСистемни настройки → Клавишни комбинации → Airglide."))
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
        s.deep_effort = self.deep_effort.currentText()
        s.think_mode = self.think.currentData()
        s.reply_hide = float(self.hide_after.currentData())
        s.speak_replies = self.speak.isChecked()
        s.confirm_risky = self.confirm.isChecked()
        s.whisper_model = self.whisper.currentText()
        s.speech_service = self.stt.currentData()
        s.voice_language = self.lang.currentData()
        s.voice_stream = self.stream.isChecked()
        s.follow_up = self.follow.isChecked()
        s.silence_stop = float(self.silence.currentData())
        s.cloudflare_account = self.cf_account.text().strip()
        s.save()
        if self.groq_key.text().strip():
            config.set_groq_key(self.groq_key.text())
        if self.cf_token.text().strip():
            config.set_cloudflare_token(self.cf_token.text())
        if self.key.text().strip():
            return config.set_api_key(self.key.text())
        return None


# --------------------------------------------------------------------------- voice setup

class VoiceSetupDialog(QDialog):
    """Read a few sentences once: voice print, their words, Whisper's usual mistakes."""

    result_ready = Signal(int, str, float)    # index, what was heard, accuracy
    failed = Signal(str)
    level = Signal(float)
    saved = Signal(str)

    def __init__(self, settings: config.Settings, cloud, parent=None):
        super().__init__(parent)
        from . import voice
        self.voice = voice
        self.settings = settings
        self.cloud = cloud
        self.setWindowTitle("Airglide — настрой гласа ми")
        self.setMinimumWidth(620)
        self.recordings: dict[int, tuple[bytes, str]] = {}
        self.idx = 0
        self.stop_rec = threading.Event()

        intro = QLabel("Прочети на глас изреченията едно по едно (натисни „Запиши“, говори, спри — "
                       "записът спира сам след кратка пауза). От тях Airglide научава гласа ти, за да "
                       "пропуска чужди гласове, и какво обикновено бърка при теб. Всичко остава на "
                       "лаптопа; само текстът се разпознава от Groq, както при диктовка.")
        intro.setWordWrap(True)
        self.words = QLineEdit(settings.my_words)
        self.words.setPlaceholderText("T3 Code, имената на проектите ти…")
        self.words.editingFinished.connect(self._refresh_sentences)
        self.fixes = QPlainTextEdit(voice.format_corrections(voice.load_corrections()))
        self.fixes.setPlaceholderText("Т3 код → T3 Code\nЕър глайд → Airglide")
        self.fixes.setFixedHeight(90)
        self.only_mine = QCheckBox("Слушай само моя глас (пропускай чужди гласове)")
        self.only_mine.setChecked(settings.only_my_voice)
        self.only_mine.toggled.connect(self._only_mine_toggled)   # applies at once, even without Save
        form = QFormLayout()
        form.addRow("Моите думи", self.words)
        form.addRow("Поправки", self.fixes)
        form.addRow("", self.only_mine)

        self.count = QLabel()
        self.sentence = QLabel()
        self.sentence.setWordWrap(True)
        self.sentence.setStyleSheet("font-size:20px; padding:10px; background:#20232e; color:white;"
                                    "border-radius:10px;")
        self.heard = QLabel()
        self.heard.setWordWrap(True)
        self.meter = QProgressBar()
        self.meter.setRange(0, 100)
        self.meter.setTextVisible(False)
        self.meter.setFixedHeight(6)
        self.rec = QPushButton("● Запиши")
        self.prev = QPushButton("← Назад")
        self.next = QPushButton("Напред →")
        self.save = QPushButton("Запази")
        self.rec.clicked.connect(self._record)
        self.prev.clicked.connect(lambda: self._go(self.idx - 1))
        self.next.clicked.connect(lambda: self._go(self.idx + 1))
        self.save.clicked.connect(self._save)
        row = QHBoxLayout()
        for b in (self.prev, self.rec, self.next):
            row.addWidget(b)
        row.addStretch(1)
        row.addWidget(self.save)
        lay = QVBoxLayout(self)
        lay.addWidget(intro)
        lay.addLayout(form)
        lay.addWidget(self.count)
        lay.addWidget(self.sentence)
        lay.addWidget(self.meter)
        lay.addWidget(self.heard)
        lay.addLayout(row)
        self.result_ready.connect(self._on_result)
        self.failed.connect(lambda t: (self.heard.setText(t), self.rec.setEnabled(True)))
        self.level.connect(lambda v: self.meter.setValue(int(v * 100)))
        self.saved.connect(self._on_saved)
        self._refresh_sentences()

    def _refresh_sentences(self):
        self.items = self.voice.sentences(self.voice.parse_words(self.words.text()))
        self._go(min(self.idx, len(self.items) - 1))

    def _go(self, i: int):
        self.idx = max(0, min(i, len(self.items) - 1))
        self.count.setText(f"Изречение {self.idx + 1} от {len(self.items)} · записани: {len(self.recordings)}")
        self.sentence.setText(self.items[self.idx])
        done = self.recordings.get(self.idx)
        self.heard.setText(f"Чух: „{done[1]}“" if done else "")
        self.prev.setEnabled(self.idx > 0)
        self.next.setEnabled(self.idx < len(self.items) - 1)
        self.save.setEnabled(len(self.recordings) >= 4)

    def _record(self):
        self.rec.setEnabled(False)
        self.heard.setText("Говори… (спира сам след пауза)")
        i, expected = self.idx, self.items[self.idx]
        words = self.voice.parse_words(self.words.text())

        def run():
            try:
                pcm = record_phrase(on_level=self.level.emit, stop=self.stop_rec)
                if not pcm:
                    self.failed.emit("Не чух нищо — опитай пак, по-близо до микрофона.")
                    return
                self.recordings[i] = (pcm, "")
                heard = ""
                if self.cloud:
                    # Raw Whisper output (no corrections), with their words in the prompt.
                    listener = Listener("small", self.settings.voice_language, cloud=self.cloud)
                    listener.vocabulary = ", ".join(words)
                    heard = listener.transcribe(pcm)
                self.recordings[i] = (pcm, heard)
                self.result_ready.emit(i, heard, self.voice.accuracy(expected, heard) if heard else -1.0)
            except Exception as e:
                traceback.print_exc()
                self.failed.emit(f"Записът не проработи: {e}")

        threading.Thread(target=run, daemon=True).start()

    def _on_result(self, i: int, heard: str, acc: float):
        self.rec.setEnabled(True)
        self.meter.setValue(0)
        expected = self.items[i]
        learned = self.voice.learn(expected, heard, self.voice.parse_words(self.words.text())) if heard else {}
        if learned:
            fixes = self.voice.parse_corrections(self.fixes.toPlainText())
            fixes.update(learned)
            self.fixes.setPlainText(self.voice.format_corrections(fixes))
        note = f"Чух: „{heard}“" if heard else "Записах (без Groq ключ не мога да проверя текста)."
        if acc >= 0:
            note += f"  · съвпадение {acc:.0%}"
        if learned:
            note += "  · научих: " + ", ".join(f"{w} → {r}" for w, r in learned.items())
        if i < len(self.items) - 1:
            self._go(i + 1)
        else:
            self._go(i)
        self.heard.setText(note)

    def _save(self):
        self.save.setEnabled(False)
        self.rec.setEnabled(False)
        self.heard.setText("Запазвам гласовия отпечатък…")
        recs = dict(self.recordings)
        items = list(self.items)

        def run():
            v = self.voice
            try:
                if v.available():
                    v.download_model()
                    embed = v.Embedder()
                    v.save_profile(v.build_profile([embed(pcm) for pcm, _ in recs.values()]))
                else:
                    raise RuntimeError("липсва пакетът sherpa-onnx (пусни ./install.sh)")
                v.SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
                from .speech import _wav
                for i, (pcm, heard) in recs.items():   # for checking recognition later, on their voice
                    (v.SAMPLES_DIR / f"{i:02d}.wav").write_bytes(_wav(pcm))
                    (v.SAMPLES_DIR / f"{i:02d}.json").write_text(json.dumps(
                        {"expected": items[i], "heard": heard}, ensure_ascii=False))
                self.saved.emit("")
            except Exception as e:
                traceback.print_exc()
                self.saved.emit(str(e))

        threading.Thread(target=run, daemon=True).start()

    def _on_saved(self, error: str):
        if error:
            self.heard.setText(f"Гласовият отпечатък не се запази: {error}")
            self.save.setEnabled(True)
            self.rec.setEnabled(True)
            return
        self.apply()
        self.accept()

    def _only_mine_toggled(self, on: bool):
        self.settings.only_my_voice = on
        self.settings.save()

    def apply(self):
        self.voice.save_corrections(self.voice.parse_corrections(self.fixes.toPlainText()))
        self.settings.my_words = ", ".join(self.voice.parse_words(self.words.text()))
        self.settings.only_my_voice = self.only_mine.isChecked()
        self.settings.save()

    def reject(self):
        self.stop_rec.set()
        super().reject()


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
        self.front: dict | None = None     # the window they were last in, whatever it is
        self.agent = None
        self._agents: dict = {}            # Claude Code conversations: "quick" and "deep"
        self.req_level: dict[int, str] = {}  # which of them each request went to
        self.deep_until = 0.0              # follow-ups until then stay in the deep conversation
        self.need_input = False            # the last answer asked them for something
        self.details_on = True             # show the steps and thinking live in the bar
        self.trace_lines: list[tuple] = [] # the steps of the work going on now
        self.history_win = None
        self._last_ask = ("", 0.0)         # the last request's words and when: repeats are dropped
        self.model_used = False            # the latest burst of work went to the model
        self.cancel = threading.Event()
        # Requests. Each dictation or typed line is one request (an id). A worker thread runs
        # them in order from `pending`; pieces of the request being worked on go straight into
        # the model's running turn, and a new request waits in the queue behind it.
        self.work_lock = threading.Lock()
        self.pending: list[dict] = []      # {"id", "kind": voice|typed|raw, "texts": [...]}
        self.working = False
        self.seq = 0
        self.rec_id: int | None = None     # the request being dictated now
        self.cur_id: int | None = None     # the request the worker is on
        self.started: set[int] = set()     # requests the model has seen
        self.ended: set[int] = set()       # requests whose recording is over (typed: at once)
        self.done_sent: set[int] = set()   # "[done speaking]" went to the model
        self.waiting_id: int | None = None # the model answered WAITING to this request
        self.local_done: dict[int, list[str]] = {}   # what ran without the model, per request
        self.ahead: set[int] = set()       # dictations the model started reading while they talked
        self.req_log: dict[int, dict] = {}            # for the history
        self.heard: list[str] = []         # phrases of the current dictation
        self.follow_text = ""              # the answer a follow-up dictation listens after
        self._phrase_count = 0             # phrases heard so far (all dictations), for send checks
        self._last_phrase_at = 0.0
        self.live_status = ""
        self.voice = False                 # the latest request came by voice
        self.replies: dict[int, str] = {}  # answers not shown yet, per request
        self.wrapped = True                # the latest answers are on show
        self._answer: list = []
        self._answered = threading.Event()
        # Runs: tasks other agents hand over (`airglide run`), each to an instance of its own.
        self.run_of: dict[int, str] = {}   # request id -> run id
        self.runs_seen: set[str] = set()

        self.desktop_w, self.desktop_h = desktop.desktop_size()
        self.vin = VirtualInput(self.desktop_w, self.desktop_h)

        b = self.bridge
        b.reply.connect(self._on_reply)
        b.status.connect(self._on_status)
        b.level.connect(self._on_level)
        b.heard.connect(self._on_heard)
        b.phrase.connect(self._on_phrase)
        b.done.connect(self._on_done)
        b.ask.connect(self._on_ask)
        b.point.connect(self.pointer.show_at)
        b.shortcut.connect(self._on_shortcut)
        b.command.connect(self._on_shortcut)
        b.busy.connect(self.bar.set_busy)
        b.trace.connect(self._on_trace)
        self.bar.submitted.connect(self.submit)
        self.bar.mic_clicked.connect(self.talk)
        self.bar.stop_clicked.connect(self.stop)
        self.bar.menu_clicked.connect(lambda: self.menu.popup(self.bar.mapToGlobal(self.bar.gear.geometry().bottomLeft())))
        self.bar.answered.connect(self._on_answered)
        self.bar.dragged.connect(self._on_dragged)
        self.bar.hovered.connect(self._on_hover)
        self.bar.escaped.connect(self._on_escape)
        self.bar.close_clicked.connect(self._close_bar)
        self.bar.history_clicked.connect(self.open_history)
        self.bar.details_clicked.connect(self._toggle_details)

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
        self.tray.setToolTip(f"Airglide — {TOGGLE_KEY}")
        self.menu = QMenu()
        for text, fn in ((f"Покажи лентата  ({TOGGLE_KEY})", self.show_bar),
                         (f"Говори  ({TALK_KEY})", self.talk),
                         ("История…", self.open_history),
                         ("Настрой гласа ми…", self.open_voice_setup),
                         ("Нов разговор (без история)", self.new_conversation),
                         ("Лентата горе в центъра", self.reset_bar_position),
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
        kwin.on_command("runs", lambda: b.command.emit("runs"))
        self.runs_timer = QTimer(self)
        self.runs_timer.timeout.connect(self.check_runs)
        self.runs_timer.start(3000)
        QTimer.singleShot(2000, self.check_runs)
        kwin.app_handlers.update(status=b.status.emit, confirm=self._confirm, point=b.point.emit,
                                 focus_target=self._focus_target, target_info=lambda: self.target,
                                 dictation=self._dictation_state, request_id=lambda: self.cur_id)
        kwin.export_app()
        self.shortcuts_ok = _safe(kwin.register_shortcuts, SHORTCUTS, lambda a: b.shortcut.emit(a)) or {}
        # Always know the window they (or the assistant) last worked in: keys go there, never
        # to a window remembered from when the dictation started.
        _safe(kwin.watch_activation, self._on_activated)

        # Load the speech model in the background so the first "talk" is quick.
        self._load_listener()
        self._warm_model()
        if plat.MAC:   # ask for what macOS must allow: Accessibility, Screen Recording
            from . import macperm
            QTimer.singleShot(1500, lambda: _safe(macperm.ask_first_time))
        # Apps fill in their accessibility trees (buttons by name) only while this is on.
        from . import a11y
        threading.Thread(target=lambda: _safe(a11y.enable), daemon=True).start()

    def _make_listener(self) -> Listener:
        s = self.settings
        cloud = None
        if s.speech_service == "groq":
            services = []
            key = config.get_groq_key()
            if key:
                services.append(GroqTranscriber(key, s.groq_model, s.voice_language))
            token = config.get_cloudflare_token()
            if token and s.cloudflare_account:
                services.append(CloudflareTranscriber(s.cloudflare_account, token, s.voice_language))
            if services:
                cloud = services[0] if len(services) == 1 else CloudChain(services)
        listener = Listener(s.whisper_model, s.voice_language, cloud=cloud)
        from . import voice
        listener.vocabulary = ", ".join(voice.parse_words(s.my_words) + [_safe(context.vocabulary) or ""])
        listener.corrections = voice.load_corrections()
        listener.save_to = str(config.DATA_DIR / "last-dictation.wav")
        return listener

    def _load_listener(self):
        listener = self.listener
        def load():
            if listener.cloud and hasattr(listener.cloud, "warm"):
                _safe(listener.cloud.warm)   # a slow or failing service must not stop the rest
            from . import voice
            if self.settings.only_my_voice and voice.has_profile() and voice.available() \
                    and voice.MODEL_FILE.exists():
                listener.voice_check = _safe(voice.VoiceCheck)
            _safe(listener.load)
        threading.Thread(target=load, daemon=True).start()

    # ----------------------------------------------------------- showing
    def eventFilter(self, obj, ev):
        if obj is self.bar and ev.type() == ev.Type.Resize and self.bar.isVisible():
            self.replace_timer.start(30)
        return False

    def _place(self, activate: bool):
        """Top centre of the screen with their window (or where they dragged it to)."""
        h = self.bar.height()
        # Opening the bar must leave them where they were: if KWin hands the bar the focus, it goes
        # back to the window they were in (T3 Code too), not to where Airglide would type.
        here = self.front or self.target
        ref = here["id"] if here else None
        pos = self.settings.extra.get("bar_pos") or {}
        dx, dy = int(pos.get("x", 0)), int(pos.get("y", BAR_TOP))
        threading.Thread(target=lambda: _safe(kwin.place_own, BAR_CAPTION, "top", BAR_WIDTH, h, dx, dy,
                                              activate=activate, screen_of=ref, restore=ref),
                         daemon=True).start()

    def _on_dragged(self):
        """They are moving the bar: once it settles, remember where (relative to the screen)."""
        self._drag_seq = getattr(self, "_drag_seq", 0) + 1
        seq = self._drag_seq

        def watch():
            last, still, started = None, 0, time.time()
            while seq == self._drag_seq and time.time() - started < 60:
                time.sleep(0.3)
                pos = _safe(kwin.own_offset, BAR_CAPTION)
                if pos is None:
                    return
                still = still + 1 if pos == last else 0
                last = pos
                if still >= 4 and time.time() - started > 1.0:
                    self.settings.extra["bar_pos"] = pos
                    _safe(self.settings.save)
                    return
        threading.Thread(target=watch, daemon=True).start()

    def reset_bar_position(self):
        self.settings.extra.pop("bar_pos", None)
        self.settings.save()
        if self.bar.isVisible():
            self._place(activate=False)

    @staticmethod
    def _workable(w: dict | None) -> bool:
        """A window the assistant may type into: not this bar, not T3 Code (they talk from there)."""
        return bool(w) and not desktop.is_own(w) and not desktop.is_protected(w)

    def _on_activated(self, w: dict):
        if w and not desktop.is_own(w):
            self.front = w        # where they really are (T3 Code included): the bar gives focus back here
        if self._workable(w):
            self.target = w       # where keys may go

    def _remember_target(self):
        w = _safe(kwin.active_window)
        if w and not desktop.is_own(w):
            self.front = w
        if self._workable(w):
            self.target = w

    def _set_passive(self, passive: bool):
        """A passive bar never takes the keyboard (dictation, answers, questions); the typing
        bar does. The flag can only change while the bar is hidden."""
        if self.bar.testAttribute(Qt.WA_ShowWithoutActivating) == passive:
            return
        if self.bar.isVisible():
            self.bar.hide()
        self.bar.setWindowFlag(Qt.WindowDoesNotAcceptFocus, passive)
        self.bar.setAttribute(Qt.WA_ShowWithoutActivating, passive)

    def _show_passive(self):
        if self.bar.isVisible():
            return
        self._set_passive(True)
        self.bar.fit()
        self.bar.show()
        self._place(activate=False)

    def show_bar(self):
        self._remember_target()
        self._set_passive(False)
        self.bar.fit()
        self.bar.show()
        self.bar.raise_()
        self.bar.activateWindow()
        self._place(activate=True)
        self.bar.edit.setFocus()
        self.autohide.stop()

    def toggle(self):
        if self.bar.isVisible() and self.bar.testAttribute(Qt.WA_ShowWithoutActivating):
            self.show_bar()   # showing an answer or listening: switch to typing
        elif self.bar.isVisible() and not self.bar.busy:
            self.bar.hide()
        else:
            self.show_bar()

    def _on_hover(self, inside: bool):
        """Reading or scrolling: stay. Leaving: hide a little later."""
        if inside:
            self._hide_pending = self.autohide.isActive() or getattr(self, "_hide_pending", False)
            self.autohide.stop()
        elif getattr(self, "_hide_pending", False):
            self._hide_pending = False
            self.autohide.start(3000)

    def _maybe_hide(self):
        if (self.bar.busy or self.bar.listening or self.working or self.pending
                or self.bar.question_box.isVisible()):
            return   # never while a task is still running or waiting to run
        if self.bar.underMouse():
            self._hide_pending = True   # hide once the pointer leaves
            return
        if self.bar.edit.hasFocus() and self.bar.isActiveWindow() and (self.bar.edit.text() or not self.voice):
            return   # they are typing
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
        elif action == "history-refresh" and self.history_win is not None:
            self.history_win.reload()
        elif action == "runs":
            self.check_runs()
        elif action == "show-passive":
            self._show_passive()

    # ----------------------------------------------------------- voice
    def talk(self):
        if self.bar.listening:
            self.finish_talking()
            return
        self._listen()

    def _maybe_follow_up(self, answer: str, tries: int = 0):
        """The spoken request is done: listen again, with the answer still on show, so they can
        answer a question or say the next thing. Silence for FOLLOW_UP_WAIT s ends it."""
        if not self.settings.follow_up or self.cancel.is_set() or not self.bar.isVisible():
            return
        if self.bar.listening or self.working or self.pending or self.bar.question_box.isVisible():
            return
        if self.speaker.speaking:   # don't record our own voice reading the answer
            if tries < 200:
                QTimer.singleShot(300, lambda: self._maybe_follow_up(answer, tries + 1))
            return
        self._listen(follow_up=answer)

    def _listen(self, follow_up: str = ""):
        """Start a dictation; follow_up = the answer it follows (then silence ends it quickly)."""
        self.follow_text = follow_up
        self.autohide.stop()
        if not self.bar.isVisible():
            # Show without taking the focus: their app keeps it, and the bar can hide by itself.
            self._remember_target()
            self._show_passive()
        self.speaker.stop()
        self.voice = True
        with self.work_lock:
            self.seq += 1
            self.rec_id = self.seq     # a new request; queued if the model is busy with another
            self.req_log[self.rec_id] = {"ask": [], "did": [], "reply": "", "t0": time.time()}
        self.heard = []
        self.wrapped = False
        self.live_status = "" if not self.working else self.live_status
        self.bar.set_listening(True)
        self._show_live()
        listener = self.listener
        silence = self.settings.silence_stop
        give_up = FOLLOW_UP_WAIT if follow_up else 0.0
        long_pause = min(8.0, max(LONG_PAUSE, silence * 2))
        rec = self.rec_id

        def unfinished(_text):
            # The model, reading along, said the thought is not finished yet (WAITING).
            return self.waiting_id is not None and self.waiting_id == rec

        def run():
            try:
                text = listener.listen(on_level=lambda v: self.bridge.level.emit(v),
                                       on_phrase=lambda t: self.bridge.phrase.emit(t), silence_stop=silence,
                                       give_up=give_up, quick_first=QUICK_FIRST,
                                       unfinished=unfinished, long_pause=long_pause,
                                       on_rejected=lambda score: self.bridge.status.emit(
                                           f"↷ пропуснах фраза, която не звучи като твоя глас ({score:.2f})"
                                           " — изключва се в „Настрой гласа ми…“"))
                self.bridge.heard.emit(text)
            except Exception as e:
                traceback.print_exc()
                self.bridge.heard.emit("")
                self.bridge.reply.emit(f"Микрофонът не проработи: {e}")

        threading.Thread(target=run, daemon=True).start()

    def finish_talking(self):
        """The person is done: stop recording; what is still being recognised gets sent."""
        self.listener.stop()

    def _on_level(self, v: float):
        self.bar.level = v

    def _show_live(self):
        """What they said (pink), what is happening (grey), the queue: separate wrapped lines."""
        heard = " ".join(self.heard)
        if len(heard) > 800:
            heard = "…" + heard[-800:]
        lines = []
        if heard:
            lines.append(("„" + heard + "“", "#ffd0d6" if self.bar.listening else "#c9cde0"))
        elif self.bar.listening and getattr(self, "follow_text", ""):
            lines.append((self.follow_text, "#eef1ff"))   # the answer stays readable
            lines.append((f"Слушам — кажи още нещо или замълчи (спирам след {FOLLOW_UP_WAIT:.0f} s)", "#ff9aa6"))
        elif self.bar.listening:
            lines.append((f"Слушам… {TALK_KEY} или ● спира микрофона" if not self.settings.silence_stop
                          else f"Слушам… спирам сам, когато замълчиш ({TALK_KEY} — веднага)", "#ff9aa6"))
        engine = _safe(self.listener.engine_now) if self.listener else ""
        if engine and engine.startswith("local") and self.bar.listening:
            why = self.listener.cloud_error or "няма облачна услуга"
            lines.append((f"⚠ разпознавам локално ({why}) — по-неточно", "#ffb86b"))
        if self.live_status:
            lines.append(("→ " + self.live_status[:1200], "#eef1ff" if not self.live_status.endswith("…")
                          else "#9aa3c7"))
        if self.details_on and self.trace_lines:
            lines.extend(self.trace_lines[-DETAIL_LINES:])
        queued = len({e["id"] for e in self.pending if e["id"] != self.cur_id})
        if queued:
            lines.append((f"на опашка: {queued}", "#ffd88a"))
        if engine:
            # Which speech model is in use, small and quiet at the end.
            lines.append((f"🎙 {engine_label(engine)}", "#ffb86b" if engine.startswith("local") else "#7d86a8", 11))
            self._show_engine(engine)
        self.bar.set_lines(lines, follow_end=True)

    def _show_engine(self, engine: str):
        if engine != getattr(self, "_engine_shown", None):
            self._engine_shown = engine
            self.tray.setToolTip(f"Airglide — {TOGGLE_KEY}\nГлас: {engine_label(engine)}")

    def _on_status(self, text: str):
        if is_waiting(text):
            return
        text = plat.ui(strip_tags(text)) if text else text   # [DONE] / [NEED_INPUT] are for Airglide, not for them
        if not text:   # just a refresh (a new request started)
            if self.voice:
                self.live_status = ""
                self._show_live()
            return
        if self.bar.listening or self.working:
            self.live_status = text
            self._show_live()
        else:
            self.bar.set_reply(text, "#aab3d6")

    def _on_phrase(self, text: str):
        """A recognised piece of the dictation, while they may still be talking."""
        if not self.bar.listening or self.rec_id is None:
            return   # cancelled
        said = commands._clean(text)
        if self.bar.question_box.isVisible() and (said in YES_WORDS or said in NO_WORDS):
            self._on_answered(said in YES_WORDS)
            return
        if said in STOP_WORDS:
            self.stop()
            self.bar.set_reply("Спрях.", "#aab3d6")
            self.autohide.start(2000)
            return
        last, when = self._last_ask
        if (self.follow_text and not self.heard and said and said == last and time.time() - when < 120
                and len(said.split()) >= 4 and commands.parse(text) is None):
            # The same sentence as the request just answered, heard again by the follow-up microphone:
            # an echo or the recogniser repeating itself, not a new request. (A short command said
            # again, like "надолу", is meant.)
            self.live_status = "↷ пропуснах повторение на предната фраза"
            self._show_live()
            return
        self.heard.append(text)
        self._phrase_count += 1
        self._last_phrase_at = time.time()
        if self.settings.voice_stream:
            self._dispatch(self.rec_id, "voice", text)
        else:
            self._think_ahead(self.rec_id, text)
        self._show_live()

    def _think_ahead(self, d: int, text: str):
        """Act-when-I-stop mode. A plain command ends the recording at once (it is complete, and
        runs without the model). Anything else goes to the model now, so it reads, thinks and
        looks while they finish; whatever it does on the screen waits until the microphone is
        off (actions.hold_while_speaking)."""
        if d in self.ahead:
            self._dispatch(d, "voice", text)
            return
        joined = " ".join(self.heard)
        if commands.parse(joined) is not None:
            if not self.listener.mid_phrase and not sounds_unfinished(joined):
                self.finish_talking()
            return
        self.ahead.add(d)
        self._dispatch(d, "voice", joined)

    def _on_heard(self, text: str):
        """Recording ended (by itself, by hand or cancelled)."""
        if not self.bar.listening:
            return   # cancelled with Esc / ■
        self.bar.set_listening(False)
        if self.working:
            self.bar.set_busy(True)   # it was thinking ahead quietly; now it is working
        d, self.rec_id = self.rec_id, None
        err = self.listener.cloud_error
        if err and err != self._cloud_warned:
            self._cloud_warned = err
            self.tray.showMessage("Airglide", f"Groq не отговори ({err}) — ползвам локалното разпознаване.")
        if self.heard:
            self._last_ask = (commands._clean(" ".join(self.heard)), time.time())
        if d is not None and not self.settings.voice_stream and self.heard and d not in self.ahead:
            self._dispatch(d, "typed", " ".join(self.heard))
        self.ahead.discard(d)
        with self.work_lock:
            if d is not None:
                self.ended.add(d)
                if self.waiting_id == d and d not in self.done_sent:
                    # They stopped mid-thought: let the model act on what it has.
                    self.done_sent.add(d)
                    if not (self.working and self.cur_id == d and self.code_agent is not None
                            and self.code_agent.send_more("[done speaking]")):
                        self._enqueue(d, "raw", "[done speaking]", first=True)
            start = self.pending and not self.working and not self._held()
            if start:
                self.working = True
        if start:
            self._start_worker()
        self._flush_history(d)
        self._show_live()
        self._wrap_up()

    # ----------------------------------------------------------- requests
    def submit(self, text: str):
        """Typed into the bar."""
        self.voice = False
        self.heard = []
        self.live_status = ""
        self.speaker.stop()
        with self.work_lock:
            self.seq += 1
            d = self.seq
            self.req_log[d] = {"ask": [], "did": [], "reply": "", "t0": time.time()}
            self.ended.add(d)
        self.bar.set_reply("…" if not self.working else "Добавих го на опашката.", "#aab3d6")
        self._dispatch(d, "typed", text)

    def _enqueue(self, d: int, kind: str, text: str, first: bool = False):
        """Add a piece of request d to the queue, which stays in request order (work_lock held).

        first=True puts it before the other pieces of the same request.
        """
        for e in self.pending:
            if e["id"] == d and e["kind"] == kind:
                e["texts"].append(text)
                return
        at = next((i for i, e in enumerate(self.pending)
                   if e["id"] > d or (first and e["id"] == d)), len(self.pending))
        self.pending.insert(at, {"id": d, "kind": kind, "texts": [text]})

    def _held(self) -> bool:
        """The next request must wait: the one before it is still being dictated (work_lock held)."""
        return bool(self.pending) and self.rec_id is not None and self.rec_id in self.started \
            and self.pending[0]["id"] > self.rec_id

    def _dispatch(self, d: int, kind: str, text: str):
        """Hand over a piece of request d.

        The request being worked on takes it at once (into the model's running turn when it
        is mid-way); any other request waits in the queue behind the current one.
        """
        if d in self.req_log:
            self.req_log[d]["ask"].append(text)
        with self.work_lock:
            if self.working and self.cur_id == d and kind == "voice" and d in self.started \
                    and self.code_agent is not None and self.code_agent.send_more("[more] " + text):
                return
            self._enqueue(d, kind, text)
            if self.working or self._held():
                return   # queued behind what is running, or behind a dictation still going on
            self.working = True
        self._start_worker()

    def _start_worker(self):
        self.wrapped = False
        self.cancel.clear()
        self.autohide.stop()
        self.trace_lines = []
        self.model_used = False
        if not self.bar.listening:   # while they talk, the red line shows; busy once the mic is off
            self.bar.set_busy(True)
        threading.Thread(target=self._work, daemon=True).start()

    def stop(self):
        """■ / Esc / "стоп": stop the current request, the queue and the recording."""
        self.cancel.set()
        self.follow_text = ""
        with self.work_lock:
            dropped = [e["texts"][0] for e in self.pending if e["kind"] == "run"]
            self.pending.clear()
        for rid in dropped:
            _safe(runs.finish, rid, "stopped", "Спряно от човека, преди да започне.")
            self.waiting_id = None
        if self.bar.listening:
            self.listener.stop(discard=True)
            self.rec_id = None
            self.bar.set_listening(False)
            self.bar.set_reply("Отказах.", "#aab3d6")
            self.autohide.start(2000)
        self.speaker.stop()
        if self.agent:
            self.agent.cancel.set()
        for ca in list(self._agents.values()):
            ca.stop()
        if self.bar.question_box.isVisible():
            self._on_answered(False)

    def _work(self):
        last = ""
        while True:
            with self.work_lock:
                if not self.pending or self.cancel.is_set() or self._held():
                    if self.cancel.is_set():
                        self.pending.clear()
                    self.working = False
                    prev, self.cur_id = self.cur_id, None
                    break
                entry = self.pending.pop(0)
                prev, self.cur_id = self.cur_id, entry["id"]
            if prev is not None and prev != entry["id"]:
                self._flush_history(prev)
            self.bridge.status.emit("")   # refresh the queue count
            d = entry["id"]
            try:
                reply = self._handle(d, entry["kind"], entry["texts"])
            except Exception as e:
                traceback.print_exc()
                reply = self._explain_error(e)
            waiting = is_waiting(reply)
            if waiting:
                self.bridge.status.emit("")   # it stopped working: no "Мисля…" left behind
            with self.work_lock:
                if waiting:
                    if d in self.done_sent and d in self.ended:
                        did = (self.req_log.get(d) or {}).get("did") or []
                        reply = strip_waiting(reply) or (
                            "Направих: " + ", ".join(did[-6:]) + "." if did else "Не разбрах докрай — кажи го пак.")
                        waiting = False
                    else:
                        self.waiting_id = d
                        if d in self.ended:
                            self.done_sent.add(d)
                            self._enqueue(d, "raw", "[done speaking]", first=True)
                elif self.waiting_id == d:
                    self.waiting_id = None
            if not waiting:
                if d in self.req_log:
                    self.req_log[d]["reply"] = reply
                with self.work_lock:
                    self.replies[d] = reply   # the latest answer of each request, until shown
                if self.pending or self.bar.listening:
                    self.bridge.status.emit(reply)   # still dictating: show it as it comes
            self._flush_history(d)
        self._flush_history(prev)
        self.bridge.done.emit("")

    def _flush_history(self, d: int | None):
        """Write what request d asked and got so far to the history, once it has an answer.

        A long dictation goes in as several entries, one per answer, rather than one at the end.
        """
        if d is None:
            return
        with self.work_lock:
            busy = any(e["id"] == d for e in self.pending)
            log = self.req_log.get(d)
            if busy or log is None or not (log["ask"] and log["reply"]) and d not in self.ended:
                return
            if d in self.ended:
                self.req_log.pop(d)
            else:
                self.req_log[d] = {"ask": [], "did": [], "reply": "", "t0": time.time()}
        if log["ask"] and log["reply"]:
            app = log.get("app") or (self.target or {}).get("app", "")
            secs = time.time() - log["t0"] if log.get("t0") else 0.0
            _safe(history.add, " ".join(log["ask"]), log["reply"], log["did"], app,
                  steps=log.get("steps"), level=self.req_level.get(d, "").split(":")[0], seconds=secs)
            if self.history_win is not None and self.history_win.isVisible():
                self.bridge.command.emit("history-refresh")

    def _on_done(self, reply: str):
        self.bar.set_busy(False)
        if self.live_status.endswith("…"):   # "Мисля…", "Гледам екрана…": nothing is running any more
            self.live_status = ""
            if self.bar.listening:
                self._show_live()
        self._wrap_up()

    def _wrap_up(self):
        """Called when recording or the work ends: finish up once both have."""
        if self.bar.listening or self.working or self.wrapped:
            return
        self.wrapped = True   # once per burst of work: a late signal must not show "Готово." over it
        with self.work_lock:
            answers = [self.replies[k] for k in sorted(self.replies)][-3:]
            self.replies.clear()
        reply = "\n".join(a for a in answers if a)
        self.live_status = ""
        follow, self.follow_text = getattr(self, "follow_text", ""), ""
        if follow and not self.heard:   # the follow-up mic went unused: back to the answer, which stays
            self.bar.set_reply(follow)
            self._hide_later(follow)
            return
        if self.voice and not reply:
            self.bar.set_reply("Не чух нищо." if not self.heard else "Готово.", "#aab3d6")
            self.autohide.start(2500)
            return
        self._on_reply(reply or "Готово.")
        if self.voice and self.heard and not self.cancel.is_set():
            answer = reply or "Готово."
            QTimer.singleShot(400, lambda: self._maybe_follow_up(answer))

    def _handle(self, d: int, kind: str, texts: list[str]) -> str:
        if kind == "run":
            try:
                return self._do_run(d, texts[0])
            except Exception as e:
                traceback.print_exc()
                _safe(runs.finish, texts[0], "failed", f"Грешка в Airglide: {e}")
                with self.work_lock:
                    self.run_of.pop(d, None)
                return f"🤖 Задачата не стана: {e}"
        first = d not in self.started
        if kind in ("voice", "typed") and first and len(texts) == 1:
            plan = commands.parse(texts[0], self._can_open)
            if plan is not None:
                try:
                    reply = self._run_plan(plan, commands.is_bg(texts[0]))
                except NeedModel as e:
                    # "кликни на X" and X has no name in the app's accessibility tree: the model looks.
                    hint = (f"(Not found by name in the accessibility tree: «{e}»; any earlier part of "
                            "this request is done already.) ")
                    texts = [hint + texts[0]]
                else:
                    self.local_done.setdefault(d, []).append(texts[0])
                    if d in self.req_log:
                        self.req_log[d]["did"].append("без модел: " + texts[0][:60])
                    return reply
        text = " ".join(texts)
        if kind == "voice":
            if first:
                note = ""
                if self.local_done.get(d):
                    note = "(Already done without you from this dictation: " + "; ".join(
                        f"«{t}»" for t in self.local_done[d]) + ".) "
                # A dictation that has already ended is a whole request.
                text = note + text if d in self.ended else "[speaking] " + note + text
            else:
                text = "[more] " + text
        self.started.add(d)
        level = self.req_level.get(d)
        if level is None:
            level = self.req_level[d] = self._level_for(d, " ".join(texts))
            if level == "deep":
                self.bridge.status.emit("Мисля по-задълбочено…")
        reply = self._ask_model(text, level)
        agent = self._agents.get(level) if self.settings.effective_backend() == "subscription" else self.agent
        did = list(getattr(agent, "actions", [])) if agent is not None else []
        # A task that did things but stopped without saying it is finished or needs them: send it
        # on its way again (it may have given up at an error), a few times at most.
        nudges = 0
        while (did and nudges < MAX_NUDGES.get(level, 3) and not self.cancel.is_set()
               and not is_waiting(reply)
               and DONE_TAG not in reply and NEED_TAG not in reply
               and not any(e["id"] == d for e in self.pending)):   # newer words from them come first
            nudges += 1
            if d in self.req_log:
                self.req_log[d]["did"] += did
            self.bridge.status.emit("Продължавам към целта…")
            reply = self._ask_model(CONTINUE, level)
            did = list(getattr(agent, "actions", [])) if agent is not None else []
        if d in self.req_log:
            self.req_log[d]["did"] += did
        if level == "deep":
            self.deep_until = time.time() + DEEP_STICKY
        self.need_input = NEED_TAG in reply
        return strip_tags(reply)

    # ----------------------------------------------------------- runs: tasks from other agents
    def check_runs(self):
        """Take new runs (`airglide run`) into the queue; act on stop requests; close instances
        nobody has used for a while."""
        for r in _safe(lambda: list(runs.unseen(self.runs_seen))) or []:
            if r.get("status") == "queued":
                self._take_run(r)
            elif r["id"] not in self.run_of.values():   # left "running" by an Airglide that is gone
                _safe(runs.finish, r["id"], "failed", "Airglide беше спрян или рестартиран по време на задачата.")
        with self.work_lock:
            taken = list(self.run_of.items())
        for d, rid in taken:
            if runs.stop_requested(rid):
                self._stop_run(d, rid)
        self._close_idle_runs()

    def _take_run(self, r: dict):
        rid = r["id"]
        from_t3 = bool((r.get("requester") or {}).get("t3_thread"))
        with self.work_lock:
            self.seq += 1
            d = self.seq
            self.req_log[d] = {"ask": ["🤖 " + r.get("task", "")], "did": [], "reply": "", "t0": time.time(),
                               "app": "T3 Code → Airglide" if from_t3 else "airglide run"}
            self.ended.add(d)
            self.run_of[d] = rid
            self.req_level[d] = "run:" + (r.get("root") or rid)   # follow-ups share the instance
            self._enqueue(d, "run", rid)
            ahead = sum(1 for e in self.pending if e["id"] < d) + (1 if self.working else 0)
            start = not (self.working or self._held())
            if start:
                self.working = True
        _safe(runs.update, rid, status="queued", position=ahead, accepted=time.time())
        if not self.bar.listening:
            self.voice = False   # a run's answer is not followed by the mic
        if start:
            self._start_worker()

    def _stop_run(self, d: int, rid: str):
        with self.work_lock:
            queued = any(e["id"] == d for e in self.pending)
            self.pending = [e for e in self.pending if e["id"] != d]
            current = self.cur_id == d
            if queued:
                self.run_of.pop(d, None)
                self.req_log.pop(d, None)
        if queued:
            _safe(runs.finish, rid, "stopped", "Спряно, преди да започне (airglide runs stop).")
        elif current and (ca := self._agents.get(self.req_level.get(d, ""))) is not None:
            ca.stop()

    def _close_idle_runs(self):
        """Instances live on for follow-ups: the two used last stay up to INSTANCE_IDLE, older go."""
        with self.work_lock:
            busy = {self.req_level.get(e["id"]) for e in self.pending} | {self.req_level.get(self.cur_id)}
        idle = sorted((k for k in list(self._agents) if k.startswith("run:") and k not in busy),
                      key=lambda k: self._agents[k].last_used)
        for i, k in enumerate(idle):
            ca = self._agents[k]
            if i < len(idle) - 2 or time.time() - ca.last_used > runs.INSTANCE_IDLE:
                ca.close()
                self._agents.pop(k, None)

    def _do_run(self, d: int, rid: str) -> str:
        """Work on a run (worker thread) and write its report."""
        r = runs.load(rid) or {"id": rid, "task": ""}
        key = self.req_level.get(d) or "run:" + rid
        t0 = time.time()
        old = self._agents.get(key)
        same = bool(r.get("parent")) and old is not None and old.proc is not None and old.proc.poll() is None
        runs.update(rid, status="running", started=t0, position=0, same_instance=same)
        tid = (r.get("requester") or {}).get("t3_thread")
        title = ""
        if tid:
            title = _safe(lambda: (context.t3_show(tid, 0).get("thread") or {}).get("title", "")) or ""
            if title:
                runs.update(rid, thread_title=title)
                r["thread_title"] = title
        self.bridge.command.emit("show-passive")
        self.bridge.status.emit(("🤖 Задача от T3" + (f" «{title}»" if title else "") if tid else "🤖 Задача")
                                + ": " + " ".join(r.get("task", "").split())[:160])

        def stopped():
            return self.cancel.is_set() or runs.stop_requested(rid)

        reply = self._ask_model(runs.prompt(r, same), key)
        agent = self._agents.get(key)
        did = list(getattr(agent, "actions", []) or [])
        turns = 0
        # It ends with [DONE] or [NEED_INPUT]; anything else is sent on its way again a few times.
        while not stopped() and turns < MAX_NUDGES["deep"] and DONE_TAG not in reply and NEED_TAG not in reply \
                and runs.outcome(reply, False) != "failed":
            turns += 1
            if is_waiting(reply):
                reply = self._ask_model("[done speaking]", key)
            else:
                self.bridge.status.emit("Продължавам към целта…")
                reply = self._ask_model(CONTINUE, key)
            did += list(getattr(agent, "actions", []) or [])
        status = runs.outcome(reply, stopped())
        clean = strip_tags(strip_waiting(reply) if is_waiting(reply) else reply)
        if status == "stopped":
            clean = "Спряно, преди да свърши." + (f" Последно: {clean}" if clean and clean != "Спрях." else "")
        with self.work_lock:
            log = self.req_log.get(d) or {}
            steps = list(log.get("steps") or [])
            if d in self.req_log:
                self.req_log[d]["did"] += did
        shot = ""
        try:
            img = desktop.capture()
            img.thumbnail((1600, 1600))
            img.save(runs.folder(rid) / "screen.png")
            shot = str(runs.folder(rid) / "screen.png")
        except Exception as e:
            print(f"run {rid}: no screenshot ({e!r})", file=sys.stderr)
        _safe(runs.finish, rid, status, clean, steps, did, shot, time.time() - t0,
              extra={"effort": agent.effort() if agent is not None and hasattr(agent, "effort") else ""})
        with self.work_lock:
            self.run_of.pop(d, None)
        return "🤖 " + clean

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

    def _ask_model(self, text: str, level: str = "quick") -> str:
        self.model_used = True
        if self.settings.effective_backend() == "subscription":
            ca = self._code(level)
            def answered(t):
                if t and not is_waiting(t):
                    self.bridge.status.emit(strip_tags(t))
            return ca.run(text, self.bridge.status.emit, on_answer=answered)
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
                      target_info=lambda: self.target, dictation=self._dictation_state, request_id=lambda: self.cur_id)
            self.agent = Agent(self.settings, key, env)
        self.agent.settings = self.settings
        return self.agent.run(text)

    def _warm_model(self):
        """Start Claude Code ahead of time (both conversations) so the first request answers quickly."""
        if self.settings.effective_backend() == "subscription":
            levels = {"quick": ["quick"], "deep": ["deep"]}.get(self.settings.think_mode, ["quick", "deep"])
            for level in levels:
                threading.Thread(target=self._code(level).warm, daemon=True).start()

    # ----------------------------------------------------------- the two conversations
    def _code(self, level: str):
        """The Claude Code conversation for a level, made when first needed."""
        from .claude_code import CodeAgent
        ca = self._agents.get(level)
        if ca is None:
            ca = self._agents[level] = CodeAgent(self.settings, lambda: self.target, level.split(":")[0])
            ca.on_trace = self._trace_from_worker
        ca.settings = self.settings
        return ca

    def _close_agents(self):
        for ca in list(self._agents.values()):
            ca.close()
        self._agents.clear()

    @property
    def code_agent(self):
        """The conversation the request being worked on went to (None before it started)."""
        level = self.req_level.get(self.cur_id) if self.cur_id is not None else None
        return self._agents.get(level) if level else None

    def _level_for(self, d: int, text: str) -> str:
        """Quick (little thinking) for short commands, deep for anything with a goal, and for
        follow-ups to a deep task, which keep its conversation."""
        mode = self.settings.think_mode
        if mode in ("quick", "deep"):
            return mode
        words = len(text.split())
        if time.time() < self.deep_until and (self.need_input or words <= 8 or DEEP_WORDS.search(text)):
            return "deep"
        if words >= 7 or (words >= 2 and DEEP_WORDS.search(text)):
            return "deep"
        return "quick"

    def _trace_from_worker(self, kind: str, text: str):
        """A step of the work (any thread): kept for the history, shown live in the bar."""
        d = self.cur_id
        with self.work_lock:
            log = self.req_log.get(d) if d is not None else None
            if log is not None:
                log.setdefault("steps", []).append({"k": kind, "text": text, "t": round(time.time(), 1)})
        self.bridge.trace.emit(kind, text)

    def _on_trace(self, kind: str, text: str):
        icon = {"think": "💭 ", "tool": "• ", "result": "↳ ", "error": "⚠ ", "say": "💬 "}.get(kind, "")
        color = {"think": "#8f97bd", "tool": "#b9c2e8", "result": "#8fd1b0", "error": "#ffb86b",
                 "say": "#dfe4ff"}.get(kind, "#b9c2e8")
        one = " ".join(text.split())
        limit = 260 if kind in ("think", "say") else 160
        self.trace_lines.append((icon + (one[:limit] + ("…" if len(one) > limit else "")), color, 12))
        self.trace_lines = self.trace_lines[-40:]
        if self.voice and (self.bar.listening or self.working) or self.working:
            self._show_live()

    def _toggle_details(self):
        self.details_on = not self.details_on
        self.bar.details.setText("▾" if self.details_on else "▸")
        if self.working or self.bar.listening:
            self._show_live()

    def new_conversation(self):
        _safe(history.clear)
        if self.agent:
            self.agent.reset()
        for ca in list(self._agents.values()):
            ca.reset()
        self.bar.set_reply("Започваме начисто.", "#aab3d6")
        self.show_bar()

    # Called from worker threads.
    def _confirm(self, question: str) -> bool:
        if not self.settings.confirm_risky:
            return True   # they turned confirmations off: approve without asking
        self._answered.clear()
        self._answer = []
        self.bridge.ask.emit(question)
        while not self._answered.wait(0.2):
            if self.cancel.is_set():
                return False
        return bool(self._answer and self._answer[0])

    def _on_ask(self, question: str):
        self._show_passive()
        self.bar.ask(question)
        if self.settings.speak_replies:
            self.speaker.say(question)

    def _on_answered(self, ok: bool):
        self.bar.clear_question()
        self._answer = [ok]
        self._answered.set()

    def _dictation_state(self) -> dict | None:
        """For sends: is the request being worked on still being dictated? (any thread)"""
        d = self.cur_id
        if d is None:
            return None
        listener = self.listener
        active = bool(self.bar.listening and self.rec_id is not None and self.rec_id == d)
        ca = self.code_agent
        unread = bool(ca is not None and ca.in_turn and ca.taken < ca.sent) or \
            any(e["id"] == d for e in list(self.pending))
        if not active and not unread:
            return None
        last = max(getattr(listener, "last_voice", 0.0), self._last_phrase_at)
        return {"active": active, "phrases": self._phrase_count, "quiet": time.time() - last,
                "recognising": bool(active and getattr(listener, "recognising", False)),
                "unread": unread, "pause": float(self.settings.send_pause or 6.0),
                "hold": not self.settings.voice_stream}

    def _focus_target(self) -> dict | None:
        """Make sure keys go to the person's app, not to this bar."""
        active = _safe(kwin.active_window)
        if self._workable(active):
            self.target = active
            return active
        if not self._workable(self.target):
            self.target = _safe(desktop.browser_window)
        if self.target:
            _safe(kwin.activate, self.target["id"])
            time.sleep(0.15)
        return self.target

    def _run_plan(self, plan: commands.Plan, bg: bool) -> str:
        replies = [plan.reply] if plan.reply else []
        named_t3 = None   # "отвори T3 Code и напиши…": they named it, so keys go there

        def aim():
            if named_t3:
                _safe(kwin.activate, named_t3["id"])
                time.sleep(0.15)
                return named_t3
            return self._focus_target()

        for step in plan.steps:
            if self.cancel.is_set():
                return "Спрях."
            if step.risky and self.settings.confirm_risky:
                what = {"ctrl+w": "затворя таба", "close": "затворя прозореца"}.get(step.arg, f"натисна {step.arg}")
                if not self._confirm(f"Да {what}?" if bg else f"OK to {what}?"):
                    return "Добре, не го правя." if bg else "OK, I won't."
            if step.do == "open":
                w = desktop.find_window(step.arg, allow_protected=True)
                if w:
                    kwin.activate(w["id"])
                    self.target = w if self._workable(w) else self.target
                    named_t3 = w if desktop.is_protected(w) else None
                    continue
                app = desktop.find_app(step.arg)
                if not app:
                    return f"Не намерих „{step.arg}“." if bg else f"I couldn't find {step.arg}."
                self.bridge.status.emit(f"Отварям {app.name}…")
                desktop.launch(app)
                w = desktop.wait_for_window(step.arg, timeout=8) or desktop.wait_for_window(app.name, 2)
                if w:
                    kwin.activate(w["id"])
                    self.target = w if self._workable(w) else self.target
                    named_t3 = w if desktop.is_protected(w) else None
            elif step.do == "wait_app":
                w = desktop.wait_for_window(step.arg, timeout=8)
                if w:
                    kwin.activate(w["id"])
                    self.target = w if self._workable(w) else self.target
                    named_t3 = w if desktop.is_protected(w) else None
                    time.sleep(0.6)
            elif step.do == "switch":
                w = desktop.find_window(step.arg, allow_protected=True)
                if not w:
                    app = desktop.find_app(step.arg)
                    if not app:
                        return f"„{step.arg}“ не е отворено." if bg else f"{step.arg} isn't open."
                    desktop.launch(app)
                    w = desktop.wait_for_window(step.arg, timeout=8)
                if w:
                    kwin.activate(w["id"])
                    self.target = w if self._workable(w) else self.target
                    named_t3 = w if desktop.is_protected(w) else None
            elif step.do == "key":
                aim()
                self.vin.press(plat.keys(step.arg))
                time.sleep(0.05)
            elif step.do == "type":
                target = aim()
                desktop.paste_text(self.vin, step.arg, target)
            elif step.do == "scroll":
                target = aim()
                x = y = None
                if target:
                    x, y = target["x"] + target["w"] / 2, target["y"] + target["h"] / 2
                self.vin.scroll(step.arg, 5, x, y)
            elif step.do == "window":
                target = aim()
                if not target:
                    return "Няма прозорец отпред." if bg else "There's no window in front."
                if step.arg == "close":
                    kwin.close_window(target["id"])
                elif step.arg == "minimize":
                    kwin.set_minimized(target["id"], True)
                elif step.arg == "maximize":
                    kwin.toggle_maximized(target["id"])
            elif step.do == "url":
                self.bridge.status.emit("Отварям в Zen…")
                w = desktop.open_url(step.arg)
                if w and self._workable(w):
                    self.target = w
            elif step.do == "click_name":
                from . import a11y
                target = aim()
                found = a11y.find(target, step.arg) if target and a11y.available() else []
                if not found:
                    raise NeedModel(step.arg)
                e = found[0]
                if not a11y.press(e):
                    self.vin.click(e.x, e.y)
                replies.append(f"Натиснах „{e.name}“." if bg else f"Pressed “{e.name}”.")
            elif step.do == "run":
                subprocess.Popen(shlex.split(step.arg), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True)
        return " ".join(r for r in replies if r) or ("Готово." if bg else "Done.")

    def _on_reply(self, text: str):
        self.bar.set_busy(False)
        steps = sum(1 for t in self.trace_lines if t[0].startswith(("• ", "💭")))
        if steps and self.model_used:
            self.bar.set_lines([(text, "#eef1ff"),
                                (f"🕘 {steps} стъпки и мисли — подробно в Историята", "#7d86a8", 11)],
                               follow_end=False)
        else:
            self.bar.set_reply(text)
        self._show_passive()
        if self.settings.speak_replies and not self.bar.listening:
            self.speaker.say(text)
        self._hide_later(text)

    def _hide_later(self, text: str):
        """An answer stays until they close it (✕, Esc, the toggle key) or start something new,
        unless they chose to hide answers after a while. A plain command's "done" goes by itself."""
        self.autohide.stop()
        hide = float(self.settings.reply_hide or 0)
        if hide > 0:
            self.autohide.start(int(max(hide * 1000, len(text) * 60)))
        elif not self.model_used and len(text) <= 60:
            self.autohide.start(5000)

    def _on_escape(self):
        """Esc hides the bar; a dictation going on is dropped. Work goes on (■ stops it)."""
        if self.bar.listening:
            self.stop()   # a dictation is dropped whole, with whatever it started
            return
        self._close_bar()

    def _close_bar(self):
        self.autohide.stop()
        self.bar.hide()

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
            self._close_agents()
            self._warm_model()
            if where:
                self.tray.showMessage("Airglide", "Ключът е запазен " + ("в KWallet." if where == "keyring"
                                                                        else "във файл (без KWallet)."))

    def open_history(self):
        if self.history_win is None:
            self.history_win = HistoryWindow(lambda text: (self._show_passive(), self.submit(text)))
        self.history_win.reload()
        self.history_win.show()
        self.history_win.raise_()
        self.history_win.activateWindow()

    def open_voice_setup(self):
        if self.bar.listening:
            self.stop()
        d = VoiceSetupDialog(self.settings, self.listener.cloud)
        d.exec()
        old = self.listener   # pick up the new profile, words and corrections
        self.listener = self._make_listener()
        self.listener._model = old._model
        self._load_listener()

    def check_setup(self):
        lines = []
        def row(ok, text):
            lines.append(("✅ " if ok else "❌ ") + text)
        if plat.MAC:
            from . import macperm
            for ok, text in macperm.report():
                row(ok, text)
        else:
            row(True, f"Виртуална клавиатура и мишка ({self.desktop_w}×{self.desktop_h})")
            row(_safe(kwin.cursor) is not None, "Връзка с KWin (прозорци, курсор)")
            try:
                desktop.screenshot(self.desktop_w, self.desktop_h)
                row(True, "Снимки на екрана (KWin)" if desktop._kwin_shots else "Снимки на екрана (spectacle)")
            except Exception as e:
                row(False, f"Снимки на екрана: {e}")
        row(bool(self.shortcuts_ok.get("toggle")), f"Клавиш {TOGGLE_KEY}")
        row(bool(self.shortcuts_ok.get("talk")), f"Клавиш {TALK_KEY}")
        row(self.listener._model is not None, f"Локално разпознаване (whisper {self.listener.model_size})"
            + ("" if self.listener._model is not None else " — още се зарежда"))
        from . import voice
        if voice.has_profile():
            row(True, "Гласов отпечатък: " + ("слуша само твоя глас" if self.settings.only_my_voice
                                               else "записан, но изключен"))
        else:
            row(False, "Гласов отпечатък: няма (⋯ → Настрой гласа ми…)")
        if self.settings.speech_service == "groq":
            row(bool(config.get_groq_key()), "Разпознаване: Groq " + self.settings.groq_model
                + ("" if config.get_groq_key() else " — добави Groq ключ в Настройки"))
            cf = bool(config.get_cloudflare_token() and self.settings.cloudflare_account)
            row(cf, "Резерва след лимита на Groq: Cloudflare Workers AI" if cf else
                "Резерва след лимита на Groq: няма (Cloudflare в Настройки), иначе локален small")
        from .claude_code import logged_in
        backend = self.settings.effective_backend()
        if backend == "subscription":
            row(logged_in(), "Модел: Claude абонамент през Claude Code" + ("" if logged_in() else " — пусни `claude` и влез"))
        else:
            row(bool(config.get_api_key()), "Модел: Anthropic API ключ" + ("" if config.get_api_key() else " — добави го в Настройки"))
        QMessageBox.information(None, "Airglide — проверка", "\n".join(lines))

    def quit(self):
        self.stop()
        self._close_agents()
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
        if cmd == "open":   # the Mac app opened again (Finder, Spotlight): show the bar
            cmd = "show"
        return 0 if kwin.send_command(cmd if cmd in ("toggle", "talk", "show", "quit") else "show") else 1
    if cmd == "quit":
        return 0
    QGuiApplication.setDesktopFileName("airglide")
    app = QApplication(argv)
    if plat.MAC:
        # A menu bar app: no Dock icon, and showing the bar doesn't pull the person out of their app.
        from AppKit import NSApplication
        NSApplication.sharedApplication().setActivationPolicy_(1)   # accessory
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
