"""Fonts the students used and this computer doesn't have: fetched by name from Google Fonts (free, ~1900
families, most of what Canva, Google Slides and Figma offer), so text looks and wraps as they made it.

Two moments:
  - ensure()      a deck needs a font: get it before converting. Only the font's name is sent.
  - fetch_pack()  once, in the background: the most used families, so a show day without internet works too.

Google's files carry odd names inside ("Montserrat Thin" for the regular Montserrat), and decks write styles as
separate fonts ("Poppins Bold"). So every file is renamed inside to exactly what the deck calls it.

Where they go, without admin rights:
  Windows: Showrunner's own data folder, switched on for this Windows session only
  macOS:   ~/Library/Fonts/Showrunner          Linux: ~/.local/share/fonts/showrunner
"""
from __future__ import annotations

import os
import re
import struct
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import system

CSS = "https://fonts.googleapis.com/css"
FILES = "https://fonts.gstatic.com/"
SUBSETS = "latin,latin-ext,cyrillic,cyrillic-ext,greek,greek-ext,vietnamese,hebrew,arabic"
OFF = "SHOWRUNNER_NO_FONT_DOWNLOAD"  # environment variable: never go online for fonts

# The families students use most (Canva, Google Slides, Keynote and PowerPoint templates).
PACK = ("Montserrat", "Poppins", "Open Sans", "Roboto", "Lato", "Oswald", "Raleway", "Playfair Display", "Inter",
        "Nunito", "Nunito Sans", "Merriweather", "Bebas Neue", "Anton", "Archivo Black", "Archivo", "League Spartan",
        "League Gothic", "DM Sans", "DM Serif Display", "Work Sans", "Quicksand", "Josefin Sans", "Rubik", "Ubuntu",
        "Source Sans 3", "Noto Sans", "Noto Serif", "Roboto Condensed", "Roboto Slab", "Roboto Mono", "Libre Baskerville",
        "Libre Franklin", "EB Garamond", "Cormorant Garamond", "Lora", "PT Sans", "PT Serif", "Barlow", "Barlow Condensed",
        "Karla", "Space Grotesk", "Space Mono", "Outfit", "Manrope", "Figtree", "Lexend", "Jost", "Abril Fatface",
        "Alfa Slab One", "Righteous", "Lobster", "Pacifico", "Dancing Script", "Great Vibes", "Caveat", "Permanent Marker",
        "Amatic SC", "Press Start 2P", "VT323", "Orbitron", "Special Elite", "Courier Prime", "Comic Neue", "Gelasio",
        "Cabin", "Inconsolata")

# Fonts that can't be downloaded freely, and a free one that looks and measures alike. LibreOffice only.
LOOKALIKE = {
    "menlo": "DejaVu Sans Mono", "monaco": "DejaVu Sans Mono", "sf mono": "DejaVu Sans Mono", "consolas": "Inconsolata",
    "helvetica neue": "Liberation Sans", "aptos": "Liberation Sans", "aptos display": "Liberation Sans",
    "sf pro": "Inter", "sf pro display": "Inter", "sf pro text": "Inter", "avenir": "Nunito Sans",
    "avenir next": "Nunito Sans", "futura": "Jost", "gotham": "Montserrat", "proxima nova": "Figtree",
    "gill sans": "Cabin", "gill sans mt": "Cabin", "segoe ui": "Open Sans", "verdana": "DejaVu Sans",
    "georgia": "Gelasio", "garamond": "EB Garamond", "impact": "Anton", "franklin gothic": "Libre Franklin",
    "century gothic": "Questrial", "comic sans ms": "Comic Neue", "bodoni": "Bodoni Moda", "didot": "Bodoni Moda",
}

_STYLES = (("extra light", 200), ("extralight", 200), ("ultra light", 200), ("ultralight", 200), ("semi bold", 600),
           ("semibold", 600), ("demi bold", 600), ("demibold", 600), ("extra bold", 800), ("extrabold", 800),
           ("ultra bold", 800), ("ultrabold", 800), ("hairline", 100), ("thin", 100), ("light", 300), ("regular", 400),
           ("normal", 400), ("roman", 400), ("book", 400), ("medium", 500), ("demi", 600), ("bold", 700), ("heavy", 800),
           ("black", 900))


class Offline(RuntimeError):
    pass


def folder() -> Path:
    if system.IS_WINDOWS:
        from .libreoffice import data_dir

        return data_dir() / "fonts"
    if system.IS_MAC:
        return Path.home() / "Library" / "Fonts" / "Showrunner"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "fonts" / "showrunner"


