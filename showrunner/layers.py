"""Slides in layers: the parts of a slide that need to stay above a video, or that appear one by one.

Normally a slide is one picture with its videos drawn on top. That goes wrong when something on the slide lies
over a video (a title, a photo, another video): the playing video would cover it. And builds need their
shapes apart. So for those slides only:

  plan()        cuts the slide into layers, from the back to the front: at every video/GIF and animated shape
  write_deck()  a small extra .pptx with one slide per layer (transparent ones twice: on white and on black,
                which gives the exact transparency with every converter)
  render()      turns its PDF into cropped, transparent PNGs, and checks that they add up to the same picture
                as the normal slide. If not, the slide simply stays one picture.
"""
from __future__ import annotations

import copy
import math
import posixpath
import re
import threading
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree

P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
CT = "{http://schemas.openxmlformats.org/package/2006/content-types}"
MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"

WIDTH = 2560          # pixels across for a full-slide layer: sharp on a full-HD beamer, good on 4K
MAX_LAYERS = 60       # per slide; more than that is not worth the time and memory
WHITE, BLACK = "FFFFFF", "000000"


@dataclass
class Unit:
    """A shape (or a group that is never cut) in the slide's stack."""
    path: tuple[int, ...]                       # child positions from the shape tree down
    ids: set[str]
    rect: tuple[float, float, float, float] | None  # slide fractions, None = unknown
    media: list[int] = field(default_factory=list)  # which of the slide's media sit in it
    texts: list[str] = field(default_factory=list)  # its paragraphs


@dataclass
class Spec:
    """One layer to draw."""
    units: list[Unit]
    base: bool = False                          # the slide's background and everything behind the first cut
    target: str | None = None                   # the animated shape
    part: str = "all"                           # "all" / "body" (shape without its text) / "text"
    ranges: list[tuple[int, int]] = field(default_factory=list)  # text built paragraph by paragraph
    media: list[int] = field(default_factory=list)


def _local(node) -> str:
    return node.tag.rsplit("}", 1)[-1]


SHAPES = {"sp", "pic", "graphicFrame", "cxnSp", "contentPart", "AlternateContent", "grpSp"}


def _shape_ids(node) -> set[str]:
    return {c.get("id") for c in node.iter(f"{P}cNvPr")}


def _own_id(node) -> str | None:
    cnv = node.find(f"{P}nvGrpSpPr/{P}cNvPr")
    return cnv.get("id") if cnv is not None else None


def _bounds(node, place, cx, cy):
    """Where the shape is, at most (turned shapes: the circle around them). None if it follows the layout."""
    if _local(node) == "AlternateContent":
        node = next(iter(next(iter(node), node)), node)
    xfrm = node.find(f"{P}grpSpPr/{A}xfrm")
    if xfrm is None:
        xfrm = node.find(f"{P}spPr/{A}xfrm")
    if xfrm is None:
        xfrm = node.find(f"{P}xfrm")
    off, ext = (xfrm.find(f"{A}off"), xfrm.find(f"{A}ext")) if xfrm is not None else (None, None)
    if off is None or ext is None:
        return None
    ox, oy, sx, sy = place
    x, y = ox + int(off.get("x", 0)) * sx, oy + int(off.get("y", 0)) * sy
    w, h = int(ext.get("cx", 0)) * sx, int(ext.get("cy", 0)) * sy
    return (x / cx, y / cy, w / cx, h / cy), int(xfrm.get("rot", 0) or 0) % 21_600_000 != 0


def _around(rect, turned, aspect):
    x, y, w, h = rect
    if not turned:
        return rect
    r = math.hypot(w * aspect, h) / 2  # in slide heights
    return x + w / 2 - r / aspect, y + h / 2 - r, 2 * r / aspect, 2 * r


def overlap(a, b) -> bool:
    if a is None or b is None:
        return True  # Unknown place: play it safe.
    slack = 0.002
    return (min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]) > slack
            and min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]) > slack)


