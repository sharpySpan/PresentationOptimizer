"""Builds and transitions: read from the deck, turned into numbers, played on the stage."""
import math
import os
from xml.etree import ElementTree

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRectF, Qt  # noqa: E402
from PySide6.QtGui import QColor, QImage, QPixmap  # noqa: E402

import anim_deck as ad  # noqa: E402
from showrunner import effects, layers, prepare, pptx_info, show, timeline  # noqa: E402
from showrunner.library import Kind, Presentation  # noqa: E402
from test_show import _pdf, app, wait_for  # noqa: E402,F401

pytest.importorskip("pptx")
BOX = (0.2, 0.2, 0.2, 0.2)


def slide_xml(*steps, transition=""):
    return ElementTree.fromstring(f"<p:sld {ad.NS}><p:cSld/>{transition}{ad.timing(*steps)}</p:sld>")


def test_formulas():
    names = {"ppt_x": 0.3, "ppt_w": 0.2, "ppt_y": 0.5, "ppt_h": 0.1, "pi": math.pi, "t_": 0.5}
    assert timeline.evaluate("1+#ppt_h/2", names) == pytest.approx(1.05)
    assert timeline.evaluate("0-#ppt_w/2", names) == pytest.approx(-0.1)
    assert timeline.evaluate("#ppt_w*sin(pi*$)", names) == pytest.approx(0.2)
    assert timeline.evaluate("#ppt_x", names) == 0.3
    for bad in ("visible", "", "__import__('os')", "ppt_x.real", "1/0", "9**9**9"):
        assert timeline.evaluate(bad, names) is None


def test_steps_are_read_in_order_with_their_times():
    a, b = ad.target(4), ad.target(5)
    steps = timeline.read(slide_xml(
        ad.click((0, ad.effect("entr", ad.visible(a) + ad.fx(a, "fade", 500), delay=250)),
                 (750, ad.effect("entr", ad.visible(b), "afterEffect"))),
        ad.click((0, ad.effect("exit", ad.visible(a, False)))),
    ))
    assert [s.auto for s in steps] == [False, False]
    assert [(x.kind, x.spid, x.at, x.dur) for x in steps[0].behaviours] == [
        ("set", "4", 0.25, 0.001), ("fx", "4", 0.25, 0.5), ("set", "5", 0.75, 0.001)]
    assert timeline.read(slide_xml(ad.click((0, ad.effect("entr", ad.visible(a))), auto=True)))[0].auto


def tracks(*behaviours):
    steps = timeline.read(slide_xml(ad.click((0, ad.effect("entr", "".join(behaviours))))))
    return [t for b in steps[0].behaviours for t in timeline.resolve(b, BOX)]


def test_an_entrance_fades_in_and_flies_in():
    t = ad.target(4)
    mine = tracks(ad.visible(t), ad.fx(t, "fade", 1000), ad.anim(t, "ppt_y", "1+#ppt_h/2", "#ppt_y", 1000))
    assert timeline.state(True, []) == {**timeline.REST, "show": 0.0}
    half = timeline.state(True, [(mine, 0.5, False)])
    assert half["show"] and half["opacity"] == pytest.approx(0.5)
    assert half["y"] == pytest.approx((1.1 - 0.3) / 2)  # from just below the slide to its own place
    end = timeline.state(True, [(mine, math.inf, True)])
    assert end == timeline.REST


def test_wipe_exit_motion_spin_and_grow():
    t = ad.target(4)
    wipe = tracks(ad.visible(t), ad.fx(t, "wipe(left)", 1000))
    assert timeline.state(True, [(wipe, 0.25, False)])["cut"] == pytest.approx([0, 0, 0.75, 0])
    leave = tracks(ad.fx(t, "fade", 400, "out"), ad.visible(t, False, 399))
    assert timeline.state(False, [(leave, 0.2, False)])["opacity"] == pytest.approx(0.5)
    assert not timeline.state(False, [(leave, 1.0, True)])["show"]
    # Gone, and then back in: whole again.
    assert timeline.state(False, [(leave, 5.0, True), (tracks(ad.visible(t)), 1.0, True)]) == timeline.REST
    move = tracks(ad.motion(t, "M 0 0 L 0.25 0 L 0.25 0.25 E", 1000), ad.spin(t, 180, 1000), ad.grow(t, 200, 1000))
    now = timeline.state(False, [(move, 0.5, False)])
    assert (now["x"], now["y"], now["rot"], now["sx"]) == pytest.approx((0.25, 0.0, 90, 1.5))
    end = timeline.state(False, [(move, math.inf, True)])
    assert (end["x"], end["y"], end["rot"], end["sy"]) == pytest.approx((0.25, 0.25, 180, 2.0))


