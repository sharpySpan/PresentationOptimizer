"""Fonts a deck uses that this computer can't draw: warned about while preparing."""
import struct
import zipfile

from showrunner import fonts, libreoffice
from test_lo_fixes import eot  # noqa: E402


def ttf(*names: tuple[int, str], collection: bool = False) -> bytes:
    """A font file with only a 'name' table: (name id, text) records, Windows platform (UTF-16BE)."""
    strings = b"".join(text.encode("utf-16-be") for _id, text in names)
    records, pos = b"", 0
    for name_id, text in names:
        size = len(text.encode("utf-16-be"))
        records += struct.pack(">6H", 3, 1, 0x409, name_id, size, pos)
        pos += size
    table = struct.pack(">HHH", 0, len(names), 6 + len(records)) + records + strings
    base = 16 if collection else 0
    font = struct.pack(">IHHHH", 0x00010000, 1, 16, 0, 0) + struct.pack(">4sIII", b"name", 0, base + 28, len(table)) + table
    if collection:
        return b"ttcf" + struct.pack(">II", 0x00010000, 1) + struct.pack(">I", 16) + font
    return font


def test_reads_family_names_from_font_files(tmp_path):
    (tmp_path / "a.ttf").write_bytes(ttf((1, "Poppins"), (4, "Poppins Bold"), (2, "Bold")))
    assert fonts.font_names(tmp_path / "a.ttf") == {"poppins", "poppins bold"}
    (tmp_path / "b.otf").write_bytes(ttf((1, "Segoe UI Semibold"), (16, "Segoe UI")))
    assert fonts.font_names(tmp_path / "b.otf") == {"segoe ui semibold", "segoe ui"}
    (tmp_path / "c.ttc").write_bytes(ttf((1, "Cambria Math"), collection=True))
    assert fonts.font_names(tmp_path / "c.ttc") == {"cambria math"}
    (tmp_path / "broken.ttf").write_bytes(b"\x00\x01")
    assert fonts.font_names(tmp_path / "broken.ttf") == set()


def deck(path, slide_fonts=(), theme=("Aptos Display", "Aptos"), embedded=()):
    runs = "".join(f'<a:r><a:rPr><a:latin typeface="{f}"/></a:rPr><a:t>x</a:t></a:r>' for f in slide_fonts)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("ppt/slides/slide1.xml", f"<p:sld><a:p>{runs}</a:p></p:sld>")
        z.writestr("ppt/slideMasters/slideMaster1.xml",
                   '<p:sldMaster><a:latin typeface="+mj-lt"/><a:latin typeface="+mn-lt"/></p:sldMaster>')
        z.writestr("ppt/theme/theme1.xml",
                   f'<a:theme><a:majorFont><a:latin typeface="{theme[0]}"/></a:majorFont>'
                   f'<a:minorFont><a:latin typeface="{theme[1]}"/></a:minorFont></a:theme>')
        rels = "".join(f'<Relationship Id="rId{n}" Target="fonts/font{n}.fntdata"/>' for n, _ in enumerate(embedded))
        lst = "".join(f'<p:embeddedFont><p:font typeface="{name}"/><p:regular r:id="rId{n}"/></p:embeddedFont>'
                      for n, (name, _family) in enumerate(embedded))
        z.writestr("ppt/presentation.xml", f"<p:presentation><p:embeddedFontLst>{lst}</p:embeddedFontLst></p:presentation>")
        z.writestr("ppt/_rels/presentation.xml.rels", f"<Relationships>{rels}</Relationships>")
        for n, (_name, family) in enumerate(embedded):
            z.writestr(f"ppt/fonts/font{n}.fntdata", eot(family, 700))
    return path


def test_lists_fonts_that_are_neither_installed_nor_embedded(tmp_path):
    path = deck(tmp_path / "talk.pptx", ["Poppins", "Canva Sans Bold", "Calibri", "Arial", "Segoe UI"],
                embedded=[("Canva Sans Bold", "Canva Sans")])
    with zipfile.ZipFile(path) as z:
        used, embedded = fonts.deck_fonts(z)
    assert used == {"Poppins", "Canva Sans Bold", "Calibri", "Arial", "Segoe UI", "Aptos Display", "Aptos"}
    assert embedded == {"Canva Sans Bold", "Canva Sans"}
    # Calibri and Arial: LibreOffice's same-width Carlito / Liberation Sans will do.
    available = frozenset({"segoe ui", "carlito", "liberation sans"})
    assert fonts.missing(path, available) == ["Aptos", "Aptos Display", "Poppins"]
    assert fonts.missing(path, available | {"aptos", "aptos display", "poppins"}) == []


def test_warning_names_the_fonts(tmp_path, monkeypatch):
    monkeypatch.setattr(fonts, "installed", lambda: frozenset({"aptos", "aptos display"}))
    assert fonts.warning(deck(tmp_path / "ok.pptx")) is None
    one = fonts.warning(deck(tmp_path / "one.pptx", ["Poppins"]))
    assert one.startswith("Font not on this computer or in the file: Poppins.")
    many = fonts.warning(deck(tmp_path / "many.pptx", [f"Font {n}" for n in range(8)]))
    assert many.startswith("Fonts not on this computer or in the file: Font 0, Font 1") and "and 2 more" in many
    assert fonts.warning(tmp_path / "missing.pptx") is None


def test_libreoffices_own_fonts_are_put_where_it_loads_them(tmp_path):
    root = tmp_path / "libreoffice"
    (root / "Fonts").mkdir(parents=True)
    (root / "Fonts" / "Carlito-Regular.ttf").write_bytes(b"font")
    (root / "Fonts" / "desktop.ini").write_text("x")
    libreoffice.place_fonts(root, root)
    target = root / "share" / "fonts" / "truetype"
    assert [p.name for p in target.iterdir()] == ["Carlito-Regular.ttf"]
    libreoffice.place_fonts(root, root)  # again: nothing changes, nothing fails
    assert (target / "Carlito-Regular.ttf").read_bytes() == b"font"