def _units(tree, media_nodes: dict, targets: set[str], cx, cy) -> list[tuple[Unit, tuple]]:
    from .pptx_info import IDENTITY, group_place

    found = []

    def walk(parent, path, place):
        for n, node in enumerate(parent):
            if _local(node) not in SHAPES:
                continue
            ids = _shape_ids(node)
            media = [i for pic, i in media_nodes.items() if any(d is pic for d in node.iter())]
            if _local(node) == "grpSp" and _own_id(node) not in targets and (media or ids & targets):
                walk(node, path + (n,), group_place(node, place))  # Cut through this group.
                continue
            bounds = _bounds(node, place, cx, cy)
            rect = bounds[0] if bounds else None
            texts = ["".join(t.text or "" for t in p.iter(f"{A}t")) for p in node.iterfind(f"{P}txBody/{A}p")]
            around = _around(*bounds, cx / cy) if bounds else None
            found.append((Unit(path + (n,), ids, rect, media, texts), around))

    walk(tree, (), IDENTITY)
    return found


def plan(tree, media: list[tuple], steps, cx: int, cy: int) -> list[Spec] | None:
    """The layers of a slide, or None when one picture will do.
    media: (its p:pic, its MediaRef) in slide order."""
    moving = [(n, pic, ref) for n, (pic, ref) in enumerate(media) if ref.kind in ("video", "gif")]
    ids = _shape_ids(tree)
    targets = {b.spid for s in steps for b in s.behaviours} & ids
    if not moving and not targets:
        return None
    found = _units(tree, {pic: n for n, pic, _ref in moving}, targets, cx, cy)
    units = [u for u, _ in found]
    if not targets:
        covered = any(overlap(found[i][1], around)
                      for i, u in enumerate(units) if u.media for _, around in found[i + 1:])
        hides = any(ref.hide_when_stopped and not ref.fullscreen for _, _, ref in moving)
        if not covered and not hides:
            return None

    specs = [Spec([], base=True)]
    for unit in units:
        target = next((t for t in targets if t in unit.ids), None)
        if target is None and not unit.media:
            if specs[-1].target is None and not specs[-1].media:
                specs[-1].units.append(unit)
            else:
                specs.append(Spec([unit]))
            continue
        mine = [b for s in steps for b in s.behaviours if b.spid == target] if target else []
        ranges = sorted({b.para for b in mine if b.para})
        if (ranges or any(b.background for b in mine)) and unit.texts:
            specs.append(Spec([unit], target=target, part="body"))
            specs.append(Spec([unit], target=target, part="text", ranges=ranges))
        else:
            specs.append(Spec([unit], target=target, media=unit.media))
    return specs if len(specs) <= MAX_LAYERS else None


# --- writing the extra deck --------------------------------------------------------

_NAMESPACES = threading.Lock()  # ElementTree keeps its prefixes in one global table.


def _to_xml(root, source: bytes) -> bytes:
    """Written with the prefixes of the original: 'mc:Ignorable="p14"' only works if p14 is still declared."""
    declared = dict(re.findall(rb'xmlns:([\w.-]+)="([^"]+)"', source))
    from .pptx_info import STRICT

    declared = {k.decode(): STRICT.get(v, v).decode() for k, v in declared.items()}
    with _NAMESPACES:
        for prefix, uri in declared.items():
            if not re.fullmatch(r"ns\d+|xml", prefix):
                ElementTree.register_namespace(prefix, uri)
        text = ElementTree.tostring(root, encoding="unicode")
    if root.tag.startswith((REL, CT)):  # The package's own lists: PowerPoint and LibreOffice want no prefix there.
        prefix = re.match(r"<(\w+):", text)
        if prefix:
            name = prefix.group(1)
            text = text.replace(f"<{name}:", "<").replace(f"</{name}:", "</").replace(f"xmlns:{name}=", "xmlns=")
    end = text.index(">")
    end -= text[end - 1] == "/"
    needed = set((root.get(f"{MC}Ignorable") or "").split())
    for node in root.iter(f"{MC}Choice"):
        needed |= set((node.get("Requires") or "").split())
    missing = "".join(f' xmlns:{p}="{declared[p]}"' for p in sorted(needed)
                      if p in declared and f"xmlns:{p}=" not in text)
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n' + text[:end] + missing + text[end:]).encode()


