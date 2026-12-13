"""Screens plugged in, unplugged, mirrored and changed live on a real X server (see x11/scenario.py).

Needs Xorg with the dummy driver running on $DISPLAY; CI sets that up (.github/workflows/screens.yml)
and sets SHOWRUNNER_X11=1. Skipped everywhere else."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).parent


@pytest.mark.skipif(os.environ.get("SHOWRUNNER_X11") != "1", reason="needs the CI's Xorg dummy server")
def test_screens_change_live_on_a_real_x_server():
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(HERE.parent), str(HERE)]))
    env.pop("QT_QPA_PLATFORM", None)
    result = subprocess.run([sys.executable, str(HERE / "x11" / "scenario.py")], env=env, capture_output=True,
                            text=True, timeout=600)
    print(result.stdout)
    print(result.stderr[-5000:])
    assert result.returncode == 0 and "OK all real-X11 screen steps passed" in result.stdout
