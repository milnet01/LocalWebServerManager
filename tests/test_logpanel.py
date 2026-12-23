"""LWSM-1015 — the live log panel, in the window.

The core half (the ring, the followers, the journal argv) is
`test_logbuffer.py`'s; where a project's output comes from is
`test_controller.py`'s. These tests are the widget: plain text only, follow
unless the user has scrolled up, say so when a server's output is not ours to
show, and open from the row by keyboard.
"""

from __future__ import annotations

import dataclasses
import functools
import signal
import subprocess
import sys
import threading
from collections.abc import Collection, Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtWidgets import QPlainTextEdit

from core_translator import marked
from lwsm import controller as controller_module
from lwsm import logbuffer
from lwsm.controller import (
    RUNNING_STATES,
    ProjectController,
    ProjectStatus,
    RowView,
)
from lwsm.logbuffer import LogSource
from lwsm.mainwindow import MIN_TARGET_PX, MainWindow, ProjectRow
from lwsm.message import Message
from lwsm.ports import PortSnapshot, ProbeError
from lwsm.registry import ProjectRecord
from lwsm.theme import Theme

pytestmark = pytest.mark.gui

OUR_PID = 4242
STRANGER_PID = 9999


@pytest.fixture(autouse=True)
def _holders_look_like_their_projects(monkeypatch) -> None:
    """A stranger's process that looks like the project, in no unit of its
    own: ADR-0004's `running (foreign)`."""
    monkeypatch.setattr(controller_module, "looks_like", lambda pid, project: True)
    monkeypatch.setattr(controller_module, "unit_for_pid", lambda pid: None)
    monkeypatch.setattr(
        controller_module, "unit_belongs_to", lambda unit, project: False
    )


class Probe:
    def __init__(self, holders: dict[int, int]) -> None:
        self.holders = holders

    def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
        return PortSnapshot(frozenset(self.holders), dict(self.holders))


class LogDirSupervisor:
    """Holds a child for `ours`, and keeps every log in `log_dir`."""

    def __init__(self, log_dir: Path, ours=()) -> None:
        self.log_dir = log_dir
        self._running = {Path(path): object() for path in ours}

    def running(self) -> dict:
        return dict(self._running)

    def owns_pid(self, project: Path, pid: int) -> bool:
        return Path(project) in self._running and pid == OUR_PID

    def exited(self, project: Path) -> bool:
        return False

    def is_stopping(self, project: Path) -> bool:
        return False

    def log_path_for(self, project: Path, name: str) -> Path:
        return self.log_dir / f"{name}.log"


def record(name: str, port: int) -> ProjectRecord:
    return ProjectRecord(
        path=Path(f"/srv/{name}"), name=name, port=port, port_override=None
    )


@pytest.fixture
def windows() -> Iterator[list[tuple[MainWindow, ProjectController]]]:
    built: list[tuple[MainWindow, ProjectController]] = []
    yield built
    for window, controller in built:
        window.shutdown()
        controller.stop()


def log_window(qtbot, windows, tmp_path, holders, ours=("/srv/web",), extra=()):
    supervisor = LogDirSupervisor(tmp_path, ours)
    records = [record("web", 5005), *extra]
    controller = ProjectController(records, Probe(holders), supervisor)
    window = MainWindow(controller, Theme.default(), [])
    windows.append((window, controller))
    qtbot.addWidget(window)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    with qtbot.waitExposed(window):
        window.show()
    return window, controller, tmp_path / "web.log"


def row_of(window: MainWindow) -> ProjectRow:
    return window._rows[Path("/srv/web")]


def test_the_output_is_shown_as_plain_text_and_never_rendered(
    qtbot, windows, tmp_path
) -> None:
    """LWSM-1049, inherited: Qt's auto-detected rich text loads local
    resources, so a server printing markup must be shown it, not drawn."""
    window, _, log = log_window(qtbot, windows, tmp_path, {5005: OUR_PID})
    hostile = "<b>bold</b> <img src='file:///etc/hostname'> &amp;"
    log.write_text(hostile + "\n")

    window.show_output(Path("/srv/web"))
    panel = window._log_panel
    qtbot.waitUntil(lambda: hostile in panel.view.toPlainText(), timeout=3000)

    assert isinstance(panel.view, QPlainTextEdit)
    assert panel.view.isReadOnly()
    assert panel.view.document().toPlainText() == hostile


def test_the_panel_follows_a_compose_project_from_its_start_to_its_containers(
    qtbot, windows, tmp_path, monkeypatch
) -> None:
    """LWSM-1628 § 4.7: `up` writes the project's file and ends; the server's own
    output is then Docker's. The open panel moves over by itself, once."""
    window, controller, log = log_window(qtbot, windows, tmp_path, {5005: OUR_PID})
    log.write_text("Container web-1 Started\n")
    source = LogSource(file=log)
    monkeypatch.setattr(controller, "log_source", lambda path: source)
    window.show_output(Path("/srv/web"))
    panel = window._log_panel
    opened: list[LogSource] = []
    real = panel.open_for
    monkeypatch.setattr(
        panel, "open_for", lambda name, to: (opened.append(to), real(name, to))
    )
    monkeypatch.setattr("lwsm.logbuffer.docker_env", lambda: {"PATH": "/nowhere"})

    window._refresh_log_notice()
    assert opened == []

    source = LogSource(file=log, compose_project="site")
    window._refresh_log_notice()
    window._refresh_log_notice()
    assert opened == [source]
    qtbot.waitUntil(
        lambda: "Docker cannot be run here" in panel.status.text(), timeout=3000
    )


def test_the_panel_reconnects_when_ended_containers_run_again(
    qtbot, windows, tmp_path, monkeypatch
) -> None:
    """LWSM-1628 § 4.7: Docker's output ends with the containers. Their next run
    is shown; while it has not ended, or for the same run, nothing is reopened."""
    window, controller, _ = log_window(qtbot, windows, tmp_path, {5005: OUR_PID})
    source = LogSource(compose_project="site", run=1)
    monkeypatch.setattr(controller, "log_source", lambda path: source)
    monkeypatch.setattr("lwsm.logbuffer.docker_env", lambda: {"PATH": "/nowhere"})
    monkeypatch.setattr("lwsm.logbuffer.LogFeed.start", lambda self: None)
    window.show_output(Path("/srv/web"))
    panel = window._log_panel
    opened: list[LogSource] = []
    real = panel.open_for
    monkeypatch.setattr(
        panel, "open_for", lambda name, to: (opened.append(to), real(name, to))
    )

    source = LogSource(compose_project="site", run=2)
    window._refresh_log_notice()
    assert opened == [], "still being read"

    panel.feed.failed.emit("compose-ended", "0")
    window._refresh_log_notice()
    window._refresh_log_notice()
    assert opened == [source]

    panel.feed.failed.emit("compose-ended", "0")
    window._refresh_log_notice()
    assert opened == [source], "the same run"


