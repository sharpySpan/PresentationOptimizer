"""PowerPoint's Crop, Rotate and Flip of a video: the beamer shows only the cropped part, where the frame is."""
import os
import zipfile

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, QRectF, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

from showrunner import pptx_info, prepare  # noqa: E402
from showrunner.show import Look, StageView  # noqa: E402
from test_playback_options import CX, CY, write_deck  # noqa: E402
from test_show import app  # noqa: E402,F401  (app is a fixture)


def cropped_pic(shape_id, src_rect="", xfrm_attrs="", x=0, y=0, w=CX // 4, h=CY // 4):
    rid = f"rId{shape_id}"
    return (f'<p:pic><p:nvPicPr><p:cNvPr id="{shape_id}" name="Video {shape_id}"/><p:cNvPicPr/><p:nvPr>'
            f'<a:videoFile r:link="{rid}"/><p:extLst><p:ext uri="{{DAA4B4D4-6D71-4841-9C94-3DE7FCFB9230}}">'
            f'<p14:media r:embed="{rid}"/></p:ext></p:extLst></p:nvPr></p:nvPicPr>'
            f'<p:blipFill><a:blip r:embed="rIdPoster"/>{src_rect}<a:stretch><a:fillRect/></a:stretch></p:blipFill>'
            f'<p:spPr><a:xfrm{xfrm_attrs}><a:off x="{x}" y="{y}"/><a:ext cx="{w}" cy="{h}"/></a:xfrm></p:spPr></p:pic>')


def test_crop_rotation_and_flip_are_read(tmp_path):
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"\x00" * 100)
    pics = (cropped_pic(4, '<a:srcRect t="20000" b="35000"/>')
            + cropped_pic(5, '<a:srcRect l="25000" t="10000" r="25000" b="10000"/>', ' rot="480000" flipH="1"')
            + cropped_pic(6, '<a:srcRect l="0" t="0" r="0" b="0"/>', ' flipH="false" flipV="true" rot="0"')
            + cropped_pic(7, '<a:srcRect l="-10000" r="-10000"/>'))
    rels = {f"rId{n}": f"../media/media{n}.mp4" for n in (4, 5, 6, 7)}
    write_deck(tmp_path / "deck.pptx", [(f"<p:cSld><p:spTree>{pics}</p:spTree></p:cSld>", rels)],
               {f"ppt/media/media{n}.mp4": clip for n in (4, 5, 6, 7)})
    media = pptx_info.read_deck(tmp_path / "deck.pptx").slides[0].media
    assert [m.crop for m in media] == [(0.0, 0.2, 0.0, 0.35), (0.25, 0.1, 0.25, 0.1), None, (-0.1, 0.0, -0.1, 0.0)]
    assert [m.rotation for m in media] == [0.0, 8.0, 0.0, 0.0]
    assert [m.flip for m in media] == [(False, False), (True, False), (False, True), (False, False)]


def test_prepared_clips_keep_the_look():
    media = pptx_info.MediaRef("video", "ppt/media/m.mp4", None, (0, 0, 0.5, 0.5), False)
    media.crop, media.rotation, media.flip = (0.1, 0.2, 0.3, 0.0), 90.0, (True, False)
    clip = prepare.Clip("clip1.mkv", "video", [0, 0, 0.5, 0.5], **prepare._look(media))
    again = prepare.Clip(**clip.__dict__)  # what the cache does: to JSON and back
    assert Look.of(again) == Look((0.1, 0.2, 0.3, 0.0), 90.0, (True, False))
    assert Look.of(prepare.Clip("old.mkv", "video")) == Look()  # older caches: no crop


@pytest.fixture
def stage(app):  # noqa: F811
    view = StageView()
    view.resize(1600, 900)
    view.show()
    QTest.qWait(50)
    view.set_slide(None, 16 / 9)
    yield view
    view.clear_videos()
    view.close()


def close(a: QRectF, b: QRectF, tol=1.5):
    return all(abs(p - q) <= tol for p, q in zip(a.getRect(), b.getRect()))


