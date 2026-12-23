"""Keystone: the four corners, kept per beamer, applied to everything the audience sees."""
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, Qt  # noqa: E402
from PySide6.QtGui import QColor, QPixmap  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

from showrunner import keystone, show  # noqa: E402
from test_show import app  # noqa: E402,F401

TILTED = ((0.1, 0.1), (0.9, 0.0), (1.0, 1.0), (0.0, 0.9))


def test_only_real_shapes_are_accepted():
    assert keystone.usable(keystone.STRAIGHT) and keystone.usable(TILTED)
    assert not keystone.usable(((1, 0), (0, 0), (1, 1), (0, 1)))   # crossed over
    assert not keystone.usable(((0, 0), (1, 0), (0.3, 0.3), (0, 1)))  # folded inwards
    assert not keystone.usable(((0, 0), (0, 0), (0, 0), (0, 0)))
    assert not keystone.usable(None) and not keystone.usable([[0, 0]])


def test_corners_land_where_they_were_put():
    transform = keystone.transform(TILTED, 1000, 500)
    for (sx, sy), (x, y) in zip(keystone.STRAIGHT, TILTED):
        point = transform.map(QPointF(sx * 1000, sy * 500))
        assert (point.x(), point.y()) == pytest.approx((x * 1000, y * 500), abs=0.01)
    assert keystone.transform(keystone.STRAIGHT, 1000, 500).isIdentity()


def test_kept_per_beamer(app):  # noqa: F811
    keystone.save("Beamer A", TILTED)
    assert keystone.load("Beamer A") == TILTED and keystone.load("Laptop") == keystone.STRAIGHT
    keystone.save("Beamer A", keystone.STRAIGHT)
    assert keystone.load("Beamer A") == keystone.STRAIGHT


def test_corner_pad(app):  # noqa: F811
    dialog = keystone.KeystoneDialog(app.primaryScreen(), keystone.STRAIGHT)
    seen = []
    dialog.moved.connect(lambda corners, active: seen.append((corners, active)))
    dialog.show()
    pad = dialog.pad
    QTest.keyClick(pad, Qt.Key_2)
    QTest.keyClick(pad, Qt.Key_Left, Qt.ShiftModifier)
    QTest.keyClick(pad, Qt.Key_Down)
    x, y = dialog.corners[1]
    assert (round((1 - x) * pad.pixels[0]), round(y * pad.pixels[1])) == (10, 1)
    assert seen[-1] == (dialog.corners, 1)
    pad.move_corner(1, -5, 0)  # can't be dragged over the others
    assert keystone.usable(dialog.corners)
    pad.reset()
    assert dialog.corners == keystone.STRAIGHT
    dialog.close()


def test_the_slide_is_drawn_through_the_corners_and_clicks_follow(app):  # noqa: F811
    stage = show.StageView()
    stage.resize(1600, 900)
    stage.show()
    white = QPixmap(1600, 900)
    white.fill(QColor("white"))
    stage.set_slide(white, 16 / 9)
    stage.set_keystone(TILTED)
    image = stage.viewport().grab().toImage()
    assert image.pixelColor(20, 20).name() == "#000000"      # outside the tilted picture
    assert image.pixelColor(800, 450).name() == "#ffffff"
    assert stage.snapshot().toImage().pixelColor(20, 20).name() == "#ffffff"  # transitions work on the straight one
    video = stage.add_video((0.0, 0.0, 0.25, 0.25), show.Look())
    clicked = []
    stage.on_video_click = lambda item: clicked.append(item) or True
    QTest.mouseClick(stage.viewport(), Qt.LeftButton, pos=stage.mapFromScene(stage.root.mapToScene(QPointF(200, 110))))
    QTest.mouseClick(stage.viewport(), Qt.LeftButton, pos=stage.mapFromScene(stage.root.mapToScene(QPointF(600, 110))))
    assert clicked == [video]
    stage.clear_videos()
    stage.close()