def test_the_view_follows_new_output_unless_the_user_has_scrolled_up(
    qtbot, windows, tmp_path
) -> None:
    """Both halves in one test, so neither can hold on its own: a view that
    never scrolled would pass the second, one that always did the first."""
    window, _, _ = log_window(qtbot, windows, tmp_path, {5005: OUR_PID})
    window.show_output(Path("/srv/web"))
    panel = window._log_panel
    bar = panel.view.verticalScrollBar()

    panel.append_lines([f"line {n}" for n in range(300)])
    assert bar.maximum() > 0, "the fixture must overflow the view"
    assert bar.value() == bar.maximum(), "new output was not followed"
    assert "Following" in panel.status.text()

    bar.setValue(0)
    panel.append_lines([f"more {n}" for n in range(50)])
    assert bar.value() == 0, "the view jumped away from what the user was reading"
    assert "Paused" in panel.status.text()

    bar.setValue(bar.maximum())
    panel.append_lines(["back"])
    assert bar.value() == bar.maximum()
    assert "Following" in panel.status.text()


def test_a_foreign_server_says_its_output_is_not_available(
    qtbot, windows, tmp_path
) -> None:
    """design.md § Observability: a server this app did not start writes
    nothing it can read, so the panel says so rather than showing an empty
    view as though the server were silent."""
    window, controller, _ = log_window(
        qtbot, windows, tmp_path, {5005: STRANGER_PID}, ours=()
    )
    assert controller.row(Path("/srv/web")).status is ProjectStatus.RUNNING_FOREIGN

    window.show_output(Path("/srv/web"))
    panel = window._log_panel

    assert "not started by this app" in panel.status.text()
    assert panel.view.toPlainText() == ""


def test_the_tail_is_still_shown_after_the_server_has_exited(
    qtbot, windows, tmp_path
) -> None:
    """Criterion 5: a server that died on startup is diagnosable without a
    terminal. Nothing holds the port; the file still has its last words."""
    window, _, log = log_window(qtbot, windows, tmp_path, {}, ours=())
    log.write_text("Traceback (most recent call last):\nOSError: address in use")

    window.show_output(Path("/srv/web"))
    view = window._log_panel.view

    qtbot.waitUntil(
        lambda: view.toPlainText().endswith("OSError: address in use"), timeout=3000
    )


def test_the_panel_opens_from_the_row_and_takes_the_focus(
    qtbot, windows, tmp_path
) -> None:
    """Keyboard first: the row's own action, from its context menu or
    Ctrl+L. Focus moves into the output so a magnifier and a screen reader
    both land on it; that is the user's own request, not stolen focus."""
    window, _, _ = log_window(qtbot, windows, tmp_path, {5005: OUR_PID})
    with qtbot.waitActive(window):
        window.activateWindow()
    row = row_of(window)
    row.setFocus()

    assert row.show_output_action in row.actions(), "not in the row's menu"
    qtbot.keyClick(row, Qt.Key.Key_L, Qt.KeyboardModifier.ControlModifier)

    panel = window._log_panel
    assert panel.isVisible()
    assert "web" in panel.title.text()
    assert panel.view.hasFocus()
    assert panel.view.accessibleName() == "Output of web"


def test_escape_closes_the_panel_and_returns_to_the_row(
    qtbot, windows, tmp_path
) -> None:
    """Back to the row the output belongs to — the SECOND of two here. When
    a focused widget hides, Qt moves focus to the next in the chain, and
    rows join the chain after the panel, so for the first row Qt's own
    choice would pass for this one (a mutant survived on that fixture)."""
    window, _, _ = log_window(
        qtbot, windows, tmp_path, {5005: OUR_PID}, extra=[record("api", 6006)]
    )
    with qtbot.waitActive(window):
        window.activateWindow()
    window.show_output(Path("/srv/api"))
    panel = window._log_panel
    assert panel.view.hasFocus()

    qtbot.keyClick(panel.view, Qt.Key.Key_Escape)

    assert not panel.isVisible()
    assert window._rows[Path("/srv/api")].hasFocus()
    assert panel.feed is None, "the follower outlived the panel"


def test_tab_reaches_the_panel_after_the_list_it_sits_under(
    qtbot, windows, tmp_path
) -> None:
    """Tab order follows visual order (design-accessibility.md). Rows join
    Qt's focus chain when they are parented, after the panel was built, so
    left alone Tab reached the panel before the list above it."""
    window, _, _ = log_window(
        qtbot, windows, tmp_path, {5005: OUR_PID}, extra=[record("api", 6006)]
    )
    window.show_output(Path("/srv/web"))
    panel = window._log_panel
    last_row = window._rows[Path("/srv/api")]

    chain = []
    widget = window._filter.nextInFocusChain()
    while widget is not window._filter:
        if widget.focusPolicy() & Qt.FocusPolicy.TabFocus and widget.isVisible():
            chain.append(widget)
        widget = widget.nextInFocusChain()

    assert chain.index(panel.close_button) > chain.index(last_row.open_button)
    # LWSM-1036 put the error controls between Close and the output, as they
    # sit on screen; their own test pins the order.
    assert chain.index(panel.jump_button) == chain.index(panel.close_button) + 1


def test_the_panel_controls_are_named_and_big_enough_to_hit(
    qtbot, windows, tmp_path
) -> None:
    window, _, _ = log_window(qtbot, windows, tmp_path, {5005: OUR_PID})
    window.show_output(Path("/srv/web"))
    panel = window._log_panel

    assert panel.close_button.accessibleName() == "Close the output of web"
    assert panel.close_button.height() >= MIN_TARGET_PX
    assert panel.view.accessibleDescription() == panel.status.text()
    # Readable, not a sliver: a few lines at the least, whatever the list.
    lines = panel.view.fontMetrics().lineSpacing()
    assert panel.view.height() >= 6 * lines


def failed_view(status: ProjectStatus) -> RowView:
    return RowView(
        path=Path("/srv/web"), name="web", effective_port=5005, status=status
    )


def test_a_failed_row_offers_its_output_next_to_it(qtbot) -> None:
    """Feedback where the action happened: the row that failed carries the
    way to read why, visible at rest rather than only in a menu."""
    row = ProjectRow(failed_view(ProjectStatus.FAILED), Theme.default())
    qtbot.addWidget(row)
    triggered: list[bool] = []
    row.show_output_action.triggered.connect(lambda *_: triggered.append(True))

    button = row.output_button
    assert button is not None
    assert button.text() == "View output"
    assert button.accessibleName() == "View the output of web"
    assert button.height() >= MIN_TARGET_PX or button.minimumHeight() >= MIN_TARGET_PX
    button.click()
    assert triggered == [True]

    row.update_from(failed_view(ProjectStatus.STOPPED))
    assert row.output_button is None, "the offer outlived the failure"


