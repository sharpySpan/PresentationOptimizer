"""Fixes to a .pptx before LibreOffice draws it: embedded font names (Canva) and room in text boxes."""
import re
import struct
import zipfile

from showrunner import lo_fixes


def eot(family: str, weight: int = 400, italic: bool = False) -> bytes:
    """Just enough of an Embedded OpenType header: what PowerPoint/Canva put in ppt/fonts/*.fntdata."""
    head = bytearray(82)
    head[27] = 1 if italic else 0
    struct.pack_into("<I", head, 28, weight)
    head[34:36] = b"\x4c\x50"
    name = family.encode("utf-16-le")
    return bytes(head) + struct.pack("<H", len(name)) + name + b"\x00\x00" + b"\x00" * 16


def box(text: str, x: int, cx: int, typeface: str = "Canva Sans Bold", algn: str = "ctr", body: str = "") -> str:
    return (f'<p:sp><p:nvSpPr><p:cNvPr id="2" name="T"/><p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr>'
            f'<p:spPr><a:xfrm><a:off x="{x}" y="0"/><a:ext cx="{cx}" cy="500000"/></a:xfrm></p:spPr>'
            f'<p:txBody><a:bodyPr{body}><a:spAutoFit/></a:bodyPr><a:p><a:pPr algn="{algn}"/>'
            f'<a:r><a:rPr lang="en-US" sz="9200"><a:latin typeface="{typeface}"/></a:rPr><a:t>{text}</a:t></a:r>'
            f'</a:p></p:txBody></p:sp>')


def write_deck(path, shapes: str, fonts=(("Canva Sans Bold", eot("Canva Sans", 700)), ("Neo Contact", eot("Neo Contact")))):
    rels, lst = [], []
    for n, (name, data) in enumerate(fonts, 20):
        rels.append(f'<Relationship Id="rId{n}" Target="fonts/font{n}.fntdata" '
                    f'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/font"/>')
        lst.append(f'<p:embeddedFont><p:font typeface="{name}" charset="1"/><p:regular r:id="rId{n}"/></p:embeddedFont>')
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("ppt/presentation.xml", f'<p:presentation><p:embeddedFontLst>{"".join(lst)}</p:embeddedFontLst></p:presentation>')
        z.writestr("ppt/_rels/presentation.xml.rels", f'<Relationships>{"".join(rels)}</Relationships>')
        for n, (_name, data) in enumerate(fonts, 20):
            z.writestr(f"ppt/fonts/font{n}.fntdata", data)
        z.writestr("ppt/slides/slide1.xml", f"<p:sld><p:cSld><p:spTree>{shapes}</p:spTree></p:cSld></p:sld>")
        z.writestr("ppt/media/video1.mp4", b"\x00" * 2_000_000)
    return path


def slide(path) -> str:
    with zipfile.ZipFile(path) as z:
        return z.read("ppt/slides/slide1.xml").decode()


def test_reads_the_family_inside_an_embedded_font():
    assert lo_fixes.eot_font(eot("Canva Sans", 700)) == ("Canva Sans", True, False)
    assert lo_fixes.eot_font(eot("Neo Contact")) == ("Neo Contact", False, False)
    assert lo_fixes.eot_font(eot("Serif", 400, italic=True)) == ("Serif", False, True)
    assert lo_fixes.eot_font(b"\x00\x01\x00\x00" + b"\x00" * 200) is None  # a bare TrueType font
    assert lo_fixes.eot_font(b"short") is None


def test_canva_font_names_become_the_real_family_in_bold(tmp_path):
    src = write_deck(tmp_path / "talk.pptx", box("Projections", 1000000, 6500000) + box("body", 0, 1000000, "Neo Contact"))
    out = lo_fixes.prepare(src, tmp_path / "lo-input.pptx")
    assert out == tmp_path / "lo-input.pptx"
    xml = slide(out)
    assert 'typeface="Canva Sans Bold"' not in xml
    title = re.search(r"<a:rPr[^>]*>(?:(?!</a:rPr>).)*Canva Sans\"", xml, re.S).group(0)
    assert ' b="1"' in title  # the family's bold face, not a stand-in
    body = re.search(r"<a:rPr[^>]*>(?:(?!</a:rPr>).)*Neo Contact\"", xml, re.S).group(0)
    assert " b=" not in body  # already the right name: untouched
    with zipfile.ZipFile(out) as z, zipfile.ZipFile(src) as orig:
        assert sorted(z.namelist()) == sorted(orig.namelist())
        assert z.read("ppt/media/video1.mp4") == orig.read("ppt/media/video1.mp4")
        assert z.getinfo("ppt/media/video1.mp4").compress_type == zipfile.ZIP_STORED
    assert 'typeface="Canva Sans Bold"' in slide(src)  # the original is never changed


