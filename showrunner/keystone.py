"""Keystone: straightening the beamer picture when the beamer stands at an angle.

The four corners of the picture can each be moved (fractions of the screen; (0,0) is the top left). Everything
the audience sees is drawn through that shape: slides, videos, builds and the 'Up next' screens.
"""
from __future__ import annotations

import json

from PySide6.QtCore import QPointF, QRectF, QSettings, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPolygonF, QTransform
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

STRAIGHT = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))  # top left, top right, bottom right, bottom left
NAMES = ("top left", "top right", "bottom right", "bottom left")
Corners = tuple  # four (x, y)


def usable(corners) -> bool:
    """Four corners in the right order around a real, not folded, not paper-thin shape."""
    try:
        if len(corners) != 4 or not all(-0.5 <= v <= 1.5 for point in corners for v in point):
            return False
    except TypeError:
        return False
    for n in range(4):
        (ax, ay), (bx, by), (cx, cy) = (corners[(n + i) % 4] for i in range(3))
        if (bx - ax) * (cy - by) - (by - ay) * (cx - bx) < 0.01:
            return False
    return True


def transform(corners, width: float, height: float) -> QTransform:
    """From the straight picture to the corrected one, in pixels."""
    if tuple(map(tuple, corners)) == STRAIGHT or not usable(corners):
        return QTransform()
    source = QPolygonF([QPointF(x * width, y * height) for x, y in STRAIGHT])
    target = QPolygonF([QPointF(x * width, y * height) for x, y in corners])
    result = QTransform()
    return result if QTransform.quadToQuad(source, target, result) else QTransform()


def load(screen_name: str) -> Corners:
    """The correction belongs to the beamer it was set for."""
    try:
        corners = tuple((float(x), float(y)) for x, y in json.loads(QSettings().value(f"keystone/{screen_name}", "")))
    except (TypeError, ValueError):
        return STRAIGHT
    return corners if usable(corners) else STRAIGHT


def save(screen_name: str, corners):
    settings = QSettings()
    if tuple(map(tuple, corners)) == STRAIGHT:
        settings.remove(f"keystone/{screen_name}")
    else:
        settings.setValue(f"keystone/{screen_name}", json.dumps([[round(v, 5) for v in point] for point in corners]))


def draw_pattern(painter: QPainter, width: float, height: float, corners, active: int = -1):
    """A grid with a circle: straight lines, square squares and a round circle on the wall = done."""
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setTransform(transform(corners, width, height), True)
    painter.fillRect(QRectF(0, 0, width, height), QColor("#1d2024"))
    step = height / 9
    painter.setPen(QPen(QColor("#6b7178"), max(1.0, height / 720)))
    x = width / 2 % step
    while x < width:
        painter.drawLine(QPointF(x, 0), QPointF(x, height))
        x += step
    for n in range(1, 9):
        painter.drawLine(QPointF(0, n * step), QPointF(width, n * step))
    line = max(2.0, height / 200)
    painter.setPen(QPen(QColor("white"), line))
    painter.setBrush(Qt.NoBrush)
    painter.drawRect(QRectF(line / 2, line / 2, width - line, height - line))
    painter.drawEllipse(QPointF(width / 2, height / 2), height * 0.4, height * 0.4)
    font = QFont()
    font.setPixelSize(max(9, int(height * 0.05)))
    font.setBold(True)
    painter.setFont(font)
    size = height * 0.16
    for n, (cx, cy) in enumerate(STRAIGHT):
        box = QRectF(cx * (width - size), cy * (height - size), size, size)
        painter.fillRect(box, QColor("#f5b841" if n == active else "#4a5058"))
        painter.setPen(QColor("black" if n == active else "white"))
        painter.drawText(box, Qt.AlignCenter, str(n + 1))


class PatternWindow(QWidget):
    """The test picture on the beamer, while there is no show running."""

    def __init__(self, screen, windowed: bool, parent=None):
        super().__init__(parent, Qt.Window if windowed else Qt.Window | Qt.FramelessWindowHint)
        self.setWindowTitle("Showrunner - beamer")
        self.corners, self.active = STRAIGHT, 0
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setScreen(screen)
        if windowed:
            area = screen.availableGeometry()
            self.setGeometry(area.x() + 40, area.y() + 60, min(960, area.width() - 80), min(540, area.height() - 100))
            self.show()
        else:
            self.setGeometry(screen.geometry())
            self.showFullScreen()

    def set_corners(self, corners, active: int):
        self.corners, self.active = corners, active
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("black"))
        draw_pattern(painter, self.width(), self.height(), self.corners, self.active)


