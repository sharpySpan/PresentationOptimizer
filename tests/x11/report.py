"""CI helper: show the X11 test's key lines as an annotation on the run page (readable without
logging in to GitHub). Usage: python report.py <log file> <title>"""
import sys
from pathlib import Path

log, title = Path(sys.argv[1]), sys.argv[2]
lines = log.read_text(errors="replace").splitlines() if log.exists() else []
keep = [line for line in lines
        if line.startswith(("PASS", "OK", "Qt sees", "mirrored", "extended", "$ xrandr"))
        or "Error" in line or "assert" in line.lower() or "Traceback" in line or 'File "' in line]
text = "\n".join((keep or lines)[-90:]) or "no output"
escaped = text.replace("%", "%25").replace("\r", "").replace("\n", "%0A")
print(f"::notice title={title}::{escaped}")