def test_only_the_cropped_part_fills_the_frame(stage):
    # A vertical phone video, top 20% and bottom 35% cropped off; the frame is the part that is left.
    item = stage.add_video((0.5, 0.25, 0.25, 0.5), Look(crop=(0.0, 0.2, 0.0, 0.35)))
    frame = QRectF(800, 225, 400, 450)
    assert close(stage.visible_rect(item), frame)
    assert item.aspectRatioMode() == Qt.IgnoreAspectRatio  # stretched to the frame, as PowerPoint does
    # The whole picture is larger, shifted so that the cropped part lands in the frame.
    assert item.size().width() == pytest.approx(400) and item.size().height() == pytest.approx(450 / 0.45)
    assert close(item.sceneBoundingRect(), QRectF(800, 225 - 0.2 * 1000, 400, 1000))
    # Clicking the frame starts it; clicking where the cropped-off part would be is just Next.
    clicked = []
    stage.on_video_click = lambda it: clicked.append(it) or True
    QTest.mouseClick(stage.viewport(), Qt.LeftButton, pos=stage.mapFromScene(QPointF(1000, 450)))
    QTest.mouseClick(stage.viewport(), Qt.LeftButton, pos=stage.mapFromScene(QPointF(1000, 120)))
    assert clicked == [item]


def test_a_video_hanging_over_the_slide_edge_is_cut_off(stage):
    stage.resize(1200, 900)  # a 4:3 beamer: black bars above and below the slide
    QTest.qWait(50)
    slide = stage.slide_rect()
    item = stage.add_video((0.8, -0.2, 0.4, 1.4), Look())
    visible = stage.visible_rect(item)
    assert close(visible, QRectF(slide.x() + 0.8 * slide.width(), slide.y(), 0.2 * slide.width(), slide.height()))


def test_rotated_and_flipped_like_powerpoint(stage):
    item = stage.add_video((0.25, 0.25, 0.5, 0.5), Look(rotation=90.0, flip=(True, False)))
    _outer, frame, _look = stage.frames[id(item)]
    # Turned a quarter around the frame's centre: the 800x450 frame now stands 450 wide, 800 high.
    box = frame.sceneBoundingRect()
    assert box.width() == pytest.approx(450, abs=1) and box.height() == pytest.approx(800, abs=1)
    assert box.center().x() == pytest.approx(800, abs=1) and box.center().y() == pytest.approx(450, abs=1)
    # Flipped: the picture's left edge ends up on the right before turning.
    flipped = stage.add_video((0.0, 0.0, 0.5, 0.5), Look(flip=(True, False)))
    _o, flip_frame, _l = stage.frames[id(flipped)]
    assert flip_frame.mapToScene(QPointF(0, 0)).x() == pytest.approx(800, abs=1)


def test_full_screen_keeps_the_frames_proportions(stage):
    stage.resize(1600, 1000)  # a 16:10 beamer
    QTest.qWait(50)
    item = stage.add_video((0.1, 0.1, 0.25, 0.5), Look(crop=(0.0, 0.3, 0.0, 0.3)))  # a tall frame
    stage.set_full_screen(item)
    slide = stage.slide_rect()
    visible = stage.visible_rect(item)
    shape_aspect = (0.25 * slide.width()) / (0.5 * slide.height())
    assert visible.height() == pytest.approx(slide.height(), abs=1)
    assert visible.width() / visible.height() == pytest.approx(shape_aspect, rel=0.01)
    assert visible.center().x() == pytest.approx(slide.center().x(), abs=1)
    stage.set_full_screen(None)
    assert close(stage.visible_rect(item), QRectF(slide.x() + 0.1 * slide.width(), slide.y() + 0.1 * slide.height(),
                                                  0.25 * slide.width(), 0.5 * slide.height()))


def test_a_video_file_of_its_own_keeps_its_proportions(stage):
    item = stage.add_video((0, 0, 1, 1))  # a talk that is just a video: shown whole, never stretched
    assert item.aspectRatioMode() == Qt.KeepAspectRatio
    assert close(stage.visible_rect(item), stage.slide_rect())