def test_repeats_and_auto_reverse():
    t = ad.target(4)
    xml = slide_xml(ad.click((0, ad.effect("emph", ad.spin(t, 90, 1000), extra=' repeatCount="indefinite" autoRev="1"'))))
    mine = timeline.resolve(timeline.read(xml)[0].behaviours[0], BOX)
    assert [timeline.state(False, [(mine, s, True)])["rot"] for s in (0.5, 1.0, 1.5, 2.5)] == pytest.approx([45, 90, 45, 45])
    assert timeline.state(False, [(mine, math.inf, True)])["rot"] == 0  # previews: standing still


@pytest.mark.parametrize("xml, expected", [
    ('<p:transition spd="slow"><p:push dir="u"/></p:transition>', ("push", "u", 0.75, False)),
    ('<p:transition><p:fade thruBlk="1"/></p:transition>', ("fade", "l", 0.25, True)),
    ('<p:transition xmlns:p14="http://schemas.microsoft.com/office/powerpoint/2010/main" p14:dur="1500">'
     '<p14:vortex dir="r"/></p:transition>', ("fade", "r", 1.5, False)),
    ('<p:transition spd="med" advClick="1"/>', None), ('<p:transition><p:cut/></p:transition>', None), ("", None)])
def test_transitions(xml, expected):
    found = timeline.transition(slide_xml(transition=xml))
    assert (found and (found["kind"], found["dir"], found["dur"], found["black"])) == expected


# --- layers ----------------------------------------------------------------------

def plan_of(path, slide=0):
    return pptx_info.read_deck(path).slides[slide]


def test_only_slides_that_need_it_are_cut_up(tmp_path):
    info = pptx_info.read_deck(ad.build_deck(tmp_path / "builds.pptx"))
    one, two, three = info.slides
    assert two.layers is None and two.transition["kind"] == "push"
    assert [(s.base, s.part, len(s.ranges)) for s in one.layers] == [
        (True, "all", 0), (False, "all", 0), (False, "all", 0), (False, "all", 0), (False, "body", 0), (False, "text", 3)]
    assert [s.base for s in three.layers] == [True, False] and three.steps[0].auto


def test_paragraph_strips():
    rows = [(0.1, 0.2), None, (0.3, 0.4), (0.5, 0.6)]
    assert layers.cut_rows(rows, [(0, 0), (2, 3)]) == [(0, -1.0, 0.25), (1, 0.25, 2.0)]
    assert layers.cut_rows(rows, [(2, 2)])[0][0] is None  # the first paragraph is just there


# --- on the stage -----------------------------------------------------------------

def patch(path, color, w=64, h=36):
    image = QImage(w, h, QImage.Format_ARGB32_Premultiplied)
    image.fill(QColor(color))
    image.save(str(path))
    return path.name


@pytest.fixture
def controller(app, tmp_path):  # noqa: F811
    """Two slides: the first with a red square that fades in and a blue one that comes with the next click."""
    from showrunner.audio import AudioBus

    talk = tmp_path / "talk.pdf"
    _pdf(talk, 2, "x")
    folder = tmp_path / "cache"
    folder.mkdir()
    t = ad.target(4)
    red = tracks(ad.visible(t), ad.fx(t, "fade", 200))
    blue = tracks(ad.visible(t))
    full = {"rect": [0, 0, 1, 1], "box": [0, 0, 1, 1], "clip": None, "hidden": False}
    one = prepare.Slide(
        layers=[{**full, "file": patch(folder / "0.png", "white")},
                {**full, "file": patch(folder / "1.png", "red"), "rect": [0.1, 0.1, 0.2, 0.2], "box": [0.1, 0.1, 0.2, 0.2], "hidden": True},
                {**full, "file": patch(folder / "2.png", "blue"), "rect": [0.6, 0.6, 0.2, 0.2], "box": [0.6, 0.6, 0.2, 0.2], "hidden": True}],
        steps=[{"auto": False, "tracks": [[1, red]], "media": [], "len": 0.2},
               {"auto": False, "tracks": [[2, blue]], "media": [], "len": 0.0}])
    two = prepare.Slide(transition={"kind": "push", "dir": "l", "dur": 0.15, "black": False})
    prepared = prepare.Prepared("slides", dir=str(folder), pdf=prepare.SOURCE, slides=[one, two])
    item = Presentation(talk, Kind.PDF)
    prepared_key = str(talk)
    screen = app.primaryScreen()
    made = show.ShowController([item], {prepared_key: prepared}, AudioBus(), show.ShowSettings(
        screen, screen, True, 0, 0, tmp_path / "fb"))
    made.start(0)
    made._begin_talk(item, prepared)
    yield made
    made.stop()


def color_at(controller, x, y):
    stage = controller.audience.stage
    r = stage.slide_rect()
    return stage.viewport().grab().toImage().pixelColor(int(r.x() + x * r.width()), int(r.y() + y * r.height())).name()


