"""Shared editor controls and interactive LED panel."""
from copy import deepcopy

from PySide6.QtCore import Qt, QRectF, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QWidget, QLabel, QPushButton, QComboBox, QSpinBox, QHBoxLayout, QVBoxLayout, QFrame,
)


def label(text, role="heading"):
    widget = QLabel(text)
    widget.setObjectName(role)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    return widget


def button(text, callback, primary=False):
    w = QPushButton(text)
    if primary:
        w.setObjectName("primary")
    w.clicked.connect(lambda: callback())
    return w


def spin(low, high, value=1, suffix=""):
    w = QSpinBox()
    w.setRange(low, high)
    w.setValue(value)
    w.setSuffix(suffix)
    w.setKeyboardTracking(False)
    return w


def combo(values):
    w = QComboBox()
    w.addItems(values)
    w.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    return w


def row(*items):
    box = QHBoxLayout()
    box.setSpacing(7)
    for item in items:
        if item is None:
            box.addStretch()
        else:
            box.addWidget(item)
    return box


def panel(layout, stretch=1):
    widget = QFrame()
    widget.setObjectName("panel")
    layout.addWidget(widget, stretch)
    box = QVBoxLayout(widget)
    box.setContentsMargins(15, 14, 15, 14)
    box.setSpacing(10)
    return box


class Preview(QWidget):
    picked = Signal(int)
    moved = Signal(int, int, int, int)

    def __init__(self, width=144, height=16):
        super().__init__()
        self.cols, self.rows = width, height
        self.edit_height = height
        self.setMinimumHeight(132 if height == 16 else 190)
        self.photo = self.drag = self.regions = None
        self.index = 0
        self._bg_pixmap = None
        self._bg_size = None
        self._last_frame_key = None
        self.setToolTip("Select and drag a region. Drag its lower right corner to resize.")

    def geometry_led(self):
        step = min((self.width()-32)/self.cols, (self.height()-16)/self.rows)
        return step, (self.width()-self.cols*step)/2, (self.height()-self.rows*step)/2

    def _ensure_bg_pixmap(self):
        size = (self.width(), self.height())
        if self._bg_pixmap is not None and self._bg_size == size:
            return self._bg_pixmap
        pix = QPixmap(self.width(), self.height())
        pix.fill(Qt.GlobalColor.transparent)
        bp = QPainter(pix)
        bp.setRenderHint(QPainter.RenderHint.Antialiasing)
        bp.setPen(Qt.PenStyle.NoPen)
        bp.setBrush(QColor("#090b0e"))
        bp.drawRoundedRect(pix.rect(), 9, 9)
        s, a, b = self.geometry_led()
        bp.setBrush(QColor("#242729"))
        d_led = .78 * s
        for y in range(self.rows):
            by = b + (y + .11) * s
            for x in range(self.cols):
                bp.drawEllipse(QRectF(a + (x + .11) * s, by, d_led, d_led))
        bp.end()
        self._bg_pixmap = pix
        self._bg_size = size
        return pix

    def paintEvent(self, event):
        p = QPainter(self)
        if self.photo is None:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#090b0e"))
            p.drawRoundedRect(self.rect(), 9, 9)
            return
        p.drawPixmap(0, 0, self._ensure_bg_pixmap())
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        s, a, b = self.geometry_led()
        pixels = self.photo.load()
        d_led = .78 * s
        p.setBrush(QColor("#ffb338"))
        for y in range(self.rows):
            by = b + (y + .11) * s
            for x in range(self.cols):
                pixel = pixels[x, y]
                if pixel and pixel != (0, 0, 0):
                    if self.photo.mode == "RGB":
                        p.setBrush(QColor(*pixel))
                    p.drawEllipse(QRectF(a + (x + .11) * s, by, d_led, d_led))
        if self.regions:
            r = self.regions[self.index]
            rect = QRectF(a+r.x*s, b+r.y*s, r.w*s, r.h*s)
            p.setPen(QPen(QColor("#76d9c0"), 1.2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(rect)
            p.fillRect(QRectF(rect.right()-4, rect.bottom()-4, 8, 8), QColor("#76d9c0"))

    def coords(self, event):
        s, a, b = self.geometry_led()
        if s <= 0:
            return 0.0, 0.0
        return (event.position().x()-a)/s, (event.position().y()-b)/s

    def mousePressEvent(self, event):
        if not self.regions:
            return
        x, y = self.coords(event)
        r = self.regions[self.index]
        resize = abs(x-r.x-r.w) < 1 and abs(y-r.y-r.h) < 1
        if not resize:
            for i in reversed(range(len(self.regions))):
                r = self.regions[i]
                if r.x <= x < r.x+r.w and r.y <= y < r.y+r.h:
                    self.picked.emit(i)
                    break
            else:
                return
        self.drag = x, y, deepcopy(r), resize

    def mouseMoveEvent(self, event):
        if self.drag and self.regions:
            x, y = self.coords(event)
            a, b, r, resize = self.drag
            dx, dy = round(x-a), round(y-b)
            if resize:
                self.moved.emit(r.x, r.y, max(1, min(self.cols-r.x, r.w+dx)),
                                max(1, min(self.edit_height-r.y, r.h+dy)))
            else:
                self.moved.emit(max(0, min(self.cols-r.w, r.x+dx)),
                                max(0, min(self.edit_height-r.h, r.y+dy)), r.w, r.h)

    def mouseReleaseEvent(self, event):
        self.drag = None
