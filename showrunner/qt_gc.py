"""Python's garbage collector only ever runs on the main (Qt) thread.

Left alone, it runs in whichever thread happens to allocate when a threshold is reached. That can be
a preparation thread, which then frees an old show's windows (Python reference cycles) while the main
thread is building new widgets: Qt objects deleted off the main thread freeze or crash the app.
So automatic collection is off, and a timer on the main thread collects at the same thresholds."""
import gc

from PySide6.QtCore import QCoreApplication, QObject, QTimer

_collector = None


class _Collector(QObject):
    def __init__(self, app: QCoreApplication):
        super().__init__(app)
        self.timer = QTimer(self, interval=500)
        self.timer.timeout.connect(self.check)
        self.timer.start()

    @staticmethod
    def check():
        counts, limits = gc.get_count(), gc.get_threshold()
        for generation in (2, 1, 0):
            if limits[generation] and counts[generation] > limits[generation]:
                gc.collect(generation)
                return


def collect_on_main_thread() -> None:
    """Call on the main thread once a QApplication exists; later calls do nothing."""
    global _collector
    app = QCoreApplication.instance()
    if app is None or _collector is not None:
        return
    gc.disable()
    _collector = _Collector(app)
