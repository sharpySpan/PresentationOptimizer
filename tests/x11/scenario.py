"""Real screens, changed live: a real X server (Xorg with the dummy driver) whose virtual outputs
are switched on, off, mirrored, extended, resized and moved with xrandr while Showrunner runs -
what happens when a beamer cable goes in or out, or someone presses Win+P / changes settings.

Where the windows end up is read back from the X server itself (xwininfo), not taken from Qt.
DUMMY0 plays the laptop screen, DUMMY1 the beamer. Run by test_x11_screens.py.
"""
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "xcb"

from PySide6.QtCore import QRect, QSettings, QStandardPaths, Qt  # noqa: E402
from PySide6.QtGui import QGuiApplication  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

WM = os.environ.get("SHOWRUNNER_WM", "none")


def log(*parts):
    print(*parts, flush=True)


def xrandr(*args, check=True):
    log("$ xrandr", *args)
    result = subprocess.run(["xrandr", *args], capture_output=True, text=True)
    if check and result.returncode:
        raise AssertionError(f"xrandr {args} failed: {result.stderr}")
    return result.stdout


def ensure_mode(output, width, height):
    name = f"{width}x{height}"
    listing = xrandr("-q")
    block = re.search(rf"^{output} .*?(?=^\S|\Z)", listing, re.S | re.M)
    if block and re.search(rf"^\s+{name}[\s_]", block.group(0), re.M):
        return name
    modeline = subprocess.run(["cvt", str(width), str(height), "60"], capture_output=True, text=True).stdout
    parts = next(line for line in modeline.splitlines() if line.startswith("Modeline")).split()[1:]
    mode = parts[0].strip('"')
    xrandr("--newmode", mode, *parts[1:], check=False)  # Already there from an earlier run: fine.
    xrandr("--addmode", output, mode)
    return mode


def plug(output, width, height, *placement):
    xrandr("--output", output, "--mode", ensure_mode(output, width, height), *placement)


def unplug(output):
    xrandr("--output", output, "--off")


def x_geometry(title):
    """Where the X server says the window is (client area, root coordinates)."""
    out = subprocess.run(["xwininfo", "-name", title], capture_output=True, text=True).stdout

    def get(key):
        return int(re.search(rf"{key}:\s+(-?\d+)", out).group(1))

    return QRect(get("Absolute upper-left X"), get("Absolute upper-left Y"), get("Width"), get("Height"))


def x_state(title):
    return subprocess.run(["xprop", "-name", title, "_NET_WM_STATE"], capture_output=True, text=True).stdout


def wait_until(condition, seconds=20, what="condition"):
    end = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > end:
            raise AssertionError(f"timed out waiting for {what}; screens: {describe()}")
        QTest.qWait(50)


def describe():
    return [(s.name(), s.geometry().getRect()) for s in QGuiApplication.screens()]


def by_name(name):
    return next(s for s in QGuiApplication.screens() if s.name() == name)


def has(names):
    return lambda: sorted({s.name() for s in QGuiApplication.screens()}) == sorted(names)


def near(a, b, slack=2):
    return all(abs(x - y) <= slack for x, y in zip(a.getRect(), b.getRect()))


# --- start: only the laptop screen ------------------------------------------------
for n in range(1, 4):
    xrandr("--output", f"DUMMY{n}", "--off", check=False)
plug("DUMMY0", 1366, 768, "--pos", "0x0", "--primary")
log(xrandr("-q"))

app = QApplication(["test"])
app.setOrganizationName("ShowrunnerTest")
app.setApplicationName("ShowrunnerX11")
QSettings().clear()
from showrunner import screens, system  # noqa: E402

system.converter_names = lambda: ["LibreOffice"]
documents = Path(tempfile.mkdtemp())
real = QStandardPaths.writableLocation
QStandardPaths.writableLocation = lambda loc: str(documents) if loc == QStandardPaths.DocumentsLocation else real(loc)
from showrunner.main_window import MainWindow  # noqa: E402

sys.path.insert(0, str(Path(__file__).parent.parent))
from test_show import _pdf  # noqa: E402

wait_until(has(["DUMMY0"]), what="one screen")
log("Qt sees", describe(), "window manager:", WM)
window = MainWindow()
window.show()
QTest.qWait(500)
assert "Only one screen" in window.screen_hint.text(), window.screen_hint.text()
assert not window.extend_button.isHidden()
log("PASS one screen: explains mirroring, offers 'Use the beamer as a second screen'")

# --- beamer plugged in, mirrored (the usual first state) -----------------------
plug("DUMMY1", 1366, 768, "--same-as", "DUMMY0")
QTest.qWait(2000)
log("mirrored: Qt sees", describe())
assert screens.distinct_count() == 1, describe()
assert window.extend_button.isVisible(), "no extend button while mirrored"
log("PASS mirrored: still one picture, hint:", window.screen_hint.text())

# --- switched to extend --------------------------------------------------------
plug("DUMMY1", 1920, 1080, "--right-of", "DUMMY0")
wait_until(lambda: screens.distinct_count() == 2, what="extend")
QTest.qWait(1000)  # The set-up screen refreshes its lists
log("extended: Qt sees", describe())
assert window._screen(window.beamer_combo).name() == "DUMMY1", window.beamer_combo.currentText()
assert window._screen(window.console_combo).name() == "DUMMY0", window.console_combo.currentText()
assert window.screen_hint.isHidden() and window.extend_button.isHidden(), window.screen_hint.text()
log("PASS extend: lists refreshed by themselves, beamer = DUMMY1, console = DUMMY0")

