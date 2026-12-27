"""The icon in the tray and the one menu of the app.

The desktop draws the tray's own menu (only words and icons reach it); the same entries, in our
look, open from the „⋯“ button and a right click on the bar.
"""
from __future__ import annotations

import configparser
import os
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, QPoint, Signal
from PySide6.QtGui import QAction, QCursor, QIcon
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from .. import plat
from . import icons
from .theme import T
from .widgets import Menu


@dataclass
class Item:
    text: str
    fn: object = None
    icon: str = ""
    keys: str = ""
    tip: str = ""


def items(host) -> list:
    """The entries, in groups (None: a gap)."""
    return [Item("Покажи лентата", host.show_bar, "pen", plat.TOGGLE_KEY),
            Item("Говори", host.talk, "mic", plat.TALK_KEY), None,
            Item("История…", host.open_history, "history"),
            Item("Какво мога да кажа…", host.open_help, "help"),
            Item("Настрой гласа ми…", host.open_voice, "voice"), None,
            Item("Нов разговор", host.new_conversation, "fresh", "", "Забравям досегашния разговор. Историята остава."),
            Item("Лентата горе в центъра", host.reset_bar_position, "center"), None,
            Item("Провери настройката…", lambda: host.open_settings("check"), "check"),
            Item("Настройки…", host.open_settings, "settings"),
            Item("Изход", host.quit, "power")]


def dark_panel() -> bool:
    """Is the panel under the icon dark? A Plasma theme can say so against the colour scheme."""
    if not plat.MAC:
        cp = configparser.RawConfigParser(strict=False)
        try:
            cp.read(Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "plasmarc", encoding="utf-8")
            name = cp.get("Theme", "name", fallback="").lower()
            if "dark" in name or "light" in name:
                return "dark" in name
        except (OSError, configparser.Error, UnicodeDecodeError):
            pass
    return T.system_dark()


class Tray(QObject):
    clicked = Signal()

    def __init__(self, host, parent=None):
        super().__init__(parent)
        self.host = host
        self.state, self.tip, self.now = "", "", ""
        self._icons: dict = {}
        self.icon = QSystemTrayIcon(self._pic("free"), self)
        self.menu = QMenu()
        self.status = QAction("", self.menu)
        self.status.setEnabled(False)
        self.stop = QAction("Спри задачата", self.menu)
        self.stop.triggered.connect(lambda *_: host.stop())
        self.gap = QAction(self.menu)
        self.gap.setSeparator(True)
        for a in (self.status, self.stop, self.gap):
            a.setVisible(False)
            self.menu.addAction(a)
        self.actions: list[tuple[QAction, Item]] = []
        for it in items(host):
            if it is None:
                self.menu.addSeparator()
                continue
            a = QAction(self._words(it), self.menu)
            a.triggered.connect(lambda *_, fn=it.fn: fn())
            self.menu.addAction(a)
            self.actions.append((a, it))
        self._dress()
        self.icon.setContextMenu(self.menu)
        self.icon.activated.connect(self._activated)
        T.changed.connect(self._dress)
        self.set("free", "Свободен")
        self.icon.show()

    def _activated(self, why):
        if why == QSystemTrayIcon.Trigger:
            self.clicked.emit()

    def _pic(self, state: str) -> QIcon:
        dark = dark_panel()
        key = (state, dark)
        if key not in self._icons:
            ic = icons.tray_icon(state, True if plat.MAC and state == "free" else dark)
            if plat.MAC and state == "free":
                ic.setIsMask(True)                # the menu bar colours it itself
            self._icons[key] = ic
        return self._icons[key]

    @staticmethod
    def _words(it: Item) -> str:
        return it.text + (f"  ({it.keys})" if it.keys else "")

    def rename(self):
        """The shortcuts are others now."""
        for (a, _), it in zip(self.actions, (i for i in items(self.host) if i is not None)):
            a.setText(self._words(it))

    def _dress(self):
        for a, it in self.actions:
            if it.icon and not plat.MAC:
                a.setIcon(icons.icon(it.icon, "t2", 16))
        if self.state:
            self.icon.setIcon(self._pic(self.state))

    def set(self, state: str, now: str, more: str = ""):
        """state: free, listening, working, ask, problem. now: what it does, in words."""
        if state != self.state:
            self.state = state
            self.icon.setIcon(self._pic(state))
            for a in (self.status, self.stop, self.gap):
                a.setVisible(state in ("working", "ask"))
        if now != self.now:
            self.now = now
            self.status.setText(now)
        tip = "\n".join(x for x in (f"Airglide · {now}", more) if x)
        if tip != self.tip:
            self.tip = tip
            self.icon.setToolTip(tip)

    def tell(self, title: str, text: str):
        self.icon.showMessage(title, text, icons.app_icon())

    def popup(self, parent, at: QPoint | None = None, status: str = "", closed=None) -> QMenu:
        """The menu in our own look, over the bar."""
        m = Menu(parent)
        if status:
            m.add(status, enabled=False, icon="trail")
            m.add("Спри задачата", self.host.stop, "stop")
            m.addSeparator()
        for it in items(self.host):
            if it is None:
                m.addSeparator()
            else:
                m.add(it.text + (f"\t{it.keys}" if it.keys else ""), it.fn, it.icon, it.tip)
        if closed:
            m.aboutToHide.connect(closed)
        m.aboutToHide.connect(m.deleteLater)
        m.popup(at or QCursor.pos())
        return m
