"""Every playback option PowerPoint stores for audio/video, read from the file and honoured in the show.

The XML below is shaped like what PowerPoint itself writes (main sequence with click groups,
trigger sequences, p:video/p:audio media nodes, the p14:media extension, slide transitions)."""
import os
import subprocess
import zipfile
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

from showrunner import convert, loudness, pptx_info, prepare, system  # noqa: E402
from showrunner.library import Kind, Presentation  # noqa: E402
from showrunner.pdf import fitz  # noqa: E402
from test_pipeline import P, REL  # noqa: E402
from test_show import app, wait_for  # noqa: E402,F401  (app is a fixture)

CX, CY = 12192000, 6858000


def ffmpeg(*args):
    subprocess.run([loudness.ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    d = tmp_path_factory.mktemp("opts")
    ffmpeg("-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=6", "-f", "lavfi", "-i",
           "sine=frequency=300:duration=6", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
           str(d / "clip.mp4"))
    ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:duration=6", str(d / "tone.mp3"))
    return d


# --- XML the way PowerPoint writes it ----------------------------------------------------

def pic(shape_id, kind="video", rid=None, x=0, y=0, w=CX // 4, h=CY // 4, p14_extra=""):
    rid = rid or f"rId{shape_id}"
    tag = "a:videoFile" if kind == "video" else "a:audioFile"
    return (f'<p:pic><p:nvPicPr><p:cNvPr id="{shape_id}" name="Media {shape_id}"/><p:cNvPicPr/><p:nvPr>'
            f'<{tag} r:link="{rid}"/><p:extLst><p:ext uri="{{DAA4B4D4-6D71-4841-9C94-3DE7FCFB9230}}">'
            f'<p14:media r:embed="{rid}">{p14_extra}</p14:media></p:ext></p:extLst></p:nvPr></p:nvPicPr>'
            f'<p:blipFill/><p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{w}" cy="{h}"/></a:xfrm></p:spPr></p:pic>')


def play_step(shape_id, auto=False, delay=0, ids=iter(range(100, 10_000))):
    """One click group of the main sequence that plays a clip ('On Click' or 'Automatically')."""
    group_conds = '<p:cond delay="indefinite"/>' + ('<p:cond evt="onBegin" delay="0"><p:tn val="2"/></p:cond>'
                                                    if auto else "")
    node = "afterEffect" if auto else "clickEffect"
    return (f'<p:par><p:cTn id="{next(ids)}" fill="hold"><p:stCondLst>{group_conds}</p:stCondLst><p:childTnLst>'
            f'<p:par><p:cTn id="{next(ids)}" fill="hold"><p:stCondLst><p:cond delay="0"/></p:stCondLst><p:childTnLst>'
            f'<p:par><p:cTn id="{next(ids)}" presetID="1" presetClass="mediacall" presetSubtype="0" fill="hold" '
            f'nodeType="{node}"><p:stCondLst><p:cond delay="{delay}"/></p:stCondLst><p:childTnLst>'
            f'<p:cmd type="call" cmd="playFrom(0.0)"><p:cBhvr><p:cTn id="{next(ids)}" dur="6000" fill="hold"/>'
            f'<p:tgtEl><p:spTgt spid="{shape_id}"/></p:tgtEl></p:cBhvr></p:cmd>'
            f'</p:childTnLst></p:cTn></p:par></p:childTnLst></p:cTn></p:par></p:childTnLst></p:cTn></p:par>')


def trigger(shape_id, ids=iter(range(20_000, 30_000))):
    """'When Clicked On': a trigger sequence on the shape itself."""
    return (f'<p:seq concurrent="1" nextAc="seek"><p:cTn id="{next(ids)}" restart="whenNotActive" fill="hold" '
            f'evtFilter="cancelBubble" nodeType="interactiveSeq"><p:stCondLst><p:cond evt="onClick" delay="0">'
            f'<p:tgtEl><p:spTgt spid="{shape_id}"/></p:tgtEl></p:cond></p:stCondLst><p:childTnLst><p:par>'
            f'<p:cTn id="{next(ids)}" fill="hold"><p:stCondLst><p:cond delay="0"/></p:stCondLst><p:childTnLst>'
            f'<p:par><p:cTn id="{next(ids)}" presetID="2" presetClass="mediacall" presetSubtype="0" fill="hold" '
            f'nodeType="clickEffect"><p:stCondLst><p:cond delay="0"/></p:stCondLst><p:childTnLst>'
            f'<p:cmd type="call" cmd="togglePause"><p:cBhvr><p:cTn id="{next(ids)}" dur="1" fill="hold"/>'
            f'<p:tgtEl><p:spTgt spid="{shape_id}"/></p:tgtEl></p:cBhvr></p:cmd></p:childTnLst></p:cTn></p:par>'
            f'</p:childTnLst></p:cTn></p:par></p:childTnLst></p:cTn></p:seq>')


def media_node(shape_id, kind="video", full_screen=False, loop=False, slides=1, hide=False, vol=100000,
               ids=iter(range(40_000, 50_000))):
    attrs = f' vol="{vol}"' + (f' numSld="{slides}"' if slides != 1 else "") + (' showWhenStopped="0"' if hide else "")
    repeat = ' repeatCount="indefinite"' if loop else ""
    return (f'<p:{kind}{" fullScrn=\"1\"" if full_screen else ""}><p:cMediaNode{attrs}><p:cTn id="{next(ids)}"'
            f'{repeat} fill="hold" display="0"><p:stCondLst><p:cond delay="indefinite"/></p:stCondLst></p:cTn>'
            f'<p:tgtEl><p:spTgt spid="{shape_id}"/></p:tgtEl></p:cMediaNode></p:{kind}>')


def timing(main_steps="", extra=""):
    main = (f'<p:seq concurrent="1" nextAc="seek"><p:cTn id="2" dur="indefinite" nodeType="mainSeq"><p:childTnLst>'
            f'{main_steps}</p:childTnLst></p:cTn></p:seq>') if main_steps else ""
    return (f'<p:timing><p:tnLst><p:par><p:cTn id="1" dur="indefinite" restart="never" nodeType="tmRoot">'
            f'<p:childTnLst>{main}{extra}</p:childTnLst></p:cTn></p:par></p:tnLst></p:timing>')


def transition(after_ms):
    # PowerPoint 2010+ wraps transitions in mc:AlternateContent.
    return ('<mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006">'
            f'<mc:Choice Requires="p14"><p:transition spd="slow" advTm="{after_ms}"/></mc:Choice>'
            f'<mc:Fallback><p:transition spd="slow" advTm="{after_ms}"/></mc:Fallback></mc:AlternateContent>')


def write_deck(path: Path, slides: list[tuple[str, dict[str, str]]], files: dict[str, Path], use_timings=True):
    """slides: (slide xml body after spTree, {rId: target}); files: zip part -> local file."""
    with zipfile.ZipFile(path, "w") as zf:
        ids = "".join(f'<p:sldId id="{256 + n}" r:id="rId{n + 1}"/>' for n in range(len(slides)))
        zf.writestr("ppt/presentation.xml", f'<p:presentation {P}><p:sldIdLst>{ids}</p:sldIdLst>'
                                            f'<p:sldSz cx="{CX}" cy="{CY}"/></p:presentation>')
        rels = "".join(f'<Relationship Id="rId{n + 1}" Type="slide" Target="slides/slide{n + 1}.xml"/>'
                       for n in range(len(slides)))
        zf.writestr("ppt/_rels/presentation.xml.rels", f"<Relationships {REL}>{rels}</Relationships>")
        if not use_timings:
            zf.writestr("ppt/presProps.xml", f'<p:presentationPr {P}><p:showPr useTimings="0"/></p:presentationPr>')
        for n, (xml, slide_rels) in enumerate(slides, 1):
            zf.writestr(f"ppt/slides/slide{n}.xml", f'<p:sld {P}>{xml}</p:sld>')
            body = "".join(f'<Relationship Id="{rid}" Type="t" Target="{target}"'
                           + (' TargetMode="External"' if target.startswith("http") else "") + "/>"
                           for rid, target in slide_rels.items())
            zf.writestr(f"ppt/slides/_rels/slide{n}.xml.rels", f"<Relationships {REL}>{body}</Relationships>")
        for part, local in files.items():
            zf.write(local, part)


def tree(*pics):
    return f'<p:cSld><p:spTree>{"".join(pics)}</p:spTree></p:cSld>'


def options_deck(path: Path, media: Path, use_timings=True):
    """
    Slide 1: 4 = On Click (2nd in the click order), 5 = On Click (1st), 6 = Automatically after 1.5 s,
             7 = When Clicked On (trigger), muted; 8 = no command at all, with sound;
             after 4 s the slide moves on by itself.
    Slide 2: 9 = background music: Automatically, loops, plays across 2 slides, hidden.
             10 = video, Play Full Screen, trimmed 1 s / 2 s, fades 0.5 s / 0.7 s.
    Slide 3: an online (YouTube) video.
    Slide 4: nothing, the music has stopped here.
    """
    video = lambda n: (f"rId{n}", f"../media/media{n}.mp4")  # noqa: E731
    s1 = (tree(*(pic(n, x=(n - 4) * CX // 5, y=CY // 3, w=CX // 6) for n in (4, 5, 6, 7, 8)))
          + timing(play_step(5) + play_step(4) + play_step(6, auto=True, delay=1500),
                   trigger(7) + "".join(media_node(n, vol=0 if n == 7 else 100000) for n in (4, 5, 6, 7, 8)))
          + transition(4000))
    s2 = (tree(pic(9, "audio"), pic(10, p14_extra='<p14:trim st="1000" end="2000"/><p14:fade in="500" out="700"/>'))
          + timing(play_step(9, auto=True) + play_step(10),
                   media_node(9, "audio", loop=True, slides=2, hide=True) + media_node(10, full_screen=True)))
    s3 = tree(pic(11)) + timing(play_step(11))
    s4 = tree()
    rels1 = dict(video(n) for n in (4, 5, 6, 7, 8))
    rels2 = {"rId9": "../media/media9.mp3", "rId10": "../media/media10.mp4"}
    rels3 = {"rId11": "https://www.youtube.com/embed/dQw4w9WgXcQ"}
    files = {f"ppt/media/media{n}.mp4": media / "clip.mp4" for n in (4, 5, 6, 7, 8, 10)}
    files["ppt/media/media9.mp3"] = media / "tone.mp3"
    write_deck(path, [(s1, rels1), (s2, rels2), (s3, rels3), (s4, {})], files, use_timings)


# --- reading -------------------------------------------------------------------------------

def test_every_option_is_read(tmp_path, media):
    options_deck(tmp_path / "deck.pptx", media)
    deck = pptx_info.read_deck(tmp_path / "deck.pptx")
    s1, s2, s3, s4 = deck.slides
    by_id = {m.part.rsplit("media", 1)[-1].split(".")[0]: m for m in s1.media}
    assert (by_id["4"].start, by_id["5"].start) == ("next", "next")
    assert by_id["5"].order < by_id["4"].order  # the animation pane order, not the shape order
    assert (by_id["6"].start, by_id["6"].delay, by_id["6"].autoplay) == ("auto", 1.5, True)
    assert (by_id["7"].start, by_id["7"].volume) == ("click", 0.0)
    assert by_id["8"].start == "click"
    assert s1.advance_after == 4.0 and s2.advance_after is None

    music, film = s2.media
    assert (music.kind, music.start, music.loop, music.across, music.hide_when_stopped) == ("audio", "auto", True, 2, True)
    assert (film.fullscreen, film.trim, film.fade, film.loop) == (True, (1.0, 2.0), (0.5, 0.7), False)

    assert s3.media[0].external.startswith("https://www.youtube.com/") and s3.media[0].part is None
    assert not s4.media

    options_deck(tmp_path / "no-timings.pptx", media, use_timings=False)  # Slide Show > Use Timings off
    assert pptx_info.read_deck(tmp_path / "no-timings.pptx").slides[0].advance_after is None


def test_canva_style_deck_is_all_when_clicked_on(tmp_path, media):
    """No play commands at all (Canva): PowerPoint treats every video as 'When Clicked On'."""
    s1 = tree(pic(4), pic(5)) + timing("", media_node(4, vol=0) + media_node(5))
    write_deck(tmp_path / "c.pptx", [(s1, {"rId4": "../media/a.mp4", "rId5": "../media/b.mp4"})],
               {"ppt/media/a.mp4": media / "clip.mp4", "ppt/media/b.mp4": media / "clip.mp4"})
    clips = pptx_info.read_deck(tmp_path / "c.pptx").slides[0].media
    assert [(m.start, m.volume) for m in clips] == [("click", 0.0), ("click", 1.0)]


# --- the show --------------------------------------------------------------------------------

@pytest.fixture
def show(app, tmp_path, media, monkeypatch):  # noqa: F811
    from showrunner.audio import AudioBus
    from showrunner.show import ShowController, ShowSettings

    folder = tmp_path / "talks"
    folder.mkdir()
    deck = folder / "Options.pptx"
    options_deck(deck, media)

    def fake_convert(src, workdir):
        doc = fitz.open()
        for n in range(4):
            doc.new_page(width=960, height=540).insert_text((60, 120), f"Slide {n + 1}", fontsize=48)
        doc.save(workdir / "slides.pdf")
        return workdir / "slides.pdf", src

    monkeypatch.setattr(convert, "convert", fake_convert)
    monkeypatch.setattr(system, "converter_names", lambda: ["LibreOffice"])
    item = Presentation(deck, Kind.POWERPOINT)
    prepared = prepare.prepare(item, tmp_path / "cache")
    assert prepared.error is None, prepared.error
    controller = ShowController([item], {str(deck): prepared}, AudioBus(), ShowSettings(
        None, None, windowed=True, talk_minutes=0, auto_start=0, cache_root=tmp_path / "cache"))
    controller.start(0)
    controller.audience.resize(960, 540)
    controller.start_talk()
    assert controller.mode.name == "TALK"
    yield controller, prepared
    controller.stop()


def _clip_no(player):
    return Path(player.clip.file).stem  # clipN


def test_prepared_options_and_online_video_warning(show):
    _controller, prepared = show
    slide1, slide2, slide3, _ = prepared.slides
    assert [c.starts for c in slide1.clips] == ["next", "next", "auto", "click", "click"]
    music, film = slide2.clips
    assert (music.loop, music.across, film.fullscreen, film.trim, film.fade) == (True, 2, True, [1.0, 2.0], [0.5, 0.7])
    assert slide1.advance_after == 4.0
    assert not slide3.clips
    assert any("online video" in w and "youtube" in w for w in prepared.warnings), prepared.warnings
    # The cache keeps every option.
    cached = prepare.load_cached(_controller.items[0], _controller.settings.cache_root)
    assert cached.slides[1].clips[1].trim == [1.0, 2.0] and cached.slides[0].advance_after == 4.0


def test_start_modes_and_click_order(show):
    controller, prepared = show
    players = {p.clip.order if p.clip.starts == "next" else p.clip.starts + str(i): p
               for i, p in enumerate(controller.players)}
    by_shape = controller.players  # shape order: 4, 5, 6, 7, 8
    p4, p5, p6, p7, p8 = by_shape
    assert players  # noqa
    assert not p6.started  # Automatically, but after 1.5 s
    assert wait_for(lambda: p6.started, 4000)
    # Next: first 5 and 4 (On Click, in animation order), then the When Clicked On ones in slide order,
    # muted (7) or not (8): a silent video must not behave differently from one without a sound track.
    assert controller.pending_clicks == [p5, p4, p7, p8]
    controller.next()
    assert p5.started and not p4.started
    controller.next()
    assert p4.started and not p7.started
    # Clicking a video on the beamer starts it too, and takes it out of the Next order.
    stage = controller.audience.stage
    item_rect = p8.video_item.sceneBoundingRect()
    QTest.mouseClick(stage.viewport(), Qt.LeftButton, pos=stage.mapFromScene(item_rect.center()))
    assert p8.started and controller.page == 0 and controller.pending_clicks == [p7]
    controller.next()
    assert p7.started and controller.page == 0  # the muted one
    assert not controller.pending_clicks
    # A click next to the videos still means Next.
    QTest.mouseClick(stage.viewport(), Qt.LeftButton, pos=stage.mapFromScene(QPointF(stage.width() - 5,
                                                                                         stage.height() - 5)))
    assert controller.page == 1


def test_slide_advances_by_itself(show):
    controller, _ = show
    assert controller.page == 0 and controller.advance_timer.isActive()
    assert wait_for(lambda: controller.page == 1, 7000)
    assert not controller.advance_timer.isActive()  # Slide 2 has no timing


def test_across_slides_loop_full_screen_trim_and_fade(show):
    controller, _ = show
    controller._enter_slide(1)
    music, film = controller.players
    assert music.started and music.loop and music.last_page == 2
    assert not music.video_item  # audio
    # Full screen video: hidden on the slide until it plays, then over the whole beamer.
    assert not film.video_item.isVisible()
    controller.next()
    assert film.started
    stage = controller.audience.stage
    if wait_for(lambda: film.player.position() > 0, 5000):  # Machines without audio may not advance
        assert film.player.position() >= 900  # trimmed: starts at 1 s
        assert stage.full_video is film.video_item and film.video_item.isVisible()
        assert film.video_item.size().width() == pytest.approx(stage.slide_rect().width(), abs=2)
        assert wait_for(lambda: film._ended, 8000)
        assert film.player.position() <= 6000 - 2000 + 300  # 2 s cut off the end
        # The pause goes through the event loop (media_call): full screen ends a moment later.
        assert wait_for(lambda: stage.full_video is None and not film.video_item.isVisible(), 3000)
        # Fade out: the sound went down to (nearly) nothing at the end
        assert film.output.volume() < 0.15 * music.output.volume() + 0.01
        # Background music loops past its 6 s length.
        assert wait_for(lambda: music.player.position() < 2000 and music.is_playing(), 9000)
    controller.next()  # slide 3: the music plays across
    assert controller.page == 2 and music in controller.players and not music._closed
    controller.next()  # slide 4: past its 2 slides, it stops
    assert controller.page == 3 and music._closed and not controller.players


def test_going_back_restarts_a_slides_own_clips(show):
    controller, _ = show
    controller._enter_slide(1)
    music = controller.players[0]
    controller.previous()
    assert controller.page == 0 and music._closed  # back before the slide it started on
    controller._enter_slide(1)
    fresh = controller.players[0]
    assert fresh is not music and fresh.started


def test_video_playing_across_slides(app, tmp_path, media, monkeypatch):  # noqa: F811
    """Its sound goes on over the next slide; the picture is kept hidden (never detached, see keep_video)."""
    from showrunner.audio import AudioBus
    from showrunner.show import ShowController, ShowSettings

    folder = tmp_path / "talks"
    folder.mkdir()
    deck = folder / "Across.pptx"
    s1 = tree(pic(4)) + timing(play_step(4, auto=True), media_node(4, slides=2))
    write_deck(deck, [(s1, {"rId4": "../media/media4.mp4"}), (tree(), {}), (tree(), {})],
               {"ppt/media/media4.mp4": media / "clip.mp4"})

    def fake_convert(src, workdir):
        doc = fitz.open()
        for _ in range(3):
            doc.new_page(width=960, height=540)
        doc.save(workdir / "slides.pdf")
        return workdir / "slides.pdf", src

    monkeypatch.setattr(convert, "convert", fake_convert)
    item = Presentation(deck, Kind.POWERPOINT)
    prepared = prepare.prepare(item, tmp_path / "cache")
    assert prepared.error is None, prepared.error
    controller = ShowController([item], {str(deck): prepared}, AudioBus(), ShowSettings(
        None, None, windowed=True, talk_minutes=0, auto_start=0, cache_root=tmp_path / "cache"))
    controller.start(0)
    controller.start_talk()
    try:
        film = controller.players[0]
        picture = film.video_item
        assert film.started and film.last_page == 1
        wait_for(lambda: film.player.position() > 300, 3000)
        controller.next()  # slide 2: still playing, picture hidden but alive
        stage = controller.audience.stage
        assert controller.page == 1 and controller.players == [film] and not film._closed
        assert film.video_item is None and film.kept_item is picture and picture in stage.kept
        assert not picture.isVisible() and not stage.videos
        wait_for(lambda: False, 500)
        controller.next()  # slide 3: past its 2 slides
        assert controller.page == 2 and film._closed and not stage.kept and not controller.players
    finally:
        controller.stop()
