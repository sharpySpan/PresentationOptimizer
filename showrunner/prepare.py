"""Preparing every presentation before the show, so switching speakers is instant.

For each file we produce, in a cache folder:
  - slides.pdf          what goes on the beamer
  - notes + media list  from the .pptx
  - clipN.m4a / .mkv    every audio/video clip, loudness-normalized to the same level
  - gifN.gif            animated GIFs (frozen in any PDF), played on top of the slide
  - slideN-M.png        slides with builds, or with something lying over a video: their layers (see layers.py)
  - thumb.png           preview for the set-up screen

The cache lives in '<folder>/.showrunner/' when the folder is writable, so a folder prepared
on one computer is ready on the next.
"""
from __future__ import annotations

import collections
import hashlib
import json
import shutil
import tempfile
import threading
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from . import convert, fonts, layers, loudness, pptx_info, system, timeline
from .library import DECK_KINDS, FIGMA_ADVICE, Kind, Presentation, fresh_paired_pdf, paired_pdf, resolve_web_url

CACHE_VERSION = 9
CACHE_DIRNAME = ".showrunner"
SOURCE = "@source"  # Placeholder for "the original file", so caches survive moving the folder.


@dataclass
class Clip:
    file: str
    kind: str                                   # "audio" / "video" / "gif"
    rect: list[float] | None = None             # x, y, w, h as slide fractions (video, gif)
    autoplay: bool = False
    volume: float = 1.0                         # PowerPoint's own volume for this clip (0 = muted)
    # PowerPoint's playback options (see pptx_info.MediaRef):
    start: str = ""                             # "auto" / "next" / "click"; "" = from autoplay
    delay: float = 0.0
    loop: bool = False
    across: int = 1
    hide_when_stopped: bool = False
    fullscreen: bool = False
    trim: list[float] | None = None             # seconds cut off [the start, the end]
    fade: list[float] = field(default_factory=lambda: [0.0, 0.0])
    order: int = 1_000_000
    crop: list[float] | None = None             # fraction cut off [left, top, right, bottom] (PowerPoint's Crop)
    rotation: float = 0.0                       # degrees clockwise
    flip: list[bool] = field(default_factory=lambda: [False, False])  # horizontal, vertical

    @property
    def starts(self) -> str:
        return self.start or ("auto" if self.autoplay else "next")


@dataclass
class Slide:
    notes: str = ""
    clips: list[Clip] = field(default_factory=list)
    advance_after: float | None = None          # seconds: the slide moves on by itself (Transitions > After)
    transition: dict | None = None              # how it comes in (timeline.transition)
    # Back to front: {"file" (None: nothing to draw), "rect", "box" (the shape itself), "clip" (index), "hidden"}
    layers: list[dict] = field(default_factory=list)
    # Builds, one per click: {"auto", "tracks": [[layer, [track]]], "media": [[clip, command, at]], "len" (seconds)}
    steps: list[dict] = field(default_factory=list)


@dataclass
class Prepared:
    kind: str                                   # "slides" / "image" / "video" / "web"
    dir: str = ""
    pdf: str | None = None
    image: str | None = None
    video: str | None = None
    url: str | None = None
    thumb: str | None = None
    aspect: float = 16 / 9
    slides: list[Slide] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    error: str | None = None

    def path(self, name: str | None, source: Path) -> Path | None:
        if not name:
            return None
        return source if name == SOURCE else Path(self.dir) / name

    @property
    def page_count(self) -> int:
        return len(self.slides)


def cache_key(item: Presentation) -> str:
    """Changes whenever the file (or its paired PDF) is replaced, so new versions are re-prepared."""
    parts = [item.path.name]
    for path in (item.path, paired_pdf(item.path) if item.kind in DECK_KINDS else None):
        if path is not None:
            stat = path.stat()
            parts += [str(stat.st_size), str(stat.st_mtime_ns)]
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:16]


def is_current(item: Presentation, prepared: Prepared) -> bool:
    try:
        return bool(prepared.dir) and Path(prepared.dir).name == cache_key(item)
    except OSError:
        return False


CLOUD_FOLDERS = ("onedrive", "dropbox", "google drive", "googledrive", "mobile documents", "icloud")


def _in_cloud_folder(path: Path) -> bool:
    """OneDrive/iCloud/Dropbox would upload hundreds of MB of prepared clips: keep the cache local there."""
    return any(part.casefold().startswith(CLOUD_FOLDERS) for part in path.parts)