def _plain_picture(node):
    """A video becomes the still picture that PowerPoint shows until it plays."""
    for nvpr in node.iter(f"{P}nvPr"):
        for child in list(nvpr):
            if _local(child) in ("videoFile", "audioFile", "extLst", "quickTimeFile", "wavAudioFile"):
                nvpr.remove(child)


_FILLS = {"noFill", "solidFill", "gradFill", "blipFill", "pattFill", "grpFill"}
_AFTER_FILL = {"ln", "effectLst", "effectDag", "scene3d", "sp3d", "extLst"}


def _only_text(shape):
    """No fill, no outline, no shadow: just the text, in the same place."""
    props = shape.find(f"{P}spPr")
    if props is None:
        return
    for child in list(props):
        if _local(child) in _FILLS | {"ln", "effectLst", "effectDag", "scene3d", "sp3d"}:
            props.remove(child)
    at = next((n for n, c in enumerate(props) if _local(c) in _AFTER_FILL), len(props))
    line = ElementTree.Element(f"{A}ln")
    ElementTree.SubElement(line, f"{A}noFill")
    for n, node in enumerate((ElementTree.Element(f"{A}noFill"), line, ElementTree.Element(f"{A}effectLst"))):
        props.insert(at + n, node)


def _without_text(shape):
    body = shape.find(f"{P}txBody")
    if body is None:
        return
    props = body.find(f"{A}bodyPr")
    if props is not None:
        for child in list(props):
            if _local(child) in ("spAutoFit", "normAutofit"):
                props.remove(child)  # The empty box must not shrink around its text.
    for para in body.findall(f"{A}p"):
        for child in list(para):
            if _local(child) in ("r", "fld", "br"):
                para.remove(child)
        props = para.find(f"{A}pPr")
        if props is not None:
            for child in list(props):
                if _local(child).startswith("bu"):
                    props.remove(child)


def _node(tree, path):
    for n in path:
        tree = tree[n]
    return tree


def _layer_slide(root, spec: Spec, number: int, back: str | None):
    root = copy.deepcopy(root)
    for tag in ("timing", "transition"):
        for child in [c for c in root if _local(c) == tag or (_local(c) == "AlternateContent" and
                                                              any(_local(d) == tag for d in c.iter()))]:
            root.remove(child)
    slide = root.find(f"{P}cSld")
    tree = slide.find(f"{P}spTree")
    if spec.part == "body":
        _without_text(_node(tree, spec.units[0].path))
    elif spec.part == "text":
        _only_text(_node(tree, spec.units[0].path))
    wanted = [u.path for u in spec.units]

    def trim(parent, path):
        for n, node in reversed(list(enumerate(parent))):
            here = path + (n,)
            if _local(node) not in SHAPES or here in wanted:
                continue
            if any(w[:len(here)] == here for w in wanted):
                trim(node, here)
            else:
                parent.remove(node)

    trim(tree, ())
    _plain_picture(tree)
    for parent in tree.iter():  # A slide number shows the number it had, not the place in this extra deck.
        for n, node in enumerate(parent):
            if node.tag == f"{A}fld" and (node.get("type") or "") == "slidenum":
                run = ElementTree.Element(f"{A}r")
                run.extend([c for c in node if _local(c) in ("rPr", "t")])
                text = run.find(f"{A}t")
                if text is not None:
                    text.text = str(number)
                parent[n] = run
    if back is not None:
        root.set("showMasterSp", "0")
        old = slide.find(f"{P}bg")
        if old is not None:
            slide.remove(old)
        bg = ElementTree.Element(f"{P}bg")
        fill = ElementTree.SubElement(ElementTree.SubElement(bg, f"{P}bgPr"), f"{A}solidFill")
        ElementTree.SubElement(fill, f"{A}srgbClr", val=back)
        ElementTree.SubElement(bg[0], f"{A}effectLst")
        slide.insert(0, bg)
    root.set("show", "1")
    return root


_MEDIA = re.compile(r"\.(mp4|m4v|mov|wmv|avi|mkv|webm|mpe?g|asf|flv|mp3|m4a|aac|wav|aiff?|caf|wma|ogg|flac|midi?)$", re.I)


