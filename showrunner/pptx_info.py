"""Reads what we need out of a .pptx: speaker notes, audio/video and animated GIFs on each slide.

Plain zipfile + ElementTree, so it works the same on every platform.
"""
from __future__ import annotations

import posixpath
import urllib.parse
import zipfile
import zlib
from dataclasses import dataclass, field
from xml.etree import ElementTree

from . import layers, timeline

NS = {
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "p14": "http://schemas.microsoft.com/office/powerpoint/2010/main",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
}
R_ID = f"{{{NS['r']}}}id"
R_EMBED = f"{{{NS['r']}}}embed"
R_LINK = f"{{{NS['r']}}}link"

AUDIO_EXTENSIONS = {".mp3", ".m4a", ".aac", ".wav", ".aif", ".aiff", ".caf", ".wma", ".ogg", ".flac", ".mid", ".midi"}
VIDEO_EXTENSIONS = {".mp4", ".m4v", ".mov", ".wmv", ".avi", ".mkv", ".webm", ".mpg", ".mpeg", ".asf", ".flv"}


@dataclass
class MediaRef:
    kind: str                 # "audio", "video" or "gif"
    part: str | None          # path inside the zip when embedded
    external: str | None      # file name when only linked (the classic "no sound on the day")
    rect: tuple[float, float, float, float] | None  # x, y, w, h as fractions of the slide
    autoplay: bool            # start == "auto" (kept for older callers)
    volume: float = 1.0       # PowerPoint's own volume for this clip: 0 = muted, 1 = 100%
    # Playback options from PowerPoint (Playback tab / Animation pane):
    start: str = "next"       # "auto" (Automatically), "next" (On Click / In Click Sequence: the Next key),
                              # "click" (When Clicked On: only by clicking the video itself)
    delay: float = 0.0        # seconds after the slide (or the click) before it starts
    loop: bool = False        # Loop until Stopped
    across: int = 1           # Play Across Slides: how many slides it keeps playing (1 = this one only)
    hide_when_stopped: bool = False  # Hide While Not Playing
    fullscreen: bool = False  # Play Full Screen
    trim: tuple[float, float] | None = None  # Trim Video/Audio: seconds cut off (the start, the end)
    fade: tuple[float, float] = (0.0, 0.0)          # Fade In / Fade Out in seconds
    order: int = 1_000_000    # place in the click sequence (the animation pane order)
    # How the picture sits in its frame (Picture/Video Format tab):
    crop: tuple[float, float, float, float] | None = None  # Crop: fraction cut off left, top, right, bottom
    rotation: float = 0.0     # degrees clockwise
    flip: tuple[bool, bool] = (False, False)  # Flip Horizontal, Flip Vertical
    spid: str = ""            # its shape id on the slide


@dataclass
class SlideInfo:
    notes: str = ""
    media: list[MediaRef] = field(default_factory=list)
    advance_after: float | None = None  # Transitions > Advance Slide "After" (also recorded narration timings)
    part: str = ""                      # its place in the zip
    number: int = 0                     # as printed by a slide number (hidden slides count too)
    steps: list = field(default_factory=list)  # builds: [timeline.Step]
    transition: dict | None = None      # how this slide comes in (timeline.transition)
    layers: list | None = None          # [layers.Spec] when one picture won't do


@dataclass
class DeckInfo:
    slides: list[SlideInfo]      # visible slides only, in show order
    aspect: float                # width / height


# "Strict Open XML" (a Save As option in PowerPoint) uses other namespaces for the same elements.
STRICT = {
    b"http://purl.oclc.org/ooxml/presentationml/main": NS["p"].encode(),
    b"http://purl.oclc.org/ooxml/drawingml/main": NS["a"].encode(),
    b"http://purl.oclc.org/ooxml/officeDocument/relationships": NS["r"].encode(),
}


def read_part(zf: zipfile.ZipFile, name: str) -> bytes:
    """One damaged picture in the file must not cost the whole deck: that one comes out empty."""
    try:
        return zf.read(name)
    except (zipfile.BadZipFile, zlib.error, EOFError):
        if name.endswith((".xml", ".rels")):
            raise
        return b""


def _xml(zf: zipfile.ZipFile, part: str):
    data = zf.read(part)
    for strict, transitional in STRICT.items():
        data = data.replace(strict, transitional)
    return ElementTree.fromstring(data)


def _rels(zf: zipfile.ZipFile, part: str) -> dict[str, tuple[str, bool]]:
    """rId -> (resolved target, is_external)."""
    folder, name = posixpath.split(part)
    rels_part = posixpath.join(folder, "_rels", name + ".rels")
    if rels_part not in zf.namelist():
        return {}
    result = {}
    for rel in _xml(zf, rels_part).findall("rel:Relationship", NS):
        target = rel.get("Target", "")
        external = rel.get("TargetMode") == "External"
        if not external:
            target = posixpath.normpath(posixpath.join(folder, target)) if not target.startswith("/") else target[1:]
        result[rel.get("Id")] = (target, external)
    return result