def cache_dir(item: Presentation, fallback_root: Path) -> Path:
    key = cache_key(item)
    roots = [fallback_root] if _in_cloud_folder(item.path.parent) else [item.path.parent / CACHE_DIRNAME, fallback_root]
    for root in roots:
        try:
            target = root / key
            target.mkdir(parents=True, exist_ok=True)
            probe = target / ".write-test"
            probe.write_text("")
            probe.unlink()
            return target
        except OSError:
            continue
    raise OSError("No writable cache folder")


def load_cached(item: Presentation, fallback_root: Path) -> Prepared | None:
    try:
        folder = cache_dir(item, fallback_root)
        data = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if data.pop("version", None) != CACHE_VERSION:
        return None
    slides = [Slide(**{**s, "clips": [Clip(**c) for c in s["clips"]]}) for s in data.pop("slides", [])]
    prepared = Prepared(**data, slides=slides)
    prepared.dir = str(folder)
    return prepared


def prepare(item: Presentation, fallback_root: Path, progress=lambda text: None) -> Prepared:
    cached = load_cached(item, fallback_root)
    if cached:
        return cached
    folder = cache_dir(item, fallback_root)
    result = Prepared(kind="slides", dir=str(folder))
    try:
        if item.kind is Kind.PDF:
            _prepare_pdf(item, result, item.path, None, progress)
        elif item.kind in DECK_KINDS and fresh_paired_pdf(item.path):
            # The student also exported a PDF: it looks exactly like their own app, no converter needed.
            _use_paired_pdf(item, result, folder, fresh_paired_pdf(item.path), progress)
        elif item.kind in DECK_KINDS:
            is_pptx = item.kind is Kind.POWERPOINT and zipfile.is_zipfile(item.path)
            if is_pptx:
                fonts.fetch_missing(item.path, progress)
            progress("Converting slides…")
            with tempfile.TemporaryDirectory(prefix="showrunner-") as tmp:
                try:
                    pdf, pptx = convert.convert(item.path, Path(tmp))
                    if not is_pptx and pptx is not None and fonts.fetch_missing(pptx, progress):
                        progress("Converting slides…")  # Only now we know its fonts: once more, with them.
                        again = Path(tmp) / "again"
                        again.mkdir()
                        pdf, pptx = convert.convert(item.path, again)
                except convert.ConvertError:
                    stale = paired_pdf(item.path)
                    if stale is None:
                        raise
                    # The deck was edited after its PDF export and won't convert: an older PDF beats nothing.
                    _use_paired_pdf(item, result, folder, stale, progress)
                    result.warnings.append(f"{stale.name} is older than {item.path.name}: showing the older PDF.")
                    return result  # Not cached: converted properly once a converter works.
                _use_converted(item, result, folder, pdf, pptx, progress)
        elif item.kind is Kind.IMAGE:
            result.kind = "image"
            result.image = SOURCE
            result.slides = [Slide()]
            _image_thumb(item.path, folder / "thumb.png")
            result.thumb = "thumb.png"
        elif item.kind is Kind.VIDEO:
            result.kind = "video"
            result.slides = [Slide()]
            progress("Levelling sound…")
            try:
                result.video = loudness.normalize(item.path, folder / "video", "video").name
            except (loudness.MediaError, OSError) as exc:
                result.video = SOURCE
                result.warnings.append(f"Sound could not be levelled ({exc}); plays as-is.")
            if loudness.video_frame(item.path, folder / "thumb.png"):
                result.thumb = "thumb.png"
        elif item.kind is Kind.WEB:
            result.kind = "web"
            result.url = resolve_web_url(item.path)
            result.slides = [Slide()]
            if not result.url:
                raise RuntimeError("Shortcut contains no link")
            result.warnings.append("Opens in the browser: sound is not controlled by Showrunner.")
            if "figma.com/" in result.url:
                result.warnings.append("Figma needs internet, and shows this only if the link is shared with "
                                       "'anyone with the link' (or you're signed in). Try it on this computer beforehand.")
        elif item.kind is Kind.FIGMA:
            raise RuntimeError(FIGMA_ADVICE[item.path.suffix.lower()])
    except Exception as exc:
        result.error = str(exc) or exc.__class__.__name__
        return result  # Not cached, so it's retried next time.

    data = asdict(result)
    data.pop("dir")
    data["version"] = CACHE_VERSION
    (folder / "manifest.json").write_text(json.dumps(data, indent=1), encoding="utf-8")
    return result


