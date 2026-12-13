"""PowerPoint's own volume per video/sound (Playback > Volume, or muted) is respected.

Canva exports, for example, mute most background videos with vol="0"; those must stay silent
instead of being levelled up to full loudness."""
import os
import subprocess
import zipfile
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from showrunner import convert, loudness, pptx_info, prepare  # noqa: E402
from showrunner.library import Kind, Presentation  # noqa: E402
from showrunner.pdf import fitz  # noqa: E402
from test_pipeline import P, REL, _pic, media  # noqa: E402,F401  (media is a fixture)


def _media_node(shape_id, **attrs):
    extra = "".join(f' {k}="{v}"' for k, v in attrs.items())
    return (f'<p:video><p:cMediaNode{extra}><p:cTn fill="hold" display="false"><p:stCondLst>'
            f'<p:cond delay="indefinite"/></p:stCondLst></p:cTn><p:tgtEl><p:spTgt spid="{shape_id}"/></p:tgtEl>'
            f'</p:cMediaNode></p:video>')


def make_deck(path: Path, media: Path):
    """One slide like a Canva export: videos with vol=0 (muted), vol=50000, mute=1, none set, plus a muted sound."""
    cx, cy = 12192000, 6858000
    pics = "".join(_pic(n, "video", f"rId{n}", f"rId{n}", 0, 0, cx // 4, cy // 4) for n in (2, 3, 4, 5))
    pics += _pic(6, "audio", "rId6", "rId6", 0, 0, 10, 10)
    timing = ("<p:timing><p:tnLst><p:par><p:cTn dur=\"indefinite\" restart=\"never\" nodeType=\"tmRoot\"><p:childTnLst>"
              + _media_node(2, vol="0") + _media_node(3, vol="50000") + _media_node(4, vol="100000", mute="1")
              + _media_node(6, vol="0")
              + "</p:childTnLst></p:cTn></p:par></p:tnLst></p:timing>")
    slide = f'<p:sld {P}><p:cSld><p:spTree>{pics}</p:spTree></p:cSld>{timing}</p:sld>'
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("ppt/presentation.xml", f'<p:presentation {P}><p:sldIdLst><p:sldId id="256" r:id="rId1"/>'
                                            f'</p:sldIdLst><p:sldSz cx="{cx}" cy="{cy}"/></p:presentation>')
        zf.writestr("ppt/_rels/presentation.xml.rels",
                    f'<Relationships {REL}><Relationship Id="rId1" Type="slide" Target="slides/slide1.xml"/>'
                    f'</Relationships>')
        zf.writestr("ppt/slides/slide1.xml", slide)
        rels = "".join(f'<Relationship Id="rId{n}" Type="t" Target="../media/media{n}.mp4"/>' for n in (2, 3, 4, 5))
        rels += '<Relationship Id="rId6" Type="t" Target="../media/media6.mp3"/>'
        zf.writestr("ppt/slides/_rels/slide1.xml.rels", f"<Relationships {REL}>{rels}</Relationships>")
        for n in (2, 3, 4, 5):
            zf.write(media / "clip.mp4", f"ppt/media/media{n}.mp4")
        zf.write(media / "quiet.mp3", "ppt/media/media6.mp3")


def _has_audio(path: Path) -> bool:
    probe = subprocess.run([loudness.ffmpeg_exe(), "-hide_banner", "-i", str(path)], capture_output=True,
                           text=True, errors="replace").stderr
    return "Audio:" in probe


def test_volumes_are_read(tmp_path, media):
    make_deck(tmp_path / "deck.pptx", media)
    clips = pptx_info.read_deck(tmp_path / "deck.pptx").slides[0].media
    assert [(m.kind, m.volume) for m in clips] == [("video", 0.0), ("video", 0.5), ("video", 0.0), ("video", 1.0),
                                                     ("audio", 0.0)]


def test_muted_clips_stay_silent(tmp_path, media, monkeypatch):
    folder = tmp_path / "talks"
    folder.mkdir()
    deck = folder / "Canva.pptx"
    make_deck(deck, media)

    def fake_convert(src, workdir):
        doc = fitz.open()
        doc.new_page(width=960, height=540)
        doc.save(workdir / "slides.pdf")
        return workdir / "slides.pdf", src

    monkeypatch.setattr(convert, "convert", fake_convert)
    item = Presentation(deck, Kind.POWERPOINT)
    result = prepare.prepare(item, tmp_path / "fallback")
    assert result.error is None, result.error
    clips = result.slides[0].clips
    assert [(c.kind, c.volume) for c in clips] == [("video", 0.0), ("video", 0.5), ("video", 0.0), ("video", 1.0)]
    assert [_has_audio(result.path(c.file, deck)) for c in clips] == [False, True, False, True]
    for clip in clips:  # Muted videos still show their picture
        assert loudness.video_frame(result.path(clip.file, deck), tmp_path / f"{clip.file}.png")
    cached = prepare.load_cached(item, tmp_path / "fallback")
    assert [c.volume for c in cached.slides[0].clips] == [0.0, 0.5, 0.0, 1.0]


def test_clip_volume_on_top_of_the_master_level():
    from PySide6.QtCore import QObject
    from PySide6.QtWidgets import QApplication

    from showrunner.audio import MAX_GAIN, AudioBus

    QApplication.instance() or QApplication([])
    bus = AudioBus()
    owner = QObject()
    half, muted, full = (bus.create_output(owner, v) for v in (0.5, 0.0, 1.0))
    assert half.volume() == pytest.approx(bus.gain / MAX_GAIN * 0.5, abs=0.01)
    assert full.volume() == pytest.approx(bus.gain / MAX_GAIN, abs=0.01)
    assert muted.isMuted() and not half.isMuted()
    bus.set_percent(200)  # Master slider moves: the clip keeps its share
    assert half.volume() == pytest.approx(0.5, abs=0.01) and full.volume() == pytest.approx(1.0, abs=0.01)
    bus.toggle_mute()
    bus.toggle_mute()  # Un-muting the show doesn't un-mute a clip muted in PowerPoint
    assert muted.isMuted() and not full.isMuted()