def write_deck(source: Path, plans: dict[int, tuple[str, int, list[Spec]]], dest: Path) -> list[tuple[int, int, str | None]]:
    """plans: slide index -> (its part in the zip, its number, its layers).
    Returns what is on each slide of the new deck: (slide index, layer index, background or None for the base)."""
    from .pptx_info import _xml, read_part

    pages = []
    with zipfile.ZipFile(source) as zin, zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as zout:
        names = set(zin.namelist())
        slides, targets = [], set()
        for index, (part, number, specs) in plans.items():
            raw = zin.read(part)
            root = _xml(zin, part)
            rels_part = posixpath.join(posixpath.dirname(part), "_rels", posixpath.basename(part) + ".rels")
            rels = _xml(zin, rels_part) if rels_part in names else ElementTree.Element(f"{REL}Relationships")
            for rel in list(rels):
                kind = rel.get("Type", "").rsplit("/", 1)[-1]
                if kind == "slide":  # A link to another slide, which isn't in this deck.
                    rel.set("Type", rel.get("Type").rsplit("/", 1)[0] + "/hyperlink")
                    rel.set("Target", "https://localhost/")
                    rel.set("TargetMode", "External")
                elif kind in ("notesSlide", "video", "audio", "media", "comments", "tags"):
                    rels.remove(rel)
            for link in root.iter():
                if _local(link) in ("hlinkClick", "hlinkHover", "hlinkMouseOver"):
                    link.attrib.pop("action", None)
            kept = {rel.get("Id") for rel in rels}
            for parent in list(root.iter()):  # 'Play' links on videos and the like: they point nowhere now.
                for link in list(parent):
                    if _local(link) in ("hlinkClick", "hlinkHover", "hlinkMouseOver") and link.get(f"{R}id") not in kept:
                        parent.remove(link)
                    elif _local(link) == "custDataLst":
                        parent.remove(link)
            rels_xml = _to_xml(rels, b"")
            targets |= {rel.get("Target", "") for rel in rels}
            for layer, spec in enumerate(specs):
                for back in ((None,) if spec.base else (WHITE, BLACK)):
                    name = f"layer{len(pages) + 1}.xml"
                    slides.append(name)
                    zout.writestr(f"ppt/slides/{name}", _to_xml(_layer_slide(root, spec, number, back), raw))
                    zout.writestr(f"ppt/slides/_rels/{name}.rels", rels_xml)
                    pages.append((index, layer, back))

        dropped = {n for n in names if n.startswith(("ppt/slides/", "ppt/notesSlides/", "ppt/comments/", "ppt/tags/"))
                   or _MEDIA.search(n)}
        # Photos of the other slides: a deck can hold hundreds of MB of them.
        needed = {posixpath.normpath(posixpath.join("ppt/slides", t)) for t in targets}
        for name in names - dropped:
            if name.endswith(".rels"):
                folder = posixpath.dirname(posixpath.dirname(name))
                needed |= {posixpath.normpath(posixpath.join(folder, rel.get("Target", ""))) for rel in _xml(zin, name)}
        dropped |= {n for n in names if n.startswith("ppt/media/") and n not in needed}
        types = _xml(zin, "[Content_Types].xml")
        for node in list(types):
            if (node.get("PartName") or "").lstrip("/") in dropped:
                types.remove(node)
        for name in slides:
            ElementTree.SubElement(types, f"{CT}Override", PartName=f"/ppt/slides/{name}", ContentType=(
                "application/vnd.openxmlformats-officedocument.presentationml.slide+xml"))
        pres_rels = _xml(zin, "ppt/_rels/presentation.xml.rels")
        for rel in list(pres_rels):
            target = posixpath.normpath(posixpath.join("ppt", rel.get("Target", ""))) \
                if not rel.get("Target", "").startswith("/") else rel.get("Target")[1:]
            if target in dropped:
                pres_rels.remove(rel)
        slide_type = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide"
        pres = _xml(zin, "ppt/presentation.xml")
        id_list = pres.find(f"{P}sldIdLst")
        for node in list(id_list):
            id_list.remove(node)
        for n, name in enumerate(slides):
            ElementTree.SubElement(pres_rels, f"{REL}Relationship", Id=f"rIdLayer{n}", Type=slide_type,
                                   Target=f"slides/{name}")
            ElementTree.SubElement(id_list, f"{P}sldId", {"id": str(1000 + n), f"{R}id": f"rIdLayer{n}"})
        for node in [c for c in pres if _local(c) in ("extLst", "custShowLst", "custDataLst")]:
            pres.remove(node)  # Sections and custom shows name the original slides.
        changed = {"[Content_Types].xml": _to_xml(types, b""),
                   "ppt/_rels/presentation.xml.rels": _to_xml(pres_rels, b""),
                   "ppt/presentation.xml": _to_xml(pres, zin.read("ppt/presentation.xml"))}
        for name in zin.namelist():
            if name in dropped:
                continue
            if name in changed:
                zout.writestr(name, changed[name])
            elif name.startswith("ppt/") and name.endswith(".rels"):
                zout.writestr(name, _drop_media_rels(zin.read(name)))
            elif name != "docProps/app.xml" or b"<TitlesOfParts" not in zin.read(name):
                zout.writestr(name, read_part(zin, name))
            else:
                zout.writestr(name, re.sub(rb"<(TitlesOfParts|HeadingPairs)>.*?</\1>", b"", zin.read(name), flags=re.S))
    return pages