def _use_paired_pdf(item: Presentation, result: Prepared, folder: Path, pdf: Path, progress):
    shutil.copyfile(pdf, folder / "slides.pdf")
    deck_src = item.path if item.kind is Kind.POWERPOINT and zipfile.is_zipfile(item.path) else None
    _prepare_pdf(item, result, folder / "slides.pdf", deck_src, progress)


def _use_converted(item: Presentation, result: Prepared, folder: Path, pdf: Path, pptx: Path | None, progress):
    shutil.copyfile(pdf, folder / "slides.pdf")
    deck_src = None
    if pptx is not None:
        deck_src = folder / "deck-source.pptx" if pptx != item.path else item.path
        if pptx != item.path:
            shutil.copyfile(pptx, deck_src)
        font_warning = fonts.warning(deck_src)
        if font_warning:
            result.warnings.append(font_warning)
    _prepare_pdf(item, result, folder / "slides.pdf", deck_src, progress)
    if deck_src is not None and deck_src != item.path:
        deck_src.unlink(missing_ok=True)


def _prepare_pdf(item: Presentation, result: Prepared, pdf_path: Path, deck_path: Path | None, progress):
    from .pdf import open_pdf

    folder = Path(result.dir)
    with open_pdf(pdf_path) as doc:
        if doc.needs_pass:
            raise RuntimeError("PDF is password protected")
        if doc.page_count == 0:
            raise RuntimeError("PDF has no pages")
        pages = doc.page_count
        rect = doc[0].rect
        result.aspect = rect.width / rect.height if rect.height else 16 / 9
        pix = doc[0].get_pixmap(matrix=_fit(rect, 480), alpha=False)
        pix.save(str(folder / "thumb.png"))
    result.thumb = "thumb.png"
    result.pdf = SOURCE if pdf_path == item.path else pdf_path.name
    result.slides = [Slide() for _ in range(pages)]

    if deck_path is None or not zipfile.is_zipfile(deck_path):
        return
    try:
        deck = pptx_info.read_deck(deck_path)
    except Exception as exc:
        result.warnings.append(f"Could not read speaker notes ({exc}).")
        return
    if len(deck.slides) != pages:
        result.warnings.append(f"Slide count differs ({len(deck.slides)} in deck, {pages} in PDF): notes may be off.")

    clip_no = 0
    clip_of: dict[tuple[int, int], int] = {}  # (slide, which media on it) -> its place in slide.clips
    with zipfile.ZipFile(deck_path) as zf:
        for index, info in enumerate(deck.slides[:pages]):
            slide = result.slides[index]
            slide.notes = info.notes
            slide.advance_after = info.advance_after
            slide.transition = info.transition
            for which, media in enumerate(info.media):
                clip_no += 1
                try:
                    clip = _prepare_media(zf, media, item, result, folder, clip_no, progress)
                except Exception as exc:  # noqa: BLE001 - one broken clip must not sink the whole talk
                    result.warnings.append(f"Slide {index + 1}: a {media.kind} on this slide can't be played ({exc}).")
                    continue
                if clip is not None:
                    clip_of[index, which] = len(slide.clips)
                    slide.clips.append(clip)
    if len(deck.slides) == pages:
        _prepare_layers(deck, deck_path, pdf_path, result, folder, clip_of, progress)


def _prepare_layers(deck, deck_path: Path, flat_pdf: Path, result: Prepared, folder: Path, clip_of: dict, progress):
    """Slides with builds, or with something lying over a video, get their layers. Whatever goes wrong here,
    those slides still show as one picture, with everything on it."""
    plans = {n: (info.part, info.number, info.layers) for n, info in enumerate(deck.slides) if info.layers}
    # Only its place behind a video that turned out missing, or GIFs that don't move: one picture is fine.
    plans = {n: plan for n, plan in plans.items() if any(spec.target for spec in plan[2]) or any(
        (n, which) in clip_of for spec in plan[2] for which in spec.media)}
    if not plans:
        return
    progress("Preparing animations and layers…")
    made, reason = {}, ""
    try:
        with tempfile.TemporaryDirectory(prefix="showrunner-") as tmp:
            work = Path(tmp) / "out"
            work.mkdir()
            pages = layers.write_deck(deck_path, plans, Path(tmp) / "layers.pptx")
            pdf, _ = convert.convert(Path(tmp) / "layers.pptx", work)
            made = layers.render(pdf, pages, plans, flat_pdf, folder)
    except Exception as exc:  # noqa: BLE001 - a nicety, never worth losing the talk over
        reason = f" ({exc})"
    for index, drawn in made.items():
        _use_layers(result.slides[index], deck.slides[index], drawn, {
            which: clip for (slide, which), clip in clip_of.items() if slide == index}, folder)
    still = [n for n in plans if n not in made]
    builds = [str(n + 1) for n in still if any(spec.target for spec in plans[n][2])]
    covered = [str(n + 1) for n in still if str(n + 1) not in builds]
    if builds:
        result.warnings.append(f"Slide {', '.join(builds)}: the animations can't be played{reason}. "
                               "Everything is shown at once.")
    if covered:
        result.warnings.append(f"Slide {', '.join(covered)}: something lies over a video{reason}. "
                               "The playing video will cover it.")