def _notes_text(zf: zipfile.ZipFile, part: str) -> str:
    root = _xml(zf, part)
    for shape in root.iter(f"{{{NS['p']}}}sp"):
        ph = shape.find("p:nvSpPr/p:nvPr/p:ph", NS)
        if ph is None or ph.get("type") != "body":
            continue
        paragraphs = []
        for para in shape.iterfind(".//a:p", NS):
            paragraphs.append("".join(t.text or "" for t in para.iterfind(".//a:t", NS)))
        return "\n".join(paragraphs).strip()
    return ""


P_TAG = f"{{{NS['p']}}}"
START_RANK = {"click": 0, "next": 1, "auto": 2}


def _ms(value) -> float | None:
    try:
        return float(value) / 1000
    except (TypeError, ValueError):
        return None  # 'indefinite' or missing


def _media_options(slide) -> dict[str, dict]:
    """Shape id -> playback options, from the slide's timing (animation) tree.

    How PowerPoint stores 'Start':
      Automatically     a playFrom command in the main sequence, in a step that begins by itself
      On Click / In Click Sequence   a playFrom in the main sequence, in a step that waits for a click
      When Clicked On   only a trigger (interactive sequence) on the shape, or no command at all
    """
    options: dict[str, dict] = {}
    timing = slide.find("p:timing", NS)
    if timing is None:
        return options
    parent = {child: node for node in timing.iter() for child in node}

    for node in timing.iter(P_TAG + "cMediaNode"):
        target = node.find(".//p:spTgt", NS)
        if target is None:
            continue
        opt = options.setdefault(target.get("spid"), {})
        try:
            volume = int(node.get("vol", "100000")) / 100000
        except ValueError:
            volume = 1.0
        if node.get("mute") in ("1", "true"):
            volume = 0.0
        opt["volume"] = max(0.0, min(1.0, volume))
        ctn = node.find("p:cTn", NS)
        if ctn is not None and ctn.get("repeatCount") == "indefinite":
            opt["loop"] = True
        try:
            opt["across"] = max(1, int(node.get("numSld", "1")))
        except ValueError:
            pass
        if node.get("showWhenStopped") in ("0", "false"):
            opt["hide_when_stopped"] = True
        media_el = parent.get(node)
        if media_el is not None and media_el.get("fullScrn") in ("1", "true"):
            opt["fullscreen"] = True

    for order, cmd in enumerate(timing.iter(P_TAG + "cmd")):
        if not (cmd.get("cmd") or "").startswith("playFrom"):
            continue
        target = cmd.find(".//p:spTgt", NS)
        if target is None:
            continue
        ancestors, element = [], cmd
        while element in parent:
            element = parent[element]
            if element.tag == P_TAG + "cTn":
                ancestors.append(element)
        seq_index = next((n for n, c in enumerate(ancestors) if c.get("nodeType") in ("mainSeq", "interactiveSeq")),
                         None)
        if seq_index is None:  # Not in a sequence (hand-made files): go by the effect type.
            start = "next" if any(c.get("nodeType") == "clickEffect" for c in ancestors) else "auto"
            inner = ancestors
        elif ancestors[seq_index].get("nodeType") == "interactiveSeq":
            start, inner = "click", ancestors[:seq_index]
        else:
            inner = ancestors[:seq_index]
            step = inner[-1] if inner else None  # One step of the main sequence = one click
            conds = step.findall("p:stCondLst/p:cond", NS) if step is not None else []
            begins_itself = any(c.get("evt") == "onBegin" or _ms(c.get("delay")) is not None for c in conds)
            start = "auto" if begins_itself else "next"
        delay = sum(_ms(c.get("delay")) or 0.0 for ctn in inner[:-1] if start != "click"
                    for c in ctn.findall("p:stCondLst/p:cond", NS))
        opt = options.setdefault(target.get("spid"), {})
        if START_RANK[start] >= START_RANK.get(opt.get("start", "click"), 0):
            opt["start"], opt["delay"], opt["order"] = start, max(0.0, delay), order
    return options


