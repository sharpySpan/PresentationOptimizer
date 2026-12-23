"""The set-up screen: pick the folder, see a preview of every file, put them in order, start."""
from __future__ import annotations

import random
import shutil
import threading
import time
from pathlib import Path

from PySide6.QtCore import QFileSystemWatcher, QObject, QSettings, QSize, QStandardPaths, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QGuiApplication, QIcon, QKeySequence, QPainter, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout,
    QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QProgressBar, QPushButton, QSizePolicy, QSlider, QSpinBox,
    QFrame, QScrollArea, QStyle, QTextBrowser, QVBoxLayout, QWidget,
)

from . import font_store, keystone, libreoffice, qt_gc, screens, system
from .audio import AudioBus
from .library import Presentation, kind_for, load_order, natural_key, needs_converter, save_link, save_order
from .prepare import CACHE_DIRNAME, Prepared, PrepareWorker, is_current, load_cached
from .show import ShowController, ShowSettings

PATH_ROLE = Qt.UserRole
NUMBER_ROLE = Qt.UserRole + 1
THUMB = QSize(192, 108)
SETTLE_SECONDS = 3      # A file still being copied in (USB stick, network) is left alone until it stops changing.
COPYING = "Copying in…"


class OrderList(QListWidget):
    reordered = Signal()
    files_dropped = Signal(list)

    def __init__(self):
        super().__init__()
        self.placeholder = ""
        self.setDragDropMode(QAbstractItemView.InternalMove)
        self.setDefaultDropAction(Qt.MoveAction)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setIconSize(THUMB)
        self.setSpacing(3)
        self.setUniformItemSizes(True)

    def _external(self, event) -> bool:
        return event.mimeData().hasUrls() and event.source() is None

    def dragEnterEvent(self, event):
        if self._external(event):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if self._external(event):
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event):
        if self._external(event):  # Files from Finder/Explorer
            event.acceptProposedAction()
            self.files_dropped.emit([Path(u.toLocalFile()) for u in event.mimeData().urls() if u.isLocalFile()])
            return
        super().dropEvent(event)
        self.reordered.emit()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.count() == 0 and self.placeholder:
            painter = QPainter(self.viewport())
            painter.setPen(QColor("#8a8f96"))
            painter.drawText(self.viewport().rect().adjusted(40, 0, -40, 0), Qt.AlignCenter | Qt.TextWordWrap,
                             self.placeholder)


class ConverterDownload(QObject):
    """Fetches LibreOffice in a background (daemon) thread (see libreoffice.py).

    Not a QThread: quitting mid-download must not crash the app.
    """

    progress = Signal(int, int, str)  # kB done, kB total, text
    done = Signal(str)                # error message, empty on success

    def __init__(self, parent=None):
        super().__init__(parent)
        self.cancel = threading.Event()

    def start(self):
        threading.Thread(target=self.run, name="converter-download", daemon=True).start()

    def run(self):
        try:
            libreoffice.install(lambda done, total, text: self.progress.emit(done >> 10, total >> 10, text), self.cancel)
            self.done.emit("")
        except Exception as exc:
            self.done.emit(str(exc) or exc.__class__.__name__)


def _readable_dir(path: Path) -> bool:
    try:
        next(path.iterdir(), None)
        return True
    except OSError:
        return False


def _still_copying(path: Path) -> bool:
    try:
        return time.time() - path.stat().st_mtime < SETTLE_SECONDS
    except OSError:
        return True


