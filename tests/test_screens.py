"""Picking the beamer and console screens: two-screen layouts, mirroring, and the 'Extend' help."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings, QStandardPaths  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from showrunner import screens, system  # noqa: E402

HERE = Path(__file__).parent


def _screen(name, x, y, w, h, scale=1, **extra):
    """w x h in the OS's scaled ("logical") pixels; x, y and the config's size in real pixels, as on
    Windows. Scaling goes through QT_SCREEN_SCALE_FACTORS, as Qt does with Windows' own scaling."""
    return dict(name=name, x=x, y=y, width=round(w * scale), height=round(h * scale), logicalDpi=96, dpr=1,
                scale=scale, **extra)


MAC = "Built-in Retina Display"
EPSON = "EPSON PJ"
# Every layout: (screens, beamer, console, builtin, pick). Positions are in the OS's desktop
# coordinates. The first screen listed is meant to be the main (primary) screen; Qt's offscreen
# platform makes the alphabetically first name primary (capitals first), so the names are chosen to match.
LAYOUTS = {
    # Usual: laptop is the main screen, beamer extends to the right.
    "laptop-main": ([_screen(MAC, 0, 0, 1440, 900), _screen(EPSON, 1440, 0, 1920, 1080)], EPSON, MAC, MAC, None),
    # Beamer made the main screen (Windows sometimes does this): the console still goes on the laptop.
    "beamer-main": ([_screen(EPSON, 0, 0, 1920, 1080), _screen("eDP-1", 1920, 0, 1440, 900)], EPSON, "eDP-1",
                    "eDP-1", None),
    # Beamer placed left of the laptop: negative coordinates.
    "beamer-left": ([_screen(MAC, 0, 0, 1440, 900), _screen(EPSON, -1920, 0, 1920, 1080)], EPSON, MAC, MAC, None),
    # Beamer placed above the laptop.
    "beamer-above": ([_screen(MAC, 0, 0, 1440, 900), _screen(EPSON, -240, -1080, 1920, 1080)], EPSON, MAC, MAC,
                     None),
    # Cheap school laptop (1366×768) and an old 1024×768 beamer.
    "small-laptop": ([_screen("Built-in Display", 0, 0, 1366, 768), _screen("VGA-1", 1366, 0, 1024, 768)],
                     "VGA-1", "Built-in Display", "Built-in Display", None),
    # Old beamer with a low resolution.
    "old-beamer": ([_screen(MAC, 0, 0, 1440, 900), _screen("Generic PnP Monitor", 1440, 0, 1024, 768)],
                   "Generic PnP Monitor", MAC, MAC, None),
    # Sharp laptop screen (200% scaling) next to a 100% beamer, and the other way round.
    "hidpi-laptop": ([_screen(MAC, 0, 0, 1440, 900, scale=2), _screen(EPSON, 2880, 0, 1920, 1080)], EPSON, MAC, MAC,
                     None),
    "hidpi-beamer": ([_screen("LVDS-1", 0, 0, 1366, 768), _screen("Samsung TV", 1366, 0, 1920, 1080, scale=2)],
                     "Samsung TV", "LVDS-1", "LVDS-1", None),
    # Full-HD laptop next to a 4K TV at 200%: same size, twice the pixels.
    "4k-tv": ([_screen("Built-in Display", 0, 0, 1920, 1080), _screen("LG TV", 1920, 0, 1920, 1080, scale=2)],
              "LG TV", "Built-in Display", "Built-in Display", None),
    # 125% scaling on a Windows laptop: odd sizes after rounding.
    # (Windows device names; the laptop is recognised as the main screen here.)
    "windows-125": ([_screen(r"\\.\DISPLAY1", 0, 0, 1536, 864, scale=1.25),
                     _screen(r"\\.\DISPLAY2", 1920, 0, 1920, 1080)],
                    r"\\.\DISPLAY2", r"\\.\DISPLAY1", None, None),
    # Dutch Mac: the laptop screen has a Dutch name.
    "dutch-mac": ([_screen("Ingebouwd Retina-beeldscherm", 0, 0, 1512, 982, scale=2),
                   _screen("Projector", 3024, 0, 1920, 1080)],
                  "Projector", "Ingebouwd Retina-beeldscherm", "Ingebouwd Retina-beeldscherm", None),
    # Desktop PC in the classroom: no laptop screen. Console on the main screen.
    "desktop-pc": ([_screen("Dell P2419H", 0, 0, 1920, 1080), _screen(EPSON, 1920, 0, 1920, 1080)], EPSON,
                   "Dell P2419H", None, None),
    # Two identical monitors (same name): told apart by position.
    "twin-monitors": ([_screen("Generic PnP Monitor", 0, 0, 1920, 1080, serialNumber="A"),
                       _screen("Generic PnP Monitor ", 1920, 0, 1920, 1080, serialNumber="B")],
                      "Generic PnP Monitor ", "Generic PnP Monitor", None, None),
    # Laptop + extra monitor + beamer: the teacher picks the beamer, the console stays on the laptop.
    "three-screens": ([_screen("Built-in Display", 0, 0, 1920, 1200), _screen("DP-2", 1920, 0, 2560, 1440),
                       _screen("HDMI-1", 4480, 0, 1280, 720)], "HDMI-1", "Built-in Display", "Built-in Display",
                      "HDMI-1"),
}