def _p14_options(nvpr) -> dict:
    """Trim and fade, set on the Playback tab (stored in the p14:media extension, in ms)."""
    media = nvpr.find(".//p14:media", NS) if nvpr is not None else None
    if media is None:
        return {}
    result = {}
    trim = media.find("p14:trim", NS)
    if trim is not None:
        # [MS-PPTX] CT_MediaTrim: both are amounts of time cut off, from the start and from the end.
        start, end = _ms(trim.get("st")) or 0.0, _ms(trim.get("end")) or 0.0
        if start > 0 or end > 0:
            result["trim"] = (start, end)
    fade = media.find("p14:fade", NS)
    if fade is not None:
        result["fade"] = (_ms(fade.get("in")) or 0.0, _ms(fade.get("out")) or 0.0)
    return result


def _advance_after(slide) -> float | None:
    """Transitions > Advance Slide > After (seconds). The p:transition may sit inside mc:AlternateContent."""
    for transition in slide.iter(P_TAG + "transition"):
        seconds = _ms(transition.get("advTm"))
        if seconds is not None:
            return seconds
    return None


def _kind_for(name: str, tag_kind: str | None) -> str:
    ext = posixpath.splitext(name.lower())[1]
    if ext in VIDEO_EXTENSIONS:
        return "video"
    if ext in AUDIO_EXTENSIONS:
        return "audio"
    return tag_kind or "video"


def read_deck(path) -> DeckInfo:
    with zipfile.ZipFile(path) as zf:
        pres = _xml(zf, "ppt/presentation.xml")
        size = pres.find("p:sldSz", NS)
        cx = int(size.get("cx", 12192000)) if size is not None else 12192000
        cy = int(size.get("cy", 6858000)) if size is not None else 6858000
        pres_rels = _rels(zf, "ppt/presentation.xml")
        # Slide Show > Use Timings (off = ignore the 'advance after' times).
        props = _xml(zf, "ppt/presProps.xml") if "ppt/presProps.xml" in zf.namelist() else None
        show_pr = props.find("p:showPr", NS) if props is not None else None
        use_timings = show_pr is None or show_pr.get("useTimings") not in ("0", "false")

        slides = []
        first = int(pres.get("firstSlideNum", 1) or 1)
        for number, sld_id in enumerate(pres.iterfind("p:sldIdLst/p:sldId", NS), first):
            part, _ = pres_rels.get(sld_id.get(R_ID), (None, False))
            if not part or part not in zf.namelist():
                continue
            slide = _xml(zf, part)
            if slide.get("show") == "0":
                continue  # Hidden slide: not exported to PDF either.
            rels = _rels(zf, part)
            info = SlideInfo(part=part, number=number)
            for target, external in rels.values():
                if target.endswith(".xml") and "/notesSlides/" in target and target in zf.namelist():
                    info.notes = _notes_text(zf, target)
            options = _media_options(slide)
            if use_timings:
                info.advance_after = _advance_after(slide)
            tree = slide.find("p:cSld/p:spTree", NS)
            found = []
            for pic, place in _pictures(tree, IDENTITY) if tree is not None else ():
                media = _media_for_pic(pic, rels, cx, cy, place)
                if media is None:
                    continue
                if media.kind != "gif":
                    # No play command at all (e.g. Canva exports): PowerPoint's 'When Clicked On'.
                    opt = {"start": "click", **options.get(_shape_id(pic), {}),
                           **_p14_options(pic.find("p:nvPicPr/p:nvPr", NS))}
                    for key, value in opt.items():
                        setattr(media, key, value)
                    media.autoplay = media.start == "auto"
                    if media.fullscreen:
                        media.hide_when_stopped = True  # Shown full screen while it plays
                media.spid = _shape_id(pic) or ""
                info.media.append(media)
                found.append((pic, media))
            try:
                info.steps = timeline.read(slide)
                info.transition = timeline.transition(slide)
                if tree is not None:
                    info.layers = layers.plan(tree, found, info.steps, cx, cy)
            except (ValueError, KeyError, IndexError, AttributeError):  # An odd animation: the slide just stands still.
                info.steps, info.layers = [], None
            slides.append(info)
        return DeckInfo(slides, cx / cy if cy else 16 / 9)


IDENTITY = (0.0, 0.0, 1.0, 1.0)  # slide x = ox + x * sx (EMU), same for y


def group_place(group, place):
    """The transform for the shapes inside a group."""
    xfrm = group.find("p:grpSpPr/a:xfrm", NS)
    if xfrm is None:
        return place
    off, ext = xfrm.find("a:off", NS), xfrm.find("a:ext", NS)
    ch_off, ch_ext = xfrm.find("a:chOff", NS), xfrm.find("a:chExt", NS)
    if None in (off, ext, ch_off, ch_ext):
        return place
    gsx = int(ext.get("cx", 0)) / max(1, int(ch_ext.get("cx", 1)))
    gsy = int(ext.get("cy", 0)) / max(1, int(ch_ext.get("cy", 1)))
    gox = int(off.get("x", 0)) - int(ch_off.get("x", 0)) * gsx
    goy = int(off.get("y", 0)) - int(ch_off.get("y", 0)) * gsy
    ox, oy, sx, sy = place
    return ox + gox * sx, oy + goy * sy, sx * gsx, sy * gsy


