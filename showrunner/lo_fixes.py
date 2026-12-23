"""Small fixes to a .pptx before LibreOffice draws it, so slides look as they do in PowerPoint/Canva.

1. Embedded fonts under their real name. Canva embeds e.g. its bold font as typeface "Canva Sans Bold",
   but the font inside is family "Canva Sans", style Bold. LibreOffice loads the embedded font under its
   family name, so "Canva Sans Bold" isn't found and a wider stand-in (Arial Black) is drawn instead.
   We rename the typeface to the family and set bold/italic on the text that uses it.
2. A little room in text boxes. Canva sizes a text box to exactly its text, with PowerPoint's letter
   spacing. LibreOffice's is a hair wider, and a title that no longer fits breaks in the middle of a word
   ("Projectio / ns"). Text boxes get 2% more width, around the same anchor (centred text stays centred).
3. Fonts that can't be downloaded (Menlo, Gotham, ...) become the free font that comes closest, not Arial.
4. A video's preview is drawn as the picture it is. LibreOffice paints a dark box behind a see-through one.

Only the copy LibreOffice converts is changed; notes and media are still read from the original.
"""
from __future__ import annotations

import re
import struct
import zipfile
from pathlib import Path

from .pptx_info import read_part

WIDEN = 0.02
_EOT_MAGIC = b"\x4c\x50"


def eot_font(data: bytes) -> tuple[str, bool, bool] | None:
    """(family, bold, italic) from an Embedded OpenType header (ppt/fonts/*.fntdata), None if it isn't one."""
    try:
        if len(data) < 90 or data[34:36] != _EOT_MAGIC:
            return None
        italic = bool(data[27])
        weight = struct.unpack_from("<I", data, 28)[0]
        size = struct.unpack_from("<H", data, 82)[0]
        family = data[84:84 + size].decode("utf-16-le").strip("\x00 ")
    except (struct.error, UnicodeDecodeError):
        return None
    return (family, weight >= 600, italic) if family else None


def font_renames(zf: zipfile.ZipFile) -> dict[str, tuple[str, bool, bool]]:
    """Embedded typefaces whose name isn't the family name of the font inside: name -> (family, bold, italic)."""
    try:
        pres = zf.read("ppt/presentation.xml").decode("utf-8")
        rels = zf.read("ppt/_rels/presentation.xml.rels").decode("utf-8")
    except KeyError:
        return {}
    targets = {}
    for rel in re.findall(r"<Relationship\b[^>]*>", rels):
        rid, target = re.search(r'\bId="([^"]+)"', rel), re.search(r'\bTarget="([^"]+)"', rel)
        if rid and target:
            targets[rid.group(1)] = target.group(1)
    renames = {}
    for block in re.findall(r"<p:embeddedFont>(.*?)</p:embeddedFont>", pres, re.S):
        typeface = re.search(r'<p:font\b[^>]*\btypeface="([^"]+)"', block)
        # The face actually used: regular if there, else whichever one was embedded.
        rid = re.search(r'<p:(?:regular|bold|italic|boldItalic)\b[^>]*\br:id="([^"]+)"', block)
        if not typeface or not rid or rid.group(1) not in targets:
            continue
        target = targets[rid.group(1)].lstrip("/")
        path = target if target.startswith("ppt/") else "ppt/" + target
        try:
            font = eot_font(zf.read(path))
        except KeyError:
            continue
        name = typeface.group(1)
        if font and font[0] != name:
            renames[name] = font
    return renames


_RPR = re.compile(r"<a:(rPr|defRPr|endParaRPr)\b([^>]*?)>(.*?)</a:\1>", re.S)


def _rename_fonts(xml: str, renames: dict[str, tuple[str, bool, bool]]) -> str:
    def run_props(m: re.Match) -> str:
        tag, attrs, body = m.groups()
        for old, (_family, bold, italic) in renames.items():
            if f'typeface="{old}"' in body:
                if bold and not re.search(r"\sb=", attrs):
                    attrs += ' b="1"'
                if italic and not re.search(r"\si=", attrs):
                    attrs += ' i="1"'
        return f"<a:{tag}{attrs}>{body}</a:{tag}>"

    xml = _RPR.sub(run_props, xml)
    for old, (family, _bold, _italic) in renames.items():
        xml = xml.replace(f'typeface="{old}"', f'typeface="{family}"')
    return xml


