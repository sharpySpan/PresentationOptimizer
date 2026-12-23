"""The running show.

Two windows:
  - AudienceWindow on the beamer: 'Up next' screens, slides, videos. Nothing else.
  - ConsoleWindow on the monitor: current + next slide, speaker notes, timer, the sound
    controls (0-200%, mute, output) and the running order.

Keys work in both windows (arrow keys, clickers, Alt+S for mute).
"""
from __future__ import annotations

import math
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from enum import Enum, auto
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QRectF, QSizeF, Qt, QTimer, QUrl, QVariantAnimation, Signal
from PySide6.QtGui import (
    QColor, QDesktopServices, QFont, QGuiApplication, QImage, QMovie, QPainter, QPixmap, QScreen, QTransform,
)
from PySide6.QtWidgets import (
    QSizePolicy, QGraphicsItem, QGraphicsPixmapItem, QGraphicsRectItem,
    QApplication, QComboBox, QFrame, QGraphicsScene, QGraphicsView, QGridLayout, QHBoxLayout, QLabel,
    QListWidget, QListWidgetItem, QPushButton, QSlider, QStackedWidget, QTextBrowser, QVBoxLayout, QWidget,
)

from . import effects, keystone, qt_gc, system, timeline
from .audio import AudioBus, free_from_python, media_call
from .library import Presentation
from .prepare import Prepared, is_animated, is_current, prepare

NEXT_KEYS = {Qt.Key_Right, Qt.Key_Down, Qt.Key_PageDown, Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter, Qt.Key_N}
PREV_KEYS = {Qt.Key_Left, Qt.Key_Up, Qt.Key_PageUp, Qt.Key_Backspace, Qt.Key_P}
ACCENT = "#f5b841"
END_MARGIN_MS = 300
CONSOLE_WIDTH = 960
FRONT = 1_000_000.0  # depth on the stage: in front of any slide


@dataclass
class ShowSettings:
    audience_screen: QScreen | None
    console_screen: QScreen | None
    windowed: bool          # test mode: both views as normal windows
    talk_minutes: int       # 0 = no time limit
    auto_start: int         # seconds before the next talk starts by itself, 0 = off
    cache_root: Path


class Mode(Enum):
    IDLE = auto()
    UP_NEXT = auto()
    TALK = auto()
    END = auto()


# --- rendering -----------------------------------------------------------------

@dataclass
class Look:
    """How a picture sits in its frame on the slide (PowerPoint's Crop, Rotate, Flip)."""
    crop: tuple[float, float, float, float] | None = None  # fraction cut off left, top, right, bottom
    rotation: float = 0.0
    flip: tuple[bool, bool] = (False, False)

    @classmethod
    def of(cls, clip) -> "Look":
        crop = getattr(clip, "crop", None)
        return cls(tuple(crop) if crop else None, float(getattr(clip, "rotation", 0.0) or 0.0),
                   tuple(getattr(clip, "flip", None) or (False, False)))


class SlideSource:
    """Pixmaps for one prepared presentation, cached by page and size."""

    def __init__(self, item: Presentation, prepared: Prepared):
        self.item = item
        self.prepared = prepared
        self._doc = None
        self._image: QImage | None = None
        self._cache: OrderedDict[tuple, QPixmap] = OrderedDict()
        self._layers: OrderedDict[tuple[int, int], list] = OrderedDict()  # (page, slide width) -> [QImage or None]
        self._layers_lock = threading.Lock()
        if prepared.pdf:
            from .pdf import open_pdf

            self._doc = open_pdf(prepared.path(prepared.pdf, item.path))
        elif prepared.image:
            self._image = QImage(str(prepared.path(prepared.image, item.path)))
        elif prepared.thumb:
            self._image = QImage(str(prepared.path(prepared.thumb, item.path)))

    @property
    def aspect(self) -> float:
        if self._image is not None and not self._image.isNull() and self.prepared.kind == "image":
            return self._image.width() / max(1, self._image.height())
        return self.prepared.aspect

    def page_aspect(self, page: int) -> float:
        """Pages can differ in shape: Figma exports every frame at its own size."""
        if self._doc is not None and 0 <= page < self._doc.page_count:
            rect = self._doc[page].rect
            if rect.width > 0 and rect.height > 0:
                return rect.width / rect.height
        return self.aspect

    def slide(self, page: int):
        return self.prepared.slides[page] if 0 <= page < len(self.prepared.slides) else None

    def _layer_images(self, page: int, width: int) -> list:
        """The slide's layers, for a slide this many pixels wide. Also called from a helper thread."""
        with self._layers_lock:
            if (page, width) in self._layers:
                self._layers.move_to_end((page, width))
                return self._layers[page, width]
        images = []
        for layer in self.prepared.slides[page].layers:
            image = QImage(str(self.prepared.path(layer["file"], self.item.path))) if layer["file"] else QImage()
            if image.isNull():
                images.append(None)
                continue
            target = max(1, round(layer["rect"][2] * width))
            if target < image.width():
                image = image.scaled(target, max(1, round(image.height() * target / image.width())),
                                     Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
            images.append(image.convertToFormat(QImage.Format_ARGB32_Premultiplied))
        with self._layers_lock:
            self._layers[page, width] = images
            while len(self._layers) > 5:
                self._layers.popitem(last=False)
        return images

    def layer_pixmaps(self, page: int, width: int) -> list:
        return [QPixmap.fromImage(image) if image is not None else None for image in self._layer_images(page, width)]

    def load_ahead(self, page: int, widths: tuple[int, ...]):
        """Reads the next slide's layers now, so that pressing Next doesn't wait for them."""
        slide = self.slide(page)
        if slide is None or not slide.layers:
            return
        threading.Thread(target=lambda: [self._layer_images(page, width) for width in widths],
                         name="load-ahead", daemon=True).start()

    def pixmap(self, page: int, width: int, height: int, dpr: float = 1.0) -> QPixmap:
        key = (page, width, height, dpr)
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        pixmap = QPixmap()
        if self._doc is not None and 0 <= page < self._doc.page_count:
            from .pdf import render

            samples, w, h, stride = render(self._doc, page, int(width * dpr), int(height * dpr))
            pixmap = QPixmap.fromImage(QImage(samples, w, h, stride, QImage.Format_RGB888).copy())
        elif self._image is not None and not self._image.isNull():
            pixmap = QPixmap.fromImage(self._image.scaled(int(width * dpr), int(height * dpr), Qt.KeepAspectRatio,
                                                          Qt.SmoothTransformation))
        pixmap.setDevicePixelRatio(dpr)
        self._cache[key] = pixmap
        while len(self._cache) > 12:
            self._cache.popitem(last=False)
        return pixmap

    def close(self):
        if self._doc is not None:
            self._doc.close()
            self._doc = None


class PixmapBox(QWidget):
    """Draws a pixmap scaled to fit, on black."""

    def __init__(self, placeholder: str = ""):
        super().__init__()
        self.pixmap: QPixmap | None = None
        self.placeholder = placeholder
        self.setMinimumSize(160, 90)

    def set_pixmap(self, pixmap: QPixmap | None, placeholder: str = ""):
        self.pixmap = pixmap
        self.placeholder = placeholder
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#000"))
        if self.pixmap is not None and not self.pixmap.isNull():
            size = self.pixmap.deviceIndependentSize().scaled(self.size().toSizeF(), Qt.KeepAspectRatio)
            x = (self.width() - size.width()) / 2
            y = (self.height() - size.height()) / 2
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            painter.drawPixmap(QRectF(x, y, size.width(), size.height()), self.pixmap, QRectF(self.pixmap.rect()))
        elif self.placeholder:
            painter.setPen(QColor("#888"))
            painter.drawText(self.rect(), Qt.AlignCenter | Qt.TextWordWrap, self.placeholder)


# --- audience (beamer) -----------------------------------------------------------

class MessagePage(QWidget):
    def __init__(self):
        super().__init__()
        self.kicker, self.title, self.meta, self.error, self.hint = (QLabel() for _ in range(5))
        layout = QVBoxLayout(self)
        layout.addStretch(3)
        for label in (self.kicker, self.title, self.meta):
            label.setAlignment(Qt.AlignCenter)
            label.setWordWrap(True)
            layout.addWidget(label)
        layout.addSpacing(30)
        self.error.setAlignment(Qt.AlignCenter)
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        layout.addStretch(4)
        self.hint.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.hint)
        layout.addSpacing(30)

    def resizeEvent(self, event):
        h = max(self.height(), 300)
        self.kicker.setStyleSheet(f"color:{ACCENT}; font-size:{int(h * 0.035)}px; font-weight:600; letter-spacing:4px;")
        self.title.setStyleSheet(f"color:white; font-size:{int(h * 0.09)}px; font-weight:700;")
        self.meta.setStyleSheet(f"color:#9a9a9a; font-size:{int(h * 0.03)}px;")
        self.error.setStyleSheet(f"color:#ff6b6b; font-size:{int(h * 0.028)}px;")
        self.hint.setStyleSheet(f"color:#555; font-size:{int(h * 0.022)}px;")
        super().resizeEvent(event)

    def set(self, kicker: str, title: str, meta: str = "", hint: str = "", error: str = ""):
        self.kicker.setText(kicker.upper())
        self.title.setText(title)
        self.meta.setText(meta)
        self.error.setText(error)
        self.error.setVisible(bool(error))
        self.hint.setText(hint)


