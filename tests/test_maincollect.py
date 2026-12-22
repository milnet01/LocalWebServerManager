"""LWSM-1580: Python's cycle collector runs on the GUI thread only."""

from __future__ import annotations

import gc
import threading

import pytest

from lwsm import maincollect


class _Cycle:
    def __init__(self) -> None:
        self.me = self


@pytest.mark.gui
def test_garbage_made_on_another_thread_is_collected_on_this_one(
    qtbot, monkeypatch
) -> None:
    """A collection on a pool thread deadlocks against a Qt call here."""
    monkeypatch.setattr(maincollect, "COLLECT_INTERVAL_MS", 10)
    ran_on: list[threading.Thread] = []

    def note(phase: str, _info: dict[str, int]) -> None:
        if phase == "stop":
            ran_on.append(threading.current_thread())

    def litter() -> None:
        # Several times the threshold, so the automatic collector would run.
        for _ in range(5 * gc.get_threshold()[0]):
            _Cycle()

    gc.enable()  # what a fresh process has
    try:
        collector = maincollect.MainThreadCollector()
        gc.callbacks.append(note)
        worker = threading.Thread(target=litter)
        worker.start()
        worker.join()
        assert ran_on == []
        qtbot.waitUntil(lambda: bool(ran_on), timeout=5000)
        assert set(ran_on) == {threading.current_thread()}
        collector.deleteLater()
    finally:
        gc.callbacks.remove(note)
        gc.disable()  # as `conftest` keeps it
