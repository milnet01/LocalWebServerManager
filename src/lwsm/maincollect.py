"""Run Python's cycle collector on the GUI thread only (LWSM-1580).

Python starts a collection on whichever thread crosses the allocation
threshold, a pool thread included. A dead QObject freed there froze the app:
`~QObject` holds a lock Qt picks by address from a small shared pool, then
asks each connected sender for its `metaObject()`, which PySide6 answers in
Python and so waits for the interpreter lock. The GUI thread, holding that
lock inside a Qt call that connects something, waits for the same Qt lock.

So the automatic collector is off and the GUI thread's own timer does its work.
"""

from __future__ import annotations

import gc

from PySide6.QtCore import QObject, QTimer

COLLECT_INTERVAL_MS = 1000


def collect_due() -> None:
    """Collect the oldest generation past its threshold, as Python would."""
    counts, thresholds = gc.get_count(), gc.get_threshold()
    for generation in (2, 1, 0):
        if counts[generation] > thresholds[generation]:
            gc.collect(generation)
            return


class MainThreadCollector(QObject):
    """Turns the automatic collector off and collects from a timer here."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        gc.disable()
        self._timer = QTimer(self)
        self._timer.setInterval(COLLECT_INTERVAL_MS)
        self._timer.timeout.connect(collect_due)
        self._timer.start()