def test_a_source_with_no_file_and_no_unit_says_there_is_nothing(qtbot) -> None:
    """A window built with no supervisor has no log directory."""
    from lwsm.logpanel import LogPanel

    panel = LogPanel()
    qtbot.addWidget(panel)
    panel.open_for("web", LogSource())
    assert "no output" in panel.status.text().lower()
    panel.close_panel()


@pytest.mark.gui
def test_a_flushed_progress_line_is_redrawn_in_place(qtbot, tmp_path) -> None:
    """LWSM-1608 (review row 08.3): the view shows a slow progress line once,
    at its latest value, as a terminal would, in both views."""
    from lwsm.logpanel import LogPanel

    log = tmp_path / "web.log"
    log.write_bytes(b"")
    panel = LogPanel()
    qtbot.addWidget(panel)
    panel.open_for("web", LogSource(file=log))
    feed = panel.feed
    try:
        feed._on_text(b"Error: boom\nDownloading \r51%")
        feed._flush()
        feed._on_text(b"\r52%")
        feed._flush()
        assert panel.view.toPlainText() == "Error: boom\n52%"
        feed._on_text(b"\r100%\n")
        assert panel.view.toPlainText() == "Error: boom\n100%"
    finally:
        panel.close_panel()


# --- LWSM-1036: find the error in the log -------------------------------------

NOISE = [f"GET /page/{n} 200" for n in range(200)]


@pytest.fixture
def heard(monkeypatch) -> list[str]:
    """What the panel announced to a screen reader, in order."""
    from lwsm import logpanel

    said: list[str] = []
    monkeypatch.setattr(logpanel, "_announce", lambda widget, text: said.append(text))
    return said


def open_panel(qtbot, windows, tmp_path):
    window, _, _ = log_window(qtbot, windows, tmp_path, {5005: OUR_PID})
    with qtbot.waitActive(window):
        window.activateWindow()
    window.show_output(Path("/srv/web"))
    return window, window._log_panel


def test_jump_to_last_error_selects_it_shows_it_and_says_it(
    qtbot, windows, tmp_path, heard
) -> None:
    """The point of the item: the app finds the line, so a magnifier user
    does not scroll for it. The LAST error, with an earlier one present, so a
    jump to the first would fail; and noise after it, so the bottom is not it."""
    _, panel = open_panel(qtbot, windows, tmp_path)
    panel.append_lines(
        ["ERROR first failure", *NOISE, "Traceback (most recent call last):", *NOISE]
    )
    bar = panel.view.verticalScrollBar()
    assert bar.value() == bar.maximum()

    panel.jump_button.setFocus()
    qtbot.keyClick(panel.jump_button, Qt.Key.Key_Space)

    cursor = panel.view.textCursor()
    assert cursor.block().text() == "Traceback (most recent call last):"
    assert cursor.selectedText() == "Traceback (most recent call last):"
    assert bar.value() < bar.maximum(), "the line was not scrolled into view"
    # Centred, so the lines after it (the rest of a traceback) are in view
    # too, not one line at the very edge of the lens.
    middle = panel.view.viewport().height() / 2
    assert abs(panel.view.cursorRect().center().y() - middle) < middle / 2
    assert panel.view.hasFocus(), "the lens follows focus; it was left behind"
    assert heard[-1] == "Last error: Traceback (most recent call last):"
    assert "Last error" in panel.status.text()
    assert panel.view.accessibleDescription() == panel.status.text()

    # Reading it must not be interrupted by more output.
    panel.append_lines(["more"])
    assert panel.view.textCursor().block().text().startswith("Traceback")
    assert bar.value() < bar.maximum()


def test_jump_with_no_error_says_so_and_moves_nothing(
    qtbot, windows, tmp_path, heard
) -> None:
    _, panel = open_panel(qtbot, windows, tmp_path)
    panel.append_lines(NOISE)
    bar = panel.view.verticalScrollBar()

    panel.jump_button.click()

    assert bar.value() == bar.maximum()
    assert heard[-1] == "No error lines in this output."
    assert "No error lines" in panel.status.text()


def test_errors_only_shows_error_lines_and_off_brings_the_rest_back(
    qtbot, windows, tmp_path
) -> None:
    """Both directions, and output arriving while filtered: a filter applied
    only to what was already shown would let new noise straight through."""
    _, panel = open_panel(qtbot, windows, tmp_path)
    feed = panel.feed
    assert feed is not None
    every = ["boot", "ERROR one", "ok", "exited with code 2"]
    feed.buffer.feed("\n".join(every) + "\n")
    panel.append_lines(every)

    qtbot.keyClick(panel.errors_only, Qt.Key.Key_Space)
    assert panel.errors_only.isChecked()
    assert panel.view.toPlainText().splitlines() == ["ERROR one", "exited with code 2"]
    assert "only" in panel.status.text().lower()

    feed.buffer.feed("noise\nCRITICAL two\n")
    panel.append_lines(["noise", "CRITICAL two"])
    assert panel.view.toPlainText().splitlines()[-1] == "CRITICAL two"
    assert "noise" not in panel.view.toPlainText()

    panel.errors_only.click()
    assert panel.view.toPlainText().splitlines() == [*every, "noise", "CRITICAL two"]


def test_the_window_hands_the_panel_the_markers_in_force(
    qtbot, windows, tmp_path, heard
) -> None:
    """Preferences changes the set while the panel is open; the next jump
    uses the new set, and a filtered view is redrawn by it."""
    window, panel = open_panel(qtbot, windows, tmp_path)
    panel.append_lines(["panic: nil map", *NOISE])

    panel.jump_button.click()
    assert heard[-1] == "No error lines in this output."

    window.set_error_markers(("panic:",))
    assert window.error_markers() == ("panic:",)
    panel.jump_button.click()
    assert heard[-1] == "Last error: panic: nil map"


def test_the_error_controls_are_named_reachable_and_big_enough(
    qtbot, windows, tmp_path
) -> None:
    """`§ O8`: a name, a mnemonic for the keyboard, the target floor, and a
    place in the tab order between Close and the output."""
    window, panel = open_panel(qtbot, windows, tmp_path)

    assert panel.jump_button.text() == "Jump to last &error"
    assert panel.errors_only.text() == "Errors &only"
    assert (
        panel.jump_button.accessibleName()
        == "Jump to the last error in the output of web"
    )
    for control in (panel.jump_button, panel.errors_only):
        assert control.height() >= MIN_TARGET_PX
        assert control.focusPolicy() & Qt.FocusPolicy.TabFocus

    chain = []
    widget = window._filter.nextInFocusChain()
    while widget is not window._filter:
        if widget.focusPolicy() & Qt.FocusPolicy.TabFocus and widget.isVisible():
            chain.append(widget)
        widget = widget.nextInFocusChain()
    at = chain.index(panel.close_button)
    assert chain[at : at + 8] == [
        panel.close_button,
        panel.jump_button,
        panel.copy_button,
        panel.errors_only,
        panel.find_box,
        panel.find_next_button,
        panel.find_previous_button,
        panel.view,
    ]


