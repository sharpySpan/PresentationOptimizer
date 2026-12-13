"""What the operating system itself knows about the connected displays, which Qt doesn't tell:
is it the laptop's own panel, how is it connected (HDMI, VGA, ...), and is it mirrored.

Windows: the DisplayConfig API. macOS: CoreGraphics. Both through ctypes, so nothing extra to
install. Everything is best effort: on any failure the caller falls back to screen names.
"""
from __future__ import annotations

import ctypes
import sys
from dataclasses import dataclass


@dataclass
class Display:
    x: int  # Top-left corner in desktop coordinates; Qt's screen geometry starts at the same point.
    y: int
    builtin: bool
    name: str = ""
    connection: str = ""  # "HDMI", "DisplayPort", "VGA", ... ("" when unknown or built in)
    mirrored: bool = False  # Shows the same picture as another display.


def displays() -> list[Display]:
    try:
        if sys.platform == "win32":
            return _windows()
        if sys.platform == "darwin":
            return _mac()
    except Exception:
        pass
    return []


# --- Windows -----------------------------------------------------------------------

_CONNECTIONS = {0: "VGA", 4: "DVI", 5: "HDMI", 10: "DisplayPort", 12: "UDI", 15: "Miracast (wireless)",
                16: "USB", 17: "virtual", 18: "USB-C"}
_INTERNAL = {6, 11, 13, 0x80000000}  # LVDS, embedded DisplayPort, embedded UDI, internal


def _windows() -> list[Display]:
    from ctypes import wintypes as w

    class LUID(ctypes.Structure):
        _fields_ = [("LowPart", w.DWORD), ("HighPart", w.LONG)]

    class Rational(ctypes.Structure):
        _fields_ = [("Numerator", ctypes.c_uint32), ("Denominator", ctypes.c_uint32)]

    class SourceInfo(ctypes.Structure):
        _fields_ = [("adapterId", LUID), ("id", ctypes.c_uint32), ("modeInfoIdx", ctypes.c_uint32),
                    ("statusFlags", ctypes.c_uint32)]

    class TargetInfo(ctypes.Structure):
        _fields_ = [("adapterId", LUID), ("id", ctypes.c_uint32), ("modeInfoIdx", ctypes.c_uint32),
                    ("outputTechnology", ctypes.c_uint32), ("rotation", ctypes.c_uint32),
                    ("scaling", ctypes.c_uint32), ("refreshRate", Rational),
                    ("scanLineOrdering", ctypes.c_uint32), ("targetAvailable", w.BOOL),
                    ("statusFlags", ctypes.c_uint32)]

    class PathInfo(ctypes.Structure):
        _fields_ = [("sourceInfo", SourceInfo), ("targetInfo", TargetInfo), ("flags", ctypes.c_uint32)]

    class SourceMode(ctypes.Structure):
        _fields_ = [("width", ctypes.c_uint32), ("height", ctypes.c_uint32), ("pixelFormat", ctypes.c_uint32),
                    ("x", ctypes.c_long), ("y", ctypes.c_long)]

    class ModeUnion(ctypes.Union):
        _fields_ = [("sourceMode", SourceMode), ("raw", ctypes.c_uint64 * 6)]  # targetMode is 48 bytes

    class ModeInfo(ctypes.Structure):
        _fields_ = [("infoType", ctypes.c_uint32), ("id", ctypes.c_uint32), ("adapterId", LUID), ("u", ModeUnion)]

    class Header(ctypes.Structure):
        _fields_ = [("type", ctypes.c_uint32), ("size", ctypes.c_uint32), ("adapterId", LUID),
                    ("id", ctypes.c_uint32)]

    class TargetName(ctypes.Structure):
        _fields_ = [("header", Header), ("flags", ctypes.c_uint32), ("outputTechnology", ctypes.c_uint32),
                    ("edidManufactureId", ctypes.c_uint16), ("edidProductCodeId", ctypes.c_uint16),
                    ("connectorInstance", ctypes.c_uint32), ("monitorFriendlyDeviceName", ctypes.c_wchar * 64),
                    ("monitorDevicePath", ctypes.c_wchar * 128)]

    assert ctypes.sizeof(PathInfo) == 72 and ctypes.sizeof(ModeInfo) == 64 and ctypes.sizeof(TargetName) == 420
    user32 = ctypes.WinDLL("user32")
    only_active = 2  # QDC_ONLY_ACTIVE_PATHS
    for _ in range(3):  # The layout can change between the two calls.
        n_paths, n_modes = ctypes.c_uint32(), ctypes.c_uint32()
        if user32.GetDisplayConfigBufferSizes(only_active, ctypes.byref(n_paths), ctypes.byref(n_modes)):
            return []
        paths, modes = (PathInfo * n_paths.value)(), (ModeInfo * n_modes.value)()
        result = user32.QueryDisplayConfig(only_active, ctypes.byref(n_paths), paths, ctypes.byref(n_modes),
                                           modes, None)
        if result == 0:
            break
        if result != 122:  # ERROR_INSUFFICIENT_BUFFER: try again
            return []
    else:
        return []

    sources: dict[tuple, int] = {}
    for path in paths[:n_paths.value]:
        key = (path.sourceInfo.adapterId.LowPart, path.sourceInfo.adapterId.HighPart, path.sourceInfo.id)
        sources[key] = sources.get(key, 0) + 1
    found = []
    for path in paths[:n_paths.value]:
        source, target = path.sourceInfo, path.targetInfo
        if source.modeInfoIdx >= n_modes.value:
            continue
        mode = modes[source.modeInfoIdx].u.sourceMode
        name = TargetName()
        name.header.type, name.header.size = 2, ctypes.sizeof(TargetName)  # GET_TARGET_NAME
        name.header.adapterId, name.header.id = target.adapterId, target.id
        friendly = name.monitorFriendlyDeviceName if not user32.DisplayConfigGetDeviceInfo(ctypes.byref(name)) else ""
        tech = target.outputTechnology
        key = (source.adapterId.LowPart, source.adapterId.HighPart, source.id)
        found.append(Display(x=mode.x, y=mode.y, builtin=tech in _INTERNAL, name=friendly.strip(),
                             connection=_CONNECTIONS.get(tech, ""), mirrored=sources[key] > 1))
    return found