_SHAPE = re.compile(r"<p:sp\b[^>]*>.*?</p:sp>", re.S)
_XFRM = re.compile(r'(<a:off x=")(-?\d+)(" y="-?\d+"/>\s*<a:ext cx=")(\d+)(")')


def _widen_text_boxes(xml: str) -> str:
    def shape(m: re.Match) -> str:
        sp = m.group(0)
        body = re.search(r"<p:txBody>.*?</p:txBody>", sp, re.S)
        if not body or "<a:t>" not in body.group(0) and "<a:t " not in body.group(0):
            return sp
        if re.search(r'<a:bodyPr\b[^>]*\bwrap="none"', body.group(0)) or re.search(r'<a:bodyPr\b[^>]*\bvert="(?!horz)', body.group(0)):
            return sp  # Never wraps, or vertical text: nothing to gain.
        align = re.search(r'<a:pPr\b[^>]*\balgn="(\w+)"', body.group(0))
        align = align.group(1) if align else "l"

        def xfrm(x: re.Match) -> str:
            off, cx = int(x.group(2)), int(x.group(4))
            extra = int(cx * WIDEN)
            if align == "ctr":
                off -= extra // 2
            elif align == "r":
                off -= extra
            return f"{x.group(1)}{off}{x.group(3)}{cx + extra}{x.group(5)}"

        sp_pr = re.search(r"<p:spPr\b.*?</p:spPr>", sp, re.S)
        if not sp_pr:
            return sp  # A placeholder without its own size: leave the layout's.
        new_pr = _XFRM.sub(xfrm, sp_pr.group(0), count=1)
        return sp[:sp_pr.start()] + new_pr + sp[sp_pr.end():]

    return _SHAPE.sub(shape, xml)


_SLIDE_XML = re.compile(r"ppt/(slides|slideLayouts|slideMasters)/[^/]+\.xml$")


_NV_PR = re.compile(r"<p:nvPr\b[^>]*[^/>]>.*?</p:nvPr>|<p:nvPr>.*?</p:nvPr>", re.S)
_MEDIA_TAG = re.compile(r"<a:(?:videoFile|audioFile|quickTimeFile)\b[^>]*/>"
                        r"|<p:ext\b[^>]*>\s*<p14:media\b(?:[^>]*/>|.*?</p14:media>)\s*</p:ext>", re.S)


def _plain_previews(xml: str) -> str:
    def fix(match: re.Match) -> str:
        return re.sub(r"<p:extLst>\s*</p:extLst>", "", _MEDIA_TAG.sub("", match.group(0)))

    return _NV_PR.sub(fix, xml)


def prepare(src: Path, dest: Path, stand_ins: dict[str, tuple[str, bool, bool]] | None = None) -> Path:
    """A copy of src with the fixes above, for LibreOffice. Returns src itself if it can't be read as a .pptx."""
    try:
        with zipfile.ZipFile(src) as zin:
            renames = {**(stand_ins or {}), **font_renames(zin)}
            with zipfile.ZipFile(dest, "w") as zout:
                for info in zin.infolist():
                    data = read_part(zin, info.filename)
                    name = info.filename
                    if name.endswith(".xml") and name.startswith("ppt/"):
                        xml = data.decode("utf-8")
                        if renames:
                            xml = _rename_fonts(xml, renames)
                        if _SLIDE_XML.match(name):
                            xml = _plain_previews(_widen_text_boxes(xml))
                        data = xml.encode("utf-8")
                        compress = zipfile.ZIP_DEFLATED
                    else:
                        # Media are already compressed: storing them is much faster on 500 MB decks.
                        compress = zipfile.ZIP_DEFLATED if len(data) < 1_000_000 else zipfile.ZIP_STORED
                    out = zipfile.ZipInfo(name, date_time=info.date_time)
                    out.external_attr = info.external_attr
                    zout.writestr(out, data, compress_type=compress)
    except (zipfile.BadZipFile, OSError, UnicodeDecodeError, KeyError):
        dest.unlink(missing_ok=True)
        return src
    return dest
