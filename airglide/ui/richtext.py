"""Answers and steps as text that can be selected, copied and scrolled with the rest of the bar.

The models write light markdown (bold, lists, links, code). It is turned into plain text with
formats, never into HTML, so nothing in an answer (it can quote web pages, mails, other agents) can
draw, load or link anything by itself: pictures are not loaded and only web and mail links open.
"""
from __future__ import annotations

import re

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QUrl, Signal
from PySide6.QtGui import (QDesktopServices, QFont, QGuiApplication, QPainter, QPen, QTextBlockFormat,
                           QTextCharFormat, QTextCursor, QTextFormat, QTextOption)
from PySide6.QtWidgets import QFrame, QSizePolicy, QTextBrowser

from . import icons
from .theme import T
from .view import clock as step_clock
from .view import step_words
from .widgets import Menu, follow_theme

URL = r"(?:https?://|www\.)[^\s<>\"'`]+[^\s<>\"'`.,;:!?)\]}»“”…]"
INLINE = re.compile(
    r"`([^`\n]+)`"                                                     # 1 code
    r"|\*\*(?=\S)(.+?)(?<=\S)\*\*"                                     # 2 bold
    r"|\[([^\]\n]+)\]\(((?:https?://|mailto:)[^\s)]+)\)"               # 3, 4 link
    r"|(" + URL + r")"                                                 # 5 bare address
    r"|([\w.+-]+@[\w-]+(?:\.[\w-]+)+)"                                 # 6 mail address
    r"|(?<![\w*])\*(?=[^\s*])([^*\n]+?)(?<=[^\s*])\*(?![\w*])"         # 7 emphasis
)
HEAD = re.compile(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*$")
BULLET = re.compile(r"^(\s*)[-*•–]\s+(.*)$")
NUMBER = re.compile(r"^(\s*)(\d{1,3})[.)]\s+(.*)$")
KIND = QTextFormat.UserProperty + 1       # what a block is, for the marks painted beside it
MARK = QTextFormat.UserProperty + 2


def spans(text: str, base: str = "") -> list[tuple[str, str, str]]:
    """(text, style, address) pieces of one line. style: "", bold, code, link (or bold link)."""
    out, at = [], 0
    for m in INLINE.finditer(text):
        if m.start() > at:
            out.append((text[at:m.start()], base, ""))
        code, bold, name, url, bare, mail, soft = m.groups()
        if code is not None:
            out.append((code, "code", ""))
        elif bold is not None:
            out.extend((t, s or "bold", u) for t, s, u in spans(bold, "bold"))
        elif name is not None:
            out.append((re.sub(r"[*`]", "", name), "link", url))
        elif bare is not None:
            out.append((bare, "link", bare if "://" in bare else "https://" + bare))
        elif mail is not None:
            out.append((mail, "link", "mailto:" + mail))
        else:
            out.extend(spans(soft, base))
        at = m.end()
    if at < len(text):
        out.append((text[at:], base, ""))
    return [s for s in out if s[0]]


def blocks(text: str) -> list[dict]:
    """The answer as blocks: {"kind": p | h | li | code | quote, "text", "mark", "depth"}."""
    out: list[dict] = []
    lines = (text or "").replace("\r\n", "\n").strip("\n").split("\n")
    i, gap = 0, True
    while i < len(lines):
        ln = lines[i]
        i += 1
        if ln.lstrip().startswith("```"):
            code = []
            while i < len(lines) and not lines[i].lstrip().startswith("```"):
                code.append(lines[i])
                i += 1
            i += 1
            out.append({"kind": "code", "text": "\n".join(code), "mark": "", "depth": 0})
            gap = True
            continue
        if not ln.strip():
            gap = True
            continue
        if re.fullmatch(r"\s*([-*_])(\s*\1){2,}\s*", ln):       # a rule: just a gap
            gap = True
            continue
        if m := HEAD.match(ln):
            out.append({"kind": "h", "text": m.group(1), "mark": "", "depth": 0})
            gap = True
            continue
        m, n = BULLET.match(ln), NUMBER.match(ln)
        if m or n:
            out.append({"kind": "li", "text": (m or n).groups()[-1], "mark": n.group(2) if n else "–",
                        "depth": min(3, len((m or n).group(1).expandtabs(4)) // 2)})
            gap = False
            continue
        if ln.lstrip().startswith(">"):
            t = ln.lstrip()[1:].strip()
            if out and out[-1]["kind"] == "quote" and not gap:
                out[-1]["text"] += "\n" + t
            else:
                out.append({"kind": "quote", "text": t, "mark": "", "depth": 0})
            gap = False
            continue
        if ln.count("|") >= 2 and ln.strip().startswith("|"):     # a table: as it is, in even columns
            if re.fullmatch(r"[\s|:-]+", ln):
                continue
            row = "  ".join(c.strip() for c in ln.strip().strip("|").split("|"))
            if out and out[-1]["kind"] == "p" and out[-1].get("table") and not gap:
                out[-1]["text"] += "\n" + row
            else:
                out.append({"kind": "p", "text": row, "mark": "", "depth": 0, "table": True})
            gap = False
            continue
        if out and not gap and out[-1]["kind"] in ("p", "li") and not out[-1].get("table") \
                and (out[-1]["kind"] == "p" or ln[:1].isspace()):
            out[-1]["text"] += "\n" + ln.strip()
        else:
            out.append({"kind": "p", "text": ln.strip(), "mark": "", "depth": 0})
        gap = False
    return out


def plain(text: str) -> str:
    """An answer in one line without marks, for lists."""
    return " ".join("".join(t for t, _, _ in spans(b["text"])) for b in blocks(text)).replace("\n", " ").strip()


def open_link(url: QUrl) -> None:
    if url.scheme().lower() in ("http", "https", "mailto"):
        QDesktopServices.openUrl(url)


class Doc(QTextBrowser):
    """Text as tall as what is in it: whoever holds it does the scrolling."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setOpenLinks(False)
        self.anchorClicked.connect(open_link)
        self.viewport().setAutoFillBackground(False)
        self.setAutoFillBackground(False)
        self.setStyleSheet("QTextBrowser { background: transparent; border: none; padding: 0; }")
        self.document().setDocumentMargin(0)
        self.document().setUndoRedoEnabled(False)
        self.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        self.setFocusPolicy(Qt.ClickFocus)
        self.raw = ""                       # what „Копирай“ copies: the text as it came
        pol = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        pol.setHeightForWidth(True)
        self.setSizePolicy(pol)
        self._w = -1
        self._tall: dict[int, int] = {}     # width -> height: a layout asks for several widths, again and again
        self.document().contentsChanged.connect(self._tall.clear)
        follow_theme(self, self._again)

    def _again(self):
        """The colours or the text size changed: write it again."""

    def loadResource(self, kind, url):
        return None                         # nothing is ever loaded from an answer

    def height_for(self, w: int) -> int:
        if w not in self._tall:
            doc = self.document()
            if doc.textWidth() != w:
                doc.setTextWidth(w)
            self._tall[w] = int(doc.size().height() + .99)
        return self._tall[w]

    def viewportEvent(self, e):
        if e.type() == QEvent.Paint:        # measuring may have left it wrapped for another width
            own = self.viewport().width()
            if self.document().textWidth() != own:
                self.document().setTextWidth(own)
        return super().viewportEvent(e)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, w):
        return self.height_for(w)

    def sizeHint(self):
        return QSize(400, self.height_for(max(120, self.width() if self.width() > 120 else 400)))

    def minimumSizeHint(self):
        return QSize(120, 10)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.width() != self._w:
            self._w = self.width()
            self.updateGeometry()

    def wheelEvent(self, e):
        e.ignore()

    def contextMenuEvent(self, e):
        m = Menu(self)
        cur = self.textCursor()
        if cur.hasSelection():
            m.add("Копирай избраното", self.copy, "copy")
        m.add("Копирай всичко", lambda: QGuiApplication.clipboard().setText(self.raw or self.toPlainText()), "page")
        link = self.anchorAt(e.pos())
        if link:
            m.add("Копирай връзката", lambda: QGuiApplication.clipboard().setText(link), "out")
        m.popup(e.globalPos())

    def _baseline(self, b) -> float:
        """Where the first line of a block stands, for the marks painted beside it."""
        r = self.document().documentLayout().blockBoundingRect(b)
        ln = b.layout().lineAt(0)
        return r.top() + (ln.y() + ln.ascent() if ln.isValid() else 0)

    # ------------------------------------------------ writing
    def _block(self, cur: QTextCursor, role: str, top: float = 0, bottom: float = 0, left: float = 0, right: float = 0,
               kind: str = "", mark: str = "", color: str = "") -> QTextCharFormat:
        """Start a block (the first one is there already) and give the format of its text."""
        bf = QTextBlockFormat()
        bf.setTopMargin(top)
        bf.setBottomMargin(bottom)
        bf.setLeftMargin(left)
        bf.setRightMargin(right)
        bf.setLineHeight(T.line(role), QTextBlockFormat.MinimumHeight.value)
        if kind:
            bf.setProperty(KIND, kind)
        if mark:
            bf.setProperty(MARK, mark)
        cf = QTextCharFormat()
        cf.setFont(T.font(role))
        cf.setForeground(T.c(color or "t1"))
        if self._first:
            self._first = False
            cur.setBlockFormat(bf)
            cur.setBlockCharFormat(cf)
        else:
            cur.insertBlock(bf, cf)
        return cf

    def _spans(self, cur: QTextCursor, cf: QTextCharFormat, text: str):
        for part, style, url in spans(text):
            f = QTextCharFormat(cf)
            if style == "bold":
                f.setFontWeight(QFont.Weight(600))
            elif style == "code":
                f.setFont(T.font("meta", mono=True))
                f.setBackground(T.c("raised"))
                part = part.replace(" ", " ") if len(part) < 40 else part
                part = " " + part + " "
            elif style == "link":
                f.setAnchor(True)
                f.setAnchorHref(url)
                f.setToolTip(url)
                f.setForeground(T.c("airText"))
                f.setFontUnderline(True)
            cur.insertText(part.replace("\n", " "), f)

    def _start(self) -> QTextCursor:
        self._first = True
        self.document().clear()
        return QTextCursor(self.document())


class Answer(Doc):
    """An answer: its first short sentence a little bigger, then the rest."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAccessibleName("Отговор")
        self.role = "body"

    def set(self, text: str):
        if text == self.raw and self._w >= 0:
            return
        self.raw = text or ""
        self._write()

    def _again(self):
        if self.raw:
            self._write()

    def _write(self):
        cur = self._start()
        cur.beginEditBlock()
        bs = blocks(self.raw)
        for i, b in enumerate(bs):
            nxt = bs[i + 1]["kind"] if i + 1 < len(bs) else ""
            if b["kind"] == "p":
                lead = i == 0 and len(bs) > 1 and len(b["text"]) <= 140 and "\n" not in b["text"]
                cf = self._block(cur, "lead" if lead else self.role, bottom=8 if nxt else 0)
            elif b["kind"] == "h":
                cf = self._block(cur, "bar", top=10 if i else 0, bottom=4)
            elif b["kind"] == "li":
                cf = self._block(cur, self.role, bottom=3 if nxt == "li" else 8 if nxt else 0,
                                 left=T.px(22) + T.px(18) * b["depth"], kind="li", mark=b["mark"])
            elif b["kind"] == "quote":
                cf = self._block(cur, self.role, bottom=8 if nxt else 0, left=16, kind="quote", color="t2")
            else:
                cf = self._block(cur, "ui", top=7, bottom=14 if nxt else 7, left=12, right=8, kind="code")
                cf.setFont(T.font("meta", mono=True))
                cur.insertText(b["text"].replace("\n", " "), cf)
                continue
            self._spans(cur, cf, b["text"])
        cur.endEditBlock()
        self.updateGeometry()
        self.viewport().update()

    def paintEvent(self, e):
        p = QPainter(self.viewport())
        p.setRenderHint(QPainter.Antialiasing)
        lay, b = self.document().documentLayout(), self.document().begin()
        marks = []
        while b.isValid():
            bf = b.blockFormat()
            kind = bf.property(KIND)
            if kind:
                r = lay.blockBoundingRect(b)
                if kind == "code":
                    p.setPen(Qt.NoPen)
                    p.setBrush(T.c("raised"))
                    p.drawRoundedRect(QRectF(0, r.top() - 5, self.width(), r.height() + 14), 10, 10)
                elif kind == "quote":
                    p.setPen(QPen(T.c("air", .6), 2, Qt.SolidLine, Qt.RoundCap))
                    p.drawLine(QPointF(3, r.top() + 3), QPointF(3, r.bottom() - 3))
                else:
                    marks.append((bf, self._baseline(b)))
            b = b.next()
        half = T.fm(self.role).xHeight() / 2
        for bf, base in marks:
            x, cy = bf.leftMargin() - T.px(22), base - half
            mark = bf.property(MARK)
            if mark == "–":
                p.setPen(QPen(T.c("air"), 1.8, Qt.SolidLine, Qt.RoundCap))
                p.drawLine(QPointF(x + 2, cy), QPointF(x + 10, cy))
            else:
                p.setFont(T.font("metaStrong", tnum=True))
                p.setPen(T.c("airText"))
                w = p.fontMetrics().horizontalAdvance(mark)
                p.drawText(QPointF(max(x - 4, bf.leftMargin() - 8 - w), base), mark)
        p.end()
        super().paintEvent(e)


# ---------------------------------------------------------------- steps
STEP_INK = {"think": "t2", "say": "t1", "tool": "t1", "result": "t2", "error": "warn"}
STEP_WORD = {"think": "Мисъл", "say": "Казва", "tool": "Действие", "result": "Прочетено", "error": "Проблем"}
CUT = {"think": 260, "say": 260}


def as_text(steps: list[dict], t0: float = 0.0) -> str:
    """The steps as plain text, for the clipboard."""
    return "\n".join(f"{step_clock(st.get('t', 0) - t0) + '  ' if t0 and st.get('t') else ''}"
                     f"{STEP_WORD.get(st.get('k'), '')}: {step_words(st.get('k', ''), str(st.get('text', '')))}" for st in steps)


class Steps(Doc):
    """What Airglide did, one under another on the line: a dot for an action, a ring for what it
    thought or said, a tick for what it read, a break where something failed. Long ones are cut
    and open with a click."""
    SPINE = 15.0
    grew = Signal()

    def __init__(self, inset: int = 44, spine: float = 15.0, parent=None):
        super().__init__(parent)
        self.setAccessibleName("Стъпки")
        self.inset, self.SPINE = inset, spine
        self.steps: list[dict] = []
        self.t0 = 0.0
        self.live = False                 # the last step is going on now
        self.limit = 0                    # show only the last N (0: all)
        self.open: set[int] = set()
        self._count = 0
        self.setCursorWidth(0)

    def set(self, steps: list[dict], t0: float = 0.0, live: bool = False, limit: int = 0):
        """Show these steps. Adding to the ones shown only writes the new ones."""
        same = steps[:self._count] == self.steps and t0 == self.t0 and limit == self.limit and live == self.live
        if same and len(steps) == self._count:
            return
        if not self.steps or steps[:1] != self.steps[:1]:
            self.open.clear()
        self.steps, self.t0, self.live, self.limit = list(steps), t0, live, limit
        self._write()

    def _again(self):
        if self.steps:
            self._write()

    def height_for(self, w: int) -> int:
        return super().height_for(w) + (8 if self.live else 2)      # the wing hangs a little lower

    def _write(self):
        cur = self._start()
        cur.beginEditBlock()
        self.raw = as_text(self.steps, self.t0)
        first = max(0, len(self.steps) - self.limit) if self.limit else 0
        n = len(self.steps)
        for i in range(first, n):
            st = self.steps[i]
            kind = st.get("k", "tool")
            text = step_words(kind, str(st.get("text", "")))
            one = " ".join(text.split())
            cut = CUT.get(kind, 160)
            now = self.live and i == n - 1
            long = len(one) > cut
            opened = i in self.open
            role = "meta" if kind == "result" else "ui"
            cf = self._block(cur, role, top=1 if kind == "result" else 5, bottom=2, left=self.inset, right=T.px(52),
                             kind=kind + ("!" if now else "") + ("+" if long else ""), mark=str(i),
                             color=STEP_INK.get(kind, "t1"))
            if now:
                cf.setFontWeight(QFont.Weight(600))
                cf.setForeground(T.c("t1"))
            if kind == "tool":
                cf.setFontWeight(QFont.Weight(600 if now else 500))
            shown = text if opened else one[:cut] + ("…" if long else "")
            if opened and kind in ("say",):
                self._spans(cur, cf, shown)
            else:
                cur.insertText(shown.replace("\n", " "), cf)
            if long:
                f = QTextCharFormat(cf)
                f.setFontWeight(QFont.Weight(500))
                f.setFont(T.font("meta", 500))
                f.setForeground(T.c("airText"))
                f.setAnchor(True)
                f.setAnchorHref(f"open:{i}")
                f.setFontUnderline(False)
                cur.insertText("  по-малко" if opened else "  още", f)
        cur.endEditBlock()
        self._count = n
        self.updateGeometry()
        self.viewport().update()

    def mouseReleaseEvent(self, e):
        link = self.anchorAt(e.position().toPoint())
        if link.startswith("open:") and not self.textCursor().hasSelection():
            i = int(link[5:])
            self.open.symmetric_difference_update({i})
            self._write()
            self.grew.emit()
            return
        super().mouseReleaseEvent(e)

    def paintEvent(self, e):
        p = QPainter(self.viewport())
        p.setRenderHint(QPainter.Antialiasing)
        b, rows = self.document().begin(), []
        while b.isValid():
            bf = b.blockFormat()
            if bf.property(KIND):
                role = "meta" if str(bf.property(KIND)).startswith("result") else "ui"
                base = self._baseline(b)
                rows.append((str(bf.property(KIND)), base - T.fm(role).xHeight() / 2 - .5, int(bf.property(MARK) or 0), base))
            b = b.next()
        x = self.SPINE
        # The spine, with a gap where a step failed.
        air = T.c("air")
        for i, (kind, cy, *_) in enumerate(rows):
            y0 = 0 if i == 0 else rows[i - 1][1]
            k = .4 + .6 * (i / max(1, len(rows) - 1)) if len(rows) > 1 else 1
            p.setPen(QPen(T.c("air", k), 2))
            bad, before = kind.startswith("error"), i > 0 and rows[i - 1][0].startswith("error")
            p.drawLine(QPointF(x, y0 + (8 if before else 0)), QPointF(x, cy - (8 if bad else 0)))
        for kind, cy, i, base in rows:
            st = self.steps[i] if i < len(self.steps) else {}
            if kind.endswith("!") or kind.endswith("!+"):
                self._knock(p, x, cy, 9)
                icons.paint_wing(p, x, cy + 1, 21, air, 112)
            elif kind.startswith(("think", "say")):
                self._knock(p, x, cy, 5.5)
                p.setPen(QPen(air, 1.6))
                p.setBrush(Qt.NoBrush)
                p.drawEllipse(QPointF(x, cy), 3.5, 3.5)
            elif kind.startswith("tool"):
                self._knock(p, x, cy, 5.8)
                p.setPen(Qt.NoPen)
                p.setBrush(air)
                p.drawEllipse(QPointF(x, cy), 3.6, 3.6)
            elif kind.startswith("result"):
                p.setPen(QPen(air, 1.6, Qt.SolidLine, Qt.RoundCap))
                p.drawLine(QPointF(x, cy), QPointF(x + 9, cy))
            else:
                p.setPen(QPen(T.c("warn"), 1.8))
                p.setBrush(Qt.NoBrush)
                p.drawEllipse(QPointF(x, cy), 3.8, 3.8)
            if self.t0 and st.get("t"):
                p.setFont(T.font("time"))
                p.setPen(T.c("t3"))
                text = step_clock(st["t"] - self.t0)
                p.drawText(QPointF(self.width() - p.fontMetrics().horizontalAdvance(text) - 1, base), text)
        p.end()
        super().paintEvent(e)

    def _knock(self, p: QPainter, x: float, y: float, r: float):
        """Clear the spine behind a mark, whatever the surface under it."""
        p.setPen(Qt.NoPen)
        p.setBrush(T.c(self.property("surface") or "card"))
        p.drawEllipse(QPointF(x, y), r, r)


__all__ = ["Answer", "Doc", "Steps", "as_text", "blocks", "open_link", "plain", "spans", "step_clock"]