# --- macOS -------------------------------------------------------------------------

def _mac() -> list[Display]:
    class Point(ctypes.Structure):
        _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]

    class Size(ctypes.Structure):
        _fields_ = [("width", ctypes.c_double), ("height", ctypes.c_double)]

    class Rect(ctypes.Structure):
        _fields_ = [("origin", Point), ("size", Size)]

    cg = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    cg.CGDisplayBounds.restype = Rect
    cg.CGDisplayBounds.argtypes = [ctypes.c_uint32]
    cg.CGDisplayIsBuiltin.argtypes = [ctypes.c_uint32]
    cg.CGDisplayMirrorsDisplay.restype = ctypes.c_uint32
    cg.CGDisplayMirrorsDisplay.argtypes = [ctypes.c_uint32]
    ids, count = (ctypes.c_uint32 * 32)(), ctypes.c_uint32()
    if cg.CGGetOnlineDisplayList(32, ids, ctypes.byref(count)):
        return []
    found = []
    mirrored_targets = {cg.CGDisplayMirrorsDisplay(ids[i]) for i in range(count.value)} - {0}
    for display in ids[:count.value]:
        bounds = cg.CGDisplayBounds(display)
        mirrors = cg.CGDisplayMirrorsDisplay(display)
        found.append(Display(x=int(bounds.origin.x), y=int(bounds.origin.y), builtin=bool(cg.CGDisplayIsBuiltin(display)),
                             mirrored=bool(mirrors) or display in mirrored_targets))
    return found
