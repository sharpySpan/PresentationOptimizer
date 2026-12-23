"""Missing fonts are fetched by name and saved under the name the deck uses."""
import struct
import urllib.parse

import pytest

from showrunner import font_store, fonts, lo_fixes
from test_fonts import deck


def sfnt(**tables) -> bytes:
    body = {"name": b"\0" * 6, "OS/2": b"\0" * 96, "head": b"\0" * 54, "cmap": b"\0" * 4, **tables}
    at, directory, data = 12 + 16 * len(body), b"", b""
    for tag in sorted(body):
        directory += struct.pack(">4sIII", tag.encode(), 0, at + len(data), len(body[tag]))
        data += body[tag] + b"\0" * (-len(body[tag]) % 4)
    return b"\0\1\0\0" + struct.pack(">4H", len(body), 0, 0, 0) + directory + data


@pytest.fixture
def store(tmp_path, monkeypatch):
    """Google Fonts with one family in it, and an empty font folder."""
    asked = []

    def get(url):
        asked.append(url)
        if url.startswith(font_store.FILES):
            return sfnt()
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        family, weights = query["family"].split(":")
        if family != "Poppins":
            raise LookupError(family)
        return "".join(
            "@font-face { font-family: 'Poppins'; font-style: %s; font-weight: %s; src: url(%spoppins/%s.ttf) format('truetype'); }\n"
            % ("italic" if "italic" in w else "normal", w.replace("italic", ""), font_store.FILES, w)
            for w in weights.split(",")).encode()

    monkeypatch.delenv(font_store.OFF, raising=False)
    monkeypatch.setattr(font_store, "_get", get)
    monkeypatch.setattr(font_store, "folder", lambda: tmp_path / "fonts")
    monkeypatch.setattr(font_store, "switch_on", lambda paths=None: None)
    monkeypatch.setattr(font_store, "_unknown", set())
    monkeypatch.setattr(font_store, "_offline", False)
    return asked


def test_what_a_font_name_can_mean():
    assert font_store.readings("Archivo Black")[0] == ("Archivo Black", None, False)
    assert ("Poppins", 700, False) in font_store.readings("Poppins Bold")
    assert font_store.readings("Montserrat Semi-Bold Italic")[-1] == ("Montserrat", 600, True)
    assert ("Open Sans", None, False) in font_store.readings("Open Sans 1")
    assert font_store.readings("Bold")[-1] == ("Bold", None, False)


def test_saved_under_the_name_in_the_deck(store, tmp_path):
    assert font_store.ensure(["Poppins", "Poppins Semi-Bold", "Canva Sans"]) == ["Poppins", "Poppins Semi-Bold"]
    folder = tmp_path / "fonts"
    assert sorted(p.name for p in folder.iterdir()) == sorted(
        f"{name}-{s}.ttf" for name in ("Poppins", "Poppins Semi-Bold") for s in ("R", "B", "I", "BI"))
    assert "poppins semi-bold" in fonts.font_names(folder / "Poppins Semi-Bold-R.ttf")
    assert fonts.font_names(folder / "Poppins-BI.ttf") == {"poppins", "poppins bold italic"}
    before = len(store)
    assert font_store.ensure(["Canva Sans", "Poppins"]) == ["Poppins"] and len(store) == before  # asked once
    assert all("subset=" in url or url.startswith(font_store.FILES) for url in store)


def test_a_renamed_font_is_a_sound_file():
    data = font_store.renamed(sfnt(DSIG=b"\0" * 8), "Poppins", True, True)
    assert font_store._checksum(data) == 0xB1B0AFBA  # what every font file must add up to
    assert b"DSIG" not in data[:200]
    for broken in (b"", b"<html>", sfnt()[:80]):
        with pytest.raises((ValueError, struct.error)):
            font_store.renamed(broken, "X", False, False)


def test_without_internet_it_asks_once(store, monkeypatch):
    calls = []

    def gone(url):
        calls.append(url)
        raise font_store.Offline("no network")

    monkeypatch.setattr(font_store, "_get", gone)
    assert font_store.ensure(["Poppins", "Lato", "Oswald"]) == [] and len(calls) == 1
    font_store.try_again()
    font_store.ensure(["Poppins"])
    assert len(calls) == 2


def test_switched_off(store, monkeypatch):
    monkeypatch.setenv(font_store.OFF, "1")
    assert font_store.ensure(["Poppins"]) == [] and not store


def test_a_look_alike_for_fonts_nobody_can_download(tmp_path, monkeypatch):
    path = deck(tmp_path / "talk.pptx", ["Menlo Regular", "Gotham Bold", "Unheard Of"], theme=("Arial", "Arial"))
    monkeypatch.setattr(fonts, "installed", lambda: frozenset({"arial", "dejavu sans mono", "montserrat"}))
    found = fonts.stand_ins(path)
    assert found == {"Menlo Regular": ("DejaVu Sans Mono", False, False), "Gotham Bold": ("Montserrat", True, False)}
    import zipfile

    with zipfile.ZipFile(lo_fixes.prepare(path, tmp_path / "lo.pptx", found)) as z:
        xml = z.read("ppt/slides/slide1.xml").decode()
    assert '<a:rPr b="1"><a:latin typeface="Montserrat"/>' in xml and 'typeface="DejaVu Sans Mono"' in xml
    assert "Menlo Regular (looks like DejaVu Sans Mono)" in fonts.warning(path)