@pytest.mark.parametrize("layout", LAYOUTS)
def test_laptop_and_beamer(tmp_path, layout):
    found, beamer, console, builtin, pick = LAYOUTS[layout]
    order = [s["name"] for s in sorted(found, key=lambda s: (s["x"], s["y"]))]
    (tmp_path / "screens.json").write_text(json.dumps({"screens": found}))
    (tmp_path / "scenario.json").write_text(json.dumps(dict(screens=found, beamer=beamer, console=console,
                                                            builtin=builtin, pick=pick, order=order,
                                                            primary=found[0]["name"])))
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(HERE.parent), str(HERE)]))
    env.pop("QT_QPA_PLATFORM", None)
    env["QT_SCREEN_SCALE_FACTORS"] = ";".join(f"{s['name']}={s['scale']}" for s in found)
    result = subprocess.run([sys.executable, str(HERE / "screens_scenario.py")], cwd=tmp_path, env=env,
                            capture_output=True, text=True, timeout=180)
    assert result.returncode == 0 and "OK" in result.stdout, result.stdout + result.stderr


def test_mirrored_pair_counts_as_one_screen(tmp_path):
    found = [_screen("eDP-1", 0, 0, 1366, 768), _screen("HDMI-1", 0, 0, 1366, 768)]
    (tmp_path / "screens.json").write_text(json.dumps({"screens": found}))
    (tmp_path / "scenario.json").write_text(json.dumps(dict(screens=found, mirrored="HDMI-1")))
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(HERE.parent), str(HERE)]))
    env.pop("QT_QPA_PLATFORM", None)
    result = subprocess.run([sys.executable, str(HERE / "screens_scenario.py")], cwd=tmp_path, env=env,
                            capture_output=True, text=True, timeout=180)
    assert result.returncode == 0 and "OK mirrored" in result.stdout, result.stdout + result.stderr


@pytest.fixture
def window(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    app.setOrganizationName("ShowrunnerTest")
    app.setApplicationName("ShowrunnerOneScreen")
    QSettings().clear()
    monkeypatch.setattr(system, "converter_names", lambda: ["LibreOffice"])
    monkeypatch.setattr(QStandardPaths, "writableLocation",
                        lambda loc, real=QStandardPaths.writableLocation: str(tmp_path / "Documents")
                        if loc == QStandardPaths.DocumentsLocation else real(loc))
    from showrunner.main_window import MainWindow

    win = MainWindow()
    yield win
    win.close()
    QSettings().clear()


def test_one_screen_explains_mirroring(window, monkeypatch):
    """Beamer in duplicate/mirror mode = one screen: say so, offer to extend, don't start silently."""
    assert not window.screen_hint.isHidden() and "Only one screen" in window.screen_hint.text()
    assert not window.extend_button.isHidden()

    from test_show import _pdf

    _pdf(window.folder / "a.pdf", 1, "a")
    window.reload_folder()
    window.windowed.setChecked(False)
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a[1]) or QMessageBox.Cancel)
    window.start_show(False)
    assert asked == ["Only one screen"] and window.controller is None

    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    window.start_show(False)
    assert window.controller is not None and window.controller.console is None
    window.controller.stop()