def test_opening_another_project_clears_the_last_jump(
    qtbot, windows, tmp_path, heard
) -> None:
    """A notice about web's error must not sit over api's output."""
    window, _, _ = log_window(
        qtbot, windows, tmp_path, {5005: OUR_PID}, extra=[record("api", 6006)]
    )
    window.show_output(Path("/srv/web"))
    panel = window._log_panel
    panel.append_lines(["ERROR web broke"])
    panel.jump_button.click()
    assert "Last error" in panel.status.text()

    window.show_output(Path("/srv/api"))
    assert "Last error" not in panel.status.text()


# --- LWSM-1516: switching rows, and reading back in a full view ---------------


def test_switching_projects_drops_the_old_feeds_queued_output(qtbot, tmp_path) -> None:
    """open_for stops web's feed and starts api's in one call, so text web's
    reader had already queued arrived after the switch, under 'Output of api'."""
    from lwsm.logpanel import LogPanel

    for name in ("web", "api"):
        (tmp_path / f"{name}.log").write_text("")
    panel = LogPanel()
    qtbot.addWidget(panel)
    panel.open_for("web", LogSource(file=tmp_path / "web.log"))
    old = panel.feed
    assert old is not None
    old._send(b"web said this\n")
    old._relay.error.emit("unreadable", "web's file")

    panel.open_for("api", LogSource(file=tmp_path / "api.log"))
    qtbot.wait(50)

    assert "web said this" not in panel.view.toPlainText()
    assert "web's file" not in panel.status.text()
    panel.close_panel()


def test_reading_back_in_a_full_view_keeps_the_same_line_in_view(
    qtbot, tmp_path
) -> None:
    """Once the view holds MAX_LINES lines every append trims from the top.
    The scroll value counts lines from the top, so holding it moved the text
    the user was reading up by what was trimmed. Long lines are mixed in
    because the view wraps, and a wrapped line is more than one scroll step."""
    from PySide6.QtCore import QPoint

    from lwsm.logbuffer import MAX_LINES
    from lwsm.logpanel import LogPanel

    panel = LogPanel()
    qtbot.addWidget(panel)
    panel.resize(500, 400)
    (tmp_path / "web.log").write_text("")
    panel.open_for("web", LogSource(file=tmp_path / "web.log"))
    with qtbot.waitExposed(panel):
        panel.show()

    def line(n: int) -> str:
        return f"line {n} " + ("wide " * 60 if n % 3 == 0 else "")

    panel.append_lines([line(n) for n in range(MAX_LINES)])
    bar = panel.view.verticalScrollBar()
    bar.setValue(bar.maximum() // 2)

    def top_text() -> str:
        return panel.view.cursorForPosition(QPoint(0, 0)).block().text()

    reading = top_text()
    assert "Paused" in panel.status.text()

    panel.append_lines([line(MAX_LINES + n) for n in range(30)])

    assert panel.view.document().blockCount() == MAX_LINES, "the view must be full"
    assert top_text() == reading, "the text being read moved"
    assert "Paused" in panel.status.text()
    panel.close_panel()


def test_a_big_chunk_is_one_append_of_only_the_lines_the_view_can_keep(
    qtbot,
) -> None:
    """64 K short lines appended one at a time froze the window for seconds
    (measured 3.2 s offscreen). The view keeps MAX_LINES, so the rest is
    never appended, and the batch goes in as one call. No red run on a clock:
    the call count is the bound."""
    from lwsm.logbuffer import MAX_LINES
    from lwsm.logpanel import LogPanel

    panel = LogPanel()
    qtbot.addWidget(panel)
    calls: list[str] = []
    real = panel.view.appendPlainText
    panel.view.appendPlainText = lambda text: (calls.append(text), real(text))[1]

    panel.append_lines([f"n{n}" for n in range(MAX_LINES * 10)])

    assert len(calls) == 1
    assert panel.view.document().blockCount() == MAX_LINES
    assert panel.view.document().lastBlock().text() == f"n{MAX_LINES * 10 - 1}"
    assert panel.view.document().firstBlock().text() == f"n{MAX_LINES * 9}"


def test_leading_blank_lines_are_kept_and_an_empty_chunk_adds_nothing(qtbot) -> None:
    """Qt's own `appendPlainText` puts text into an empty document's one
    block, so blank lines appended singly at the start vanished (LWSM-1566,
    08.8). The joined batch keeps them."""
    from lwsm.logpanel import LogPanel

    panel = LogPanel()
    qtbot.addWidget(panel)
    panel.append_lines(["", "", "x"])
    assert panel.view.toPlainText() == "\n\nx"
    assert panel.view.document().blockCount() == 3

    panel.append_lines([])

    assert panel.view.document().blockCount() == 3


def test_a_chunk_longer_than_the_view_keeps_a_held_place_valid(qtbot, tmp_path) -> None:
    """A scrolled-up reader whose block is trimmed away lands at the top, not
    on a stale or invalid block."""
    from lwsm.logbuffer import MAX_LINES
    from lwsm.logpanel import LogPanel

    panel = LogPanel()
    qtbot.addWidget(panel)
    panel.resize(500, 400)
    (tmp_path / "web.log").write_text("")
    panel.open_for("web", LogSource(file=tmp_path / "web.log"))
    with qtbot.waitExposed(panel):
        panel.show()
    panel.append_lines([f"a{n}" for n in range(MAX_LINES)])
    bar = panel.view.verticalScrollBar()
    bar.setValue(bar.maximum() // 2)
    assert "Paused" in panel.status.text()

    panel.append_lines([f"b{n}" for n in range(MAX_LINES * 2)])

    assert bar.value() == 0
    assert panel.view.document().firstBlock().text() == f"b{MAX_LINES}"
    assert "Paused" in panel.status.text()
    panel.close_panel()


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        ("bad-unit", "not a valid unit name"),
        ("journal-failed", "The journal reader failed"),
        ("no-docker", "Docker cannot be run here"),
        ("compose-ended", "Docker has no more output to give (exit the detail)"),
        ("compose-failed", "Docker's output cannot be read: the detail"),
    ],
)
def test_the_panel_words_each_new_failure_reason(qtbot, reason, expected) -> None:
    """LWSM-1534: a bad unit and a journal crash are not "The log file cannot
    be read"."""
    from lwsm.logpanel import LogPanel

    panel = LogPanel()
    qtbot.addWidget(panel)
    panel.open_for("web", LogSource())
    panel._on_failed(reason, "the detail")
    assert expected in panel.status.text()
    assert "log file" not in panel.status.text()
    panel.close_panel()


