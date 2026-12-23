"""A test that hangs (a media deadlock, say) or crashes must fail fast and say where.

Every thread's stack trace goes to hang-trace.txt, which CI turns into a readable annotation
(packaging/ci_annotate.py). Without this a hang runs into CI's 40-minute limit with no clue."""
import faulthandler
import os

import pytest

HANG_SECONDS = 200
TRACE_PATH = os.environ.get("SHOWRUNNER_HANG_TRACE", "hang-trace.txt")
_trace = None
os.environ["SHOWRUNNER_NO_FONT_DOWNLOAD"] = "1"  # Tests that want the internet say so themselves.


def pytest_configure(config):
    global _trace
    _trace = open(TRACE_PATH, "w", encoding="utf-8")
    faulthandler.enable(file=_trace, all_threads=True)  # Crashes (segfaults) too.


def pytest_unconfigure(config):
    if _trace is not None:
        faulthandler.disable()
        _trace.close()
        if os.path.getsize(TRACE_PATH) == 0:
            os.remove(TRACE_PATH)


@pytest.fixture(autouse=True)
def _hang_guard(request):
    _trace.seek(0)
    _trace.truncate()
    _trace.write(f"Stuck or crashed in {request.node.nodeid}\n")
    _trace.flush()
    faulthandler.dump_traceback_later(HANG_SECONDS, exit=True, file=_trace)
    yield
    faulthandler.cancel_dump_traceback_later()
    _trace.seek(0)
    _trace.truncate()