def _pictures(tree, place):
    """Every p:pic in show order, with the transform of the groups it sits in."""
    for child in tree:
        if child.tag == f"{{{NS['p']}}}pic":
            yield child, place
        elif child.tag == f"{{{NS['p']}}}grpSp":
            yield from _pictures(child, group_place(child, place))
        elif child.tag.endswith("}AlternateContent"):
            choice = next(iter(child), None)  # mc:Choice: what current PowerPoint shows
            if choice is not None:
                yield from _pictures(choice, place)


def _rect(pic, cx, cy, place):
    off = pic.find("p:spPr/a:xfrm/a:off", NS)
    ext = pic.find("p:spPr/a:xfrm/a:ext", NS)
    if off is None or ext is None or not cx or not cy:
        return None
    ox, oy, sx, sy = place
    return ((ox + int(off.get("x", 0)) * sx) / cx, (oy + int(off.get("y", 0)) * sy) / cy,
            int(ext.get("cx", 0)) * sx / cx, int(ext.get("cy", 0)) * sy / cy)


def _gif_for_pic(pic, rels, cx, cy, place) -> MediaRef | None:
    """A picture that is a GIF: every PDF export freezes it, so the show plays it on top."""
    blip = pic.find("p:blipFill/a:blip", NS)
    rid = blip.get(R_EMBED) if blip is not None else None
    target, external = rels.get(rid, (None, True)) if rid else (None, True)
    if external or not target or not target.lower().endswith(".gif"):
        return None
    ref = MediaRef("gif", target, None, _rect(pic, cx, cy, place), True)
    ref.crop, ref.rotation, ref.flip = _picture_format(pic)
    return ref


def _media_for_pic(pic, rels, cx, cy, place=IDENTITY) -> MediaRef | None:
    nvpr = pic.find("p:nvPicPr/p:nvPr", NS)
    if nvpr is None:
        return None
    tag = nvpr.find("a:videoFile", NS)
    tag_kind = "video"
    if tag is None:
        tag = nvpr.find("a:audioFile", NS)
        tag_kind = "audio"
    p14 = nvpr.find(".//p14:media", NS)
    if tag is None and p14 is None:
        return _gif_for_pic(pic, rels, cx, cy, place)

    part = external = None
    # The p14:media element points at the embedded copy; a:videoFile may only be a link.
    for rid in ((p14.get(R_EMBED) if p14 is not None else None), (tag.get(R_LINK) if tag is not None else None)):
        if rid and rid in rels:
            target, is_external = rels[rid]
            if is_external and target.lower().startswith(("http://", "https://")):
                external = external or target  # Online video (YouTube, Vimeo, Stream): keep the address.
            elif is_external:
                # 'file:///C:/Users/kid/My%20Movie.mp4' -> 'My Movie.mp4'
                external = external or posixpath.basename(urllib.parse.unquote(target).replace("\\", "/"))
            else:
                part = target
                break
    if part is None and external is None:
        return None

    rect = _rect(pic, cx, cy, place)
    kind = _kind_for(part or external, tag_kind)
    ref = MediaRef(kind, part, None if part else external, rect, False)
    ref.crop, ref.rotation, ref.flip = _picture_format(pic)
    return ref


def _picture_format(pic):
    """PowerPoint's Crop (a:srcRect, in 1/1000 %; negative = empty margin), Rotate and Flip of a picture/video.
    The picture never changes: PowerPoint only shows the part inside the crop, stretched to the frame."""
    crop = None
    src = pic.find("p:blipFill/a:srcRect", NS)
    if src is not None:
        try:
            sides = tuple(int(src.get(side, 0)) / 100_000 for side in ("l", "t", "r", "b"))
        except ValueError:
            sides = (0.0, 0.0, 0.0, 0.0)
        if any(sides) and 1 - sides[0] - sides[2] > 0.01 and 1 - sides[1] - sides[3] > 0.01:
            crop = sides
    xfrm = pic.find("p:spPr/a:xfrm", NS)
    rotation, flip = 0.0, (False, False)
    if xfrm is not None:
        try:
            rotation = (int(xfrm.get("rot", 0)) / 60_000) % 360
        except ValueError:
            pass
        flip = (xfrm.get("flipH") in ("1", "true"), xfrm.get("flipV") in ("1", "true"))
    return crop, rotation, flip


def _shape_id(pic) -> str | None:
    cnv = pic.find("p:nvPicPr/p:cNvPr", NS)
    return cnv.get("id") if cnv is not None else None
