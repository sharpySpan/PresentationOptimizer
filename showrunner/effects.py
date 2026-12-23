"""Drawing builds and transitions: where a layer goes at some moment, a whole slide put together from its
layers (for the console), and the change from one slide to the next."""
from __future__ import annotations

import math

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPixmap, QTransform
from PySide6.QtWidgets import QGraphicsItem

from . import timeline


def layer_states(slide, played: list[tuple[float, bool]]) -> list[dict]:
    """How every layer of the slide looks. played: per started step, oldest first (seconds since, it is over)."""
    tracks: list[list] = [[] for _ in slide.layers]
    for step, (elapsed, over) in zip(slide.steps, played):
        for layer, its in step["tracks"]:
            tracks[layer].append((its, elapsed, over))
    return [timeline.state(layer["hidden"], mine) for layer, mine in zip(slide.layers, tracks)]


def layer_transform(layer: dict, state: dict, area: QRectF) -> QTransform:
    """From the layer's place on a still slide to its place now. area: the slide, in pixels."""
    x, y, w, h = layer["box"]
    cx, cy = area.x() + (x + w / 2) * area.width(), area.y() + (y + h / 2) * area.height()
    move = QTransform().translate(cx + state["x"] * area.width(), cy + state["y"] * area.height())
    return move.rotate(state["rot"]).scale(state["sx"], state["sy"]).translate(-cx, -cy)


def layer_rect(layer: dict, area: QRectF) -> QRectF:
    x, y, w, h = layer["rect"]
    return QRectF(area.x() + x * area.width(), area.y() + y * area.height(), w * area.width(), h * area.height())


def cut_rect(rect: QRectF, cut) -> QRectF:
    """What a wipe leaves visible. A little extra all round when nothing is cut, so soft edges stay whole."""
    left, top, right, bottom = cut
    if not any(cut):
        return rect.adjusted(-1, -1, 1, 1)
    return QRectF(rect.x() + left * rect.width(), rect.y() + top * rect.height(),
                  max(0.0, 1 - left - right) * rect.width(), max(0.0, 1 - top - bottom) * rect.height())


def compose(slide, pixmaps: list, states: list[dict], width: int, height: int) -> QPixmap:
    """The slide as one picture, with its layers as they are in these states."""
    result = QPixmap(width, height)
    result.fill(Qt.black)
    painter = QPainter(result)
    painter.setRenderHint(QPainter.SmoothPixmapTransform)
    area = QRectF(0, 0, width, height)
    for layer, pixmap, state in zip(slide.layers, pixmaps, states):
        if pixmap is None or pixmap.isNull() or not state["show"]:
            continue
        rect = layer_rect(layer, area)
        painter.setTransform(layer_transform(layer, state, area))
        painter.setClipRect(cut_rect(rect, state["cut"]))
        painter.setOpacity(max(0.0, min(1.0, state["opacity"])))
        painter.drawPixmap(rect, pixmap, QRectF(pixmap.rect()))
        painter.setClipping(False)
    painter.end()
    return result


class TransitionItem(QGraphicsItem):
    """Lies over the stage while one slide turns into the next: pictures of both, moved by progress (0-1)."""

    def __init__(self, old: QPixmap, new: QPixmap, area: QRectF, transition: dict):
        super().__init__()
        self.old, self.new, self.area, self.how = old, new, area, transition
        self.progress = 0.0

    def boundingRect(self):
        return self.area

    def set_progress(self, progress: float):
        self.progress = max(0.0, min(1.0, progress))
        self.update()

    def paint(self, painter, _option, _widget=None):
        area, t = self.area, self.progress
        soft = (1 - math.cos(math.pi * t)) / 2
        dx, dy = {"l": (-1, 0), "r": (1, 0), "u": (0, -1), "d": (0, 1)}[self.how["dir"]]
        w, h = area.width(), area.height()

        def draw(pixmap, x=0.0, y=0.0):
            painter.drawPixmap(area.translated(x * w, y * h), pixmap, QRectF(pixmap.rect()))

        kind = self.how["kind"]
        painter.setClipRect(area)
        if kind in ("fade", "cut") and self.how.get("black"):
            painter.fillRect(area, QColor("black"))
            if kind == "fade":
                painter.setOpacity(abs(1 - 2 * t))
                draw(self.old if t < 0.5 else self.new)
        elif kind == "push":
            draw(self.old, dx * soft, dy * soft)
            draw(self.new, dx * (soft - 1), dy * (soft - 1))
        elif kind == "cover":
            draw(self.old)
            draw(self.new, dx * (soft - 1), dy * (soft - 1))
        elif kind == "pull":
            draw(self.new)
            draw(self.old, dx * soft, dy * soft)
        elif kind == "wipe":
            draw(self.old)
            painter.setClipRect(QRectF(area.x() + (w * (1 - t) if dx < 0 else 0), area.y() + (h * (1 - t) if dy < 0 else 0),
                                       w * (t if dx else 1), h * (t if dy else 1)))
            draw(self.new)
        else:
            draw(self.old)
            painter.setOpacity(t)
            draw(self.new)