def readings(face: str) -> list[tuple[str, int | None, bool]]:
    """What a font name in a deck can mean: (family, weight or None = all the usual ones, italic).
    'Archivo Black' is a family; 'Poppins Bold' and 'Montserrat Semi-Bold Italic' are styles of one."""
    found: list[tuple[str, int | None, bool]] = [(face, None, False)]
    rest, weight, italic = re.sub(r"[-_\s]+", " ", face).strip(), None, False
    if rest != face:
        found.append((rest, None, False))
    while True:
        lower = rest.lower()
        style = next((s for s in ("italic", "oblique") if lower.endswith(" " + s)), None)
        heavy = next(((s, w) for s, w in _STYLES if lower.endswith(" " + s)), None) if weight is None else None
        if style and not italic:
            rest, italic = rest[:-len(style)].strip(), True
        elif heavy:
            rest, weight = rest[:-len(heavy[0])].strip(), heavy[1]
        elif re.search(r"\s\d$", rest):  # Canva numbers its versions: "Open Sans 1"
            rest = rest[:-2].strip()
        else:
            return found
        found.append((rest, weight, italic))


# --- the font files ----------------------------------------------------------------

def _checksum(data: bytes) -> int:
    data += b"\0" * (-len(data) % 4)
    return sum(struct.unpack(f">{len(data) // 4}I", data)) & 0xFFFFFFFF


def renamed(data: bytes, family: str, bold: bool, italic: bool) -> bytes:
    """The same font, calling itself this family and style."""
    if data[:4] not in (b"\0\1\0\0", b"OTTO", b"true"):
        raise ValueError("not a font file")
    count = struct.unpack_from(">H", data, 4)[0]
    tables = {}
    for n in range(count):
        tag, _sum, start, length = struct.unpack_from(">4sIII", data, 12 + 16 * n)
        if start + length > len(data):
            raise ValueError("font file is cut off")
        tables[tag] = data[start:start + length]
    if not {b"name", b"OS/2", b"head", b"cmap"} <= tables.keys():
        raise ValueError("font file is incomplete")
    style = {(False, False): "Regular", (True, False): "Bold", (False, True): "Italic", (True, True): "Bold Italic"}[bold, italic]
    full = family if style == "Regular" else f"{family} {style}"
    plain = re.sub(r"[^A-Za-z0-9]", "", family)[:40] or "Font"
    strings = {1: family, 2: style, 3: f"Showrunner:{full}", 4: full, 5: "Version 1.0",
               6: f"{plain}-{style.replace(' ', '')}"}
    records, storage = b"", b""
    for number, text in strings.items():
        raw = text.encode("utf-16-be")
        records += struct.pack(">6H", 3, 1, 0x409, number, len(raw), len(storage))
        storage += raw
    tables[b"name"] = struct.pack(">3H", 0, len(strings), 6 + len(records)) + records + storage
    os2 = bytearray(tables[b"OS/2"])
    struct.pack_into(">H", os2, 4, 700 if bold else 400)
    selection = struct.unpack_from(">H", os2, 62)[0] & ~0x0261
    selection |= (0x20 if bold else 0) | (0x01 if italic else 0) or 0x40
    struct.pack_into(">H", os2, 62, selection)
    tables[b"OS/2"] = bytes(os2)
    head = bytearray(tables[b"head"])
    struct.pack_into(">I", head, 8, 0)
    struct.pack_into(">H", head, 44, (1 if bold else 0) | (2 if italic else 0))
    for tag in (b"DSIG", b"STAT"):  # A signature and a style list that no longer apply
        tables.pop(tag, None)
    tables[b"head"] = bytes(head)

    power = 1
    while power * 2 <= len(tables):
        power *= 2
    header = data[:4] + struct.pack(">4H", len(tables), power * 16, power.bit_length() - 1, (len(tables) - power) * 16)
    directory, body, at = b"", b"", 12 + 16 * len(tables)
    for tag in sorted(tables):
        table = tables[tag]
        if tag == b"head":
            head_at = at + len(body)
        directory += struct.pack(">4sIII", tag, _checksum(table), at + len(body), len(table))
        body += table + b"\0" * (-len(table) % 4)
    result = bytearray(header + directory + body)
    struct.pack_into(">I", result, head_at + 8, (0xB1B0AFBA - _checksum(bytes(result))) & 0xFFFFFFFF)
    return bytes(result)


# --- downloading --------------------------------------------------------------------

_lock = threading.Lock()            # one download at a time; decks are prepared side by side
_unknown: set[str] = set()          # asked this session, not on Google Fonts
_offline = False                    # said once is enough: a school without internet shouldn't wait per deck


def allowed() -> bool:
    return not os.environ.get(OFF)