def _use_layers(slide: Slide, info, drawn: list[dict], clip_of: dict[int, int], folder: Path):
    for layer in drawn:
        clip = next((clip_of[which] for which in layer["media"] if which in clip_of), None)
        file = layer["file"]
        if clip is not None and file:
            media = slide.clips[clip]
            if media.kind == "gif" or (media.hide_when_stopped and not media.fullscreen):
                (folder / file).unlink(missing_ok=True)  # The moving GIF itself, or Hide While Not Playing
                file = None
        slide.layers.append({"file": file, "rect": layer["rect"], "box": layer["box"] or layer["rect"],
                             "clip": clip, "hidden": False})
    by_id = {media.spid: clip_of[which] for which, media in enumerate(info.media) if which in clip_of}
    for step in info.steps:
        tracks: dict[int, list] = {}
        for b in step.behaviours:
            for n, layer in enumerate(drawn):
                if layer["target"] == b.spid and _moves(b, layer, info.steps):
                    tracks.setdefault(n, []).extend(timeline.resolve(b, slide.layers[n]["box"]))
        tracks = {n: sorted(t, key=lambda track: track["at"]) for n, t in tracks.items() if t}
        media = [[by_id[spid], command, at] for spid, command, at in step.media if spid in by_id]
        if tracks or media:
            slide.steps.append({"auto": step.auto, "tracks": [[n, t] for n, t in tracks.items()], "media": media,
                                "len": max([timeline.length(t) for ts in tracks.values() for t in ts], default=0.0)})
    if not any(step["tracks"] for step in slide.steps):
        slide.steps = []  # Only videos to start: those have their own order.
    for n, layer in enumerate(slide.layers):  # What a build brings in isn't there yet.
        first = next((track for step in slide.steps for m, ts in step["tracks"] if m == n
                      for track in ts if track["p"] == "show"), None)
        layer["hidden"] = first is not None and bool(first["k"][-1][1])


def _moves(b, layer: dict, steps) -> bool:
    """Is this layer the part of the shape that the effect is about?"""
    if b.background:
        return layer["part"] == "body"
    if b.para is None:
        return True
    if layer["range"] == "all":  # Paragraphs that couldn't be told apart follow the first one.
        first = next(o.para for step in steps for o in step.behaviours if o.spid == b.spid and o.para)
        return b.para == first
    return layer["range"] == b.para


def _prepare_media(zf, media, item: Presentation, result: Prepared, folder: Path, n: int, progress) -> Clip | None:
    rect = list(media.rect) if media.rect else None
    if media.kind == "gif":
        gif = folder / f"gif{n}.gif"
        gif.write_bytes(zf.read(media.part))
        if is_animated(gif):
            return Clip(gif.name, "gif", rect, True, start="auto", **_look(media))
        gif.unlink()  # A still GIF already looks right in the PDF.
        return None
    volume = getattr(media, "volume", 1.0)
    if media.kind == "audio" and volume <= 0:
        return None  # A sound muted in PowerPoint: nothing to play.
    source = _media_source(zf, media, item.path.parent, folder, n, result)
    if source is None:
        return None
    progress(f"Levelling sound ({n})…" if volume > 0 else f"Preparing video ({n})…")
    try:
        out = loudness.normalize(source, folder / f"clip{n}", media.kind, silent=volume <= 0)
        if source.parent == folder:
            source.unlink(missing_ok=True)  # Raw extract no longer needed.
    except loudness.MediaError as exc:
        result.warnings.append(f"A {media.kind} could not be levelled ({exc}); it plays as-is.")
        out = source
    return Clip(out.name if out.parent == folder else str(out), media.kind, rect, media.autoplay, volume,
                start=getattr(media, "start", ""), delay=getattr(media, "delay", 0.0),
                loop=getattr(media, "loop", False), across=getattr(media, "across", 1),
                hide_when_stopped=getattr(media, "hide_when_stopped", False),
                fullscreen=getattr(media, "fullscreen", False),
                trim=list(media.trim) if getattr(media, "trim", None) else None,
                fade=list(getattr(media, "fade", (0.0, 0.0))), order=getattr(media, "order", 1_000_000),
                **_look(media))


