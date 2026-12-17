"""System-tray icon and floating orb (Qt via PySide6). Imported only in --tray mode.

Wayland notes: the compositor decides where the orb window appears and may ignore
'always on top'. Drag it with the left mouse button; double-click or use the tray menu to hide it.
"""
from __future__ import annotations

import math
import threading
from typing import Callable, Tuple

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (QAction, QBrush, QColor, QFont, QIcon, QPainter, QPen, QPixmap,
                           QRadialGradient, QTextOption)
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon, QWidget

from .config import state_dir
from .events import Events

STATE_COLORS = {
    "loading": (90, 120, 200),
    "idle": (170, 30, 30),
    "listening": (255, 80, 60),
    "thinking": (255, 150, 40),
    "speaking": (255, 50, 50),
    "muted": (110, 110, 110),
    "error": (170, 60, 200),
}
STATE_LABELS = {
    "loading": "Loading...", "idle": "Listening for \"Ultron\"", "listening": "Hearing you",
    "thinking": "Thinking", "speaking": "Speaking", "muted": "Microphone muted", "error": "Problem",
}


class Bridge(QObject):
    """Thread-safe link: the assistant thread emits, the Qt thread draws."""
    state = Signal(str)
    transcript = Signal(str, str)
    level = Signal(float)


def make_icon(color: Tuple[int, int, int], size: int = 64) -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    g = QRadialGradient(QPointF(size / 2, size / 2), size / 2)
    c = QColor(*color)
    g.setColorAt(0.0, QColor(255, 255, 255, 235))
    g.setColorAt(0.35, c)
    g.setColorAt(1.0, QColor(c.red() // 3, c.green() // 3, c.blue() // 3, 255))
    p.setBrush(QBrush(g))
    p.setPen(Qt.NoPen)
    p.drawEllipse(QRectF(5, 5, size - 10, size - 10))
    p.end()
    return QIcon(pm)


class OrbWidget(QWidget):
    def __init__(self, on_toggle_mute: Callable[[], None], on_quit: Callable[[], None]):
        super().__init__()
        self.setWindowTitle("Ultron")
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.resize(280, 330)
        self.state = "loading"
        self.level = 0.0
        self.phase = 0.0
        self.you = ""
        self.ultron = ""
        self._mute, self._quit = on_toggle_mute, on_quit
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(33)

    # -- slots
    def set_state(self, s: str) -> None:
        self.state = s

    def set_level(self, v: float) -> None:
        self.level = max(self.level * 0.6, min(1.0, v))

    def add_transcript(self, who: str, text: str) -> None:
        if who == "you":
            self.you = text
        else:
            self.ultron = text
        self.update()

    def _tick(self) -> None:
        self.phase += 0.09
        self.level *= 0.9
        self.update()

    # -- painting
    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        cx, cy = self.width() / 2, 125.0
        color = QColor(*STATE_COLORS.get(self.state, STATE_COLORS["idle"]))
        pulse = {"idle": 0.04, "listening": 0.10, "thinking": 0.08, "speaking": 0.05}.get(self.state, 0.02)
        boost = self.level * 0.35 if self.state in ("speaking", "listening") else 0.0
        r = 52 * (1.0 + pulse * math.sin(self.phase * 2) + boost)

        glow = QRadialGradient(QPointF(cx, cy), r * 2.1)
        gc = QColor(color)
        gc.setAlpha(120)
        glow.setColorAt(0.0, gc)
        gc.setAlpha(0)
        glow.setColorAt(1.0, gc)
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(glow))
        p.drawEllipse(QPointF(cx, cy), r * 2.1, r * 2.1)

        core = QRadialGradient(QPointF(cx - r * 0.3, cy - r * 0.3), r * 1.3)
        core.setColorAt(0.0, QColor(255, 255, 255, 240))
        core.setColorAt(0.3, color)
        core.setColorAt(1.0, QColor(color.red() // 4, color.green() // 4, color.blue() // 4))
        p.setBrush(QBrush(core))
        p.drawEllipse(QPointF(cx, cy), r, r)

        if self.state in ("thinking", "loading"):
            pen = QPen(QColor(255, 255, 255, 200), 3)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            rect = QRectF(cx - r * 1.35, cy - r * 1.35, r * 2.7, r * 2.7)
            p.drawArc(rect, int(self.phase * 400) % 5760, 90 * 16)
            p.drawArc(rect, (int(self.phase * 400) + 2880) % 5760, 90 * 16)

        f = QFont()
        f.setPointSize(10)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor(255, 255, 255, 230))
        opt = QTextOption(Qt.AlignHCenter | Qt.AlignTop)
        p.drawText(QRectF(10, 205, self.width() - 20, 20), STATE_LABELS.get(self.state, ""), opt)
        f.setBold(False)
        f.setPointSize(9)
        p.setFont(f)
        wrap = QTextOption(Qt.AlignHCenter | Qt.AlignTop)
        wrap.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        if self.you:
            p.setPen(QColor(180, 220, 255, 230))
            p.drawText(QRectF(14, 228, self.width() - 28, 36), "You: " + self.you[-90:], wrap)
        if self.ultron:
            p.setPen(QColor(255, 190, 180, 235))
            p.drawText(QRectF(14, 266, self.width() - 28, 58), self.ultron[-140:], wrap)
        p.end()

    # -- interaction
    def mousePressEvent(self, e) -> None:  # noqa: N802
        if e.button() == Qt.LeftButton:
            h = self.windowHandle()
            if h is not None:
                h.startSystemMove()

    def mouseDoubleClickEvent(self, _e) -> None:  # noqa: N802
        self.hide()

    def contextMenuEvent(self, e) -> None:  # noqa: N802
        m = QMenu(self)
        m.addAction("Mute / unmute microphone", self._mute)
        m.addAction("Hide orb", self.hide)
        m.addAction("Quit Ultron", self._quit)
        m.exec(e.globalPos())


def run_tray(assistant_factory: Callable[[Events, threading.Event, threading.Event], Callable[[], None]],
             show_orb: bool = True) -> int:
    """assistant_factory(events, stop, mic_muted) -> a function that runs the assistant loop."""
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("Ultron")

    events, stop, muted = Events(), threading.Event(), threading.Event()
    bridge = Bridge()
    events.on_state(bridge.state.emit)
    events.on_transcript(bridge.transcript.emit)
    events.on_level(bridge.level.emit)

    def toggle_mute() -> None:
        if muted.is_set():
            muted.clear()
            events.state("idle")
        else:
            muted.set()
            events.state("muted")

    def quit_all() -> None:
        stop.set()
        app.quit()

    orb = OrbWidget(toggle_mute, quit_all)
    bridge.state.connect(orb.set_state)
    bridge.transcript.connect(orb.add_transcript)
    bridge.level.connect(orb.set_level)

    available = QSystemTrayIcon.isSystemTrayAvailable()
    tray = QSystemTrayIcon(make_icon(STATE_COLORS["loading"]), app)
    menu = QMenu()
    status = QAction("Starting...")
    status.setEnabled(False)
    menu.addAction(status)
    menu.addSeparator()
    menu.addAction("Show / hide orb", lambda: orb.setVisible(not orb.isVisible()))
    mute_act = QAction("Mute microphone")
    mute_act.setCheckable(True)
    mute_act.triggered.connect(lambda _c: toggle_mute())
    menu.addAction(mute_act)
    menu.addAction("Open actions log folder", lambda: _open_folder())
    menu.addSeparator()
    menu.addAction("Quit Ultron", quit_all)
    tray.setContextMenu(menu)
    tray.setToolTip("Ultron")

    def on_state(s: str) -> None:
        tray.setIcon(make_icon(STATE_COLORS.get(s, STATE_COLORS["idle"])))
        status.setText(STATE_LABELS.get(s, s))
        mute_act.setChecked(s == "muted")

    bridge.state.connect(on_state)
    tray.activated.connect(lambda reason: orb.setVisible(not orb.isVisible())
                           if reason == QSystemTrayIcon.Trigger else None)
    if available:
        tray.show()
    else:
        print("(no system tray found: showing the orb only; right-click it for the menu)")
        show_orb = True
    if show_orb:
        orb.show()

    run = assistant_factory(events, stop, muted)

    def worker() -> None:
        try:
            run()
        except Exception as e:  # noqa: BLE001
            print(f"[assistant stopped] {e}")
            events.state("error")

    threading.Thread(target=worker, daemon=True).start()
    events.state("loading")
    code = app.exec()
    stop.set()
    return code


def _open_folder() -> None:
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices
    d = state_dir()
    d.mkdir(parents=True, exist_ok=True)
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(d)))