@pytest.mark.parametrize(
    "reason", ["bad-unit", "journal-failed", "unreadable", "compose-failed"]
)
def test_a_failure_detail_from_outside_is_cleaned_before_it_is_shown(
    qtbot, reason
) -> None:
    """The detail is a hand-edited unit name or an exception's text, which can
    hold a scanned path."""
    from lwsm.logpanel import LogPanel

    panel = LogPanel()
    qtbot.addWidget(panel)
    panel.open_for("web", LogSource())
    panel._on_failed(reason, "oops\nforged\u2028line\u202eevil")

    shown = panel.status.text()
    assert "oops" in shown
    for bad in ("\n", "\u2028", "\u202e"):
        assert bad not in shown, repr(shown)
    panel.close_panel()


def test_a_long_reason_is_shown_whole(qtbot) -> None:
    """LWSM-1650: the bound is on what the sentence was filled with."""
    from lwsm.logpanel import LogPanel

    panel = LogPanel()
    qtbot.addWidget(panel)
    panel.open_for("web", LogSource())
    panel._on_failed("compose-failed", Message("%1 has " + "no " * 60 + "end", "web"))

    assert "no no end" in panel.status.text()
    panel.close_panel()


def test_opening_a_bad_unit_shows_why_instead_of_nothing(qtbot) -> None:
    """LWSM-1534: a hand-edited unit name raised inside `open_for`'s slot; the
    panel never showed."""
    from lwsm.logpanel import LogPanel

    panel = LogPanel()
    qtbot.addWidget(panel)
    panel.open_for("web", LogSource(unit="-bad unit"))
    qtbot.waitUntil(lambda: "valid unit name" in panel.status.text(), timeout=3000)
    assert panel.isVisible() or not panel.isHidden()
    panel.close_panel()


def test_a_failure_is_announced_through_the_announcement_seam(
    qtbot, heard: list[str]
) -> None:
    """The failure goes through `_announce`, so the test seam hears it as it
    hears "Last error"; a direct accessibility call would bypass the seam."""
    from lwsm.logpanel import LogPanel

    panel = LogPanel()
    qtbot.addWidget(panel)
    panel.open_for("web", LogSource())
    panel._on_failed("journal-failed", "the detail")

    assert heard == ["The journal reader failed: the detail"]
    panel.close_panel()


# --- LWSM-1557: find in the output, and copy the last error -------------------


def find(qtbot, panel, text: str) -> None:
    """Type into the find box and press Enter, as a keyboard user does."""
    panel.find_box.setFocus()
    panel.find_box.setText(text)
    qtbot.keyClick(panel.find_box, Qt.Key.Key_Return)


def selected_line(panel) -> str:
    return panel.view.textCursor().block().text()


def test_find_selects_the_match_shows_it_and_moves_focus_to_it(
    qtbot, windows, tmp_path, heard
) -> None:
    """The item's own words: the match scrolls into view and focus stays on
    it, because the lens follows focus. Case-insensitive, and the match far
    above the bottom, so a view left at the bottom fails, with output above it
    too, so it can be centred."""
    _, panel = open_panel(qtbot, windows, tmp_path)
    panel.append_lines([*NOISE[:50], "Listening on port 5005", *NOISE])
    bar = panel.view.verticalScrollBar()

    find(qtbot, panel, "LISTENING")

    assert panel.view.textCursor().selectedText() == "Listening"
    assert bar.value() < bar.maximum(), "the match was not scrolled into view"
    middle = panel.view.viewport().height() / 2
    assert abs(panel.view.cursorRect().center().y() - middle) < middle / 2
    assert panel.view.hasFocus(), "the lens follows focus; it was left behind"
    assert heard[-1] == "Found: Listening on port 5005"
    assert "Found" in panel.status.text()


def test_f3_moves_on_and_wraps_and_shift_f3_goes_back(
    qtbot, windows, tmp_path, heard
) -> None:
    _, panel = open_panel(qtbot, windows, tmp_path)
    panel.append_lines(["alpha one", *NOISE[:50], "alpha two", *NOISE[:50]])

    find(qtbot, panel, "alpha")
    assert selected_line(panel) == "alpha one"

    qtbot.keyClick(panel.view, Qt.Key.Key_F3)
    assert selected_line(panel) == "alpha two"

    qtbot.keyClick(panel.view, Qt.Key.Key_F3)
    assert selected_line(panel) == "alpha one"
    assert heard[-1] == "Searched from the top again. Found: alpha one"

    qtbot.keyClick(panel.view, Qt.Key.Key_F3, Qt.KeyboardModifier.ShiftModifier)
    assert selected_line(panel) == "alpha two"
    assert heard[-1] == "Searched from the bottom again. Found: alpha two"

    panel.find_previous_button.click()
    assert selected_line(panel) == "alpha one"


def test_find_with_no_match_says_so_and_moves_nothing(
    qtbot, windows, tmp_path, heard
) -> None:
    _, panel = open_panel(qtbot, windows, tmp_path)
    panel.append_lines(NOISE)
    bar = panel.view.verticalScrollBar()

    find(qtbot, panel, "segfault")

    assert bar.value() == bar.maximum()
    assert heard[-1] == "No match for segfault."
    assert panel.find_box.hasFocus(), "the box keeps focus to try another word"


def test_escape_in_the_find_box_closes_the_panel_not_the_list_filter(
    qtbot, windows, tmp_path
) -> None:
    """A line edit lets Escape through to the window, whose Escape clears the
    list's filter: the panel's own Escape must win, as it does in the output."""
    window, panel = open_panel(qtbot, windows, tmp_path)
    window._filter.setText("we")
    panel.find_box.setFocus()

    qtbot.keyClick(panel.find_box, Qt.Key.Key_Escape)

    assert panel.isHidden()
    assert window._filter.text() == "we"


def test_copy_last_error_copies_the_line_and_keeps_the_readers_place(
    qtbot, windows, tmp_path, heard
) -> None:
    from PySide6.QtGui import QGuiApplication

    _, panel = open_panel(qtbot, windows, tmp_path)
    panel.append_lines(["ERROR first failure", *NOISE, "ERROR second failure", *NOISE])
    bar = panel.view.verticalScrollBar()

    panel.copy_button.click()

    assert QGuiApplication.clipboard().text() == "ERROR second failure"
    assert heard[-1] == "Copied the last error: ERROR second failure"
    assert bar.value() == bar.maximum(), "copying moved the reader's place"