def test_next_plays_the_builds_and_back_undoes_them(controller):
    red, blue = (0.2, 0.2), (0.7, 0.7)
    assert (color_at(controller, *red), color_at(controller, *blue)) == ("#ffffff", "#ffffff")
    controller.next()
    assert controller.page == 0 and controller.steps_done == 1
    assert wait_for(lambda: color_at(controller, *red) == "#ff0000", 3000)
    assert color_at(controller, *blue) == "#ffffff"
    controller.next()
    assert color_at(controller, *blue) == "#0000ff"
    assert not controller.build_timer.isActive() or wait_for(lambda: not controller.build_timer.isActive(), 2000)
    controller.previous()
    assert controller.page == 0 and controller.steps_done == 1
    assert (color_at(controller, *red), color_at(controller, *blue)) == ("#ff0000", "#ffffff")
    controller.next()
    controller.next()  # all builds done: the next slide, pushing the old one away
    assert controller.page == 1 and controller.audience.stage.changing is not None
    assert wait_for(lambda: controller.audience.stage.changing is None, 3000)
    controller.previous()  # back to a slide shows it as it was left
    assert controller.page == 0 and controller.steps_done == 2
    assert (color_at(controller, *red), color_at(controller, *blue)) == ("#ff0000", "#0000ff")


def test_a_click_during_a_build_finishes_it(controller):
    controller.next()
    controller.next()
    assert color_at(controller, 0.2, 0.2) == "#ff0000" and color_at(controller, 0.7, 0.7) == "#0000ff"


def test_console_shows_the_next_build(controller):
    assert "build 1 of 2" in controller.console.next_caption.text()
    assert controller.console.next_box.pixmap.toImage().pixelColor(192, 108).name() == "#ff0000"
    assert controller.console.current.pixmap.toImage().pixelColor(192, 108).name() == "#ffffff"


def test_automatic_slides_play_their_builds_first(controller):
    controller._advance_by_itself()
    controller._advance_by_itself()
    assert controller.page == 0 and controller.steps_done == 2
    controller._advance_by_itself()
    assert controller.page == 1


@pytest.fixture
def stage(app):  # noqa: F811
    view = show.StageView()
    view.resize(1600, 900)
    view.show()
    view.set_slide(None, 16 / 9)
    yield view
    view.set_layers(None, [])
    view.clear_videos()
    view.close()


def test_what_lies_over_a_video_stays_over_it(stage):
    """The still of a video, the video itself, then a title on top: in that order, also after full screen."""
    slide = prepare.Slide(layers=[
        {"file": "a", "rect": [0, 0, 1, 1], "box": [0, 0, 1, 1], "clip": None, "hidden": False},
        {"file": "b", "rect": [0.2, 0.2, 0.6, 0.6], "box": [0.2, 0.2, 0.6, 0.6], "clip": 0, "hidden": False},
        {"file": "c", "rect": [0.4, 0.4, 0.2, 0.2], "box": [0.4, 0.4, 0.2, 0.2], "clip": None, "hidden": False}])
    pixmaps = []
    for color in ("white", "gray", "green"):
        pixmap = QPixmap(100, 100)
        pixmap.fill(QColor(color))
        pixmaps.append(pixmap)
    stage.set_layers(slide, pixmaps)
    video = stage.add_video((0.2, 0.2, 0.6, 0.6), show.Look(), stage.layers[1])

    def order():
        z = stage.frames[id(video)][0].zValue()
        return [layer.outer.zValue() < z for layer in stage.layers]

    assert order() == [True, True, False]
    stage.set_full_screen(video)
    assert order() == [True, True, True] and stage.backdrop.zValue() > stage.layers[2].outer.zValue()
    stage.set_full_screen(None)
    assert order() == [True, True, False]
    # A build on the video moves the video along.
    moved = {**timeline.REST, "x": 0.1, "opacity": 0.5}
    stage.set_states([timeline.REST, moved, timeline.REST])
    assert stage.visible_rect(video).x() == pytest.approx((0.2 + 0.1) * 1600, abs=1)
    assert stage.frames[id(video)][0].opacity() == pytest.approx(0.5)


def test_transition_pictures(app):  # noqa: F811
    old, new = QPixmap(100, 50), QPixmap(100, 50)
    old.fill(QColor("red"))
    new.fill(QColor("blue"))

    def at(kind, progress, x, **more):
        from PySide6.QtGui import QPainter

        item = effects.TransitionItem(old, new, QRectF(0, 0, 100, 50), {"kind": kind, "dir": "l", "black": False, **more})
        item.set_progress(progress)
        image = QImage(100, 50, QImage.Format_RGB32)
        image.fill(Qt.black)
        painter = QPainter(image)
        item.paint(painter, None)
        painter.end()
        return image.pixelColor(x, 25).name()

    for kind in ("fade", "push", "wipe", "cover", "pull"):
        assert at(kind, 0.0, 50) == "#ff0000" and at(kind, 1.0, 50) == "#0000ff"
    assert at("push", 0.5, 10) == "#ff0000" and at("push", 0.5, 90) == "#0000ff"  # everything moves to the left
    assert at("wipe", 0.5, 10) == "#ff0000" and at("wipe", 0.5, 90) == "#0000ff"
    assert at("fade", 0.5, 50, black=True) == "#000000"
