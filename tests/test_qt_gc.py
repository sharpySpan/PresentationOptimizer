"""Garbage (an old show's windows, say) is only ever freed on the main thread, never in a preparation thread."""
import gc
import threading

from PySide6.QtWidgets import QApplication

from showrunner import qt_gc
from test_show import wait_for


def test_garbage_is_freed_on_the_main_thread_only():
    QApplication.instance() or QApplication([])
    qt_gc.collect_on_main_thread()
    assert not gc.isenabled()

    freed_in = []

    class Cycle:
        def __del__(self):
            freed_in.append(threading.current_thread())

    seen_in_worker = []

    def busy_worker():
        a, b = Cycle(), Cycle()
        a.other, b.other = b, a
        del a, b
        # Far past the collector's threshold: before, it would have run right here, in this thread.
        junk = [[i] for i in range(gc.get_threshold()[0] * 20)]
        seen_in_worker.append(list(freed_in))
        del junk

    worker = threading.Thread(target=busy_worker)
    worker.start()
    worker.join()
    assert seen_in_worker == [[]]

    keep = [[i] for i in range(gc.get_threshold()[0] * 2)]  # Over the threshold for the main-thread timer.
    assert wait_for(lambda: freed_in, 5000)
    assert all(t is threading.main_thread() for t in freed_in)
    del keep