class StageLayer:
    """One layer of a slide on the stage (see layers.py), or only a video's place in the stack (item = None)."""

    def __init__(self, spec: dict, root, depth: float):
        self.spec, self.depth, self.state = spec, depth, dict(timeline.REST)
        self.outer = QGraphicsRectItem(root)  # Nothing shows outside the slide.
        self.outer.setPen(Qt.NoPen)
        self.outer.setFlag(QGraphicsItem.ItemClipsChildrenToShape)
        self.outer.setZValue(depth)
        self.window = QGraphicsRectItem(self.outer)  # What a wipe leaves visible
        self.window.setPen(Qt.NoPen)
        self.window.setFlag(QGraphicsItem.ItemClipsChildrenToShape)
        self.item = QGraphicsPixmapItem(self.window)
        self.item.setTransformationMode(Qt.SmoothTransformation)


class StageView(QGraphicsView):
    """A slide picture with live video items and animated GIFs placed where they sit on the slide.

    A slide with builds, or with something lying over a video, is a stack of layers instead of one picture.
    Everything hangs under one root item, whose transform is the keystone correction."""

    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setBackgroundBrush(QColor("black"))
        self.setRenderHint(QPainter.SmoothPixmapTransform)
        self.setFocusPolicy(Qt.NoFocus)
        self.root = QGraphicsRectItem()
        self.root.setFlag(QGraphicsItem.ItemHasNoContents)
        self.scene().addItem(self.root)
        self.corners = keystone.STRAIGHT
        self.layers: list[StageLayer] = []
        self.layered = None         # the prepared Slide the layers belong to
        self.layer_of: dict = {}    # id(video/GIF item) -> its StageLayer
        self.changing: effects.TransitionItem | None = None
        self.change: QVariantAnimation | None = None
        self.pix_item = QGraphicsPixmapItem(self.root)
        self.pix_item.setTransformationMode(Qt.SmoothTransformation)
        self.aspect = 16 / 9
        self.videos: list[tuple[object, tuple[float, float, float, float]]] = []
        self.gifs: list[tuple[object, QMovie, tuple[float, float, float, float]]] = []
        self.on_resize = None
        self.on_video_click = None  # callback(video_item) -> True when that click was used
        self.full_video = None      # a video playing full screen (PowerPoint's Play Full Screen)
        self.kept: list = []        # hidden pictures of videos whose sound plays across slides
        self.frames: dict = {}      # id(picture item) -> (slide clip, frame, Look)
        self.backdrop = QGraphicsRectItem(self.root)
        self.backdrop.setPen(Qt.NoPen)
        self.backdrop.setBrush(QColor("black"))
        self.backdrop.setZValue(FRONT - 1)
        self.backdrop.hide()

    def slide_rect(self) -> QRectF:
        w, h = self.viewport().width(), self.viewport().height()
        if w / max(h, 1) > self.aspect:
            sw, sh = h * self.aspect, h
        else:
            sw, sh = w, w / self.aspect
        return QRectF((w - sw) / 2, (h - sh) / 2, sw, sh)

    def set_slide(self, pixmap: QPixmap | None, aspect: float):
        self.aspect = aspect
        self.pix_item.setPixmap(pixmap or QPixmap())
        self._layout()

    def set_layers(self, slide, pixmaps: list):
        """slide: the prepared Slide with its layers, None = this slide is one picture."""
        if slide is None or slide is not self.layered:
            for layer in self.layers:
                self.scene().removeItem(layer.outer)
            self.layers.clear()
            self.layer_of.clear()
            self.layered = slide
            for n, spec in enumerate(slide.layers if slide is not None else ()):
                self.layers.append(StageLayer(spec, self.root, 2 * n + 1))
        for layer, pixmap in zip(self.layers, pixmaps):
            layer.item.setPixmap(pixmap or QPixmap())
        self._layout()

    def set_states(self, states: list[dict]):
        """Where the builds are now (effects.layer_states)."""
        changed = [layer for layer, state in zip(self.layers, states) if layer.state != state]
        for layer, state in zip(self.layers, states):
            layer.state = state
        if changed:
            r = self.slide_rect()
            for layer in changed:
                self._place_layer(layer, r)
            for item, rect in self.videos:
                if self.layer_of.get(id(item)) in changed:
                    self._place(item, rect, r, full_screen=item is self.full_video)
            for item, _, rect in self.gifs:
                if self.layer_of.get(id(item)) in changed and not item.pixmap().isNull():
                    self._place(item, rect, r)

    def _place_layer(self, layer: StageLayer, r: QRectF):
        state, pixmap = layer.state, layer.item.pixmap()
        shown = bool(state["show"]) and not pixmap.isNull()
        layer.outer.setVisible(shown)
        if not shown:
            return
        layer.outer.setRect(r)
        rect = effects.layer_rect(layer.spec, r)
        layer.window.setTransform(effects.layer_transform(layer.spec, state, r))
        layer.window.setRect(effects.cut_rect(rect, state["cut"]))
        layer.window.setOpacity(max(0.0, min(1.0, state["opacity"])))
        layer.item.setTransform(QTransform(rect.width() / max(1, pixmap.width()), 0, 0,
                                           rect.height() / max(1, pixmap.height()), rect.x(), rect.y()))

    def set_keystone(self, corners):
        self.corners = corners
        self._layout()

    def snapshot(self) -> QPixmap:
        """What the stage shows now, without the keystone correction."""
        ratio = self.devicePixelRatioF()
        size = self.viewport().size()
        picture = QPixmap(max(1, round(size.width() * ratio)), max(1, round(size.height() * ratio)))
        picture.fill(Qt.black)
        painter = QPainter(picture)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        correction = self.root.transform()
        self.root.setTransform(QTransform())
        self.scene().render(painter, QRectF(picture.rect()), QRectF(0, 0, size.width(), size.height()),
                            Qt.IgnoreAspectRatio)
        self.root.setTransform(correction)
        painter.end()
        return picture

    def start_transition(self, old: QPixmap, old_rect: QRectF, how: dict):
        """The new slide is on the stage already; it comes in from the old picture (and where that slide was)."""
        self.finish_transition()
        area, new = self.slide_rect(), self.snapshot()
        if old_rect == area:  # The same shape: only the slides move, not the black bars beside them.
            ratio = self.devicePixelRatioF()
            part = QRectF(area.x() * ratio, area.y() * ratio, area.width() * ratio, area.height() * ratio).toRect()
            old, new = old.copy(part), new.copy(part)
        else:
            area = QRectF(0, 0, self.viewport().width(), self.viewport().height())
        self.changing = effects.TransitionItem(old, new, area, how)
        self.changing.setZValue(FRONT * 2)
        self.changing.setParentItem(self.root)
        self.change = QVariantAnimation(self)
        self.change.setStartValue(0.0)
        self.change.setEndValue(1.0)
        self.change.setDuration(int(how["dur"] * 1000))
        self.change.valueChanged.connect(lambda value: self.changing and self.changing.set_progress(value))
        self.change.finished.connect(self.finish_transition)
        self.change.start()

    def finish_transition(self):
        change, self.change = self.change, None
        if change is not None:
            change.stop()
            change.deleteLater()
        item, self.changing = self.changing, None
        if item is not None:
            self.scene().removeItem(item)

    def add_video(self, rect: tuple[float, float, float, float], look: Look | None = None,
                  layer: StageLayer | None = None):
        """look: PowerPoint's crop/rotate/flip, and the picture stretched to its frame as PowerPoint does.
        None: a video file of its own, shown whole in its own proportions.
        layer: its place in the stack, on a slide with layers."""
        from PySide6.QtMultimediaWidgets import QGraphicsVideoItem

        item = free_from_python(QGraphicsVideoItem())
        item.setAspectRatioMode(Qt.IgnoreAspectRatio if look is not None else Qt.KeepAspectRatio)
        self._frame(item, look, layer)
        self.videos.append((item, rect))
        self._layout()
        return item

    def add_gif(self, path: Path, rect: tuple[float, float, float, float], look: Look | None = None,
                layer: StageLayer | None = None):
        movie = QMovie(str(path), parent=self)
        movie.setCacheMode(QMovie.CacheAll)
        item = QGraphicsPixmapItem()
        item.setTransformationMode(Qt.SmoothTransformation)
        self._frame(item, look or Look(), layer)
        movie.frameChanged.connect(lambda _n, item=item, movie=movie: (item.setPixmap(movie.currentPixmap()),
                                                                       self._layout()))
        self.gifs.append((item, movie, rect))
        movie.start()  # QMovie loops the way the GIF says (usually forever), like PowerPoint.
        return movie

    def _frame(self, item, look: Look | None, layer: StageLayer | None = None):
        """item sits in a frame (its place on the slide: shows only the cropped part, rotated and flipped)
        inside a clip to the slide (PowerPoint shows nothing that hangs over the slide's edge)."""
        outer = QGraphicsRectItem(self.root)
        outer.setPen(Qt.NoPen)
        outer.setFlag(QGraphicsItem.ItemClipsChildrenToShape)
        frame = QGraphicsRectItem(outer)
        frame.setPen(Qt.NoPen)
        frame.setFlag(QGraphicsItem.ItemClipsChildrenToShape)
        item.setParentItem(frame)
        self.frames[id(item)] = (outer, frame, look)
        if layer is not None:
            self.layer_of[id(item)] = layer
        outer.setZValue(self._depth(item))

    def _depth(self, item) -> float:
        """Just above its own still picture, below everything that lies over it on the slide."""
        layer = self.layer_of.get(id(item))
        return layer.depth + 1 if layer is not None else 0.5

    def _remove(self, item):
        outer, _frame, _look = self.frames.pop(id(item), (None, None, None))
        self.layer_of.pop(id(item), None)
        # The picture leaves its frame first: deleting the frame must not delete a video item the player
        # still points at (it is deleted on its own, with deleteLater, once the player is done).
        item.setParentItem(None)
        if item.scene() is self.scene():
            self.scene().removeItem(item)
        if outer is not None:
            self.scene().removeItem(outer)

    def visible_rect(self, item) -> QRectF:
        """Where the picture shows on the beamer (cropped, inside the slide)."""
        outer, frame, _look = self.frames[id(item)]
        return frame.mapRectToItem(self.root, frame.rect()).intersected(outer.mapRectToItem(self.root, outer.rect()))

    def set_full_screen(self, item):
        """item = None: back to the slide."""
        if self.full_video is not None and id(self.full_video) in self.frames:
            self.frames[id(self.full_video)][0].setZValue(self._depth(self.full_video))
        self.full_video = item
        if item is not None:
            self.frames[id(item)][0].setZValue(FRONT)
        self.backdrop.setVisible(item is not None)
        self._layout()

    def mousePressEvent(self, event):
        # 'When Clicked On' videos start by clicking them; any other click means Next/Back.
        if event.button() == Qt.LeftButton and self.on_video_click:
            place = self.root.mapFromScene(self.mapToScene(event.position().toPoint()))
            for item in [self.full_video] if self.full_video is not None else [i for i, _ in reversed(self.videos)]:
                layer = self.layer_of.get(id(item))
                if layer is not None and not layer.state["show"]:
                    continue  # Its build hasn't brought it in yet.
                # A hidden video still has its poster frame in the slide picture, at the same place.
                if self.visible_rect(item).contains(place):
                    if self.on_video_click(item):
                        event.accept()
                        return
        event.ignore()  # On to the window: Next / Back

    def keep_video(self, item):
        """A video playing across slides: its sound goes on, its picture stays hidden until it closes.
        (Detaching the picture with setVideoOutput(None) instead locks up Qt's FFmpeg backend on macOS.)"""
        self.videos = [(i, r) for i, r in self.videos if i is not item]
        if self.full_video is item:
            self.set_full_screen(None)
        item.setVisible(False)
        self.kept.append(item)

    def forget_video(self, item):
        if item in self.kept:
            self.kept.remove(item)
            self._remove(item)
            item.deleteLater()

    def clear_videos(self):
        self.set_full_screen(None)
        for item, _ in self.videos:
            self._remove(item)
            item.deleteLater()
        self.videos.clear()
        for item, movie, _ in self.gifs:
            movie.stop()
            movie.deleteLater()
            self._remove(item)
        self.gifs.clear()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._layout()
        if self.on_resize:
            self.on_resize()

    def event(self, event):
        handled = super().event(event)
        # Moved to a screen with other scaling (a 4K TV at 200%): render the slide sharp again.
        if event.type() == QEvent.DevicePixelRatioChange and self.on_resize:
            self.on_resize()
        return handled

    def _layout(self):
        self.scene().setSceneRect(0, 0, self.viewport().width(), self.viewport().height())
        self.root.setTransform(keystone.transform(self.corners, self.viewport().width(), self.viewport().height()))
        r = self.slide_rect()
        for layer in self.layers:
            self._place_layer(layer, r)
        pixmap = self.pix_item.pixmap()
        if not pixmap.isNull():
            self.pix_item.setPos(r.topLeft())
            self.pix_item.setScale(r.width() / max(1.0, pixmap.deviceIndependentSize().width()))
        self.backdrop.setRect(QRectF(0, 0, self.viewport().width(), self.viewport().height()))
        for item, rect in self.videos:
            self._place(item, rect, r, full_screen=item is self.full_video)
        for item, _, rect in self.gifs:
            if not item.pixmap().isNull():
                self._place(item, rect, r)

    def _place(self, item, rect, slide: QRectF, full_screen: bool = False):
        outer, frame, look = self.frames[id(item)]
        x, y, w, h = rect
        box = QRectF(slide.x() + x * slide.width(), slide.y() + y * slide.height(), w * slide.width(), h * slide.height())
        crop, rotation, flip = (look.crop, look.rotation, look.flip) if look else (None, 0.0, (False, False))
        layer = self.layer_of.get(id(item))
        if layer is not None:  # A video can have a build too: it moves along with its still picture.
            state = layer.state
            outer.setVisible(bool(state["show"]))
            outer.setOpacity(max(0.0, min(1.0, state["opacity"])))
            if not full_screen:
                centre = effects.layer_transform(layer.spec, state, slide).map(box.center())
                bw, bh = box.width() * state["sx"], box.height() * state["sy"]
                box = QRectF(centre.x() - bw / 2, centre.y() - bh / 2, bw, bh)
                rotation += state["rot"]
        if full_screen:
            # Play Full Screen: the whole slide, in the proportions the frame had on the slide.
            aspect = box.width() / box.height() if look and box.height() > 0 else slide.width() / max(slide.height(), 1)
            fw, fh = (slide.width(), slide.width() / aspect) if aspect >= slide.width() / max(slide.height(), 1) \
                else (slide.height() * aspect, slide.height())
            box = QRectF(slide.center().x() - fw / 2, slide.center().y() - fh / 2, fw, fh)
            rotation, flip = 0.0, (False, False)
        outer.setRect(slide)
        frame.setPos(box.topLeft())
        frame.setRect(QRectF(0, 0, box.width(), box.height()))
        cx, cy = box.width() / 2, box.height() / 2
        turn = QTransform().translate(cx, cy).rotate(rotation).scale(-1 if flip[0] else 1, -1 if flip[1] else 1)
        frame.setTransform(turn.translate(-cx, -cy))
        # The whole picture, sized so that its cropped part fills the frame (stretched, as PowerPoint does).
        left, top, right, bottom = crop or (0.0, 0.0, 0.0, 0.0)
        full_w = box.width() / max(0.01, 1 - left - right)
        full_h = box.height() / max(0.01, 1 - top - bottom)
        item.setPos(-left * full_w, -top * full_h)
        if isinstance(item, QGraphicsPixmapItem):
            size = item.pixmap().size()
            item.setTransform(QTransform.fromScale(full_w / max(1, size.width()), full_h / max(1, size.height())))
        else:
            item.setSize(QSizeF(full_w, full_h))