def _drop_media_rels(xml: bytes) -> bytes:
    """Layouts and masters can hold a video too."""
    return re.sub(rb"<Relationship\b[^>]*/relationships/(?:video|audio|media)\"[^>]*/>", b"", xml)


# --- pictures ----------------------------------------------------------------------

_INVERT = bytes(255 - n for n in range(256))


def _image(doc, page: int, width: int, clip=None):
    """The page (or a part of it) as an opaque QImage. clip: fractions of the page; image.offset() = its place."""
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QImage

    from .pdf import fitz

    sheet = doc[page]
    zoom = width / sheet.rect.width
    area = None
    if clip:
        r = sheet.rect
        area = fitz.Rect(r.x0 + clip[0] * r.width, r.y0 + clip[1] * r.height,
                         r.x0 + clip[2] * r.width, r.y0 + clip[3] * r.height)
    pix = sheet.get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=area, alpha=False)
    image = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format_RGB888).convertToFormat(QImage.Format_RGB32)
    image.setOffset(QPoint(pix.x, pix.y))
    return image


def _alpha(on_white, on_black) -> bytes:
    """How solid each pixel is: a solid one looks the same on white and on black, an empty one shows the paper."""
    from PySide6.QtGui import QPainter

    difference = on_white.copy()
    painter = QPainter(difference)
    painter.setCompositionMode(QPainter.CompositionMode_Difference)
    painter.drawImage(0, 0, on_black)
    painter.end()
    return bytes(difference.constBits())[1::4].translate(_INVERT)


def _content_box(alpha: bytes, width: int, height: int, threshold: int = 8):
    """The part with something in it (left, top, right, bottom in pixels), None when empty."""
    empty = bytes(range(threshold))
    left, right, top, bottom = width, 0, None, 0
    for y in range(height):
        row = alpha[y * width:(y + 1) * width]
        start = width - len(row.lstrip(empty))
        if start == width:
            continue
        top = y if top is None else top
        bottom = y + 1
        left, right = min(left, start), max(right, len(row.rstrip(empty)))
    return (left, top, right, bottom) if top is not None else None