# --- the show ------------------------------------------------------------------
_pdf(window.folder / "a.pdf", 3, "a")
_pdf(window.folder / "b.pdf", 2, "b")
window.reload_folder()
wait_until(lambda: len(window.prepared) == 2, seconds=60, what="preparing")
window.windowed.setChecked(False)
window.start_show(False)
show = window.controller


def check(beamer, console, step):
    """beamer: name of the screen the slides must fill, or None = windowed on the console's screen."""
    QTest.qWait(1500)  # Window manager, the 800 ms settle delay and the placement double-check
    audience = x_geometry("Showrunner - beamer")
    console_screen = by_name(console).geometry()
    if beamer:
        target = by_name(beamer).geometry()
        assert near(audience, target), f"{step}: slides at {audience}, beamer is {target}; {describe()}"
        if WM != "none":
            assert "_NET_WM_STATE_FULLSCREEN" in x_state("Showrunner - beamer"), x_state("Showrunner - beamer")
    else:
        assert console_screen.contains(audience.center()), f"{step}: slides at {audience}; {describe()}"
    if show.console is not None:
        desk = x_geometry("Showrunner - console")
        assert console_screen.contains(desk.center()), f"{step}: console at {desk}, laptop is {console_screen}"
        if beamer:
            assert not desk.intersects(by_name(beamer).geometry()), f"{step}: console {desk} reaches the beamer"
    log(f"PASS {step}: slides {audience.getRect()}, console "
        f"{x_geometry('Showrunner - console').getRect() if show.console else None}")


check("DUMMY1", "DUMMY0", "show starts")
QTest.keyClick(show.console, Qt.Key_Right)
wait_until(lambda: show.mode.name == "TALK", what="talk")
QTest.keyClick(show.console, Qt.Key_Right)
assert show.page == 1

unplug("DUMMY1")  # Cable pulled mid-talk
wait_until(has(["DUMMY0"]), what="unplug")
check(None, "DUMMY0", "beamer unplugged mid-talk (slides become a window, console stays)")
assert show.mode.name == "TALK" and show.page == 1

plug("DUMMY1", 1920, 1080, "--right-of", "DUMMY0")  # Plugged back in
wait_until(lambda: screens.distinct_count() == 2, what="replug")
check("DUMMY1", "DUMMY0", "beamer plugged back in")

plug("DUMMY1", 1280, 720, "--right-of", "DUMMY0")  # Beamer switches resolution
wait_until(lambda: by_name("DUMMY1").geometry().width() == 1280, what="resolution change")
check("DUMMY1", "DUMMY0", "beamer resolution changed to 1280x720")

xrandr("--output", "DUMMY1", "--left-of", "DUMMY0")  # Moved to the other side in the settings
wait_until(lambda: by_name("DUMMY0").geometry().x() == 1280, what="move")
check("DUMMY1", "DUMMY0", "beamer moved to the left")

xrandr("--output", "DUMMY1", "--primary")  # Beamer made the main screen
QTest.qWait(1000)
check("DUMMY1", "DUMMY0", "beamer made the main screen")

plug("DUMMY1", 1366, 768, "--same-as", "DUMMY0")  # Win+P 'Duplicate' mid-show
wait_until(lambda: screens.distinct_count() == 1, what="mirror")
xrandr("--output", "DUMMY0", "--primary")
check(None, "DUMMY0", "switched to mirror mid-show (console not covered)")

plug("DUMMY1", 1920, 1080, "--right-of", "DUMMY0")  # ... and back to extend
wait_until(lambda: screens.distinct_count() == 2, what="extend again")
check("DUMMY1", "DUMMY0", "back to extend")
QTest.keyClick(show.audience, Qt.Key_PageDown)  # Clicker still works
assert show.page == 2
show.stop()
wait_until(lambda: window.controller is None, what="show end")

# --- started while still mirrored, extended mid-show -----------------------------
plug("DUMMY1", 1366, 768, "--same-as", "DUMMY0")
wait_until(lambda: screens.distinct_count() == 1, what="mirror before start")
QTest.qWait(800)
QMessageBox.question = lambda *a, **k: QMessageBox.Yes  # 'Only one screen - start anyway?'
window.start_show(False)
show = window.controller
assert show.console is None
QTest.qWait(1500)
audience = x_geometry("Showrunner - beamer")
assert near(audience, by_name("DUMMY0").geometry()), audience
log("PASS started while mirrored: slides fill the one picture", audience.getRect())
QTest.keyClick(show.audience, Qt.Key_Right)
wait_until(lambda: show.mode.name == "TALK", what="talk 2")
plug("DUMMY1", 1920, 1080, "--right-of", "DUMMY0")
wait_until(lambda: show.console is not None, what="console appears")
check("DUMMY1", "DUMMY0", "extended mid-show: console appears on the laptop, slides on the beamer")
assert show.console.now_label.text() == show.items[0].name
show.stop()
wait_until(lambda: window.controller is None, what="show end 2")
window.close()
QSettings().clear()
log("OK all real-X11 screen steps passed")