def test_extend_button(window, monkeypatch):
    launched = []
    monkeypatch.setattr(screens.subprocess, "Popen", lambda args, **kw: launched.append(args))
    opened = []
    monkeypatch.setattr(screens.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    window.extend_button.click()
    if system.IS_WINDOWS:
        assert launched and launched[0][0].endswith("DisplaySwitch.exe") and launched[0][1] == "/extend"
    elif system.IS_MAC:
        assert opened and "Displays" in opened[0]
    assert window.screen_hint.text() and not window.screen_hint.isHidden()


class FakeScreen:
    def __init__(self, name, model="", manufacturer="", at=0):
        self._name, self._model, self._manufacturer, self._x = name, model, manufacturer, at

    def name(self):
        return self._name

    def model(self):
        return self._model

    def manufacturer(self):
        return self._manufacturer

    def devicePixelRatio(self):
        return 1.0

    def geometry(self):
        from PySide6.QtCore import QRect

        return QRect(self._x, 0, 1280, 800)


@pytest.mark.parametrize("screen, builtin", [
    (FakeScreen("Built-in Retina Display"), True),
    (FakeScreen("Color LCD"), True),
    (FakeScreen("eDP-1"), True),
    (FakeScreen("\\\\.\\DISPLAY1", "", "BOE"), True),
    (FakeScreen("HDMI-1", "EPSON PJ", "Seiko Epson"), False),
    (FakeScreen("Generic PnP Monitor"), False),
])
def test_builtin_detection(screen, builtin, monkeypatch):
    monkeypatch.setattr(screens, "_native", lambda: [])  # Names only (Linux, or the OS gave nothing)
    assert screens.is_builtin(screen) is builtin


def test_labels_are_readable(monkeypatch):
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(screens, "_native", lambda: [])
    assert screens.label(FakeScreen("\\\\.\\DISPLAY2"), 2).startswith("2 · Screen (1280×800)")
    assert "probably the beamer" in screens.label(FakeScreen("HDMI-1", "EPSON PJ"), 2)
    assert "this laptop's own screen" in screens.label(FakeScreen("eDP-1"), 1)


def test_os_display_info_beats_names(monkeypatch):
    """Windows/macOS say which display is built in, how it's connected and whether it's mirrored."""
    from showrunner.native_displays import Display

    QApplication.instance() or QApplication([])
    found = [Display(0, 0, builtin=True), Display(1280, 0, builtin=False, name="EPSON PJ", connection="HDMI")]
    monkeypatch.setattr(screens, "_native", lambda: found)
    laptop, beamer = FakeScreen(r"\\.\DISPLAY1"), FakeScreen(r"\\.\DISPLAY2", at=1280)
    assert screens.is_builtin(laptop) and not screens.is_builtin(beamer)
    assert screens.label(beamer, 2).startswith("2 · EPSON PJ (1280×800, HDMI) - ")
    assert "this laptop's own screen" in screens.label(laptop, 1)
    assert not screens.is_builtin(FakeScreen("Built-in Retina Display", at=1280))  # The OS knows better
    assert screens.mirrored() == []
    found[1].mirrored = found[0].mirrored = True
    assert screens.mirrored() == ["EPSON PJ"]


def test_mirrored_beamer_is_explained(window, monkeypatch):
    from showrunner.native_displays import Display

    monkeypatch.setattr(screens, "_native", lambda: [Display(0, 0, builtin=True, mirrored=True),
                                                     Display(0, 0, builtin=False, name="EPSON PJ", mirrored=True)])
    window._update_screen_hint()
    assert "EPSON PJ shows the same picture" in window.screen_hint.text()
    assert not window.extend_button.isHidden()


@pytest.mark.skipif(not (system.IS_WINDOWS or system.IS_MAC), reason="Windows/macOS only")
def test_os_display_info_on_this_computer(tmp_path):
    """Asks this computer's real display system, in a process with Qt's real (not offscreen) platform."""
    script = "\n".join([
        "from PySide6.QtWidgets import QApplication",
        "from showrunner import native_displays, screens",
        "app = QApplication([])",
        "found = native_displays.displays()",
        "if not found: print('NONE'); raise SystemExit(0)",
        "for s in app.screens():",
        "    assert screens.native(s), ('no OS display at', s.name(), s.geometry(), found)",
        "    print(screens.label(s, 1))",
        "print('OK', found)",
    ])
    env = dict(os.environ, PYTHONPATH=str(HERE.parent))
    env.pop("QT_QPA_PLATFORM", None)
    result = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=60)
    print(result.stdout)
    if "NONE" in result.stdout and os.environ.get("CI"):
        pytest.skip("headless CI machine: its display system reports no displays")
    assert result.returncode == 0 and "OK" in result.stdout, result.stdout + result.stderr