def _look(media) -> dict:
    """How the picture sits in its frame: PowerPoint's Crop, Rotate and Flip."""
    crop = getattr(media, "crop", None)
    return {"crop": list(crop) if crop else None, "rotation": getattr(media, "rotation", 0.0),
            "flip": list(getattr(media, "flip", (False, False)))}


def _media_source(zf, media, source_folder: Path, folder: Path, n: int, result: Prepared) -> Path | None:
    if media.part:
        target = folder / f"raw{n}{Path(media.part).suffix}"
        target.write_bytes(zf.read(media.part))
        return target
    if media.external.lower().startswith(("http://", "https://")):
        result.warnings.append(f"An online {media.kind} ({media.external}) can't be played in the show: "
                               "download it and insert the file into the presentation instead.")
        return None
    # Only linked: use it if the student put that file in the folder too.
    candidate = source_folder / media.external
    if candidate.exists():
        return candidate
    result.warnings.append(f"'{media.external}' is linked, not embedded: that sound/video is missing.")
    return None


def is_animated(path: Path) -> bool:
    from PySide6.QtGui import QImageReader

    return QImageReader(str(path)).imageCount() > 1


def _fit(rect, width: int):
    from .pdf import fitz

    zoom = width / rect.width if rect.width else 1
    return fitz.Matrix(zoom, zoom)


def _image_thumb(src: Path, dest: Path):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage

    image = QImage(str(src))
    if image.isNull():
        raise RuntimeError("Image format can't be shown")
    image.scaledToWidth(480, Qt.SmoothTransformation).save(str(dest))


def worker_count() -> int:
    """Parallel preparations: each LibreOffice/ffmpeg job mostly uses one core and some memory."""
    import os

    return max(2, min(4, (os.cpu_count() or 2) // 2))


class PrepareWorker(QObject):
    """Prepares items in background threads, several at once, in the order they were added.

    Plain Python threads (daemon), not QThreads: quitting mid-conversion can't crash the app.
    """

    progress = Signal(str, str)      # path, status text
    prepared = Signal(str, object)   # path, Prepared

    def __init__(self, fallback_root: Path, parent=None):
        super().__init__(parent)
        self.fallback_root = fallback_root
        self._queue: collections.deque[Presentation] = collections.deque()
        self._wake = threading.Condition()
        self._stopping = False
        self._locks: dict[str, threading.Lock] = {}

    def start(self):
        for n in range(worker_count()):
            threading.Thread(target=self._serve, name=f"prepare-{n}", daemon=True).start()

    def add(self, item: Presentation, urgent: bool = False):
        """urgent: the show is waiting for this one, so it goes to the front of the line."""
        with self._wake:
            (self._queue.appendleft if urgent else self._queue.append)(item)
            self._wake.notify()

    def stop(self):
        with self._wake:
            self._stopping = True
            self._queue.clear()
            self._wake.notify_all()
        system.kill_children()

    def _next(self) -> Presentation | None:
        with self._wake:
            while not self._queue and not self._stopping:
                self._wake.wait()
            return None if self._stopping else self._queue.popleft()

    def _serve(self):
        while (item := self._next()) is not None:
            key = str(item.path)
            # The same file queued twice (it changed again) never runs twice at once: same cache folder.
            with self._wake:
                lock = self._locks.setdefault(key, threading.Lock())
            with lock:
                if not item.path.exists():
                    result = Prepared(kind="slides", error="The file was removed from the folder")
                else:
                    self.progress.emit(key, "Preparing…")
                    try:
                        result = prepare(item, self.fallback_root, lambda text: self.progress.emit(key, text))
                    except Exception as exc:  # noqa: BLE001 - shown on that file's row
                        result = Prepared(kind="slides", error=str(exc) or exc.__class__.__name__)
            if not self._stopping:
                self.prepared.emit(key, result)