def test_copy_with_no_error_says_so_and_copies_nothing(
    qtbot, windows, tmp_path, heard
) -> None:
    from PySide6.QtGui import QGuiApplication

    _, panel = open_panel(qtbot, windows, tmp_path)
    QGuiApplication.clipboard().setText("left alone")
    panel.append_lines(NOISE)

    panel.copy_button.click()

    assert QGuiApplication.clipboard().text() == "left alone"
    assert heard[-1] == "No error lines in this output."


def test_the_find_and_copy_controls_are_named_and_big_enough(
    qtbot, windows, tmp_path
) -> None:
    """`§ O8`: each control says which project's output it acts on, has a
    mnemonic, and meets the target floor."""
    _, panel = open_panel(qtbot, windows, tmp_path)

    assert panel.copy_button.text() == "&Copy last error"
    assert panel.copy_button.accessibleName() == (
        "Copy the last error in the output of web"
    )
    assert panel.find_label.text() == "F&ind:"
    assert panel.find_label.buddy() is panel.find_box
    assert panel.find_box.accessibleName() == "Find in the output of web"
    assert panel.find_next_button.text() == "Find &next"
    assert panel.find_previous_button.text() == "Find &previous"
    for control in (
        panel.copy_button,
        panel.find_box,
        panel.find_next_button,
        panel.find_previous_button,
    ):
        assert control.height() >= MIN_TARGET_PX


def test_the_find_row_fits_one_lens_view_in_a_wide_window(
    qtbot, windows, tmp_path
) -> None:
    """A stretched box put Find previous at the panel's far edge, out of the
    600 px a magnifier user reads through."""
    window, panel = open_panel(qtbot, windows, tmp_path)
    window.resize(1400, window.height())
    qtbot.waitUntil(lambda: window.width() == 1400, timeout=2000)

    button = panel.find_previous_button
    right = button.mapTo(panel, button.rect().topRight()).x()
    assert right <= 600, f"Find previous ends at x={right}"


def test_a_long_unbroken_line_in_the_notice_cannot_widen_the_panel(
    qtbot, windows, tmp_path, heard
) -> None:
    """The notice quotes the line it found or copied (LWSM-1601). A 4096
    character token has no break to wrap at, so it widened the whole panel."""
    _, panel = open_panel(qtbot, windows, tmp_path)
    before = panel.minimumSizeHint().width()
    token = "ERROR " + "x" * 4000
    panel.append_lines([token, *NOISE])

    panel.copy_button.click()

    assert panel.minimumSizeHint().width() <= before
    assert panel.status.text().startswith("Copied the last error: ERROR xxx")
    assert "…" in panel.status.text()
    assert len(panel.status.text()) < 400


# --- LWSM-1637: the panel shows the output it says it shows ------------------


@pytest.mark.parametrize(
    ("shown", "now", "status", "moves"),
    [
        ("file", "unit", ProjectStatus.RUNNING, True),
        ("unit", "file", ProjectStatus.RUNNING_FOREIGN, True),
        ("unit", "file", ProjectStatus.STARTING, True),
        ("file", "unit", ProjectStatus.FAILED, False),
        ("file", "unit", ProjectStatus.STOPPED, False),
        ("unit", "file", ProjectStatus.STOPPED, False),
    ],
)
def test_the_panel_follows_the_server_between_our_file_and_its_journal(
    qtbot, windows, tmp_path, monkeypatch, shown, now, status, moves
) -> None:
    """The panel stayed on the old source and said "Following new output." A
    server that has gone writes nothing new anywhere, so its last words stay."""
    window, controller, log = log_window(qtbot, windows, tmp_path, {5005: OUR_PID})
    monkeypatch.setattr("lwsm.logbuffer.LogFeed.start", lambda self: None)
    sources = {"file": LogSource(file=log), "unit": LogSource(unit="web.service")}
    source = sources[shown]
    monkeypatch.setattr(controller, "log_source", lambda path: source)
    window.show_output(Path("/srv/web"))
    panel = window._log_panel
    panel.append_lines(["the last words"])
    row = dataclasses.replace(
        controller.row(Path("/srv/web")),
        status=status,
        holder_pid=None if status is ProjectStatus.STARTING else OUR_PID,
        supervised=status is ProjectStatus.STARTING,
    )
    monkeypatch.setattr(controller, "row", lambda path: row)

    window._refresh_log_notice()
    assert "the last words" in panel.view.toPlainText(), "nothing had changed yet"
    source = sources[now]
    window._refresh_log_notice()

    assert (panel._source == source) is moves
    assert ("the last words" in panel.view.toPlainText()) is not moves


def test_the_panel_follows_a_start_through_the_projects_unit(
    qtbot, windows, tmp_path, monkeypatch
) -> None:
    """Nobody holds the port yet, and the app runs no child of its own, so the
    panel stayed on old output while the unit wrote the new."""
    window, controller, log = log_window(qtbot, windows, tmp_path, {5005: OUR_PID})
    monkeypatch.setattr("lwsm.logbuffer.LogFeed.start", lambda self: None)
    source = LogSource(file=log)
    monkeypatch.setattr(controller, "log_source", lambda path: source)
    window.show_output(Path("/srv/web"))
    row = dataclasses.replace(
        controller.row(Path("/srv/web")),
        status=ProjectStatus.STARTING,
        holder_pid=None,
        supervised=False,
        service_start=True,
    )
    monkeypatch.setattr(controller, "row", lambda path: row)
    source = LogSource(unit="web.service")

    window._refresh_log_notice()

    assert window._log_panel._source == source


def test_errors_only_keeps_the_readers_place_as_the_last_line_grows(
    qtbot, windows, tmp_path, heard
) -> None:
    """A slow progress line redrew the whole view on every step, which dropped
    the selection and jumped to the bottom."""
    _, panel = open_panel(qtbot, windows, tmp_path)
    lines = [f"ERROR number {n}" for n in range(200)]
    panel.feed._on_text("\n".join([*lines, "50%"]).encode())
    panel.feed._flush()
    panel.errors_only.click()
    bar = panel.view.verticalScrollBar()
    panel.jump_to_last_error()
    bar.setValue(3)
    notice = panel.status.text()
    selected = panel.view.textCursor().selectedText()
    assert selected == lines[-1]
    assert "Paused" in notice

    panel.replace_last_line("51%")
    panel.replace_last_line("ERROR at 52%")
    panel.replace_last_line("ERROR at 53%")
    assert panel.view.toPlainText().splitlines() == [*lines, "ERROR at 53%"]
    panel.replace_last_line("54%")

    assert panel.view.toPlainText().splitlines() == lines
    assert bar.value() == 3, "the reader was pulled away"
    assert panel.status.text() == notice
    assert panel.view.textCursor().selectedText() == selected

    panel.append_lines(["ERROR new", "noise"])
    panel.replace_last_line("more noise")
    assert panel.view.toPlainText().splitlines() == [*lines, "ERROR new"], (
        "a line that is not shown replaced one that is"
    )