class CornerPad(QWidget):
    """A small picture of the beamer: drag a corner, or pick one and use the arrow keys."""
    changed = Signal()

    MARGIN = 26

    def __init__(self, corners, aspect: float, pixels: tuple[int, int]):
        super().__init__()
        self.corners = [tuple(c) for c in corners]
        self.pixels = pixels  # of the beamer: one arrow key press moves one of these
        self.active = 0
        self.dragging = False
        self.setFocusPolicy(Qt.StrongFocus)
        self.setFixedSize(480 + 2 * self.MARGIN, int(480 / aspect) + 2 * self.MARGIN)

    def area(self) -> QRectF:
        return QRectF(self.rect()).adjusted(self.MARGIN, self.MARGIN, -self.MARGIN, -self.MARGIN)

    def spot(self, n: int) -> QPointF:
        area = self.area()
        return QPointF(area.x() + self.corners[n][0] * area.width(), area.y() + self.corners[n][1] * area.height())

    def move_corner(self, n: int, x: float, y: float):
        """The picture can't get larger than the beamer's own, so corners stay on the screen."""
        corners = list(self.corners)
        corners[n] = (max(0.0, min(1.0, x)), max(0.0, min(1.0, y)))
        if usable(corners) and corners != self.corners:
            self.corners = corners
            self.changed.emit()
        self.update()

    def reset(self):
        self.corners = [tuple(c) for c in STRAIGHT]
        self.changed.emit()
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        area = self.area()
        painter.fillRect(area, QColor("black"))
        painter.save()
        painter.translate(area.topLeft())
        draw_pattern(painter, area.width(), area.height(), self.corners, self.active)
        painter.restore()
        painter.setRenderHint(QPainter.Antialiasing)
        for n in range(4):
            painter.setPen(QPen(QColor("black"), 2))
            painter.setBrush(QColor("#f5b841" if n == self.active else "white"))
            painter.drawEllipse(self.spot(n), 9, 9)

    def mousePressEvent(self, event):
        distances = [(self.spot(n) - event.position()).manhattanLength() for n in range(4)]
        self.active = distances.index(min(distances))
        self.dragging = min(distances) < 40
        self.changed.emit()
        self.update()

    def mouseMoveEvent(self, event):
        if self.dragging:
            area = self.area()
            self.move_corner(self.active, (event.position().x() - area.x()) / area.width(),
                             (event.position().y() - area.y()) / area.height())

    def mouseReleaseEvent(self, _event):
        self.dragging = False

    def keyPressEvent(self, event):
        steps = {Qt.Key_Left: (-1, 0), Qt.Key_Right: (1, 0), Qt.Key_Up: (0, -1), Qt.Key_Down: (0, 1)}
        if event.key() in steps:
            size = 10 if event.modifiers() & Qt.ShiftModifier else 1
            dx, dy = steps[event.key()]
            x, y = self.corners[self.active]
            self.move_corner(self.active, x + dx * size / self.pixels[0], y + dy * size / self.pixels[1])
        elif Qt.Key_1 <= event.key() <= Qt.Key_4:
            self.active = event.key() - Qt.Key_1
            self.changed.emit()
            self.update()
        else:
            super().keyPressEvent(event)


class KeystoneDialog(QDialog):
    """moved(corners, active corner) while adjusting. Cancel puts the old shape back."""
    moved = Signal(object, int)

    def __init__(self, screen, corners, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Keystone: straighten the beamer picture")
        geometry, ratio = screen.geometry(), screen.devicePixelRatio()
        self.before = tuple(map(tuple, corners))
        self.pad = CornerPad(corners, geometry.width() / max(1, geometry.height()),
                             (max(1, round(geometry.width() * ratio)), max(1, round(geometry.height() * ratio))))
        self.pad.changed.connect(self._changed)
        self.where = QLabel()
        self.where.setStyleSheet("font-weight:600;")
        hint = QLabel("Drag the corners until the grid on the wall looks straight.\n"
                      "Fine-tuning: 1-4 picks a corner, arrow keys move it one pixel, Shift + arrow ten.")
        reset = QPushButton("Reset")
        reset.clicked.connect(self.pad.reset)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        done = QPushButton("Done")
        done.setDefault(True)
        done.clicked.connect(self.accept)
        buttons = QHBoxLayout()
        for button in (reset, cancel, done):
            button.setFocusPolicy(Qt.NoFocus)  # The arrow keys belong to the corners.
        buttons.addWidget(reset)
        buttons.addStretch(1)
        buttons.addWidget(cancel)
        buttons.addWidget(done)
        layout = QVBoxLayout(self)
        layout.addWidget(self.pad)
        layout.addWidget(self.where)
        layout.addWidget(hint)
        layout.addLayout(buttons)
        self._show_place()

    @property
    def corners(self) -> Corners:
        return tuple(self.pad.corners)

    def showEvent(self, event):
        super().showEvent(event)
        self.pad.setFocus()
        self.moved.emit(self.corners, self.pad.active)

    def _changed(self):
        self._show_place()
        self.moved.emit(self.corners, self.pad.active)

    def _show_place(self):
        n = self.pad.active
        x, y = self.pad.corners[n]
        sx, sy = STRAIGHT[n]
        self.where.setText(f"Corner {n + 1}, {NAMES[n]}: {abs(x - sx) * self.pad.pixels[0]:.0f} px sideways, "
                           f"{abs(y - sy) * self.pad.pixels[1]:.0f} px up/down from the edge")