def test_existing_bold_setting_is_kept(tmp_path):
    shapes = box("Projections", 0, 1000).replace('<a:rPr lang="en-US"', '<a:rPr lang="en-US" b="0"')
    xml = slide(lo_fixes.prepare(write_deck(tmp_path / "talk.pptx", shapes), tmp_path / "lo.pptx"))
    assert ' b="0"' in xml and ' b="1"' not in xml


def test_text_boxes_get_a_little_room_around_the_same_anchor(tmp_path):
    shapes = (box("centred", 1_000_000, 5_000_000, algn="ctr") + box("left", 1_000_000, 5_000_000, algn="l")
              + box("right", 1_000_000, 5_000_000, algn="r") + box("single line", 1_000_000, 5_000_000, body=' wrap="none"'))
    xml = slide(lo_fixes.prepare(write_deck(tmp_path / "talk.pptx", shapes), tmp_path / "lo.pptx"))
    boxes = re.findall(r'<a:off x="(-?\d+)" y="0"/><a:ext cx="(\d+)"', xml)
    extra = int(5_000_000 * lo_fixes.WIDEN)
    assert boxes == [(str(1_000_000 - extra // 2), str(5_000_000 + extra)),  # centred: both sides
                     ("1000000", str(5_000_000 + extra)),                     # left: grows to the right
                     (str(1_000_000 - extra), str(5_000_000 + extra)),       # right: grows to the left
                     ("1000000", "5000000")]                                  # never wraps: untouched


def test_shapes_without_text_or_own_size_are_left_alone(tmp_path):
    picture_frame = ('<p:sp><p:nvSpPr><p:cNvPr id="3" name="R"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
                     '<p:spPr><a:xfrm><a:off x="10" y="0"/><a:ext cx="1000" cy="1000"/></a:xfrm></p:spPr></p:sp>')
    placeholder = ('<p:sp><p:nvSpPr><p:cNvPr id="4" name="Title"/><p:cNvSpPr/><p:nvPr><p:ph type="title"/></p:nvPr>'
                   '</p:nvSpPr><p:spPr/><p:txBody><a:bodyPr/><a:p><a:r><a:t>Title</a:t></a:r></a:p></p:txBody></p:sp>')
    src = write_deck(tmp_path / "talk.pptx", picture_frame + placeholder, fonts=())
    assert slide(lo_fixes.prepare(src, tmp_path / "lo.pptx")) == slide(src)


def test_a_file_that_is_not_a_pptx_is_used_as_it_is(tmp_path):
    src = tmp_path / "talk.pptx"
    src.write_bytes(b"not a zip")
    assert lo_fixes.prepare(src, tmp_path / "lo.pptx") == src
    assert not (tmp_path / "lo.pptx").exists()


def test_a_video_preview_becomes_a_plain_picture():
    media = ('<a:videoFile r:link="rId1"/><p:extLst><p:ext uri="{DAA4B4D4}"><p14:media xmlns:p14="x" r:embed="rId2">'
             '<p14:trim st="5"/></p14:media></p:ext></p:extLst>')
    around = '<p:nvPr/><p:nvPr userDrawn="1"><p:ph type="title"/></p:nvPr><p:nvPr>{}</p:nvPr><p:blipFill/>'
    assert lo_fixes._plain_previews(around.format(media)) == around.format("")
    kept = '<p:extLst><p:ext uri="other"><p14:modId/></p:ext></p:extLst>'
    assert lo_fixes._plain_previews(around.format(kept)) == around.format(kept)