def test_errors_only_can_empty_and_still_follows(qtbot, windows, tmp_path) -> None:
    _, panel = open_panel(qtbot, windows, tmp_path)
    panel.errors_only.click()
    panel.append_lines(["ERROR 1%"])
    panel.replace_last_line("2%")
    assert panel.view.document().isEmpty()

    panel.append_lines([f"ERROR {n}" for n in range(300)])
    panel.replace_last_line("quiet")
    panel.replace_last_line("ERROR loud")

    assert panel.view.toPlainText().splitlines()[-1] == "ERROR loud"
    bar = panel.view.verticalScrollBar()
    assert bar.value() == bar.maximum()


@pytest.mark.parametrize("ours", ["file", "unit"])
def test_a_port_reading_that_failed_does_not_move_the_panel(
    qtbot, windows, tmp_path, monkeypatch, ours
) -> None:
    """The holder is unknown until the next good reading. The panel went to the
    other source and back, and the reader's place went with it."""
    window, controller, log = log_window(
        qtbot, windows, tmp_path, {5005: STRANGER_PID}, ours=()
    )
    monkeypatch.setattr("lwsm.logbuffer.LogFeed.start", lambda self: None)
    path = Path("/srv/web")
    sources = {"file": LogSource(file=log), "unit": LogSource(unit="web.service")}
    other = LogSource(file=log, output_unavailable=True)
    guessed = {"file": sources["unit"], "unit": other}[ours]
    # As the controller answers: with no holder it can only guess.
    monkeypatch.setattr(
        controller,
        "log_source",
        lambda path: sources[ours] if controller.row(path).holder_pid else guessed,
    )
    assert controller.row(path).holder_pid == STRANGER_PID
    window.show_output(path)
    panel = window._log_panel
    panel.append_lines(["my place"])

    controller._on_probe_error(ProbeError("the ports could not be read"))
    assert controller.row(path).holder_pid is None
    assert controller.row(path).status in RUNNING_STATES

    assert panel._source == sources[ours]
    assert "my place" in panel.view.toPlainText()


def test_a_failure_detail_that_is_a_sentence_is_drawn_translated(qtbot) -> None:
    """LWSM-1478. Cleaned after it is translated, so the bound holds on both."""
    from lwsm.logpanel import LogPanel

    panel = LogPanel()
    qtbot.addWidget(panel)
    panel.open_for("web", LogSource())

    with marked():
        panel._on_failed("compose-failed", Message("%1 is not a name", "x\n"))

    detail = f"«x{chr(0xFFFD)} is not a name»"
    assert f"Docker's output cannot be read: {detail}" in panel.status.text()
    panel.close_panel()


@pytest.mark.parametrize("following", [True, False])
def test_a_last_line_that_grows_past_the_edge_is_followed(
    qtbot, windows, tmp_path, following: bool
) -> None:
    """LWSM-1640 (11.6). Wrapping onto more rows, it ended below the view while
    the status line still said it was being followed."""
    _, panel = open_panel(qtbot, windows, tmp_path)
    panel.append_lines([f"line {n}" for n in range(200)])
    bar = panel.view.verticalScrollBar()
    if not following:
        bar.setValue(3)
    before = bar.maximum()

    panel.replace_last_line("word " * 400)

    assert bar.maximum() > before, "the line did not wrap, so this proves nothing"
    assert bar.value() == (bar.maximum() if following else 3)


# --- LWSM-1669: what a search says and finds stays in view --------------------


def test_a_notice_is_shown_after_the_output_has_ended(
    qtbot, windows, tmp_path, heard
) -> None:
    """Once the containers had stopped, Find and Copy answered a screen reader
    alone: nothing changed on screen."""
    _, panel = open_panel(qtbot, windows, tmp_path)
    panel.append_lines(NOISE)
    find(qtbot, panel, "before")
    panel._on_failed("compose-ended", "0")
    assert "before" not in panel.status.text(), "an old notice hides the news"

    find(qtbot, panel, "segfault")

    assert panel.status.text().startswith("No match for segfault.")
    assert "Docker has no more output" in panel.status.text()


@pytest.mark.parametrize("after", [0, 1, 3], ids=["the last", "next to last", "near"])
def test_new_output_does_not_push_a_found_line_away(
    qtbot, windows, tmp_path, after: int
) -> None:
    """Too near the end to be centred, the line left the view at the bottom,
    which counted as following."""
    _, panel = open_panel(qtbot, windows, tmp_path)
    panel.append_lines([*NOISE, "ERROR it broke", *NOISE[:after]])
    qtbot.wait(20)  # the panel has its height

    panel.jump_button.click()
    qtbot.wait(20)
    panel.append_lines(NOISE)
    qtbot.wait(20)

    assert panel.view.textCursor().selectedText() == "ERROR it broke"
    assert panel.view.viewport().rect().contains(panel.view.cursorRect().center())
    assert "Last error: ERROR it broke Paused" in panel.status.text()


def test_ctrl_end_follows_again_from_a_line_found_at_the_bottom(
    qtbot, windows, tmp_path
) -> None:
    """All of a short output is in view, so nothing scrolls to say so."""
    _, panel = open_panel(qtbot, windows, tmp_path)
    panel.append_lines(["starting", "ERROR it broke"])
    panel.jump_button.click()
    qtbot.wait(20)
    assert "Paused" in panel.status.text()

    qtbot.keyClick(panel.view, Qt.Key.Key_End, Qt.KeyboardModifier.ControlModifier)
    assert "Following" in panel.status.text()
    panel.append_lines(NOISE)

    bar = panel.view.verticalScrollBar()
    assert bar.value() == bar.maximum()


# --- LWSM-1697: Qt moving the view is not the reader moving it --------------


def laid_out_panel(qtbot, tmp_path):
    """A panel by itself, whose size and text size a test can set. Its last lines
    wrap onto more rows the narrower it is or the larger the text."""
    from lwsm.logpanel import LogPanel

    panel = LogPanel()
    qtbot.addWidget(panel)
    panel.resize(700, 500)
    panel.open_for("web", LogSource(file=tmp_path / "web.log"))
    with qtbot.waitExposed(panel):
        panel.show()
    panel.append_lines(
        [f"line {n} {'word ' * (n % 40)}" for n in range(100)]
        + ["ERROR it broke", "last " + "word " * 300]
    )
    settle(panel)
    return panel


