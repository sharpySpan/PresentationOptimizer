"""A test that hangs (a media deadlock, say) must fail within minutes with every thread's
stack trace, instead of running into CI's 40-minute limit with no clue where it stuck."""
import faulthandler
import sys

import pytest

HANG_SECONDS = 180


@pytest.fixture(autouse=True)
def _hang_guard(request):
    sys.stderr.write(f"\n[start] {request.node.nodeid}\n")
    sys.stderr.flush()
    faulthandler.dump_traceback_later(HANG_SECONDS, exit=True)
    yield
    faulthandler.cancel_dump_traceback_later()
