"""Figma: links open in presentation view, .fig/.deck files say what to do, exports with mixed page sizes fit."""
import os
import zipfile

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from showrunner import prepare, show  # noqa: E402
from showrunner.library import Kind, Presentation, kind_for, presenting_url, resolve_web_url, save_link, scan_folder  # noqa: E402
from showrunner.pdf import fitz  # noqa: E402
from test_show import app  # noqa: E402,F401


@pytest.mark.parametrize("url, expected", [
    ("https://www.figma.com/design/AbC123/My-Deck?node-id=1-2&t=xyz-1&m=dev",
     "https://www.figma.com/proto/AbC123/My-Deck?node-id=1-2&hotspot-hints=0&scaling=contain&hide-ui=1"),
    ("https://figma.com/file/AbC123", "https://www.figma.com/proto/AbC123?hotspot-hints=0&scaling=contain&hide-ui=1"),
    ("https://www.figma.com/proto/AbC123/P?starting-point-node-id=4%3A5&scaling=min-zoom&hide-ui=0",
     "https://www.figma.com/proto/AbC123/P?starting-point-node-id=4%3A5&scaling=min-zoom&hotspot-hints=0&hide-ui=1"),
    ("https://www.figma.com/slides/AbC123/Talk?node-id=1-42", "https://www.figma.com/deck/AbC123/Talk?node-id=1-42&hide-ui=1"),
    ("https://www.figma.com/community/file/123", "https://www.figma.com/community/file/123"),
    ("https://example.com/figma.com/design/x", "https://example.com/figma.com/design/x")])
def test_links_open_in_presentation_view(url, expected):
    assert presenting_url(url) == expected


def test_added_links(tmp_path):
    first = save_link(tmp_path, 'Sam: "final"/v2?', "https://www.figma.com/slides/AbC123/Talk")
    second = save_link(tmp_path, 'Sam: "final"/v2?', "https://example.com/100%25")
    assert first != second and kind_for(first) is Kind.WEB
    assert resolve_web_url(first) == "https://www.figma.com/deck/AbC123/Talk?hide-ui=1"
    assert resolve_web_url(second) == "https://example.com/100%25"


def test_figma_files_say_what_to_export(tmp_path):
    for name, advice in (("Kim.fig", "Export frames to PDF"), ("Lee.deck", "Export slides to")):
        with zipfile.ZipFile(tmp_path / name, "w") as z:
            z.writestr("canvas.fig", b"fig-kiwi")
        result = prepare.prepare(Presentation(tmp_path / name, kind_for(tmp_path / name)), tmp_path / "fb")
        assert advice in result.error
    assert [p.name for p in scan_folder(tmp_path)] == ["Kim.fig", "Lee.deck"]
    (tmp_path / "Kim.pdf").write_bytes(b"x")  # the export arrives: that one is played
    assert [p.name for p in scan_folder(tmp_path)] == ["Kim.pdf", "Lee.deck"]


def test_pages_of_different_shapes_each_fit(app, tmp_path):  # noqa: F811
    """Figma exports every frame at its own size: a phone screen between wide slides, say."""
    from showrunner.audio import AudioBus

    doc = fitz.open()
    for size in ((1920, 1080), (390, 844), (1920, 1080)):
        page = doc.new_page(width=size[0], height=size[1])
        page.draw_rect(page.rect, color=None, fill=(1, 0, 0))
    doc.save(tmp_path / "frames.pdf")
    item = Presentation(tmp_path / "frames.pdf", Kind.PDF)
    prepared = prepare.prepare(item, tmp_path / "fb")
    screen = app.primaryScreen()
    controller = show.ShowController([item], {str(item.path): prepared}, AudioBus(), show.ShowSettings(
        screen, screen, True, 0, 0, tmp_path / "fb"))
    controller.start(0)
    controller._begin_talk(item, prepared)
    stage = controller.audience.stage
    for page, aspect in ((0, 16 / 9), (1, 390 / 844), (2, 16 / 9)):
        controller._enter_slide(page)
        shown = stage.pix_item.mapRectToScene(stage.pix_item.boundingRect())
        assert shown.width() / shown.height() == pytest.approx(aspect, rel=0.02)
        assert shown.height() <= stage.viewport().height() + 1 and shown.width() <= stage.viewport().width() + 1
    controller.stop()
