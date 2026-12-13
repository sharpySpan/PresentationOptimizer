"""Run by test_screens.py in its own process, because Qt's screens are fixed at start-up: the
offscreen platform pretends the screens in screens.json (in the cwd) are connected. scenario.json
says which screen should end up as the beamer and which as the console.

Goes through everything a teacher does: the default choice, swapping, Identify, the choice
surviving a restart, a full-screen show driven with the arrow keys, and screens rearranged
mid-show."""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen:configfile=screens.json"  # Relative: 'C:' would split the option.

from PySide6.QtCore import QSettings, QStandardPaths, Qt  # noqa: E402
from PySide6.QtGui import QGuiApplication  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from showrunner import screens, system  # noqa: E402

scenario = json.loads(Path("scenario.json").read_text())
app = QApplication(["test"])
app.setOrganizationName("ShowrunnerTest")
app.setApplicationName(f"ShowrunnerScreens{os.getpid()}")
QSettings().clear()
system.converter_names = lambda: ["LibreOffice"]
documents = Path(tempfile.mkdtemp())
real = QStandardPaths.writableLocation
QStandardPaths.writableLocation = lambda loc: str(documents) if loc == QStandardPaths.DocumentsLocation else real(loc)

from showrunner.main_window import MainWindow  # noqa: E402
from test_show import _pdf  # noqa: E402


def by_name(name):
    return next(s for s in QGuiApplication.screens() if s.name() == name)


def wait_until(condition, seconds=30):
    end = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > end:
            raise AssertionError("timed out")
        QTest.qWait(20)


def near(a, b, slack=2):
    return all(abs(x - y) <= slack for x, y in zip(a.getRect(), b.getRect()))


assert len(QGuiApplication.screens()) == len(scenario["screens"]), QGuiApplication.screens()
if scenario.get("mirrored"):
    # Linux reports a mirrored beamer as a second screen at the very same place as the laptop's.
    from PySide6.QtWidgets import QMessageBox  # noqa: E402

    window = MainWindow()
    assert scenario["mirrored"] + " shows the same picture" in window.screen_hint.text(), window.screen_hint.text()
    assert not window.extend_button.isHidden()
    _pdf(window.folder / "a.pdf", 2, "a")
    window.reload_folder()
    window.windowed.setChecked(False)
    asked = []
    QMessageBox.question = lambda *a, **k: asked.append(a[1]) or QMessageBox.Yes
    window.start_show(False)
    assert asked == ["Only one screen"], asked
    assert window.controller.console is None  # Never a full-screen slide on top of a console
    window.controller.stop()
    window.close()
    QSettings().clear()
    print("OK mirrored")
    sys.exit(0)
assert QGuiApplication.primaryScreen().name() == scenario["primary"], QGuiApplication.primaryScreen().name()
B, C = scenario["beamer"], scenario["console"]
# Screens looked up fresh each time: window.screen() ties a QScreen's Python object to the window.
beamer, console = (lambda: by_name(B)), (lambda: by_name(C))
for screen in QGuiApplication.screens():
    assert screens.is_builtin(screen) == (screen.name() == scenario.get("builtin")), screen.name()

window = MainWindow()
# The set-up window fits the main screen, Start button included (1366×768 laptops).
main_area = QGuiApplication.primaryScreen().availableGeometry()
assert window.height() <= main_area.height() and window.width() <= main_area.width(), (window.size(), main_area)
assert window.minimumSizeHint().height() <= 600, window.minimumSizeHint()
combo_labels = [window.beamer_combo.itemText(i) for i in range(window.beamer_combo.count())]
assert len(combo_labels) == len(scenario["screens"]), combo_labels
assert [s.name() for s in screens.ordered()] == scenario["order"], [s.name() for s in screens.ordered()]
for number, (text, screen) in enumerate(zip(combo_labels, screens.ordered()), 1):
    assert text.startswith(f"{number} · "), text
    real_size = next(f"{s['width']}×{s['height']}" for s in scenario["screens"] if s["name"] == screen.name())
    assert f"({real_size}" in text, (text, real_size)  # Real pixels, also on a scaled screen
if scenario.get("builtin"):
    assert sum("this laptop's own screen" in t for t in combo_labels) == 1, combo_labels

pick = scenario.get("pick")
if pick:  # More than one candidate: the teacher picks the beamer() from the list.
    window.beamer_combo.setCurrentIndex(window.beamer_combo.findData(screens.screen_id(by_name(pick))))
    window._on_screen_chosen(window.beamer_combo)
assert window._screen(window.beamer_combo) is beamer(), window.beamer_combo.currentText()
assert window._screen(window.console_combo) is console(), window.console_combo.currentText()
assert window.extend_button.isHidden() and window.screen_hint.isHidden(), window.screen_hint.text()

# Choosing the console()'s screen as the beamer() swaps them instead of clashing.
window.beamer_combo.setCurrentIndex(window.beamer_combo.findData(screens.screen_id(console())))
window._on_screen_chosen(window.beamer_combo)
assert window._screen(window.console_combo) is not console()
assert window._screen(window.beamer_combo) is not window._screen(window.console_combo)
window.beamer_combo.setCurrentIndex(window.beamer_combo.findData(screens.screen_id(beamer())))
window.console_combo.setCurrentIndex(window.console_combo.findData(screens.screen_id(console())))
window._save_settings()