def _thumb_icon(path: Path | None, text: str = "") -> QIcon:
    """A 16:9 tile with the preview fitted in, so all rows line up."""
    tile = QPixmap(THUMB * 2)
    tile.setDevicePixelRatio(2)
    tile.fill(QColor("#22262b"))
    painter = QPainter(tile)
    source = QPixmap(str(path)) if path else QPixmap()
    if not source.isNull():
        scaled = source.scaled(THUMB * 2, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        scaled.setDevicePixelRatio(2)
        size = scaled.deviceIndependentSize()
        painter.drawPixmap(int((THUMB.width() - size.width()) / 2), int((THUMB.height() - size.height()) / 2), scaled)
    else:
        painter.setPen(QColor("#9aa0a6"))
        painter.drawText(tile.rect().adjusted(0, 0, -THUMB.width(), -THUMB.height()), Qt.AlignCenter, text)
    painter.end()
    return QIcon(tile)


class MainWindow(QMainWindow):
    font_progress = Signal(int, int)  # families done, to do (0, 0 = nothing going on)

    def __init__(self):
        super().__init__()
        qt_gc.collect_on_main_thread()
        self.setWindowTitle("Showrunner")
        self.resize(1240, 800)
        screen = QGuiApplication.primaryScreen().availableGeometry()  # A 1366×768 laptop: fit, don't hang off the screen.
        if screen.width() < 1240 + 40 or screen.height() < 800 + 60:
            self.resize(min(1240, screen.width() - 40), min(800, screen.height() - 60))
        self.settings = QSettings()
        self.folder: Path | None = None
        self.items: list[Presentation] = []
        self.prepared: dict[str, Prepared] = {}
        self.status: dict[str, str] = {}
        self.controller: ShowController | None = None
        self.bus = AudioBus(self)
        self.waiting_for_converter: list[Presentation] = []
        self.download: ConverterDownload | None = None
        self.download_failures = 0
        self.font_stop: threading.Event | None = None
        self.need_libreoffice = False  # Set when PowerPoint/Keynote is there but fails.
        self.download_retry = QTimer(self, singleShot=True)
        self.download_retry.timeout.connect(self._ensure_converter)

        cache_root = Path(QStandardPaths.writableLocation(QStandardPaths.CacheLocation)) / "prepared"
        self.cache_root = cache_root
        self.worker = PrepareWorker(cache_root, self)
        self.worker.progress.connect(self._on_progress)
        self.worker.prepared.connect(self._on_prepared)
        self.worker.start()

        self.watcher = QFileSystemWatcher(self)
        self.watcher.directoryChanged.connect(lambda _: self.reload_timer.start())
        # Debounced: copying 40 files in at once fires lots of change events.
        self.reload_timer = QTimer(self, singleShot=True, interval=1500)
        self.reload_timer.timeout.connect(self.reload_folder)

        self._build_ui()
        self._load_settings()
        self._ensure_converter()
        QShortcut(QKeySequence("Alt+S"), self, self.bus.toggle_mute)
        app = QGuiApplication.instance()
        self.screens_timer = QTimer(self, singleShot=True, interval=400)
        self.screens_timer.timeout.connect(self._fill_screens)
        app.screenAdded.connect(self._watch_screen)
        app.screenRemoved.connect(lambda _: self.screens_timer.start())
        for screen in app.screens():
            self._watch_screen(screen, refill=False)

    # --- UI ------------------------------------------------------------------

    def _build_ui(self):
        style = self.style()

        self.folder_label = QLabel("No folder chosen")
        self.folder_label.setStyleSheet("font-weight:600;")
        choose = QPushButton("Choose folder…")
        choose.clicked.connect(self.choose_folder)
        reveal = QPushButton("Open folder")
        reveal.clicked.connect(lambda: self.folder and QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.folder))))
        top = QHBoxLayout()
        top.addWidget(self.folder_label, 1)
        link = QPushButton("Add link…")
        link.setToolTip("A presentation online: Figma, Google Slides, Canva, a website")
        link.clicked.connect(self._add_link)
        top.addWidget(link)
        top.addWidget(reveal)
        top.addWidget(choose)

        self.list = OrderList()
        self.list.reordered.connect(self._on_reordered)
        self.list.files_dropped.connect(self._add_files)
        self.list.itemChanged.connect(self._on_item_changed)
        self.list.currentRowChanged.connect(self._update_details)
        self.list.itemDoubleClicked.connect(lambda _: self.start_show(True))
        self.list.setStyleSheet("QListWidget { font-size: 14px; } QListWidget::item { padding: 4px; }")

        up = QPushButton(style.standardIcon(QStyle.SP_ArrowUp), "")
        up.setToolTip("Move up")
        up.clicked.connect(lambda: self._move(-1))
        down = QPushButton(style.standardIcon(QStyle.SP_ArrowDown), "")
        down.setToolTip("Move down")
        down.clicked.connect(lambda: self._move(1))
        self.sort_combo = QComboBox()
        for label, key in (("Sort by name A–Z", "az"), ("Sort by name Z–A", "za"),
                           ("Sort by date added", "date"), ("Random order", "random")):
            self.sort_combo.addItem(label, key)
        sort = QPushButton("Apply")
        sort.clicked.connect(self._sort)
        retry = QPushButton("Prepare again")
        retry.setToolTip("Re-convert the selected file (e.g. after installing LibreOffice)")
        retry.clicked.connect(self._reprepare_selected)
        list_buttons = QHBoxLayout()
        for widget in (up, down, self.sort_combo, sort):
            list_buttons.addWidget(widget)
        list_buttons.addStretch(1)
        list_buttons.addWidget(retry)

        self.summary = QLabel()
        self.summary.setStyleSheet("color:gray;")
        hint = QLabel("Drag to reorder · untick to skip someone · double-click to start from there")
        hint.setStyleSheet("color:gray;")

        left = QVBoxLayout()
        left.addLayout(top)
        left.addWidget(self.list, 1)
        left.addLayout(list_buttons)
        left.addWidget(hint)
        left.addWidget(self.summary)

        # Selected file preview
        self.preview = QLabel()
        self.preview.setFixedHeight(200)
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setStyleSheet("background:#22262b; border-radius:6px;")
        self.detail = QTextBrowser()
        self.detail.setMaximumHeight(130)
        detail_layout = QVBoxLayout()
        detail_layout.addWidget(self.preview)
        detail_layout.addWidget(self.detail)
        detail = QGroupBox("Selected")
        detail.setLayout(detail_layout)

        # Sound
        self.device_combo = QComboBox()
        self.device_combo.currentIndexChanged.connect(lambda _: self.bus.set_device_by_name(self.device_combo.currentData()))
        self.volume_slider = QSlider(Qt.Horizontal, minimum=0, maximum=200, value=100)
        self.volume_slider.setPageStep(10)
        self.volume_slider.valueChanged.connect(self.bus.set_percent)
        self.volume_value = QLabel("100%")
        self.volume_value.setMinimumWidth(42)
        self.mute_button = QPushButton("Mute (Alt+S)")
        self.mute_button.setCheckable(True)
        self.mute_button.clicked.connect(self.bus.set_muted)
        test = QPushButton("Test sound")
        test.clicked.connect(self.bus.play_test_tone)
        self.bus.changed.connect(self._sync_sound)
        volume_row = QHBoxLayout()
        volume_row.addWidget(self.volume_slider, 1)
        volume_row.addWidget(self.volume_value)
        sound_buttons = QHBoxLayout()
        sound_buttons.addWidget(self.mute_button)
        sound_buttons.addWidget(test)
        sound_form = QFormLayout()
        sound_form.addRow("Output", self.device_combo)
        sound_form.addRow("Volume", volume_row)
        sound_form.addRow(sound_buttons)
        level_note = QLabel("All sound is levelled to the same loudness. 0–200%.")
        level_note.setStyleSheet("color:gray;")
        sound_form.addRow(level_note)
        sound = QGroupBox("Sound")
        sound.setLayout(sound_form)

        # Show
        self.beamer_combo = QComboBox()
        self.console_combo = QComboBox()
        self.windowed = QCheckBox("Test mode: show in windows, not full screen")
        self.talk_spin = QSpinBox(minimum=0, maximum=60, suffix=" min")
        self.talk_spin.setSpecialValueText("No limit")
        self.auto_spin = QSpinBox(minimum=0, maximum=120, suffix=" s")
        self.auto_spin.setSpecialValueText("Off - wait for →")
        for combo in (self.beamer_combo, self.console_combo):
            combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(18)
        self.beamer_combo.setToolTip("The screen the audience sees: slides and videos, nothing else")
        self.console_combo.setToolTip("Your screen: speaker notes, next slide, timer and sound controls")
        self.beamer_combo.activated.connect(lambda _: self._on_screen_chosen(self.beamer_combo))
        self.console_combo.activated.connect(lambda _: self._on_screen_chosen(self.console_combo))
        identify = QPushButton("Identify")
        identify.setToolTip("Shows a big number on every screen for a few seconds")
        identify.clicked.connect(self._identify_screens)
        swap = QPushButton("⇅ Swap")
        swap.setToolTip("Swap beamer and console")
        swap.clicked.connect(self._swap_screens)
        screen_buttons = QHBoxLayout()
        screen_buttons.addWidget(identify)
        screen_buttons.addWidget(swap)
        straighten = QPushButton("Keystone…")
        straighten.setToolTip("Beamer at an angle? Move the four corners until its picture is straight")
        straighten.clicked.connect(self._adjust_keystone)
        screen_buttons.addWidget(straighten)
        screen_buttons.addStretch(1)
        self.screen_hint = QLabel()
        self.screen_hint.setWordWrap(True)
        self.screen_hint.setStyleSheet("color:#c98a00;")
        self.screen_hint.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        self.extend_button = QPushButton("Use the beamer as a second screen")
        self.extend_button.clicked.connect(self._extend_displays)
        self.overlays = []
        show_form = QFormLayout()
        show_form.addRow("Beamer", self.beamer_combo)
        show_form.addRow("Console", self.console_combo)
        show_form.addRow(screen_buttons)
        show_form.addRow(self.screen_hint)
        show_form.addRow(self.extend_button)
        show_form.addRow(self.windowed)
        show_form.addRow("Talk length", self.talk_spin)
        show_form.addRow("Auto-start next", self.auto_spin)
        self.converter_label = QLabel()
        self.converter_label.setWordWrap(True)
        self.converter_label.setStyleSheet("color:gray;")
        self.converter_bar = QProgressBar()
        self.converter_bar.setTextVisible(False)
        self.converter_bar.setMaximumHeight(8)
        self.converter_bar.hide()
        show_form.addRow(self.converter_label)
        show_form.addRow(self.converter_bar)
        self.font_label = QLabel()
        self.font_label.setStyleSheet("color:gray;")
        self.font_label.hide()
        self.font_progress.connect(self._on_font_progress)
        show_form.addRow(self.font_label)
        self._update_converter_label()
        show_box = QGroupBox("Show")
        show_box.setLayout(show_form)

        self.start_button = QPushButton("▶  Start the show")
        self.start_button.setMinimumHeight(52)
        self.start_button.setStyleSheet("font-size:18px; font-weight:700;")
        self.start_button.clicked.connect(lambda: self.start_show(False))
        self.start_selected = QPushButton("Start from selected")
        self.start_selected.clicked.connect(lambda: self.start_show(True))

        # The settings scroll on a small laptop screen; the start buttons always stay in view.
        boxes = QWidget()
        boxes_layout = QVBoxLayout(boxes)
        boxes_layout.setContentsMargins(0, 0, 0, 0)
        for box in (detail, sound, show_box):
            boxes_layout.addWidget(box)
        boxes_layout.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidget(boxes)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        right = QVBoxLayout()
        right.addWidget(scroll, 1)
        right.addWidget(self.start_selected)
        right.addWidget(self.start_button)

        root = QHBoxLayout()
        root.addLayout(left, 1)
        right_widget = QWidget()
        right_widget.setLayout(right)
        right_widget.setFixedWidth(400)
        root.addWidget(right_widget)
        central = QWidget()
        central.setLayout(root)
        self.setCentralWidget(central)

    def _sync_sound(self):
        self.volume_slider.blockSignals(True)
        self.volume_slider.setValue(self.bus.percent)
        self.volume_slider.blockSignals(False)
        self.volume_value.setText(f"{self.bus.percent}%")
        self.mute_button.setChecked(self.bus.muted)
        self.mute_button.setText("MUTED (Alt+S)" if self.bus.muted else "Mute (Alt+S)")

    # --- settings ------------------------------------------------------------

    def _load_settings(self):
        s = self.settings
        self.sort_combo.setCurrentIndex(max(0, self.sort_combo.findData(s.value("sort", "az"))))
        self.talk_spin.setValue(s.value("talk_minutes", 0, type=int))
        self.auto_spin.setValue(s.value("auto_start", 0, type=int))
        self.windowed.setChecked(s.value("windowed", False, type=bool))
        self.bus.set_percent(s.value("volume", 100, type=int))
        self._fill_devices(s.value("audio_device", ""))
        self._fill_screens()
        saved = s.value("folder", "")
        folder = Path(saved) if saved and _readable_dir(Path(saved)) else self._default_folder()
        self.open_folder(folder)
        self._update_summary()

    @staticmethod
    def _default_folder() -> Path:
        """Works out of the box: a folder in Documents, watched from the first launch.

        If Documents is off limits (macOS privacy prompt answered "Don't Allow", Windows
        ransomware protection), it falls back to the home folder, then the app's own data folder."""
        documents = QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation) or str(Path.home())
        for base in (Path(documents), Path.home(), libreoffice.data_dir()):
            folder = base / "Showrunner Presentations"
            try:
                folder.mkdir(parents=True, exist_ok=True)
            except OSError:
                continue
            if _readable_dir(folder):
                return folder
        return Path.home()

    def _save_settings(self):
        s = self.settings
        s.setValue("sort", self.sort_combo.currentData())
        s.setValue("talk_minutes", self.talk_spin.value())
        s.setValue("auto_start", self.auto_spin.value())
        s.setValue("windowed", self.windowed.isChecked())
        s.setValue("volume", self.bus.percent)
        s.setValue("audio_device", self.device_combo.currentData() or "")
        s.setValue("beamer", self.beamer_combo.currentData() or "")
        s.setValue("console", self.console_combo.currentData() or "")
        if self.folder:
            s.setValue("folder", str(self.folder))

    def _fill_devices(self, wanted: str):
        self.device_combo.blockSignals(True)
        self.device_combo.clear()
        self.device_combo.addItem("System default output", "")
        for device in self.bus.devices():
            self.device_combo.addItem(device.description(), device.description())
        self.device_combo.setCurrentIndex(max(0, self.device_combo.findData(wanted)))
        self.device_combo.blockSignals(False)
        self.bus.set_device_by_name(self.device_combo.currentData())

    def _watch_screen(self, screen, refill: bool = True):
        # Switching from duplicate to extend often just moves or resizes an existing screen.
        screen.geometryChanged.connect(lambda _: self.screens_timer.start())
        if refill:
            self.screens_timer.start()

    def _fill_screens(self):
        found = screens.ordered()
        beamer_default, console_default = screens.default_pair(found)
        for combo, key, default in ((self.beamer_combo, "beamer", beamer_default),
                                    (self.console_combo, "console", console_default)):
            wanted = combo.currentData() if combo.count() else self.settings.value(key, "")
            combo.clear()
            for number, screen in enumerate(found, 1):
                combo.addItem(screens.label(screen, number), screens.screen_id(screen))
                combo.setItemData(number - 1, screens.label(screen, number), Qt.ToolTipRole)
            combo.view().setMinimumWidth(combo.view().sizeHintForColumn(0) + 24)  # Full names in the list
            index = combo.findData(wanted)
            if index < 0 and wanted:  # Saved under an older id, or the screen moved: match by name.
                name = str(wanted).split("@")[0]
                index = next((i for i, s in enumerate(found) if s.name() == name), -1)
            if index < 0:
                index = found.index(default)
            combo.setCurrentIndex(index)
        if len(found) > 1 and screens.same_place(self._screen(self.beamer_combo), self._screen(self.console_combo)):
            # e.g. saved on a laptop alone, now a beamer is plugged in: use the sensible pair.
            self.beamer_combo.setCurrentIndex(found.index(beamer_default))
            self.console_combo.setCurrentIndex(found.index(console_default))
        self._update_screen_hint()

    def _update_screen_hint(self):
        count = screens.distinct_count()
        copies = screens.mirrored()
        if copies:
            self.screen_hint.setText(f"{' and '.join(copies)} shows the same picture as this computer "
                                     "(mirroring), so it can't show the slides on its own:")
        elif count == 1:
            self.screen_hint.setText("Only one screen found. Beamer showing the same picture as this "
                                     "computer? Then it's mirroring:")
        elif screens.same_place(self._screen(self.beamer_combo), self._screen(self.console_combo)):
            self.screen_hint.setText("Beamer and console are the same screen: pick two different ones.")
        else:
            self.screen_hint.setText("")
        self.screen_hint.setVisible(bool(self.screen_hint.text()))
        self.extend_button.setVisible(count == 1 or bool(copies))

    def _on_screen_chosen(self, changed: QComboBox):
        """Picking the console's screen for the beamer (or the other way round) swaps them."""
        other = self.console_combo if changed is self.beamer_combo else self.beamer_combo
        chosen = self._screen(changed)
        if screens.same_place(chosen, self._screen(other)):
            elsewhere = [i for i in range(other.count())
                         if not screens.same_place(chosen, self._screen_at(other, i))]
            if elsewhere:
                other.setCurrentIndex(elsewhere[0])
        self._save_settings()
        self._update_screen_hint()

    def _swap_screens(self):
        beamer, console = self.beamer_combo.currentIndex(), self.console_combo.currentIndex()
        self.beamer_combo.setCurrentIndex(console)
        self.console_combo.setCurrentIndex(beamer)
        self._save_settings()
        self._identify_screens()

    def _identify_screens(self):
        roles = {}
        for combo, role in ((self.console_combo, "CONSOLE: you see this (notes, timer, sound)"),
                            (self.beamer_combo, "BEAMER: the audience sees this")):
            key = combo.currentData()
            roles[key] = f"{roles[key]}\n{role}" if key in roles else role
        self.overlays = screens.identify(roles)

    def _adjust_keystone(self):
        """A grid on the beamer, and its corners to drag on this screen. Kept per beamer."""
        beamer = self._screen(self.beamer_combo)
        same = screens.same_place(beamer, self._screen(self.console_combo))
        dialog = keystone.KeystoneDialog(beamer, keystone.load(beamer.name()), self)
        # With one screen (or in test mode) a full-screen grid would cover the corners to drag.
        pattern = keystone.PatternWindow(beamer, windowed=same or self.windowed.isChecked(), parent=self)
        dialog.moved.connect(pattern.set_corners)
        if dialog.exec() == QDialog.Accepted:
            keystone.save(beamer.name(), dialog.corners)
        pattern.close()
        pattern.deleteLater()
        dialog.deleteLater()

    def _extend_displays(self):
        self.screen_hint.setText(screens.extend_displays())
        self.screen_hint.setVisible(True)

    def closeEvent(self, event):
        self._save_settings()
        if self.download is not None:
            self.download.cancel.set()
        if self.font_stop is not None:
            self.font_stop.set()
        self.worker.stop()
        super().closeEvent(event)

    # --- folder & list -------------------------------------------------------

    def choose_folder(self):
        start = str(self.folder) if self.folder else str(Path.home())
        folder = QFileDialog.getExistingDirectory(self, "Folder with all presentations", start)
        if folder:
            self.open_folder(Path(folder))

    def open_folder(self, folder: Path):
        if self.watcher.directories():
            self.watcher.removePaths(self.watcher.directories())
        self.folder = folder
        self.folder_label.setText(str(folder))
        self.list.placeholder = (f"Put the presentations in\n{folder}\n\nor drag them here. "
                                 "Everything is prepared automatically.")
        self.watcher.addPath(str(folder))
        self.prepared.clear()
        self.status.clear()
        try:
            self.items = load_order(folder)
        except OSError as exc:
            self.items = []
            self.list.placeholder = (f"Showrunner isn't allowed to open\n{folder}\n\n({exc.strerror or exc})\n\n"
                                     "Choose another folder, or allow access in your computer's privacy settings.")
        self._queue_unprepared()
        self._refresh_list()
        self._save_settings()

    def reload_folder(self):
        """New/removed files: keep the current order, add newcomers at the end."""
        if not self.folder or not self.folder.is_dir():
            return
        try:
            save_order(self.folder, self.items)
            self.items = load_order(self.folder)
        except OSError:
            return  # e.g. a network drive that dropped out: keep what we have, try again on the next change.
        self._queue_unprepared()
        self._refresh_list()

    def _queue_unprepared(self):
        settling = False
        for item in self.items:
            key = str(item.path)
            if not item.path.exists() or self.status.get(key, COPYING) != COPYING:
                continue
            if key in self.prepared and is_current(item, self.prepared[key]):
                continue  # A replaced file gets a new cache key, so it is prepared again.
            if _still_copying(item.path):
                self.status[key] = COPYING
                settling = True
                continue
            self.status.pop(key, None)
            self.prepared.pop(key, None)
            cached = load_cached(item, self.cache_root)
            if cached:
                self.prepared[key] = cached
            elif needs_converter(item) and not self._has_converter():
                self.status[key] = "Waiting for the slide converter…"
                self.waiting_for_converter.append(item)
                self._ensure_converter()
            else:
                self.status[key] = "Waiting…"
                self.worker.add(item)
        if settling:
            self.reload_timer.start()  # Look again once the copy has finished.

    def _add_files(self, paths: list[Path]):
        """Files dragged onto the list are copied into the folder, which then picks them up."""
        if not self.folder:
            return
        for path in paths:
            if kind_for(path) is None or path.parent == self.folder:
                continue
            target = self.folder / path.name
            try:
                if path.is_dir():
                    shutil.copytree(path, target, dirs_exist_ok=True)
                else:
                    shutil.copy2(path, target)
            except OSError as exc:
                QMessageBox.warning(self, "Showrunner", f"Couldn't copy {path.name} into the folder:\n{exc}")
        self.reload_folder()

    def _add_link(self):
        """A link becomes a shortcut file in the folder, in the running order like everything else."""
        if not self.folder:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Add a link")
        name, address = QLineEdit(), QLineEdit()
        name.setPlaceholderText("Who presents?")
        address.setPlaceholderText("https://www.figma.com/proto/…")
        address.setMinimumWidth(420)
        pasted = QGuiApplication.clipboard().text().strip()
        if pasted.startswith(("https://", "http://")) and "\n" not in pasted:
            address.setText(pasted)
        note = QLabel("Opens in the browser when it's their turn. Figma and Google Slides links open straight in "
                      "presentation view. Share the link with 'anyone with the link'.")
        note.setWordWrap(True)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        ok = buttons.button(QDialogButtonBox.Ok)

        def check(*_):
            url = QUrl(address.text().strip())
            ok.setEnabled(bool(name.text().strip()) and url.scheme() in ("http", "https") and bool(url.host()))

        name.textChanged.connect(check)
        address.textChanged.connect(check)
        check()
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form = QFormLayout(dialog)
        form.addRow("Name", name)
        form.addRow("Link", address)
        form.addRow(note)
        form.addRow(buttons)
        accepted = dialog.exec() == QDialog.Accepted
        dialog.deleteLater()
        if not accepted:
            return
        try:
            save_link(self.folder, name.text(), address.text().strip())
        except OSError as exc:
            QMessageBox.warning(self, "Showrunner", f"Couldn't save the link in the folder:\n{exc}")
        self.reload_folder()

    # --- fonts -----------------------------------------------------------------

    def start_font_pack(self):
        """The most used fonts, once, in the background: decks then look right without internet too."""
        if self.font_stop is not None or not font_store.allowed():
            return
        self.font_stop = threading.Event()
        threading.Thread(target=self._fetch_fonts, args=(self.font_stop,), name="font-pack", daemon=True).start()

    def _fetch_fonts(self, stop: threading.Event):
        while not stop.is_set():
            if font_store.fetch_pack(lambda done, total: self.font_progress.emit(done, total), stop):
                self.font_progress.emit(0, 0)
                return
            self.font_progress.emit(0, 0)
            if stop.wait(600):  # No internet: again in ten minutes.
                return
            font_store.try_again()

    def _on_font_progress(self, done: int, total: int):
        self.font_label.setVisible(total > 0)
        self.font_label.setText(f"Getting popular fonts (one time only): {done} of {total}")

    # --- slide converter -------------------------------------------------------

    @staticmethod
    def _has_converter() -> bool:
        return bool(system.converter_names())

    def _ensure_converter(self):
        """No PowerPoint/Keynote/LibreOffice? Fetch LibreOffice by itself, no questions asked.

        Also when PowerPoint/Keynote is installed but can't convert (not activated, access denied)."""
        if self.download is not None or "LibreOffice" in system.converter_names():
            return
        if self._has_converter() and not self.need_libreoffice:
            return
        self.download = ConverterDownload(self)
        self.download.progress.connect(self._on_download_progress)
        self.download.done.connect(self._on_download_done)
        self.download.start()
        self._update_converter_label()

    def _on_download_progress(self, done: int, total: int, text: str):
        self.converter_bar.show()
        self.converter_bar.setRange(0, total)
        self.converter_bar.setValue(done)
        pct = f" {done * 100 // total}%" if total else ""
        self.converter_label.setText(f"Getting the slide converter (one time only): {text.rstrip('…')}{pct}")
        self.converter_label.setStyleSheet("color:gray;")

    def _on_download_done(self, error: str):
        self.download.deleteLater()
        self.download = None
        self.converter_bar.hide()
        system.soffice_path.cache_clear()
        if error and (self.need_libreoffice or not self._has_converter()):
            self.download_failures += 1
            minutes = min(10, 2 ** (self.download_failures - 1))
            self.download_retry.start(minutes * 60_000)
            self.converter_label.setText(f"Couldn't get the slide converter ({error}). Trying again in {minutes} min.")
            self.converter_label.setStyleSheet("color:#c98a00;")
            return
        self._update_converter_label()
        waiting, self.waiting_for_converter = self.waiting_for_converter, []
        for item in waiting:
            self.status[str(item.path)] = "Waiting…"
            self.worker.add(item)
        for item in self.items:  # Decks that failed before the converter arrived.
            key = str(item.path)
            prepared = self.prepared.get(key)
            if prepared is not None and prepared.error and needs_converter(item):
                self.prepared.pop(key)
                self.status[key] = "Waiting…"
                self.worker.add(item)
        self._refresh_list()

    def _update_converter_label(self):
        names = system.converter_names()
        if names:
            self.converter_label.setText("Slide converter: " + ", ".join(names))
            self.converter_label.setStyleSheet("color:gray;")
        elif self.download is not None:
            self.converter_label.setText("Getting the slide converter (one time only)…")

    def _on_progress(self, key: str, text: str):
        self.status[key] = text
        self._update_row(key)

    def _on_prepared(self, key: str, prepared: Prepared):
        item = next((p for p in self.items if str(p.path) == key), None)
        self.status.pop(key, None)
        if item is not None and item.path.exists() and prepared.dir and not is_current(item, prepared):
            # Replaced while it was being prepared: do the new version.
            self.status[key] = "Waiting…"
            self.worker.add(item)
            self._update_row(key)
            return
        self.prepared[key] = prepared
        if (item is not None and prepared.error and needs_converter(item) and system.converter_names()
                and "LibreOffice" not in system.converter_names()):
            # PowerPoint/Keynote is there but failed: get LibreOffice as a second opinion.
            self.need_libreoffice = True
            self._ensure_converter()
        self._update_row(key)
        self._update_summary()
        if self._selected_path() == key:
            self._update_details()

    def _row_text(self, number: str, item: Presentation) -> str:
        key = str(item.path)
        prepared = self.prepared.get(key)
        if key in self.status:
            state = "⏳ " + self.status[key]
        elif prepared is None:
            state = ""
        elif prepared.error:
            state = "✖ " + prepared.error
        else:
            parts = []
            if prepared.kind in ("slides",):
                parts.append(f"{prepared.page_count} slides")
            clips = sum(len(s.clips) for s in prepared.slides)
            if clips:
                parts.append(f"{clips} audio/video")
            if any(s.notes for s in prepared.slides):
                parts.append("notes")
            state = ("⚠ " if prepared.warnings else "✓ ") + " · ".join(parts or ["ready"])
        return f"{number}   {item.name}\n       {item.label}  ·  {state}"

    def _update_row(self, key: str):
        for i in range(self.list.count()):
            row = self.list.item(i)
            if row.data(PATH_ROLE) == key:
                self.list.blockSignals(True)
                item = next(p for p in self.items if str(p.path) == key)
                row.setText(self._row_text(row.data(NUMBER_ROLE), item))
                row.setIcon(self._icon_for(item))
                self.list.blockSignals(False)

    def _icon_for(self, item: Presentation) -> QIcon:
        prepared = self.prepared.get(str(item.path))
        if prepared and prepared.thumb and not prepared.error:
            return _thumb_icon(prepared.path(prepared.thumb, item.path))
        return _thumb_icon(None, item.label)

    def _refresh_list(self):
        selected = self._selected_path()
        self.list.blockSignals(True)
        self.list.clear()
        number = 0
        for item in self.items:
            if item.enabled:
                number += 1
            label = f"{number:02d}" if item.enabled else " – "
            row = QListWidgetItem(self._row_text(label, item))
            row.setData(PATH_ROLE, str(item.path))
            row.setData(NUMBER_ROLE, label)
            row.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsDragEnabled | Qt.ItemIsUserCheckable)
            row.setCheckState(Qt.Checked if item.enabled else Qt.Unchecked)
            row.setIcon(self._icon_for(item))
            row.setToolTip(str(item.path))
            if not item.enabled:
                row.setForeground(Qt.gray)
            self.list.addItem(row)
            if str(item.path) == selected:
                self.list.setCurrentItem(row)
        self.list.blockSignals(False)
        self._update_details()
        self._update_summary()

    def _selected_path(self) -> str | None:
        row = self.list.currentItem()
        return row.data(PATH_ROLE) if row else None

    def _commit_order(self):
        if self.folder:
            save_order(self.folder, self.items)
        self._refresh_list()

    def _on_reordered(self):
        by_path = {str(p.path): p for p in self.items}
        self.items = [by_path[self.list.item(i).data(PATH_ROLE)] for i in range(self.list.count())]
        self._commit_order()

    def _on_item_changed(self, row: QListWidgetItem):
        for item in self.items:
            if str(item.path) == row.data(PATH_ROLE):
                item.enabled = row.checkState() == Qt.Checked
        self.list.setCurrentItem(row)
        self._commit_order()

    def _move(self, delta: int):
        i = self.list.currentRow()
        j = i + delta
        if i < 0 or not 0 <= j < len(self.items):
            return
        self.items[i], self.items[j] = self.items[j], self.items[i]
        self._commit_order()

    def _sort(self):
        key = self.sort_combo.currentData()
        if key == "random":
            if QMessageBox.question(self, "Random order", "Put all presentations in a random order?") != QMessageBox.Yes:
                return
            random.shuffle(self.items)
        elif key == "date":
            self.items.sort(key=lambda p: p.path.stat().st_mtime if p.path.exists() else 0)
        else:
            self.items.sort(key=lambda p: natural_key(p.name), reverse=key == "za")
        self._save_settings()
        self._commit_order()

    def _reprepare_selected(self):
        key = self._selected_path()
        item = next((p for p in self.items if str(p.path) == key), None)
        if item is None:
            return
        font_store.try_again()
        prepared = self.prepared.pop(key, None)
        if prepared and prepared.dir and Path(prepared.dir).parent.name in (CACHE_DIRNAME, self.cache_root.name):
            shutil.rmtree(prepared.dir, ignore_errors=True)
        self.status[key] = "Waiting…"
        self.worker.add(item)
        self._update_row(key)

    def _update_details(self, *_):
        key = self._selected_path()
        item = next((p for p in self.items if str(p.path) == key), None)
        if item is None:
            self.preview.clear()
            self.detail.setHtml("")
            return
        prepared = self.prepared.get(key)
        pixmap = QPixmap()
        if prepared and prepared.thumb and not prepared.error:
            pixmap = QPixmap(str(prepared.path(prepared.thumb, item.path)))
        if pixmap.isNull():
            self.preview.setText(self.status.get(key, item.label))
        else:
            self.preview.setPixmap(pixmap.scaled(QSize(370, 200), Qt.KeepAspectRatio, Qt.SmoothTransformation))
        html = [f"<b>{item.path.name}</b>"]
        if prepared and prepared.error:
            html.append(f"<p style='color:#d0342c'>{prepared.error}</p>")
        elif prepared:
            html += [f"<p style='color:#c98a00'>⚠ {w}</p>" for w in prepared.warnings]
            notes = next((s.notes for s in prepared.slides if s.notes), "")
            if notes:
                html.append(f"<p style='color:gray'>Notes: {notes[:200]}</p>")
        self.detail.setHtml("".join(html))

    def _update_summary(self):
        enabled = [p for p in self.items if p.enabled]
        ready = sum(1 for p in enabled if (pr := self.prepared.get(str(p.path))) and not pr.error)
        failed = sum(1 for p in enabled if (pr := self.prepared.get(str(p.path))) and pr.error)
        parts = [f"{len(enabled)} presentations", f"{ready} ready"]
        if failed:
            parts.append(f"{failed} can't be played")
        if len(self.items) - len(enabled):
            parts.append(f"{len(self.items) - len(enabled)} skipped")
        self.summary.setText("  ·  ".join(parts) if self.folder else "Choose the folder that holds everyone's presentation.")
        self.start_button.setEnabled(bool(enabled))
        self.start_selected.setEnabled(bool(enabled))

    # --- show ------------------------------------------------------------------

    def _screen(self, combo: QComboBox):
        return self._screen_at(combo, combo.currentIndex())

    def _screen_at(self, combo: QComboBox, index: int):
        return next((s for s in QGuiApplication.screens() if screens.screen_id(s) == combo.itemData(index)),
                    QGuiApplication.primaryScreen())

    def start_show(self, from_selected: bool):
        playlist = [p for p in self.items if p.enabled]
        if not playlist or self.controller is not None:
            return
        self._fill_screens()  # The screens may have changed since the lists were filled.
        if screens.distinct_count() == 1 and not self.windowed.isChecked():
            choice = QMessageBox.question(
                self, "Only one screen",
                "Only one screen is found, so the slides will fill this screen and there's no console "
                "with notes and sound controls.\n\nIf a beamer is connected and shows the same picture "
                "(duplicate/mirror), choose Cancel and click 'Use the beamer as a second screen'.\n\n"
                "Start anyway?",
                QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel)
            if choice != QMessageBox.Yes:
                return
        start = 0
        if from_selected:
            key = self._selected_path()
            start = next((i for i, p in enumerate(playlist) if str(p.path) == key), 0)
        self._save_settings()
        settings = ShowSettings(
            audience_screen=self._screen(self.beamer_combo),
            console_screen=self._screen(self.console_combo),
            windowed=self.windowed.isChecked(),
            talk_minutes=self.talk_spin.value(),
            auto_start=self.auto_spin.value(),
            cache_root=self.cache_root,
        )
        self.controller = ShowController(playlist, self.prepared, self.bus, settings, self,
                                         request_prepare=self._prepare_now)
        self.controller.finished.connect(lambda index: self._on_show_finished(playlist, index))
        self.hide()
        self.controller.start(start)

    def _prepare_now(self, item: Presentation):
        """The show is waiting for this one: front of the line."""
        key = str(item.path)
        self.prepared.pop(key, None)
        self.status[key] = "Waiting…"
        self.worker.add(item, urgent=True)

    def _on_show_finished(self, playlist: list[Presentation], index: int):
        self.controller.deleteLater()
        self.controller = None
        self.show()
        if 0 <= index < len(playlist):
            target = str(playlist[index].path)
            for i in range(self.list.count()):
                if self.list.item(i).data(PATH_ROLE) == target:
                    self.list.setCurrentRow(i)
        self.raise_()
        self.activateWindow()
