"""The show on this computer's real display system (not Qt's pretend 'offscreen' screens).

Windows: window positions are read back through the Windows API, and the slides must really cover
the whole monitor with nothing (taskbar) on top. Opt-in, because it takes over the screen for a
few seconds: SHOWRUNNER_REAL_DISPLAY=1. Also run with QT_SCALE_FACTOR=1.5 to act like 150% scaling.
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).parent

SCRIPT = r'''
import ctypes, os, sys, tempfile, time
from ctypes import wintypes
from pathlib import Path
from PySide6.QtCore import QSettings, QStandardPaths, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

app = QApplication(["test"])
app.setOrganizationName("ShowrunnerTest")
app.setApplicationName("ShowrunnerRealDisplay")
QSettings().clear()
from showrunner import screens, system
system.converter_names = lambda: ["LibreOffice"]
documents = Path(tempfile.mkdtemp())
real = QStandardPaths.writableLocation
QStandardPaths.writableLocation = lambda loc: str(documents) if loc == QStandardPaths.DocumentsLocation else real(loc)
from showrunner.main_window import MainWindow
from test_show import _pdf

user32 = ctypes.WinDLL("user32")
user32.WindowFromPoint.argtypes = [wintypes.POINT]
user32.WindowFromPoint.restype = wintypes.HWND
user32.GetAncestor.restype = wintypes.HWND
user32.GetForegroundWindow.restype = wintypes.HWND


def rect_of(widget):
    r = wintypes.RECT()
    user32.GetWindowRect(wintypes.HWND(int(widget.winId())), ctypes.byref(r))
    return (r.left, r.top, r.right, r.bottom)


def monitor_rects():
    rects = []
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
    def cb(h, dc, r, lp):
        rects.append((r.contents.left, r.contents.top, r.contents.right, r.contents.bottom))
        return True
    user32.EnumDisplayMonitors(None, None, proc(cb), 0)
    return rects


def top_window_at(x, y):
    return user32.GetAncestor(user32.WindowFromPoint(wintypes.POINT(x, y)), 2)  # GA_ROOT


print("Qt:", [(s.name(), s.geometry().getRect(), s.devicePixelRatio()) for s in QGuiApplication.screens()])
print("Windows monitors (real pixels):", monitor_rects())
window = MainWindow()
window.show()
QTest.qWait(300)
labels = [window.beamer_combo.itemText(i) for i in range(window.beamer_combo.count())]
print("labels:", labels)
assert all(" · " in t and "×" in t for t in labels), labels

window._identify_screens()
QTest.qWait(300)
for overlay in window.overlays:
    r = rect_of(overlay)
    assert any(m[0] <= r[0] and r[2] <= m[2] and m[1] <= r[1] and r[3] <= m[3] for m in monitor_rects()), r
    overlay.close()
print("PASS identify overlays inside a monitor")

_pdf(window.folder / "a.pdf", 3, "a")
window.reload_folder()
end = time.monotonic() + 60
while not window.prepared and time.monotonic() < end:
    QTest.qWait(50)
window.windowed.setChecked(False)
QMessageBox.question = lambda *a, **k: QMessageBox.Yes  # One screen here: 'start anyway'
window.start_show(False)
show = window.controller
QTest.qWait(1500)
hwnd = int(show.audience.winId())
r = rect_of(show.audience)
monitors = monitor_rects()
print("slides window (real pixels):", r, "fullscreen:", show.audience.isFullScreen())
if show.console is None:  # Slides fill a whole monitor; nothing (taskbar) on top anywhere on it
    assert r in monitors, (r, monitors)
    for x, y in ((r[0] + 5, r[3] - 5), ((r[0] + r[2]) // 2, r[3] - 2), (r[2] - 5, r[3] - 5), (r[0] + 5, r[1] + 5)):
        assert top_window_at(x, y) == hwnd, ("something covers the slides at", x, y)
    print("PASS slides cover the whole monitor, taskbar hidden")
QTest.keyClick(show.audience, Qt.Key_Right)
end = time.monotonic() + 20
while show.mode.name != "TALK" and time.monotonic() < end:
    QTest.qWait(50)
QTest.keyClick(show.audience, Qt.Key_Right)
assert show.page == 1, show.page
QTest.qWait(300)
pix = show.audience.stage.pix_item.pixmap()
rect = show.audience.stage.slide_rect()
assert abs(pix.width() - int(rect.width() * show.audience.devicePixelRatioF())) <= 2, (pix.width(), rect.width())
print("PASS keys work, slide rendered sharp:", pix.width(), "px for", rect.width(), "x", show.audience.devicePixelRatioF())
show.stop()
QTest.qWait(300)

window.windowed.setChecked(True)  # Test mode: two normal windows
window.start_show(False)
show = window.controller
QTest.qWait(1200)
ra, rc = rect_of(show.audience), rect_of(show.console)
print("test mode: slides", ra, "console", rc)
assert not show.audience.isFullScreen() and show.console is not None
assert any(m[0] <= ra[0] < m[2] and m[1] <= ra[1] < m[3] for m in monitors), ra
show.stop()
QTest.qWait(300)
window.close()
QSettings().clear()
print("OK real display")
'''


@pytest.mark.skipif(sys.platform != "win32" or os.environ.get("SHOWRUNNER_REAL_DISPLAY") != "1",
                    reason="opt-in: takes over this Windows computer's screen for a few seconds")
@pytest.mark.parametrize("scale", ["1", "1.5"])
def test_show_on_the_real_windows_display(scale):
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(HERE.parent), str(HERE)]), QT_SCALE_FACTOR=scale)
    env.pop("QT_QPA_PLATFORM", None)
    result = subprocess.run([sys.executable, "-c", SCRIPT], env=env, capture_output=True, text=True, timeout=180)
    print(result.stdout)
    assert result.returncode == 0 and "OK real display" in result.stdout, result.stdout + result.stderr