# Swap twice = back to the start; Identify puts the right role on the right screen.
window._swap_screens()
assert window._screen(window.beamer_combo) is console() and window._screen(window.console_combo) is beamer()
window._swap_screens()
assert window._screen(window.beamer_combo) is beamer() and window._screen(window.console_combo) is console()
assert sorted(o.screen().name() for o in window.overlays) == sorted(s.name() for s in QGuiApplication.screens())
for overlay in window.overlays:
    text = overlay.findChildren(type(window.screen_hint))[1].text()
    assert overlay.screen().geometry().contains(overlay.geometry()), overlay.geometry()
    if overlay.screen().name() == B:
        assert text.startswith("BEAMER"), text
    elif overlay.screen().name() == C:
        assert text.startswith("CONSOLE"), text
    else:
        assert text.startswith("Not used"), text
    overlay.close()

# The choice survives a restart.
window._save_settings()
window.close()
window = MainWindow()
assert window._screen(window.beamer_combo) is beamer() and window._screen(window.console_combo) is console()

# A real full-screen show, driven with the keyboard.
_pdf(window.folder / "a.pdf", 3, "a")
_pdf(window.folder / "b - Groep 7 Duurzame energie in Nederland eindpresentatie_definitief_versie3.pdf", 2, "b")
window.reload_folder()
wait_until(lambda: len(window.prepared) == 2 and all(not p.error for p in window.prepared.values()))
window.windowed.setChecked(False)
window.start_show(False)
show = window.controller
assert show.console is not None and window.isHidden()


def check_placed():
    QTest.qWait(50)
    assert show.audience.screen().name() == B, show.audience.screen().name()
    assert near(show.audience.geometry(), beamer().geometry()), (show.audience.geometry(), beamer().geometry())
    assert show.console.screen().name() == C, show.console.screen().name()
    assert show.console.geometry().intersects(console().availableGeometry())
    assert show.console.minimumSizeHint().width() <= 1024, show.console.minimumSizeHint()
    assert not show.console.geometry().intersects(beamer().geometry()), ("console spills onto the beamer",
                                                                         show.console.geometry(), show.console.minimumSizeHint(),
                                                                         console().availableGeometry())


check_placed()
QTest.keyClick(show.console, Qt.Key_Right)  # Up next -> first slide
wait_until(lambda: show.mode.name == "TALK")
QTest.keyClick(show.console, Qt.Key_Right)
assert show.page == 1
QTest.keyClick(show.audience, Qt.Key_PageDown)  # A presenter clicker sends Page Down
assert show.page == 2
QTest.keyClick(show.console, Qt.Key_Left)
assert show.page == 1
# The slide is rendered sharp for the beamer(): as many pixels as the beamer() has.


def check_sharp(screen):
    QTest.qWait(50)
    pixmap = show.audience.stage.pix_item.pixmap()
    rect = show.audience.stage.slide_rect()
    assert abs(pixmap.width() - int(rect.width() * screen.devicePixelRatio())) <= 2, (pixmap.width(), rect.width())


check_sharp(beamer())
# Moved to a screen with other scaling mid-talk (and back): rendered sharp for each.
show._place(show.audience, console(), fullscreen=True)
check_sharp(console())
show._place(show.audience, beamer(), fullscreen=True)
check_sharp(beamer())
assert show.console.current.pixmap is not None

# Screens rearranged mid-show (cable wobble, Win+P): slides back on the beamer(), never over the console().
show.settings.audience_screen = console()
show._replace_windows()
check_placed()
show.audience.showNormal()  # Something knocked it out of full screen: it's put right again.
show.audience.move(console().geometry().topLeft())
show._replace_windows()
check_placed()
QTest.qWait(1500)  # The placement double-check must not undo anything.
check_placed()

QTest.keyClick(show.console, Qt.Key_Escape)  # End the talk
assert show.mode.name in ("UP_NEXT", "END")
show.stop()
wait_until(lambda: window.controller is None)
assert window.isVisible()

# Started while the beamer was still mirrored (one screen: no console, slides full screen), then
# the beamer is switched to extend: slides move to the beamer and the console appears.
from showrunner.show import ShowController, ShowSettings  # noqa: E402

settings = ShowSettings(audience_screen=console(), console_screen=console(), windowed=False, talk_minutes=0,
                        auto_start=0, cache_root=window.cache_root)
playlist = [p for p in window.items if p.enabled]
show = ShowController(playlist, window.prepared, window.bus, settings, window)
show.start(0)
assert show.console is None
QTest.qWait(50)
assert near(show.audience.geometry(), console().geometry())
QTest.keyClick(show.audience, Qt.Key_Right)
wait_until(lambda: show.mode.name == "TALK")
show._screen_added(beamer())  # What Qt reports when the beamer switches from mirror to extend
wait_until(lambda: show.console is not None)
QTest.qWait(500)
check_placed()
assert show.console.now_label.text() == playlist[0].name  # Up to date straight away
QTest.keyClick(show.console, Qt.Key_Right)
assert show.page == 1
show.stop()
show.deleteLater()

window.close()
QSettings().clear()
print("OK " + json.dumps({"beamer": B, "console": C}))
