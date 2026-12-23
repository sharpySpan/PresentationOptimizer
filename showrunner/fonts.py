"""Which fonts a deck uses that this computer doesn't have, so the operator hears about it before the show.

A missing font is drawn in a stand-in (often Arial Black or Arial), which is wider or narrower: titles
break onto a second line, text runs out of its box. We read the family names straight from the font files
the converter can use (system fonts, LibreOffice's own, the deck's embedded ones).
"""
from __future__ import annotations

import os
import re
import struct
import threading
import zipfile
from functools import lru_cache
from pathlib import Path

from . import font_store, system

# LibreOffice draws these with a font of exactly the same widths (its built-in replacement table).
SAME_WIDTH = {
    "calibri": "carlito", "cambria": "caladea", "arial": "liberation sans", "helvetica": "liberation sans",
    "times new roman": "liberation serif", "times": "liberation serif", "courier new": "liberation mono",
    "courier": "liberation mono", "arial narrow": "liberation sans narrow",
}
_FONT_FILES = (".ttf", ".otf", ".ttc", ".otc")
_lock = threading.Lock()


def _names_from_table(data: bytes, offset: int) -> set[str]:
    """Family (1), typographic family (16) and full name (4) from one font's 'name' table."""
    names = set()
    num_tables = struct.unpack_from(">H", data, offset + 4)[0]
    for i in range(num_tables):
        tag, _check, table, _length = struct.unpack_from(">4sIII", data, offset + 12 + 16 * i)
        if tag != b"name":
            continue
        _fmt, count, strings = struct.unpack_from(">HHH", data, table)
        for j in range(count):
            platform, encoding, _lang, name_id, length, start = struct.unpack_from(">6H", data, table + 6 + 12 * j)
            if name_id not in (1, 4, 16):
                continue
            raw = data[table + strings + start: table + strings + start + length]
            if platform in (0, 3):
                names.add(raw.decode("utf-16-be", "ignore"))
            elif platform == 1 and encoding == 0:
                names.add(raw.decode("latin-1"))
    return {n.strip().lower() for n in names if n.strip()}


def font_names(path: Path) -> set[str]:
    try:
        data = path.read_bytes()
        if data[:4] == b"ttcf":
            count = struct.unpack_from(">I", data, 8)[0]
            offsets = struct.unpack_from(f">{count}I", data, 12)
        else:
            offsets = (0,)
        names = set()
        for offset in offsets:
            names |= _names_from_table(data, offset)
        return names
    except (OSError, struct.error):
        return set()


def font_dirs() -> list[Path]:
    home = Path.home()
    if system.IS_WINDOWS:
        windir = Path(os.environ.get("WINDIR", r"C:\Windows"))
        local = Path(os.environ.get("LOCALAPPDATA", home / "AppData" / "Local"))
        dirs = [windir / "Fonts", local / "Microsoft" / "Windows" / "Fonts"]
        if system.has_powerpoint():  # Office's cloud fonts (Aptos, ...), downloaded on first use
            dirs.append(local / "Microsoft" / "FontCache" / "4" / "CloudFonts")
    elif system.IS_MAC:
        dirs = [Path("/System/Library/Fonts"), Path("/Library/Fonts"), home / "Library" / "Fonts"]
    else:
        data_home = Path(os.environ.get("XDG_DATA_HOME", home / ".local" / "share"))
        dirs = [Path("/usr/share/fonts"), Path("/usr/local/share/fonts"), data_home / "fonts", home / ".fonts"]
    if system.IS_WINDOWS:
        dirs.append(font_store.folder())  # On macOS and Linux it lies inside the user's font folder.
    soffice = system.soffice_path()
    if soffice:
        program = Path(soffice).resolve().parent
        dirs += [program.parent / "share" / "fonts", program.parent / "Resources" / "fonts"]
    return dirs


@lru_cache(maxsize=1)
def _installed(dirs: tuple[Path, ...]) -> frozenset[str]:
    names = set()
    for folder in dirs:
        if folder.is_dir():
            for path in folder.rglob("*"):
                if path.suffix.lower() in _FONT_FILES:
                    names |= font_names(path)
    return frozenset(names)


def installed() -> frozenset[str]:
    with _lock:  # Decks are prepared side by side: read the font folders once.
        return _installed(tuple(font_dirs()))


def forget():
    """Fonts were added: read the folders again."""
    with _lock:
        _installed.cache_clear()


def fetch_missing(deck: Path, progress=lambda text: None) -> list[str]:
    """Downloads the deck's missing fonts (font_store.py), before it is converted. Returns what was added."""
    lacking = missing(deck)
    return font_store.ensure(lacking, progress) if lacking else []


def stand_ins(deck: Path) -> dict[str, tuple[str, bool, bool]]:
    """Fonts that can't be had -> the closest one that can (family, bold, italic)."""
    result = {}
    for face in missing(deck):
        close = font_store.lookalike(face)
        if close and (close[0].lower() in installed() or font_store.ensure([close[0]])):
            result[face] = close
    return result


def deck_fonts(zf: zipfile.ZipFile) -> tuple[set[str], set[str]]:
    """(fonts the text uses, fonts embedded in the file), as written in the deck."""
    def read(name):
        try:
            return zf.read(name).decode("utf-8", "replace")
        except KeyError:
            return ""

    theme = {}
    for name in zf.namelist():
        if re.match(r"ppt/theme/theme\d+\.xml$", name):
            xml = read(name)
            for kind, short in (("majorFont", "mj"), ("minorFont", "mn")):
                block = re.search(rf"<a:{kind}>(.*?)</a:{kind}>", xml, re.S)
                face = block and re.search(r'<a:latin\b[^>]*\btypeface="([^"]*)"', block.group(1))
                if face and face.group(1):
                    theme.setdefault(f"+{short}-lt", set()).add(face.group(1))
    used = set()
    for name in zf.namelist():
        if re.match(r"ppt/(slides|slideLayouts|slideMasters)/[^/]+\.xml$", name):
            for face in re.findall(r'<a:latin\b[^>]*\btypeface="([^"]*)"', read(name)):
                used |= theme.get(face, set()) if face.startswith("+") else {face}
    from .lo_fixes import font_renames

    pres = read("ppt/presentation.xml")
    embedded = set(re.findall(r'<p:font\b[^>]*\btypeface="([^"]+)"', pres))
    embedded |= {family for family, _b, _i in font_renames(zf).values()}
    return {u for u in used if u.strip()}, embedded


def missing(deck: Path, available: frozenset[str] | None = None) -> list[str]:
    """Fonts the deck's text uses that are neither embedded nor on this computer, as written in the deck."""
    try:
        with zipfile.ZipFile(deck) as zf:
            used, embedded = deck_fonts(zf)
    except (zipfile.BadZipFile, OSError):
        return []
    available = installed() if available is None else available
    have = available | {e.lower() for e in embedded}
    lacking = []
    for face in sorted(used, key=str.lower):
        key = face.lower()
        if key in have or SAME_WIDTH.get(key) in have:
            continue
        lacking.append(face)
    return lacking


def warning(deck: Path) -> str | None:
    lacking = missing(deck)
    if not lacking:
        return None
    named = [f"{face} (looks like {close[0]})" if (close := font_store.lookalike(face)) else face for face in lacking]
    names = ", ".join(named[:6]) + (f" and {len(lacking) - 6} more" if len(lacking) > 6 else "")
    which = "Font" if len(lacking) == 1 else "Fonts"
    return (f"{which} not on this computer or in the file: {names}. A stand-in font is used, so text may look "
            "different or wrap onto another line. Ask for the file with fonts embedded, or install the font.")