def _transparent(doc, white_page: int, black_page: int):
    """(picture with transparency, its place as slide fractions x, y, w, h), or None if the layer is empty."""
    from PySide6.QtGui import QImage, QPainter

    small = 480
    on_white, on_black = _image(doc, white_page, small), _image(doc, black_page, small)
    if on_white.size() != on_black.size():
        raise ValueError("layer pages differ in size")
    w, h = on_white.width(), on_white.height()
    box = _content_box(_alpha(on_white, on_black), w, h)
    if box is None:
        return None
    clip = (max(0.0, (box[0] - 2) / w), max(0.0, (box[1] - 2) / h), min(1.0, (box[2] + 2) / w), min(1.0, (box[3] + 2) / h))
    on_white, on_black = _image(doc, white_page, WIDTH, clip), _image(doc, black_page, WIDTH, clip)
    w, h, corner = on_white.width(), on_white.height(), on_white.offset()
    alpha = _alpha(on_white, on_black)
    # The picture on black is the colour already multiplied by the transparency; rounding may never lift it above.
    limit = QImage(alpha, w, h, w, QImage.Format_Grayscale8).convertToFormat(QImage.Format_RGB32)
    painter = QPainter(on_black)
    painter.setCompositionMode(QPainter.CompositionMode_Darken)
    painter.drawImage(0, 0, limit)
    painter.end()
    pixels = bytearray(on_black.constBits())
    pixels[3::4] = alpha
    image = QImage(bytes(pixels), w, h, w * 4, QImage.Format_ARGB32_Premultiplied).copy()
    page = doc[white_page].rect
    full_h = WIDTH * page.height / page.width
    return image, (corner.x() / WIDTH, corner.y() / full_h, w / WIDTH, h / full_h)


def paragraph_rows(doc, page: int, texts: list[str]) -> list[tuple[float, float]] | None:
    """Top and bottom (page fractions) of each paragraph of the only text on this page. None when unsure:
    turned or multi-column text, or text that can't be matched."""
    sheet = doc[page]
    lines = []
    for block in sheet.get_text("dict")["blocks"]:
        for line in block.get("lines", ()):
            if abs(line["dir"][1]) > 0.01 or line["dir"][0] < 0:
                return None
            lines.append((line["bbox"], "".join(s["text"] for s in line["spans"])))
    lines.sort(key=lambda item: (item[0][1] + item[0][3]) / 2)
    rows: list[list] = []  # pieces of the same row (a bullet and its text) belong together
    for (x0, y0, x1, y1), text in lines:
        if rows and (y0 + y1) / 2 < rows[-1][1] - (y1 - y0) * 0.25:
            rows[-1][1] = max(rows[-1][1], y1)
            rows[-1][0] = min(rows[-1][0], y0)
            rows[-1][2].append((x0, text))
        else:
            rows.append([y0, y1, [(x0, text)]])

    def bare(text):
        return re.sub(r"[\W_]+", "", text).casefold()

    found, at = [], 0
    height = sheet.rect.height
    for text in texts:
        wanted = bare(text)
        if not wanted:
            found.append(None)
            continue
        got, first, last = "", None, 0.0
        while at < len(rows) and len(got) < len(wanted):
            row = bare("".join(t for _, t in sorted(rows[at][2])))
            got += row
            if row:
                first = rows[at][0] if first is None else first
                last = rows[at][1]
            at += 1
        if first is None or wanted not in got or len(got) > len(wanted) + 4:  # + 4: a number in front ("12.")
            return None
        found.append((first / height, last / height))
    return found if any(found) else None


def cut_rows(rows: list, ranges: list[tuple[int, int]]) -> list[tuple[int | None, float, float]]:
    """Horizontal strips: (which range, or None for paragraphs that aren't built, top, bottom)."""
    strips = []
    for n, row in enumerate(rows):
        if row is None:
            continue
        owner = next((i for i, (st, end) in enumerate(ranges) if st <= n <= end), None)
        if strips and strips[-1][0] == owner:
            strips[-1][2] = row[1]
        else:
            strips.append([owner, row[0], row[1]])
    for a, b in zip(strips, strips[1:]):
        a[2] = b[1] = (a[2] + b[1]) / 2
    if strips:
        strips[0][1], strips[-1][2] = -1.0, 2.0  # Everything above and below goes with the first and last.
    return [tuple(s) for s in strips]