class Toast(QLabel):
    """Volume/mute feedback on the beamer, only used when there is no console screen."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setStyleSheet("background:rgba(0,0,0,190); color:white; font-size:26px; padding:14px 26px; border-radius:12px;")
        self.hide()
        self.timer = QTimer(self, singleShot=True, interval=1400)
        self.timer.timeout.connect(self.hide)

    def flash(self, text: str):
        self.setText(text)
        self.adjustSize()
        parent = self.parentWidget()
        self.move((parent.width() - self.width()) // 2, parent.height() - self.height() - 60)
        self.show()
        self.raise_()
        self.timer.start()


class WarpedMessage(QWidget):
    """The 'Up next' screen as the corrected (keystone) picture: a photo of it, drawn through the four corners."""

    def __init__(self, message: MessagePage):
        super().__init__()
        self.message, self.corners, self.picture = message, keystone.STRAIGHT, QPixmap()

    def refresh(self):
        if self.message.size() != self.size():
            self.message.resize(self.size())
        self.picture = self.message.grab()
        self.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.refresh()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("black"))
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.setTransform(keystone.transform(self.corners, self.width(), self.height()), True)
        painter.drawPixmap(0, 0, self.picture)


class AudienceWindow(QWidget):
    def __init__(self, controller: "ShowController"):
        super().__init__(None, Qt.Window if controller.settings.windowed else Qt.Window | Qt.FramelessWindowHint)
        self.controller = controller
        self.setWindowTitle("Showrunner - beamer")
        self.setStyleSheet("background:black;")
        self.stack = QStackedWidget(self)
        self.message = MessagePage()
        self.stage = StageView()
        self.black = QWidget()
        self.warped = WarpedMessage(self.message)
        for page in (self.message, self.stage, self.black, self.warped):
            self.stack.addWidget(page)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.stack)
        self.toast = Toast(self)
        if not controller.settings.windowed:
            self.setCursor(Qt.BlankCursor)

    def show_message(self):
        """The 'Up next' screen (again, after its text changed)."""
        if self.warped.corners == keystone.STRAIGHT:
            self.stack.setCurrentWidget(self.message)
        else:
            self.stack.setCurrentWidget(self.warped)
            self.warped.refresh()

    def set_keystone(self, corners):
        corners = tuple(map(tuple, corners))
        self.stage.set_keystone(corners)
        self.warped.corners = corners
        if self.stack.currentWidget() in (self.message, self.warped):
            self.show_message()

    def mousePressEvent(self, event):
        self.controller.handle_key(Qt.Key_Left if event.button() == Qt.RightButton else Qt.Key_Right)

    def closeEvent(self, event):
        self.controller.stop()
        super().closeEvent(event)


def _about_equal(a, b, slack: int = 2) -> bool:
    """Window vs screen rectangle, allowing for rounding at 125%/150% display scaling."""
    return all(abs(x - y) <= slack for x, y in zip(a.getRect(), b.getRect()))


# --- console (monitor) -------------------------------------------------------------

def _button(text: str, tip: str = "") -> QPushButton:
    button = QPushButton(text)
    button.setFocusPolicy(Qt.NoFocus)  # Keys must always reach the show, never a button.
    button.setToolTip(tip)
    return button


class ConsoleWindow(QWidget):
    def __init__(self, controller: "ShowController", bus: AudioBus):
        super().__init__(None, Qt.Window)
        self.controller = controller
        self.bus = bus
        self.setWindowTitle("Showrunner - console")
        self.setStyleSheet("""
            QWidget { background:#15171a; color:#e8e8e8; font-size:14px; }
            QPushButton { background:#2a2e33; border:1px solid #3a3f45; border-radius:6px; padding:7px 12px; }
            QPushButton:hover { background:#353a40; }
            QPushButton:checked { background:#c0392b; border-color:#e74c3c; color:white; }
            QListWidget, QTextBrowser { background:#1d2024; border:1px solid #2c3035; border-radius:6px; }
            QListWidget::item:selected { background:#3b4048; }
            QComboBox { background:#2a2e33; border:1px solid #3a3f45; border-radius:6px; padding:5px; }
            QSlider::groove:horizontal { height:8px; background:#2c3035; border-radius:4px; }
            QSlider::sub-page:horizontal { background:%s; border-radius:4px; }
            QSlider::handle:horizontal { background:white; width:22px; margin:-8px 0; border-radius:11px; }
            QLabel#dim { color:#8a8f96; }
        """ % ACCENT)

        # Header
        self.now_label = QLabel()
        self.now_label.setStyleSheet("font-size:22px; font-weight:700;")
        self.position_label = QLabel()
        self.position_label.setObjectName("dim")
        self.timer_label = QLabel("00:00")
        self.timer_label.setStyleSheet("font-size:30px; font-weight:700; font-family:monospace;")
        self.clock_label = QLabel()
        self.clock_label.setObjectName("dim")
        header = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.addWidget(self.now_label)
        title_col.addWidget(self.position_label)
        header.addLayout(title_col, 1)
        header.addWidget(self.clock_label)
        header.addSpacing(20)
        header.addWidget(self.timer_label)

        # Slides + notes
        self.current = PixmapBox()
        self.next_box = PixmapBox()
        self.next_caption = QLabel("Next")
        self.next_caption.setObjectName("dim")
        self.notes = QTextBrowser()
        self.notes.setFocusPolicy(Qt.NoFocus)
        self.notes_size = 20
        smaller = _button("A−", "Smaller notes")
        smaller.clicked.connect(lambda: self._notes_font(-2))
        bigger = _button("A+", "Bigger notes")
        bigger.clicked.connect(lambda: self._notes_font(2))
        notes_head = QHBoxLayout()
        notes_label = QLabel("Speaker notes")
        notes_label.setObjectName("dim")
        notes_head.addWidget(notes_label, 1)
        notes_head.addWidget(smaller)
        notes_head.addWidget(bigger)

        self.clips_row = QHBoxLayout()
        self.clips_label = QLabel("")
        self.clips_label.setObjectName("dim")
        clips_wrap = QHBoxLayout()
        clips_wrap.addWidget(self.clips_label)
        clips_wrap.addLayout(self.clips_row, 1)

        left = QVBoxLayout()
        left.addWidget(self.current, 5)
        left.addLayout(clips_wrap)
        left.addLayout(notes_head)
        left.addWidget(self.notes, 3)

        # Sound
        self.volume = QSlider(Qt.Horizontal, minimum=0, maximum=200, value=bus.percent)
        self.volume.setFocusPolicy(Qt.NoFocus)
        self.volume.setPageStep(10)
        self.volume.valueChanged.connect(bus.set_percent)
        self.volume_label = QLabel()
        self.volume_label.setMinimumWidth(64)
        self.volume_label.setStyleSheet("font-size:22px; font-weight:700;")
        self.mute = _button("Mute  (Alt+S)")
        self.mute.setCheckable(True)
        self.mute.clicked.connect(bus.set_muted)
        reset = _button("100%")
        reset.clicked.connect(lambda: bus.set_percent(100))
        test = _button("Test sound")
        test.clicked.connect(bus.play_test_tone)
        self.device = QComboBox()
        self.device.setFocusPolicy(Qt.NoFocus)
        self.device.addItem("System default output", "")
        for device in bus.devices():
            self.device.addItem(device.description(), device.description())
        self.device.setCurrentIndex(max(0, self.device.findData(bus.device_name() if bus.device_name() != "System default" else "")))
        self.device.currentIndexChanged.connect(lambda _: bus.set_device_by_name(self.device.currentData()))
        sound = QGridLayout()
        sound_title = QLabel("Sound - all talks levelled to the same loudness")
        sound_title.setObjectName("dim")
        sound.addWidget(sound_title, 0, 0, 1, 3)
        sound.addWidget(self.volume, 1, 0, 1, 2)
        sound.addWidget(self.volume_label, 1, 2)
        sound.addWidget(self.mute, 2, 0)
        sound.addWidget(reset, 2, 1)
        sound.addWidget(test, 2, 2)
        sound.addWidget(self.device, 3, 0, 1, 3)
        bus.changed.connect(self.sync_sound)
        self.sync_sound()

        # Running order
        self.queue = QListWidget()
        self.queue.setFocusPolicy(Qt.NoFocus)
        self.queue.itemDoubleClicked.connect(lambda item: controller.jump_to(self.queue.row(item)))
        queue_label = QLabel("Running order (double-click to jump)")
        queue_label.setObjectName("dim")

        # Controls
        prev_b = _button("◀  Back")
        prev_b.clicked.connect(controller.previous)
        next_b = _button("Next  ▶")
        next_b.setStyleSheet(f"background:{ACCENT}; color:black; font-weight:700;")
        next_b.clicked.connect(controller.next)
        self.black_b = _button("Black (B)")
        self.black_b.setCheckable(True)
        self.black_b.clicked.connect(controller.toggle_black)
        end_b = _button("End talk (Esc)")
        end_b.clicked.connect(controller.end_talk)
        exit_b = _button("Exit show")
        exit_b.clicked.connect(controller.stop)
        keystone_b = _button("Keystone…", "Straighten the beamer picture by moving its corners")
        keystone_b.clicked.connect(controller.adjust_keystone)
        controls = QGridLayout()
        controls.addWidget(prev_b, 0, 0)
        controls.addWidget(next_b, 0, 1)
        controls.addWidget(self.black_b, 1, 0)
        controls.addWidget(end_b, 1, 1)
        controls.addWidget(keystone_b, 2, 0)
        controls.addWidget(exit_b, 2, 1)

        right = QVBoxLayout()
        right.addWidget(self.next_caption)
        right.addWidget(self.next_box, 2)
        right.addLayout(sound)
        right.addSpacing(8)
        right.addWidget(queue_label)
        right.addWidget(self.queue, 3)
        right.addLayout(controls)
        right_widget = QWidget()
        right_widget.setLayout(right)
        right_widget.setFixedWidth(400)

        body = QHBoxLayout()
        body.addLayout(left, 1)
        body.addWidget(right_widget)
        hint = QLabel("→ / Space / clicker next  ·  ← back  ·  Alt+S mute  ·  Alt+↑ / Alt+↓ volume  ·  B black  ·  Esc end talk")
        hint.setObjectName("dim")
        root = QVBoxLayout(self)
        root.addLayout(header)
        root.addLayout(body, 1)
        root.addWidget(hint)
        self._notes_font(0)
        # Long file names and hints wrap, so the console never gets wider than a small laptop
        # screen (and spills onto the beamer).
        for label in self.findChildren(QLabel):
            if label not in (self.timer_label, self.clock_label, self.volume_label):
                label.setWordWrap(True)
        for label in (self.now_label, self.position_label, hint):
            label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.device.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.device.setMinimumContentsLength(12)

    def _notes_font(self, delta: int):
        self.notes_size = max(12, min(48, self.notes_size + delta))
        self.notes.setStyleSheet(f"font-size:{self.notes_size}px;")

    def sync_sound(self):
        self.volume.blockSignals(True)
        self.volume.setValue(self.bus.percent)
        self.volume.blockSignals(False)
        self.volume_label.setText(f"{self.bus.percent}%")
        self.mute.setChecked(self.bus.muted)
        self.mute.setText("MUTED  (Alt+S)" if self.bus.muted else "Mute  (Alt+S)")

    def set_clips(self, players: list, page: int = 0):
        while self.clips_row.count():
            widget = self.clips_row.takeAt(0).widget()
            if widget:
                widget.deleteLater()
        self.clips_label.setText("Media on this slide:" if players else "")
        for n, player in enumerate(players, 1):
            clip = player.clip
            icon = "🎬" if getattr(clip, "kind", "audio") == "video" else "🔊"
            text, tips = f"{icon} {n} ▶/❚❚", ["Play / pause"]
            if getattr(clip, "volume", 1.0) <= 0:
                text += "  🔇"
                tips.append("muted in the presentation itself, plays without sound")
            start = clip.starts if clip is not None else "next"
            if player.page != page:
                text += "  ↪"
                tips.append(f"still playing from slide {player.page + 1} (Play Across Slides)")
            elif start == "auto":
                tips.append("starts by itself" + (f" after {clip.delay:g} s" if clip.delay else ""))
            else:
                tips.append("starts with → / the clicker (or click it on the beamer)")
            if getattr(clip, "loop", False):
                text += "  🔁"
                tips.append("loops until the slide changes")
            button = _button(text, " - ".join(tips))
            button.clicked.connect(player.toggle)
            self.clips_row.addWidget(button)
        self.clips_row.addStretch(1)

    def closeEvent(self, event):
        self.controller.stop()
        super().closeEvent(event)


# --- media ----------------------------------------------------------------------

class ClipPlayer(QObject):
    """One audio/video clip, with PowerPoint's playback options: volume, trim, fade, loop."""
    ended = Signal()

    def __init__(self, path: Path, bus: AudioBus, video_item=None, parent=None, volume: float = 1.0,
                 clip=None, page: int = 0):
        super().__init__(parent)
        from PySide6.QtMultimedia import QMediaPlayer

        self.clip = clip
        self.page = page                                   # the slide it belongs to
        self.last_page = page + max(1, getattr(clip, "across", 1)) - 1  # Play Across Slides
        self.bus = bus
        self.video_item = video_item
        self.loop = bool(getattr(clip, "loop", False))
        trim = getattr(clip, "trim", None) or [0.0, 0.0]
        self.start_ms = int((trim[0] or 0) * 1000)
        self.cut_end_ms = int((trim[1] or 0) * 1000) if len(trim) > 1 else 0  # Trim: cut off the end
        fade = getattr(clip, "fade", None) or [0.0, 0.0]
        self.fade_in_ms, self.fade_out_ms = int(fade[0] * 1000), int(fade[1] * 1000)
        self.player = free_from_python(QMediaPlayer(self))
        self.output = bus.create_output(self.player, volume)
        self.player.setAudioOutput(self.output)
        if video_item is not None:
            self.player.setVideoOutput(video_item)
        self.player.mediaStatusChanged.connect(self._status)
        self.player.positionChanged.connect(self._position)
        media_call(self.player, "setSource", QUrl.fromLocalFile(str(path)))
        self.started = False
        self._ended = False
        self._closed = False
        self.kept_item = None
        if self.fade_in_ms:
            self._set_fade(0.0)

    def play(self):
        if self._closed:
            return  # A delayed start that fires after the slide was left.
        if self._ended or self.player.position() < self.start_ms:
            media_call(self.player, "setPosition", self.start_ms)
            self._ended = False
        self.started = True
        media_call(self.player, "play")

    def toggle(self):
        from PySide6.QtMultimedia import QMediaPlayer

        if self.player.playbackState() == QMediaPlayer.PlayingState:
            media_call(self.player, "pause")
        else:
            self.play()

    def command(self, name: str):
        """From a build: "play", "pause", "stop" or "toggle"."""
        if self._closed:
            return
        if name == "play":
            self.play()
        elif name == "toggle":
            self.toggle()
        else:
            media_call(self.player, "pause")
            if name == "stop":
                media_call(self.player, "setPosition", self.start_ms)

    def restart(self):
        media_call(self.player, "setPosition", self.start_ms)
        self._ended = False
        self.play()

    def is_playing(self) -> bool:
        from PySide6.QtMultimedia import QMediaPlayer

        return self.player.playbackState() == QMediaPlayer.PlayingState

    def _end_ms(self) -> int:
        duration = self.player.duration()
        if duration <= 0:
            return 0
        return duration - max(END_MARGIN_MS, self.cut_end_ms)

    def _position(self, position: int):
        if self._closed:
            return
        if self.start_ms and position < self.start_ms - 150 and self.started and not self._ended:
            media_call(self.player, "setPosition", self.start_ms)  # Trimmed start (asked before it had loaded)
            return
        # Pause just before the end: Qt 6.12's FFmpeg backend can lock up the whole app when a
        # stream plays into end-of-media. Losing the last fraction of a second is inaudible.
        end = self._end_ms()
        if self.fade_in_ms or self.fade_out_ms:
            factor = 1.0
            if self.fade_in_ms:
                factor = min(factor, max(0, position - self.start_ms) / self.fade_in_ms)
            if self.fade_out_ms and end > 0:
                factor = min(factor, max(0, end - position) / self.fade_out_ms)
            self._set_fade(factor)
        if not self._ended and end > 0 and position >= end:
            if self.loop:
                media_call(self.player, "setPosition", self.start_ms)  # Loop until Stopped
                return
            self._ended = True
            media_call(self.player, "pause")
            self.ended.emit()

    def _set_fade(self, factor: float):
        self.bus.set_fade(self.output, factor)
        if self.video_item is not None:
            self.video_item.setOpacity(max(0.0, min(1.0, factor)))

    def _status(self, status):
        from PySide6.QtMultimedia import QMediaPlayer

        if self._closed:
            return
        if status == QMediaPlayer.LoadedMedia and self.start_ms and self.player.position() < self.start_ms:
            media_call(self.player, "setPosition", self.start_ms)  # Trim: ready at the right frame
        if status == QMediaPlayer.EndOfMedia and not self._ended:
            if self.loop:
                media_call(self.player, "setPosition", self.start_ms)
                media_call(self.player, "play")
                return
            self._ended = True
            self.ended.emit()

    def detach_video(self):
        """The slide changed but the sound goes on: the picture item is kept (hidden) by the stage.
        Never setVideoOutput(None) on a live player: that locks up Qt's FFmpeg backend on macOS."""
        if self.video_item is not None:
            self.kept_item, self.video_item = self.video_item, None

    def close(self):
        self._closed = True
        media_call(self.player, "stop")
        media_call(self.player, "setSource", QUrl())
        self.deleteLater()  # Runs after the two calls above (posted events keep their order).


# --- controller -------------------------------------------------------------------

class ShowController(QObject):
    finished = Signal(int)  # index of the presentation we stopped at

    def __init__(self, items: list[Presentation], prepared: dict[str, Prepared], bus: AudioBus,
                 settings: ShowSettings, parent=None, request_prepare=None):
        super().__init__(parent)
        qt_gc.collect_on_main_thread()
        self.items = items
        self.prepared = prepared  # Shared with the set-up window, which fills in finished preparations.
        self.request_prepare = request_prepare
        self.waiting_for: str | None = None
        self.wait_timer = QTimer(self, interval=250)
        self.wait_timer.timeout.connect(self._check_waiting)
        self.bus = bus
        self.settings = settings
        self.mode = Mode.IDLE
        self.index = 0
        self.page = 0
        self.error = ""
        self.source: SlideSource | None = None
        self.players: list[ClipPlayer] = []
        self.pending_clicks: list[ClipPlayer] = []
        # Transitions > Advance Slide After (and recorded narrations): the slide moves on by itself.
        self.advance_timer = QTimer(self, singleShot=True)
        self.advance_timer.timeout.connect(self._advance_by_itself)
        # Builds: how many of the slide's steps have started, and when: [start time, it is over]
        self.steps_done = 0
        self.step_clock: list[list] = []
        self.clip_players: dict[int, ClipPlayer] = {}  # place in slide.clips -> its player
        self.build_timer = QTimer(self, interval=16)
        self.build_timer.timeout.connect(self._animate)
        self.come_in_timer = QTimer(self, singleShot=True)  # Builds that start by themselves wait for the transition.
        self.come_in_timer.timeout.connect(self._run_auto_steps)
        self.talk_started = 0.0
        self.awake: system.KeepAwake | None = None

        self.audience = AudienceWindow(self)
        self.audience.stage.on_resize = self._refresh_audience_slide
        self.audience.stage.on_video_click = self._video_clicked
        audience, console = settings.audience_screen, settings.console_screen
        same_screen = (audience is console or audience is None or console is None
                       or audience.geometry() == console.geometry())  # a mirrored pair counts as one
        self.console = ConsoleWindow(self, bus) if (settings.windowed or not same_screen) else None
        self.bus.changed.connect(self._sound_feedback)

        self.ticker = QTimer(self, interval=500)
        self.ticker.timeout.connect(self._tick)
        self.countdown = 0
        self.countdown_timer = QTimer(self, interval=1000)
        self.countdown_timer.timeout.connect(self._countdown_tick)
        # The beamer the teacher picked, by name: after a cable wobble it comes back as a new QScreen.
        # Started on one screen (still mirrored)? Then the screen that appears next is the beamer.
        self.beamer_name = settings.audience_screen.name() if not same_screen and settings.audience_screen else ""
        self.screens_timer = QTimer(self, singleShot=True, interval=800)
        self.screens_timer.timeout.connect(self._replace_windows)
        self.watched_screens: list[QScreen] = []

    # --- lifecycle ---------------------------------------------------------

    def start(self, index: int = 0):
        self.index = max(0, min(index, len(self.items) - 1))
        self._place(self.audience, self.settings.audience_screen, fullscreen=not self.settings.windowed)
        if self.console:
            self._place(self.console, self.settings.console_screen, fullscreen=False)
        app = QApplication.instance()
        app.installEventFilter(self)
        app.screenAdded.connect(self._screen_added)
        app.screenRemoved.connect(self._screens_changed)
        app.primaryScreenChanged.connect(self._screens_changed)
        for screen in app.screens():
            self._screen_added(screen, rearrange=False)
        self.awake = system.KeepAwake()
        self.ticker.start()
        self.show_up_next()

    def _place(self, window: QWidget, screen: QScreen | None, fullscreen: bool, attempt: int = 0):
        if screen not in QGuiApplication.screens():
            screen = QGuiApplication.primaryScreen()
        if window is self.audience:
            window.set_keystone(keystone.load(screen.name()))  # Set for that beamer; any other one is straight.
        if window.isFullScreen() or window.isMaximized():
            window.showNormal()  # Leave the old screen first, or the OS keeps it there.
        window.setScreen(screen)
        if fullscreen:
            window.setGeometry(screen.geometry())
            if system.IS_MAC:
                window.show()  # Kiosk mode hides the Dock/menu bar; real full screen would open a new Space.
            else:
                window.showFullScreen()  # Taskbars and panels step aside for a real full-screen window.
        elif window is self.audience:
            geo = screen.availableGeometry()
            window.resize(min(960, geo.width() - 80), min(540, geo.height() - 80))
            window.move(geo.x() + 40, geo.y() + 40)
            window.show()
        else:
            window.setGeometry(screen.availableGeometry())
            window.showMaximized()
        window.raise_()
        window.activateWindow()
        window.placed = (screen, fullscreen)
        if attempt < 3:  # Moving between screens with different scaling can need a second go.
            QTimer.singleShot(400, lambda: self._check_place(window, attempt + 1))

    def adjust_keystone(self):
        """During the show: the live picture itself follows the corners."""
        screen = self.audience.placed[0]
        dialog = keystone.KeystoneDialog(screen, self.audience.stage.corners, self.console)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.moved.connect(lambda corners, _active: self.audience.set_keystone(corners))
        dialog.accepted.connect(lambda: keystone.save(screen.name(), dialog.corners))
        dialog.rejected.connect(lambda: self.audience.set_keystone(dialog.before))
        dialog.setModal(True)
        dialog.open()

    def _check_place(self, window: QWidget, attempt: int):
        if self.mode is Mode.IDLE or window not in (self.audience, self.console):
            return
        screen, fullscreen = window.placed
        if screen not in QGuiApplication.screens():
            return  # The screens changed again; _replace_windows deals with it.
        # Not window.screen(): in PySide that ties the screen's Python object to the window's life.
        wrong_screen = not screen.geometry().contains(window.geometry().center())
        wrong_size = fullscreen and not _about_equal(window.geometry(), screen.geometry())
        if wrong_screen or wrong_size:
            self._place(window, screen, fullscreen, attempt)

    def _screen_added(self, screen: QScreen, rearrange: bool = True):
        # Switching duplicate -> extend, or a new resolution, changes a screen without adding one.
        screen.geometryChanged.connect(self._screens_changed)
        self.watched_screens.append(screen)
        if rearrange and not self.beamer_name:
            self.beamer_name = screen.name()
        if rearrange:
            self._screens_changed()

    def _screens_changed(self, *_):
        self.screens_timer.start()  # Let the OS finish rearranging first.

    def _replace_windows(self):
        """Beamer plugged in, unplugged, extended or changed resolution mid-show: console on the
        laptop, slides full screen on the other screen, and never a full-screen slide over the console."""
        if self.mode is Mode.IDLE or self.settings.windowed:
            return
        screens = QGuiApplication.screens()
        console_screen = self.settings.console_screen
        if console_screen not in screens:
            from .screens import is_builtin

            console_screen = next((s for s in screens if is_builtin(s)), QGuiApplication.primaryScreen())
            self.settings.console_screen = console_screen
        others = [s for s in screens if s.geometry() != console_screen.geometry()]  # not a mirror of it
        if others:
            target = (self.settings.audience_screen if self.settings.audience_screen in others
                      else next((s for s in others if s.name() == self.beamer_name), others[0]))
            self.settings.audience_screen = target
            if self.console is None:  # Started on one screen, now there are two: add the console.
                self.console = ConsoleWindow(self, self.bus)
                self.console.black_b.setChecked(self.audience.stack.currentWidget() is self.audience.black)
            self._place(self.audience, target, fullscreen=True)
        elif self.console is not None:
            # Only the laptop is left: don't cover the console with a full-screen slide.
            self._place(self.audience, console_screen, fullscreen=False)
        else:
            self._place(self.audience, console_screen, fullscreen=True)
        if self.console is not None:
            self._place(self.console, console_screen, fullscreen=False)
            self._update_console()
            self._tick()
        self._refresh_audience_slide()

    def stop(self):
        if self.mode is Mode.IDLE:
            return
        self.mode = Mode.IDLE
        app = QApplication.instance()
        app.removeEventFilter(self)
        app.screenAdded.disconnect(self._screen_added)
        app.screenRemoved.disconnect(self._screens_changed)
        app.primaryScreenChanged.disconnect(self._screens_changed)
        for screen in self.watched_screens:
            try:
                screen.geometryChanged.disconnect(self._screens_changed)
            except (RuntimeError, TypeError):
                pass  # That screen is gone already.
        self.watched_screens.clear()
        self.screens_timer.stop()
        self.wait_timer.stop()
        self.ticker.stop()
        self.countdown_timer.stop()
        self.advance_timer.stop()
        self._close_talk()
        system.set_kiosk(False)
        if self.awake:
            self.awake.release()
        self.bus.changed.disconnect(self._sound_feedback)
        for window in (self.audience, self.console):
            if window is not None:
                window.hide()
                window.deleteLater()
        self.finished.emit(min(self.index, len(self.items) - 1))

    # --- the running order ------------------------------------------------

    def show_up_next(self):
        self._close_talk()
        self.mode = Mode.END if self.index >= len(self.items) else Mode.UP_NEXT
        msg = self.audience.message
        if self.mode is Mode.END:
            msg.set("That's a wrap", f"All {len(self.items)} presentations done", hint="← back to the last one")
        else:
            item = self.items[self.index]
            msg.set("Up first" if self.index == 0 else "Up next", item.name,
                    f"{self.index + 1} of {len(self.items)}",
                    "→ to start" if not self.error else "→ try again  ·  S skip",
                    f"Couldn't play this: {self.error}" if self.error else "")
        self.audience.show_message()
        if not self.settings.windowed:
            system.set_kiosk(True)
        self._update_console()

    def start_talk(self):
        self.countdown_timer.stop()
        item = self.items[self.index]
        key = str(item.path)
        prepared = self.prepared.get(key)
        if prepared is None or prepared.error or not is_current(item, prepared):
            if self.request_prepare is not None:
                # Prepared in the background (front of the line); the show stays responsive meanwhile.
                self.waiting_for = key
                self.request_prepare(item)
                self.audience.message.set("One moment", item.name, "Preparing…", "S skip")
                self.audience.show_message()
                self.wait_timer.start()
                self._update_console()
                return
            prepared = prepare(item, self.settings.cache_root)
            self.prepared[key] = prepared
        self._begin_talk(item, prepared)

    def _check_waiting(self):
        if self.mode is not Mode.UP_NEXT or self.index >= len(self.items) \
                or str(self.items[self.index].path) != self.waiting_for:
            self.wait_timer.stop()  # Skipped or ended meanwhile.
            self.waiting_for = None
            return
        item = self.items[self.index]
        prepared = self.prepared.get(self.waiting_for)
        if prepared is None or not (prepared.error or is_current(item, prepared)):
            return
        self.wait_timer.stop()
        self.waiting_for = None
        self._begin_talk(item, prepared)

    def _begin_talk(self, item: Presentation, prepared: Prepared):
        if prepared.error:
            self.error = prepared.error
            self.show_up_next()
            return
        self.error = ""
        self.source = SlideSource(item, prepared)
        self.mode = Mode.TALK
        self.talk_started = time.monotonic()

        if prepared.kind == "web":
            self.audience.message.set("In the browser", item.name, prepared.url or "",
                                      "When finished, come back and press →")
            self.audience.show_message()
            system.set_kiosk(False)
            QDesktopServices.openUrl(QUrl(prepared.url))
            self._update_console()
        elif prepared.kind == "video":
            self.page = 0
            self.audience.stage.set_slide(None, 16 / 9)
            self.audience.stack.setCurrentWidget(self.audience.stage)
            video_item = self.audience.stage.add_video((0, 0, 1, 1))
            player = ClipPlayer(prepared.path(prepared.video, item.path), self.bus, video_item, self)
            player.ended.connect(lambda: QTimer.singleShot(0, self.end_talk))
            self.players = [player]
            player.play()
            self._update_console()
        else:
            self.audience.stack.setCurrentWidget(self.audience.stage)
            self._enter_slide(0, come_in=True)

    def end_talk(self):
        if self.mode is not Mode.TALK:
            return
        self._close_talk()
        self.index += 1
        self.show_up_next()
        if self.settings.auto_start > 0 and self.mode is Mode.UP_NEXT:
            self.countdown = self.settings.auto_start
            self.countdown_timer.start()
            self._countdown_text()

    def jump_to(self, index: int):
        self._close_talk()
        self.error = ""
        self.index = index
        self.show_up_next()

    def _close_talk(self):
        self._stop_clips()
        self.audience.stage.finish_transition()
        self.audience.stage.set_layers(None, [])
        self.audience.stage.set_slide(None, 16 / 9)
        if self.source is not None:
            self.source.close()
            self.source = None
        if self.audience.stack.currentWidget() is self.audience.black and self.console:
            self.console.black_b.setChecked(False)

    # --- slides --------------------------------------------------------------

    def _enter_slide(self, page: int, come_in: bool = False, steps_done: int = 0):
        """come_in: with the slide's transition. steps_done: so many of its builds have been shown already."""
        stage = self.audience.stage
        stage.finish_transition()
        self.build_timer.stop()
        self.come_in_timer.stop()
        slide = self.source.slide(page)
        how = slide.transition if slide is not None and come_in else None
        if self.audience.stack.currentWidget() is not stage or not stage.isVisible():
            how = None
        before, before_rect = (stage.snapshot(), stage.slide_rect()) if how else (None, None)
        # Play Across Slides: clips that already play and still cover this slide keep going.
        keep = [p for p in self.players if p.started and p.page < page <= p.last_page]
        self._stop_clips(keep)
        self.page = page
        prepared = self.source.prepared
        if prepared.kind == "image" and is_animated(prepared.path(prepared.image, self.source.item.path)):
            self.audience.stage.set_slide(None, self.source.aspect)  # The GIF itself, not its first frame.
            self.audience.stage.add_gif(prepared.path(prepared.image, self.source.item.path), (0, 0, 1, 1))
        self.steps_done = steps_done
        self.step_clock = [[-math.inf, True] for _ in range(steps_done)]
        self.clip_players = {}
        self._refresh_audience_slide()
        clips = slide.clips if slide else []
        steps = slide.steps if slide else []
        in_steps = {clip for step in steps for clip, command, _at in step["media"] if command == "play"}
        wait = how["dur"] if how else 0.0
        for n, clip in enumerate(clips):
            layer = next((l for l in stage.layers if l.spec["clip"] == n), None)
            if clip.kind == "gif":
                stage.add_gif(prepared.path(clip.file, self.source.item.path),
                              tuple(clip.rect or (0, 0, 1, 1)), Look.of(clip), layer)
                continue
            video_item = (stage.add_video(tuple(clip.rect or (0, 0, 1, 1)), Look.of(clip), layer)
                          if clip.kind == "video" else None)
            player = ClipPlayer(prepared.path(clip.file, self.source.item.path), self.bus, video_item, self,
                                volume=clip.volume, clip=clip, page=page)
            player.player.playbackStateChanged.connect(lambda _s, p=player: self._clip_state(p))
            self.players.append(player)
            self.clip_players[n] = player
            self._clip_state(player)
            start = clip.starts
            if n in in_steps and steps_done < len(steps):
                continue  # Its turn comes between the builds.
            if start == "auto":
                if clip.delay + wait > 0:
                    QTimer.singleShot(int((clip.delay + wait) * 1000), player, player.play)
                else:
                    player.play()
            else:
                # 'On Click' and 'When Clicked On' alike: → starts them one by one, sound or no sound.
                # The presenter holds a clicker, not a mouse on the beamer (clicking the video works too).
                self.pending_clicks.append(player)
        self.pending_clicks.sort(key=lambda p: (p.clip.starts != "next", p.clip.order))
        self.advance_timer.stop()
        if slide is not None and slide.advance_after is not None:
            self.advance_timer.start(int((max(0.0, slide.advance_after) + wait) * 1000))
        if how:
            stage.start_transition(before, before_rect, how)
            self.come_in_timer.start(int(wait * 1000))
        elif not steps_done:
            self._run_auto_steps()
        self._update_console()
        ratio = stage.devicePixelRatioF()
        self.source.load_ahead(page + 1, (round(stage.slide_rect().width() * ratio), CONSOLE_WIDTH))

    # --- builds ----------------------------------------------------------------

    def _steps(self) -> list[dict]:
        slide = self.source.slide(self.page) if self.source is not None else None
        return slide.steps if slide is not None else []

    def _run_auto_steps(self):
        """Builds that start by themselves, before the first click."""
        if self.mode is not Mode.TALK:
            return
        steps, ran = self._steps(), False
        while self.steps_done < len(steps) and steps[self.steps_done]["auto"]:
            self._run_step()
            ran = True
        if ran:
            self._update_console()

    def _run_step(self):
        """The next build (and the clips that belong to it). One that is still moving jumps to its end."""
        step = self._steps()[self.steps_done]
        if not step["auto"]:
            for clock in self.step_clock:
                clock[1] = True
        self.steps_done += 1
        self.step_clock.append([time.monotonic(), False])
        for clip, command, at in step["media"]:
            player = self.clip_players.get(clip)
            if player is not None:
                QTimer.singleShot(int(at * 1000), player, lambda p=player, c=command: p.command(c))
        self._animate()
        self.build_timer.start()

    def _animate(self):
        slide = self.source.slide(self.page) if self.source is not None else None
        if self.mode is not Mode.TALK or slide is None or not slide.layers:
            self.build_timer.stop()
            return
        now, moving = time.monotonic(), False
        for step, clock in zip(slide.steps, self.step_clock):
            clock[1] = clock[1] or now - clock[0] >= step["len"]
            moving = moving or not clock[1] or (not math.isinf(clock[0]) and any(
                track["rep"] == timeline.FOREVER for _, tracks in step["tracks"] for track in tracks))
        self.audience.stage.set_states(effects.layer_states(slide, [(now - at, over) for at, over in self.step_clock]))
        if not moving:
            self.build_timer.stop()

    def _clip_state(self, player: ClipPlayer):
        """Hide While Not Playing / Play Full Screen follow the clip's playing state."""
        if player.video_item is None or player.clip is None:
            return
        playing = player.is_playing()
        if player.clip.hide_when_stopped or player.clip.fullscreen:
            player.video_item.setVisible(playing or (player.started and not player._ended
                                                     and not player.clip.fullscreen))
        if player.clip.fullscreen:
            stage = self.audience.stage
            if playing:
                stage.set_full_screen(player.video_item)
            elif stage.full_video is player.video_item:
                stage.set_full_screen(None)

    def _video_clicked(self, video_item) -> bool:
        player = next((p for p in self.players if p.video_item is video_item), None)
        if player is None:
            return False
        if player in self.pending_clicks:
            self.pending_clicks.remove(player)
        player.toggle()
        return True

    def _advance_by_itself(self):
        if self.mode is not Mode.TALK or self.source is None or self.source.prepared.kind != "slides":
            return
        if self.steps_done < len(self._steps()):  # Builds first, one after the other, as PowerPoint does.
            self._run_step()
            self.advance_timer.start(int(self._steps()[self.steps_done - 1]["len"] * 1000) + 300)
            self._update_console()
        elif self.page < self.source.prepared.page_count - 1:
            self._enter_slide(self.page + 1, come_in=True)
        # The last slide stays up: ending the talk is the presenter's call.

    def _refresh_audience_slide(self):
        if self.source is None or self.source.prepared.kind == "video":
            return
        stage = self.audience.stage
        if self.source.prepared.kind == "image" and stage.gifs:
            return  # An animated GIF file: the movie is the whole picture.
        aspect = self.source.page_aspect(self.page)
        stage.aspect = aspect  # Pages can differ in shape: measure this one.
        rect, ratio = stage.slide_rect(), stage.devicePixelRatioF()
        slide = self.source.slide(self.page)
        if slide is not None and slide.layers:
            stage.set_slide(None, aspect)
            stage.set_layers(slide, self.source.layer_pixmaps(self.page, round(rect.width() * ratio)))
            self._animate()
            return
        stage.set_layers(None, [])
        stage.set_slide(self.source.pixmap(self.page, int(rect.width()), int(rect.height()), ratio), aspect)

    def _stop_clips(self, keep=()):
        self.advance_timer.stop()
        stage = self.audience.stage
        for player in self.players:
            if player in keep:
                item = player.video_item
                player.detach_video()  # Its sound carries on; the picture belongs to the old slide.
                if item is not None:
                    stage.keep_video(item)
            else:
                player.close()
                if player.kept_item is not None:
                    stage.forget_video(player.kept_item)
        self.players = list(keep)
        self.pending_clicks = []
        self.audience.stage.clear_videos()

    # --- navigation ----------------------------------------------------------

    def next(self):
        if self.countdown_timer.isActive():
            self.countdown_timer.stop()
            self.start_talk()
        elif self.mode is Mode.UP_NEXT:
            self.start_talk()
        elif self.mode is Mode.TALK:
            kind = self.source.prepared.kind
            if kind in ("video", "web", "image"):
                self.end_talk()
                return
            self.audience.stage.finish_transition()
            if self.come_in_timer.isActive():  # Clicked before the slide had fully come in.
                self.come_in_timer.stop()
                self._run_auto_steps()
            if self.steps_done < len(self._steps()):
                self._run_step()
                self.advance_timer.stop()
                self._update_console()
            elif self.pending_clicks:
                self.pending_clicks.pop(0).play()  # Click-to-play media, like PowerPoint.
                self.advance_timer.stop()  # A click took over from the automatic timing.
            elif self.page < self.source.prepared.page_count - 1:
                self._enter_slide(self.page + 1, come_in=True)
            else:
                self.end_talk()

    def previous(self):
        self.countdown_timer.stop()
        if self.mode is Mode.UP_NEXT and self.index > 0:
            self.jump_to(self.index - 1)
        elif self.mode is Mode.END:
            self.jump_to(len(self.items) - 1)
        elif self.mode is Mode.TALK:
            if self.source.prepared.kind == "video" and self.players:
                self.players[0].restart()
            elif any(not step["auto"] for step in self._steps()[:self.steps_done]):
                self._enter_slide(self.page, steps_done=self.steps_done - 1)  # Undo the last build.
            elif self.page > 0:
                before = self.source.slide(self.page - 1)  # As it was when we left it: all builds shown.
                self._enter_slide(self.page - 1, steps_done=len(before.steps) if before is not None else 0)

    def toggle_black(self):
        if self.mode is not Mode.TALK:
            return
        stack = self.audience.stack
        black = stack.currentWidget() is not self.audience.black
        stack.setCurrentWidget(self.audience.black if black else self.audience.stage)
        if self.console:
            self.console.black_b.setChecked(black)

    def handle_key(self, key: int, modifiers=Qt.NoModifier):
        alt = bool(modifiers & Qt.AltModifier)
        if (alt and key == Qt.Key_S) or key == Qt.Key_M:
            self.bus.toggle_mute()
        elif (alt and key == Qt.Key_Up) or key in (Qt.Key_Plus, Qt.Key_Equal):
            self.bus.nudge(10)
        elif (alt and key == Qt.Key_Down) or key in (Qt.Key_Minus, Qt.Key_Underscore):
            self.bus.nudge(-10)
        elif key in (Qt.Key_B, Qt.Key_Period):
            self.toggle_black()
        elif key == Qt.Key_Space and self.mode is Mode.TALK and self.source and self.source.prepared.kind == "video":
            self.players[0].toggle()
        elif key == Qt.Key_Escape:
            if self.countdown_timer.isActive():
                self.countdown_timer.stop()
                self.show_up_next()
            elif self.mode is Mode.TALK:
                self.end_talk()
            elif not self.settings.windowed and self.console is None:
                self.stop()  # No console to click 'Exit show' on.
        elif self.waiting_for is not None and key in NEXT_KEYS:
            pass  # Already preparing it.
        elif key == Qt.Key_S and self.mode is Mode.UP_NEXT:
            self.jump_to(self.index + 1)
        elif key == Qt.Key_Home and self.mode is Mode.TALK and self.source.prepared.page_count > 1:
            self._enter_slide(0)
        elif key in NEXT_KEYS:
            self.next()
        elif key in PREV_KEYS:
            self.previous()
        else:
            return False
        return True

    def eventFilter(self, obj, event):
        if event.type() == QEvent.KeyPress and isinstance(obj, QWidget):
            window = obj.window()
            if window is self.audience or window is self.console:
                return self.handle_key(event.key(), event.modifiers())
        return False

    # --- feedback ------------------------------------------------------------

    def _sound_feedback(self):
        if self.console is None:
            self.audience.toast.flash("🔇 Muted" if self.bus.muted else f"🔊 {self.bus.percent}%")

    def _countdown_tick(self):
        self.countdown -= 1
        if self.countdown <= 0:
            self.countdown_timer.stop()
            self.start_talk()
        else:
            self._countdown_text()

    def _countdown_text(self):
        self.audience.message.hint.setText(f"Starting in {self.countdown}…")
        self.audience.show_message()

    def _tick(self):
        if not self.console:
            return
        self.console.clock_label.setText(time.strftime("%H:%M"))
        base = "font-size:30px; font-weight:700; font-family:monospace;"
        if self.mode is not Mode.TALK:
            self.console.timer_label.setText("--:--")
            self.console.timer_label.setStyleSheet(base)
            return
        elapsed = int(time.monotonic() - self.talk_started)
        limit = self.settings.talk_minutes * 60
        color = ""
        if limit:  # Orange in the last minute, red when over time.
            color = "#e74c3c" if elapsed >= limit else ACCENT if elapsed >= limit - 60 else ""
        self.console.timer_label.setText(f"{elapsed // 60:02d}:{elapsed % 60:02d}")
        self.console.timer_label.setStyleSheet(base + (f"color:{color};" if color else ""))

    def _update_console(self):
        c = self.console
        if c is None:
            return
        # Running order
        c.queue.clear()
        for n, item in enumerate(self.items):
            row = QListWidgetItem(f"{n + 1:02d}  {item.name}")
            if n < self.index:
                row.setForeground(QColor("#666"))
            if n == self.index:
                font = row.font()
                font.setBold(True)
                row.setFont(font)
            c.queue.addItem(row)
        if 0 <= self.index < len(self.items):
            c.queue.setCurrentRow(self.index)
            c.queue.scrollToItem(c.queue.item(self.index), QListWidget.PositionAtCenter)

        if self.mode is Mode.END:
            c.now_label.setText("All done")
            c.position_label.setText("")
            c.current.set_pixmap(None, "That's a wrap")
            c.next_box.set_pixmap(None)
            c.notes.setPlainText("")
            c.set_clips([])
            return

        item = self.items[self.index]
        prepared = self.prepared.get(str(item.path))
        if self.mode is Mode.UP_NEXT:
            c.now_label.setText(f"Up next: {item.name}")
            c.position_label.setText(f"Talk {self.index + 1} of {len(self.items)}  ·  press → to start")
            preview = self._preview(item, prepared, 0)
            c.current.set_pixmap(preview, "Waiting to start")
            c.next_caption.setText("After this")
            following = self.items[self.index + 1] if self.index + 1 < len(self.items) else None
            c.next_box.set_pixmap(self._preview(following, self.prepared.get(str(following.path)) if following else None, 0)
                                  if following else None, following.name if following else "Last one")
            notes = prepared.slides[0].notes if prepared and prepared.slides else ""
            warnings = "\n".join("⚠ " + w for w in prepared.warnings) if prepared else ""
            c.notes.setPlainText("\n\n".join(x for x in (notes, warnings) if x))
            c.set_clips([])
            return

        prepared = self.source.prepared
        count = prepared.page_count
        c.now_label.setText(item.name)
        if prepared.kind in ("slides", "image"):
            c.position_label.setText(f"Talk {self.index + 1} of {len(self.items)}  ·  slide {self.page + 1} / {count}")
            steps = self._steps()
            c.current.set_pixmap(self._console_slide(self.steps_done))
            if self.steps_done < len(steps):
                c.next_caption.setText(f"Next: build {self.steps_done + 1} of {len(steps)} on this slide")
                c.next_box.set_pixmap(self._console_slide(self.steps_done + 1))
            elif self.page + 1 < count:
                c.next_caption.setText("Next slide")
                c.next_box.set_pixmap(self.source.pixmap(self.page + 1, 480, 270))
            else:
                following = self.items[self.index + 1] if self.index + 1 < len(self.items) else None
                c.next_caption.setText("Next: end of talk")
                c.next_box.set_pixmap(None, f"Then: {following.name}" if following else "Then: end of show")
            slide = prepared.slides[self.page]
            c.notes.setPlainText(slide.notes or "(no notes)")
            c.set_clips(self.players, self.page)
            if slide.advance_after is not None and self.page + 1 < count:
                c.next_caption.setText(f"Next slide (by itself after {slide.advance_after:g} s)")
        else:
            label = "Video playing" if prepared.kind == "video" else "Presenting in the browser"
            c.position_label.setText(f"Talk {self.index + 1} of {len(self.items)}  ·  {label}")
            c.current.set_pixmap(self.source.pixmap(0, 960, 540), label)
            c.next_caption.setText("Next")
            c.next_box.set_pixmap(None, "→ ends this talk")
            c.notes.setPlainText("Space = pause / play, ← = restart" if prepared.kind == "video" else "")
            c.set_clips([])

    def _console_slide(self, steps_done: int) -> QPixmap:
        """This slide for the console, after so many builds."""
        slide = self.source.slide(self.page)
        if slide is None or not slide.steps:
            return self.source.pixmap(self.page, CONSOLE_WIDTH, 540)
        states = effects.layer_states(slide, [(math.inf, True)] * steps_done)
        return effects.compose(slide, self.source.layer_pixmaps(self.page, CONSOLE_WIDTH), states, CONSOLE_WIDTH,
                               max(1, round(CONSOLE_WIDTH / self.source.page_aspect(self.page))))

    def _preview(self, item: Presentation | None, prepared: Prepared | None, page: int) -> QPixmap | None:
        if item is None or prepared is None or prepared.error or not prepared.thumb:
            return None
        return QPixmap(str(prepared.path(prepared.thumb, item.path)))