def settle(panel) -> None:
    """Draw the view until its lines are laid out: Qt does that as it draws."""
    for _ in range(5):
        QCoreApplication.processEvents()
        panel.view.viewport().repaint()


def change(panel, what: str) -> None:
    if what == "a shorter last line":
        panel.replace_last_line("done")
    elif what.endswith("text"):
        font = panel.font()
        font.setPointSizeF(font.pointSizeF() * (0.6 if what == "smaller text" else 2))
        panel.setFont(font)
    else:
        panel.resize(
            *{"taller": (700, 900), "wider": (1200, 500), "narrower": (430, 500)}[what]
        )
    settle(panel)


@pytest.mark.parametrize("found", [True, False], ids=["found", "scrolled up"])
@pytest.mark.parametrize(
    "what", ["a shorter last line", "taller", "wider", "smaller text"]
)
def test_a_paused_view_put_at_the_bottom_stays_paused(
    qtbot, tmp_path, what: str, found: bool
) -> None:
    """Less below the view took it to the bottom, which counted as the reader
    going back there, and the next output then moved the view on."""
    panel = laid_out_panel(qtbot, tmp_path)
    bar = panel.view.verticalScrollBar()
    if found:
        panel.jump_button.click()
    else:
        bar.setValue(bar.maximum() - 3)
    settle(panel)
    assert "Paused" in panel.status.text()

    change(panel, what)
    assert bar.value() == bar.maximum(), "not at the bottom, so this proves nothing"
    assert "Paused" in panel.status.text()
    before = bar.value()
    panel.append_lines(NOISE)
    settle(panel)

    assert bar.value() == before, "new output moved the view"
    if found:
        assert panel.view.textCursor().selectedText() == "ERROR it broke"
        assert panel.view.viewport().rect().contains(panel.view.cursorRect().center())
        assert "Last error: ERROR it broke Paused" in panel.status.text()


def test_a_found_last_line_that_is_replaced_stays_paused(qtbot, tmp_path) -> None:
    """Its selection goes with its text, which read as the reader letting go."""
    panel = laid_out_panel(qtbot, tmp_path)
    panel.append_lines(["ERROR 50%"])
    panel.jump_button.click()
    settle(panel)

    panel.replace_last_line("ERROR 51%")
    settle(panel)

    assert "Paused" in panel.status.text()


@pytest.mark.parametrize("what", ["narrower", "larger text", "taller", "smaller text"])
def test_a_followed_view_stays_at_the_end_when_laid_out_again(
    qtbot, tmp_path, what: str
) -> None:
    """The last lines went below the view while it said it was following, or it
    said it was paused though nobody had scrolled."""
    panel = laid_out_panel(qtbot, tmp_path)
    bar = panel.view.verticalScrollBar()
    assert bar.value() == bar.maximum()
    before = bar.maximum()

    change(panel, what)

    assert bar.maximum() != before, "nothing moved, so this proves nothing"
    assert bar.value() == bar.maximum()
    assert panel.status.text() == "Following new output."


def test_a_scroll_still_pauses_and_ctrl_end_resumes_where_nothing_scrolls(
    qtbot, tmp_path
) -> None:
    """Paused, and then so tall that all of it is in view: the status line's own
    way back has to work there."""
    panel = laid_out_panel(qtbot, tmp_path)
    bar = panel.view.verticalScrollBar()
    bar.triggerAction(bar.SliderAction.SliderSingleStepSub)
    settle(panel)
    assert "Paused" in panel.status.text()
    assert bar.value() < bar.maximum()
    change(panel, "taller")
    assert bar.value() == bar.maximum() and "Paused" in panel.status.text()

    qtbot.keyClick(panel.view, Qt.Key.Key_End, Qt.KeyboardModifier.ControlModifier)
    assert panel.status.text() == "Following new output."
    panel.append_lines(NOISE)
    settle(panel)

    assert bar.value() == bar.maximum()


def test_a_reader_who_scrolls_to_the_end_follows_from_there(qtbot, tmp_path) -> None:
    """Going there lays out lines that take more rows than was thought, so the
    end moves on from under the reader. They went to the end all the same."""
    panel = laid_out_panel(qtbot, tmp_path)
    bar = panel.view.verticalScrollBar()
    bar.setValue(3)
    change(panel, "narrower")
    assert "Paused" in panel.status.text()
    end = bar.maximum()

    bar.setValue(end)
    settle(panel)

    assert bar.maximum() > end, "the end did not move, so this proves nothing"
    assert bar.value() == bar.maximum()
    assert panel.status.text() == "Following new output."


@pytest.fixture
def slow_reader(qtbot, monkeypatch):
    """A panel on a journal reader that ignores the first signal, as `docker` can.
    The wait for it to go lasts until the test sets `let_go`."""
    from lwsm import logpanel

    script = (
        "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "print('up', flush=True); time.sleep(60)"
    )
    started: list[subprocess.Popen[bytes]] = []

    def popen(argv, **kwargs):
        started.append(subprocess.Popen([sys.executable, "-c", script], **kwargs))
        return started[-1]

    let_go = threading.Event()
    waited: list[bool] = []
    real = logbuffer._ended

    def ended(process, seconds):
        if seconds is None:
            return real(process, seconds)
        waited.append(let_go.wait(30))
        return real(process, 0)

    monkeypatch.setattr(logbuffer, "_ended", ended)
    monkeypatch.setattr(
        logpanel, "LogFeed", functools.partial(logbuffer.LogFeed, popen=popen)
    )
    panel = logpanel.LogPanel()
    qtbot.addWidget(panel)
    panel.open_for("web", LogSource(unit="web.service"))
    qtbot.waitUntil(lambda: "up" in panel.view.toPlainText(), timeout=30_000)
    yield panel, started[0], let_go, waited
    let_go.set()
    panel.shutdown()


def test_closing_the_panel_does_not_wait_for_a_slow_reader(qtbot, slow_reader) -> None:
    """The window froze for as long as Docker took to go, two seconds at most.
    The reader is still ended, killed and collected."""
    panel, process, let_go, waited = slow_reader

    panel.close_panel()

    assert waited == [], "closing the panel waited for the reader"
    assert panel.isHidden()
    let_go.set()
    qtbot.waitUntil(lambda: panel._ending == [], timeout=30_000)
    assert waited == [True]
    assert process.returncode == -signal.SIGKILL


def test_the_window_closing_waits_for_a_reader_still_going(slow_reader) -> None:
    """Or the app could be gone before it had killed the reader."""
    panel, process, let_go, _waited = slow_reader
    panel.close_panel()
    let_go.set()

    panel.shutdown()

    assert process.returncode == -signal.SIGKILL
    assert panel._ending == []