def _get(url: str) -> bytes:
    from .libreoffice import _open

    try:
        with _open(url, timeout=15) as response:
            return response.read(20_000_000)
    except urllib.error.HTTPError as exc:
        if exc.code in (400, 403, 404):
            raise LookupError(url) from None
        raise Offline(str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise Offline(str(getattr(exc, "reason", exc))) from exc


def _faces(family: str, weights: str) -> dict[tuple[int, bool], str]:
    """(weight, italic) -> address of the .ttf."""
    query = urllib.parse.urlencode({"family": f"{family}:{weights}", "subset": SUBSETS})
    css = _get(f"{CSS}?{query}").decode("utf-8", "replace")
    found = {}
    for block in re.findall(r"@font-face\s*{(.*?)}", css, re.S):
        weight = re.search(r"font-weight:\s*(\d+)", block)
        url = re.search(r"url\((https://[^)]+\.(?:ttf|otf))\)", block)
        if weight and url and url.group(1).startswith(FILES):
            found[int(weight.group(1)), "font-style: italic" in block] = url.group(1)
    if not found:
        raise LookupError(family)
    return found


def _file_name(face: str) -> str:
    return re.sub(r"[^\w -]", "_", face).strip() or "font"


def _save(face: str, family: str, weight: int | None, italic: bool) -> list[Path]:
    """Downloads a family and saves it under the name the deck uses, in regular, bold, italic, bold italic."""
    normal = weight or 400
    heavy = max(700, normal)
    faces = _faces(family, f"{normal},{heavy},{normal}italic,{heavy}italic")
    slots = {}
    for bold in (False, True):
        for slanted in (False, True):
            wanted = (heavy if bold else normal, slanted or italic)
            url = faces.get(wanted)
            if url is None and not bold and not slanted:  # Only comes in one style: that one.
                url = min(faces.items(), key=lambda f: (f[0][1] != wanted[1], abs(f[0][0] - wanted[0])))[1]
            if url is not None:
                slots[bold, slanted] = url
    target = folder()
    target.mkdir(parents=True, exist_ok=True)
    saved, files = [], {url: _get(url) for url in set(slots.values())}
    safe = _file_name(face)
    for (bold, slanted), url in slots.items():
        path = target / f"{safe}-{'B' if bold else ''}{'I' if slanted else ''}{'' if bold or slanted else 'R'}.ttf"
        partial = path.with_suffix(".part")
        partial.write_bytes(renamed(files[url], face, bold, slanted))
        try:
            partial.replace(path)
        except OSError:  # In use (the same font, downloaded before): that one will do.
            partial.unlink(missing_ok=True)
        saved.append(path)
    return saved


def ensure(faces: list[str], progress=lambda text: None) -> list[str]:
    """Gets these fonts if Google Fonts has them. Returns the ones that are now here."""
    global _offline
    got = []
    if not allowed():
        return got
    for face in faces:
        with _lock:
            if face.lower() in _unknown or _offline:
                continue
            if (folder() / f"{_file_name(face)}-R.ttf").exists():
                got.append(face)  # Another deck just got it.
                continue
            progress(f"Getting the font {face}…")
            try:
                for family, weight, italic in readings(face):
                    try:
                        saved = _save(face, family, weight, italic)
                    except LookupError:
                        continue
                    switch_on(saved)
                    got.append(face)
                    break
                else:
                    _unknown.add(face.lower())
            except Offline:
                _offline = True
            except (OSError, ValueError, struct.error):
                _unknown.add(face.lower())  # No room, or not a font after all
    if got:
        from . import fonts

        fonts.forget()
    return got


def lookalike(face: str) -> tuple[str, bool, bool] | None:
    """(family, bold, italic) that comes closest to a font that isn't free to download."""
    for family, weight, italic in readings(face):
        if family.lower() in LOOKALIKE:
            return LOOKALIKE[family.lower()], (weight or 400) >= 600, italic
    return None


def try_again():
    """Internet may be back."""
    global _offline
    _offline = False


def fetch_pack(progress=lambda done, total: None, stop: threading.Event | None = None) -> bool:
    """The most used families that aren't on this computer. True when all are here."""
    from . import fonts

    have = fonts.installed()
    todo = [f for f in PACK if f.lower() not in have]
    for n, family in enumerate(todo):
        if (stop is not None and stop.is_set()) or not allowed():
            return False
        progress(n, len(todo))
        ensure([family])
        if _offline:
            return False
    return True


# --- switching them on ---------------------------------------------------------------

def switch_on(paths: list[Path] | None = None):
    """Windows: make them usable, until signing out. macOS and Linux look in their font folders themselves."""
    if not system.IS_WINDOWS:
        return
    import ctypes

    add = ctypes.windll.gdi32.AddFontResourceW
    for path in paths if paths is not None else sorted(folder().glob("*.ttf")):
        if str(path) not in _on:
            _on.add(str(path))
            add(str(path))


_on: set[str] = set()


def switch_off():
    """On quitting: Windows forgets them again."""
    if not system.IS_WINDOWS:
        return
    import ctypes

    for path in _on:
        ctypes.windll.gdi32.RemoveFontResourceW(path)
    _on.clear()
