"""The whole way with the real converter: a deck with builds and with things over a video, cut into layers that
add up to the same slide. Skipped without LibreOffice; CI runs it right after downloading it."""
import os
import subprocess

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QImage  # noqa: E402

import anim_deck  # noqa: E402
from showrunner import loudness, prepare, system  # noqa: E402
from showrunner.library import Kind, Presentation  # noqa: E402
from test_show import app  # noqa: E402,F401

pptx = pytest.importorskip("pptx")
pytestmark = pytest.mark.skipif(not system.soffice_path(), reason="LibreOffice not installed")


@pytest.fixture(autouse=True)
def only_libreoffice(monkeypatch):
    monkeypatch.setattr(system, "has_powerpoint", lambda: False)
    monkeypatch.setattr(system, "has_keynote", lambda: False)


def test_builds_come_out_as_layers(app, tmp_path):  # noqa: F811
    deck = anim_deck.build_deck(tmp_path / "builds.pptx")
    result = prepare.prepare(Presentation(deck, Kind.POWERPOINT), tmp_path / "fb")
    assert result.error is None and not [w for w in result.warnings if "animations" in w], result.warnings
    one, two, three = result.slides
    assert [layer["hidden"] for layer in one.layers] == [False, True, True, False, True, True, True]
    assert [step["auto"] for step in one.steps] == [False] * 6
    assert [n for step in one.steps[1:4] for n, _tracks in step["tracks"]] == [4, 5, 6]  # the points, one by one
    x, y, w, h = one.layers[1]["rect"]  # the red square, cut out (LibreOffice draws a small shadow with it)
    assert x == pytest.approx(1 / 16, abs=0.02) and w == pytest.approx(3 / 16, abs=0.03)
    red = QImage(str(result.path(one.layers[1]["file"], deck)))
    middle = red.pixelColor(red.width() // 2, red.height() // 2)
    assert (middle.red(), middle.green(), middle.blue(), middle.alpha()) == (255, 0, 0, 255)
    assert not two.layers and two.transition["kind"] == "push"
    assert three.steps[0]["auto"]
    again = prepare.load_cached(Presentation(deck, Kind.POWERPOINT), tmp_path / "fb")
    assert again == result


def test_a_title_over_a_video_gets_its_own_layer(app, tmp_path):  # noqa: F811
    from pptx.util import Inches

    clip = tmp_path / "clip.mp4"
    subprocess.run([loudness.ffmpeg_exe(), "-y", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=10:duration=1",
                    "-pix_fmt", "yuv420p", str(clip)], check=True, capture_output=True, creationflags=system.NO_WINDOW)
    deck = pptx.Presentation()
    deck.slide_width, deck.slide_height = Inches(16), Inches(9)
    for over in (True, False):
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        slide.shapes.add_movie(str(clip), Inches(2), Inches(1), Inches(12), Inches(6), mime_type="video/mp4")
        box = slide.shapes.add_shape(1, Inches(4), Inches(3 if over else 7.5), Inches(4), Inches(1))
        box.text_frame.text = "Title"
    path = tmp_path / "film.pptx"
    deck.save(path)
    result = prepare.prepare(Presentation(path, Kind.POWERPOINT), tmp_path / "fb")
    assert result.error is None and not result.warnings, result.warnings
    covered, free = result.slides
    assert [layer["clip"] for layer in covered.layers] == [None, 0, None] and not covered.steps
    assert not free.layers  # Nothing over the video: one picture does it.