def _same_picture(flat, images: list[tuple]) -> bool:
    """Do the layers, stacked, look like the normal slide? Small differences (soft edges) are fine."""
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QImage, QPainter

    stacked = QImage(flat.size(), QImage.Format_RGB32)
    stacked.fill(0)
    painter = QPainter(stacked)
    painter.setRenderHint(QPainter.SmoothPixmapTransform)
    w, h = flat.width(), flat.height()
    for image, (x, y, iw, ih) in images:
        target = QRectF(x * w, y * h, iw * w, ih * h)
        small = image.scaled(max(1, round(target.width())), max(1, round(target.height())), Qt.IgnoreAspectRatio,
                             Qt.SmoothTransformation)
        painter.drawImage(target, small, QRectF(small.rect()))
    painter.end()
    # Compared small: resampling a photo or thin lines differs a little everywhere, a missing shape doesn't hide.
    stacked, flat = (i.scaledToWidth(240, Qt.SmoothTransformation).convertToFormat(QImage.Format_RGB32)
                     for i in (stacked, flat))
    painter = QPainter(stacked)
    painter.setCompositionMode(QPainter.CompositionMode_Difference)
    painter.drawImage(0, 0, flat)
    painter.end()
    levels = Counter(bytes(stacked.constBits())[1::4])
    total = sum(levels.values())
    average = sum(level * n for level, n in levels.items()) / total
    far_off = sum(n for level, n in levels.items() if level > 40) / total
    return average < 5 and far_off < 0.02


def render(pdf: Path, pages: list, plans: dict[int, tuple[str, int, list[Spec]]], flat_pdf: Path, folder: Path
           ) -> dict[int, list[dict]]:
    """The layers of every slide that came out right: slide index -> [{file, rect, target, part, range, media}]."""
    from PySide6.QtCore import Qt

    from .pdf import open_pdf

    result = {}
    with open_pdf(pdf) as doc, open_pdf(flat_pdf) as flat_doc:
        if doc.page_count != len(pages):
            raise ValueError(f"{doc.page_count} layer pages instead of {len(pages)}")
        where = {(index, layer, back): n for n, (index, layer, back) in enumerate(pages)}
        for index, (_part, _number, specs) in plans.items():
            made = []
            for layer, spec in enumerate(specs):
                about = {"target": spec.target, "part": spec.part, "range": None, "media": spec.media,
                         "box": list(spec.units[0].rect) if spec.target and spec.units[0].rect else None}
                if spec.base:
                    made.append((_image(doc, where[index, layer, None], WIDTH), (0.0, 0.0, 1.0, 1.0), about))
                    continue
                white, black = where[index, layer, WHITE], where[index, layer, BLACK]
                drawn = _transparent(doc, white, black)
                if drawn is None:
                    if spec.media:  # A video without a still picture: only its place in the stack matters.
                        made.append((None, tuple(spec.units[0].rect or (0, 0, 1, 1)), about))
                    continue
                image, rect = drawn
                rows = paragraph_rows(doc, white, spec.units[0].texts) if spec.ranges else None
                if not rows:
                    if spec.ranges:
                        about["range"] = "all"  # Can't tell the paragraphs apart: the text comes in one go.
                    made.append((image, rect, about))
                    continue
                for owner, top, bottom in cut_rows(rows, spec.ranges):
                    y0 = max(0, min(image.height(), round((top - rect[1]) / rect[3] * image.height())))
                    y1 = max(0, min(image.height(), round((bottom - rect[1]) / rect[3] * image.height())))
                    if y1 <= y0:
                        continue
                    strip = image.copy(0, y0, image.width(), y1 - y0)
                    place = (rect[0], rect[1] + rect[3] * y0 / image.height(), rect[2], rect[3] * (y1 - y0) / image.height())
                    made.append((strip, place, {
                        **about, "range": spec.ranges[owner] if owner is not None else None, "box": None}))
            # Drawn at the same size as the layers: image edges fall on other pixels at other sizes.
            flat = _image(flat_doc, index, WIDTH).scaledToWidth(640, Qt.SmoothTransformation)
            if not _same_picture(flat, [(image, rect) for image, rect, _ in made if image is not None]):
                continue
            layers = []
            for n, (image, rect, about) in enumerate(made):
                name = None
                if image is not None:
                    name = f"slide{index + 1}-{n}.png"
                    if not image.save(str(folder / name), "PNG", 80):  # 80: quick to write, still lossless
                        raise OSError(f"couldn't write {name}")
                layers.append({"file": name, "rect": list(rect), **about})
            result[index] = layers
    return result
