"""The rescan and import worker (`lwsm.mergetask`), without a window."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from lwsm import (
    mergetask,
    registry,
    scanner,
)
from window_fixtures import (
    HOSTILE,
    FakeScanResult,
)

pytestmark = pytest.mark.gui


def test_a_rescan_failure_is_escaped_and_clipped_before_it_is_shown(
    qtbot, built, tmp_path
) -> None:
    """`showMessage` neither escapes nor clips, and `exc` interpolates a path or
    launcher name from somebody else's tree.

    LWSM-1131 INV-10 states the rule for the neighbouring surface — "no value
    read from the file or from a scan reaches a merge report entry without
    passing `_quoted`" — and LWSM-1078, 1102 and 1114 closed this class one call
    site at a time. This is a fourth, and the second site below is a fifth.
    """
    from lwsm.configfile import MAX_REASON_CHARS
    from lwsm.mergetask import MergeSignals, RescanContext, RescanTask

    emitted: list[str] = []
    signals = MergeSignals()
    signals.failed.connect(emitted.append)

    def exploding_scan(roots):
        raise RuntimeError(HOSTILE)

    context = RescanContext(
        roots=[tmp_path],
        scan=exploding_scan,
    )
    RescanTask(context, [], signals).run()

    assert len(emitted) == 1
    message = emitted[0]
    assert "\n" not in message, "a newline can forge a second line of output"
    assert len(message) <= MAX_REASON_CHARS + 1, f"unclipped: {len(message)}"


class RaisingSignal:
    """Stands in for a signal that cannot deliver — the outer clause's trigger."""

    def __init__(self, exc: BaseException) -> None:
        self._exc = exc

    def emit(self, *args: object) -> None:
        raise self._exc


class RaisingSignals:
    def __init__(self, exc: BaseException) -> None:
        self.done = RaisingSignal(exc)
        self.failed = RaisingSignal(exc)


def run_rescan_whose_emit_raises(exc: BaseException, tmp_path: Path) -> None:
    """A rescan that succeeds and then cannot report it."""
    context = mergetask.RescanContext(
        roots=(tmp_path / "roots",),
        scan=lambda _roots: FakeScanResult(),
        now=lambda: "2026-09-07T09:00:00Z",
    )
    mergetask.RescanTask(context, [], RaisingSignals(exc)).run()


def test_a_rescan_that_never_reports_is_logged_above_the_shipped_level(
    caplog, tmp_path
) -> None:
    """`design.md` sets the app log to INFO, so DEBUG left no record at all.

    This clause is wider than a dead signaller — anything between the inner
    `except` and the `emit` lands here — and per LWSM-1131 § 6 the consequence
    is that Rescan stays disabled for the life of the process. That is the one
    residual instance of the failure both layers exist to prevent, so it is the
    one that may not be silent.
    """
    with caplog.at_level(logging.DEBUG, logger="lwsm.mergetask"):
        run_rescan_whose_emit_raises(ValueError("boom"), tmp_path)

    assert [r for r in caplog.records if r.levelno >= logging.WARNING], [
        (r.levelname, r.getMessage()) for r in caplog.records
    ]


def test_a_rescan_abandoned_at_shutdown_stays_below_it(caplog, tmp_path) -> None:
    """The expected case keeps its DEBUG line, or every quit warns.

    `shutdown()` abandons a pool whose task then emits into a destroyed
    signaller — `RuntimeError: Signal source has been deleted`. There is nobody
    left to report to, and a warning class that fires in normal operation is one
    people learn to read past.
    """
    with caplog.at_level(logging.DEBUG, logger="lwsm.mergetask"):
        run_rescan_whose_emit_raises(
            RuntimeError("Signal source has been deleted"), tmp_path
        )

    assert not [r for r in caplog.records if r.levelno >= logging.WARNING], [
        (r.levelname, r.getMessage()) for r in caplog.records
    ]
    assert any("no live signaller" in r.getMessage() for r in caplog.records)


def test_the_rescan_defaults_reach_a_patched_scanner_and_writer(monkeypatch) -> None:
    """`RescanContext`'s defaults were the functions themselves, captured when
    the class was defined, so patching the module never reached them."""
    from lwsm.mergetask import RescanContext

    calls: list[str] = []
    monkeypatch.setattr(scanner, "scan", lambda roots, **kw: calls.append("scan"))
    monkeypatch.setattr(
        registry, "save_projects", lambda *a, **kw: calls.append("save")
    )
    RescanContext(roots=()).scan(())
    registry.ProjectsFile(Path("/nowhere")).save()

    assert calls == ["scan", "save"]
