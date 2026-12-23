"""The live log panel: one project's output, inside the main window (LWSM-1015).

UI layer — imports QtWidgets, so no core module may import it back
(`docs/standards/coding-overrides.md § O1`). It owns no reading: `LogFeed`
(`logbuffer.py`, core) follows the file or the journal and hands it lines on
the GUI thread.

**In the window, under the list, not a window of its own.** Under Wayland an
application cannot place a window it opens, so a separate log window lands
wherever the compositor puts it and a magnifier user has to go looking for
it — the reason `design-accessibility.md` parents every confirmation to the
window. Here the output is one pan down from the row it belongs to, and the
text-size control reaches it with no code of its own.

**Plain text only** (LWSM-1049): a `QPlainTextEdit`, never a widget that can
render rich text, since Qt's auto-detected rich text loads local resources and
a server's output is untrusted.

**It follows new output unless the user has scrolled up**, and says which in
words (`§ O8` clause 3): scrolling back to read is never interrupted, and
reaching the bottom again — by scrolling, or Ctrl+End — resumes following.
Only the reader changes that: a new size, a new text size or a last line that
changes length moves the view too, and is told apart (LWSM-1697).

**It finds the error for the user** (LWSM-1036): *Jump to last error* selects
the last line `ErrorMatcher` (core) calls an error, scrolls to it, moves focus
there so the lens follows, and says the line aloud; *Errors only* hides the
rest. Scrolling a wall of output under a magnifier is slow and easy to lose
your place in.

**And it finds a word, and copies the last error** (LWSM-1557). Find selects
the next match, centres it and moves focus to it, as the jump does, so the
lens follows; F3 and Shift+F3 search on from the box or the output. *Copy last
error* puts the line the jump would find on the clipboard.

Every user-visible string goes through the one context "LogPanel", repeated
as a literal because `pyside6-lupdate` skips a call whose context is not one
(LWSM-1304).
"""

from __future__ import annotations

from dataclasses import replace

from PySide6.QtCore import QCoreApplication, QEvent, QObject, Qt, Signal
from PySide6.QtGui import (
    QAccessible,
    QAccessibleAnnouncementEvent,
    QGuiApplication,
    QKeyEvent,
    QKeySequence,
    QTextBlock,
    QTextCursor,
    QTextDocument,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from lwsm.configfile import display_message
from lwsm.controls import WrappedLabel, stack_where_narrow
from lwsm.logbuffer import (
    BAD_UNIT,
    COMPOSE_ENDED,
    COMPOSE_FAILED,
    JOURNAL_ENDED,
    JOURNAL_FAILED,
    MAX_LINES,
    NO_DOCKER,
    NO_JOURNAL,
    ErrorMatcher,
    LogFeed,
    LogSource,
)
from lwsm.message import Worded, clipped
from lwsm.message import isolated as _isolated
from lwsm.message import shown as _shown

# The fewest lines the view shows when it opens. A count of lines, never
# pixels (`§ O7`): the height follows the font. The window sizes the panel
# from `sizeHint()`, so the view has no preferred height of its own.
MIN_VISIBLE_LINES = 6

# The find box's width, in characters of the current font (`§ O7`). Fixed, not
# stretched: a stretched box pushed its buttons to the panel's far edge, out of
# the 600 px a magnifier user reads through (LWSM-1557).
FIND_BOX_CHARS = 24

# The most of a notice the status line shows. The notice quotes a line of the
# server's output, up to 4096 characters with no break to wrap at, which
# widened the whole panel (LWSM-1601). The full text is still announced.
_NOTICE_SHOWN_CHARS = 240


def _named(template: str, name: str) -> str:
    """`%1` filled in one pass, so a name holding `%1` cannot inject."""
    return template.replace("%1", _isolated(name))


def _announce(widget: QWidget, text: str) -> None:
    """Say `text` to a screen reader now, whatever has focus. A seam for tests."""
    QAccessible.updateAccessibility(QAccessibleAnnouncementEvent(widget, text))


class _OutputView(QPlainTextEdit):
    """The output's text, which knows when Qt moves it and the reader did not.

    Qt lays a line out only once it is near the view, so a new width or font
    changes the scroll bar when the view is resized and again as it is drawn.
    """

    laid_out = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        # Before Qt's own constructor, which may already send events here.
        self.laying_out = False
        super().__init__(parent)

    def viewportEvent(self, event: QEvent) -> bool:
        if event.type() not in (QEvent.Type.Resize, QEvent.Type.Paint):
            return super().viewportEvent(event)
        # One can arrive inside another.
        outer, self.laying_out = self.laying_out, True
        handled = super().viewportEvent(event)
        self.laying_out = outer
        self.laid_out.emit()
        return handled

    def changeEvent(self, event: QEvent) -> None:
        outer, self.laying_out = self.laying_out, True
        super().changeEvent(event)
        self.laying_out = outer
        self.laid_out.emit()


class LogPanel(QFrame):
    """A heading, a status line and the output, with a Close button.

    `closed` fires when the user closes it, so the window can return focus to
    the row the output belongs to.
    """

    closed = Signal()

    def __init__(self, parent: QWidget | None = None, *, min_target: int = 24) -> None:
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.feed: LogFeed | None = None
        # Closed, with a reader that has not gone yet.
        self._ending: list[LogFeed] = []
        self._name = ""
        self._source = LogSource()
        self._failure = ""
        self._following = True
        # Whether the app is moving the view, and not the reader.
        self._moving_view = False
        # The scroll bar's end before the reader's next move (`_on_scrolled`).
        self._end = 0
        self._matcher = ErrorMatcher()
        # With errors only on, whether the output's last line is one of those
        # shown, and so is the view's last line too.
        self._last_line_shown = False
        # What the last jump found, shown in the status line until the user
        # goes back to following or opens another project.
        self._notice = ""

        layout = QVBoxLayout(self)
        header = QHBoxLayout()
        layout.addLayout(header)
        # PlainText for the reason every label here is: the heading carries a
        # project's own name, and AutoText would render its markup.
        self.title = WrappedLabel(parent=self)
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        header.addWidget(self.title, 1)
        self.close_button = QPushButton(self)
        self.close_button.setMinimumSize(min_target, min_target)
        self.close_button.clicked.connect(self.close_panel)
        header.addWidget(self.close_button)

        # Under the heading rather than beside it: the heading wraps a long
        # project name, and three buttons beside it would not fit one lens.
        tools = QHBoxLayout()
        layout.addLayout(tools)
        error_buttons = QHBoxLayout()
        tools.addLayout(error_buttons)
        self.jump_button = QPushButton(self)
        self.jump_button.setMinimumSize(min_target, min_target)
        self.jump_button.clicked.connect(self.jump_to_last_error)
        error_buttons.addWidget(self.jump_button)
        self.copy_button = QPushButton(self)
        self.copy_button.setMinimumSize(min_target, min_target)
        self.copy_button.clicked.connect(self.copy_last_error)
        error_buttons.addWidget(self.copy_button)
        error_buttons.addStretch(1)
        self.errors_only = QCheckBox(self)
        self.errors_only.setMinimumSize(min_target, min_target)
        self.errors_only.toggled.connect(self._redraw)
        tools.addWidget(self.errors_only)
        tools.addStretch(1)

        # A row of its own, for the reason the tools are under the heading.
        # The box and the buttons apart, so that a narrow panel takes two lines.
        finding = QHBoxLayout()
        layout.addLayout(finding)
        find_field = QHBoxLayout()
        finding.addLayout(find_field)
        find_buttons = QHBoxLayout()
        finding.addLayout(find_buttons)
        self.find_label = QLabel(self)
        find_field.addWidget(self.find_label)
        self.find_box = QLineEdit(self)
        self.find_box.setMinimumHeight(min_target)
        self.find_box.returnPressed.connect(self.find_next)
        self.find_box.installEventFilter(self)
        self.find_label.setBuddy(self.find_box)
        find_field.addWidget(self.find_box)
        find_field.addStretch(1)
        self.find_next_button = QPushButton(self)
        self.find_next_button.setMinimumSize(min_target, min_target)
        self.find_next_button.clicked.connect(self.find_next)
        find_buttons.addWidget(self.find_next_button)
        self.find_previous_button = QPushButton(self)
        self.find_previous_button.setMinimumSize(min_target, min_target)
        self.find_previous_button.clicked.connect(self.find_previous)
        find_buttons.addWidget(self.find_previous_button)
        find_buttons.addStretch(1)
        finding.addStretch(1)
        for held, buttons in (
            (error_buttons, (self.jump_button, self.copy_button)),
            (find_buttons, (self.find_next_button, self.find_previous_button)),
        ):
            for button in buttons:
                # At its own width in a column too, beside where the text starts.
                held.setAlignment(button, Qt.AlignmentFlag.AlignLeft)
        # Each stacks what it holds in a panel too narrow for it (`event`).
        self._rows = (tools, error_buttons, finding, find_field, find_buttons)
        self._layout = layout

        self.status = WrappedLabel(parent=self)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        # Whatever it holds, the status line wraps to the panel's width and
        # never sets it: an unbroken word is clipped, and the output's
        # accessible description has all of it (LWSM-1601).
        self.status.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        layout.addWidget(self.status)

        self.view = _OutputView(self)
        self.view.setReadOnly(True)
        # Selectable by keyboard as well as mouse, so a line can be copied
        # without a pointer. Read-only already rules out editing it.
        self.view.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByKeyboard
            | Qt.TextInteractionFlag.TextSelectableByMouse
        )
        # Programs write left to right, whichever way the app's language reads.
        self.view.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        # Wrapped, never scrolled sideways: a magnifier user panning a long
        # line loses the line they were on.
        self.view.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        # The widget's own copy of the ring's bound, so the two agree.
        self.view.setMaximumBlockCount(MAX_LINES)
        self.view.verticalScrollBar().valueChanged.connect(self._on_scrolled)
        self.view.selectionChanged.connect(self._on_selection_changed)
        # Queued: a view cannot be scrolled while it is being drawn.
        self.view.laid_out.connect(
            self._stay_at_the_end, Qt.ConnectionType.QueuedConnection
        )
        self.view.installEventFilter(self)
        layout.addWidget(self.view, 1)
        self._apply_text_metrics()
        self.hide()

    def tab_stops(self) -> list[QWidget]:
        """Every control in visual order, for the window's tab chain."""
        return [
            self.close_button,
            self.jump_button,
            self.copy_button,
            self.errors_only,
            self.find_box,
            self.find_next_button,
            self.find_previous_button,
            self.view,
        ]

    # -- what it shows -------------------------------------------------------

    def open_for(self, name: str, source: LogSource) -> None:
        """Show `name`'s output from `source`, replacing whatever was shown."""
        self._stop_feed()
        self._name = name
        self._source = source
        self._failure = ""
        self._notice = ""
        self._following = True
        self.view.clear()
        self._last_line_shown = False
        self._retranslate()
        if source.readable:
            feed = LogFeed(source, self)
            feed.lines_added.connect(self.append_lines)
            feed.last_line_replaced.connect(self.replace_last_line)
            feed.failed.connect(self._on_failed)
            self.feed = feed
            feed.start()
        self.show()

    def set_output_unavailable(self, unavailable: bool) -> None:
        """The row's state moved on: a foreign server stopped, or one started."""
        if unavailable != self._source.output_unavailable:
            self._source = replace(self._source, output_unavailable=unavailable)
            self._show_status()

    def shows(self, source: LogSource) -> bool:
        """Whether `source` is the place the output shown comes from."""
        shown = self._source
        return (shown.unit, shown.file, shown.compose_project) == (
            source.unit,
            source.file,
            source.compose_project,
        )

    def follows(self, source: LogSource, *, serving: bool) -> bool:
        """Whether what is shown is still `source`'s output: the same Compose
        project's containers, or none's. Docker's output that has ended is not,
        once the containers run again.

        A move between our file and a unit's journal counts only while the
        project is `serving`, running or starting. Once a server has gone,
        `source` is only where the next one would write, and the one shown
        holds the last words of the one that went (LWSM-1637).
        """
        shown = self._source
        ended = bool(self._failure) and source.run != shown.run
        moved = serving and (shown.unit, shown.file) != (source.unit, source.file)
        return (
            shown.compose_project == source.compose_project and not ended and not moved
        )

    def set_error_markers(self, markers: tuple[str, ...]) -> None:
        """The lines that count as errors, from Preferences (LWSM-1036)."""
        self._matcher = ErrorMatcher(markers)
        if self.errors_only.isChecked():
            self._redraw()

    def error_markers(self) -> tuple[str, ...]:
        return self._matcher.markers

    def append_lines(self, lines: list[str]) -> None:
        """Add lines at the end; keep the reader's place unless at the bottom."""
        if not lines:
            return
        if self.errors_only.isChecked():
            self._last_line_shown = self._matcher.matches(lines[-1])
            lines = [line for line in lines if self._matcher.matches(line)]
            if not lines:
                return
        bar = self.view.verticalScrollBar()
        following = self._following
        document = self.view.document()
        # The reader's place is held as the block at the top of the view and
        # how many of its wrapped lines are scrolled past, not as the bar's
        # value: once the view is full every append trims blocks from the
        # top, and the value, a count of lines from the top, would then point
        # further down by what was trimmed (LWSM-1516).
        held = bar.value()
        top = document.findBlockByLineNumber(held)
        top_number = top.blockNumber()
        into_top = held - top.firstLineNumber()
        # Only the last MAX_LINES can survive the view's own cap, and one
        # append of the joined batch costs one layout pass, not one per line:
        # 64 K short lines took seconds on the GUI thread appended singly. An
        # empty document counts one block but takes the first append into it
        # rather than after it, so it counts as none.
        lines = lines[-MAX_LINES:]
        before = 0 if document.isEmpty() else document.blockCount()
        # Qt goes to the new end from a view at the bottom, where a found line
        # can have paused it: that is not the reader going back to follow.
        self._moving_view = True
        self.view.appendPlainText("\n".join(lines))
        if following:
            self._moving_view = False
            self._stay_at_the_end()
            return
        trimmed = before + len(lines) - document.blockCount()
        top = document.findBlockByNumber(top_number - trimmed)
        bar.setValue(top.firstLineNumber() + into_top if top.isValid() else 0)
        self._moving_view = False
        self._end = bar.maximum()

    def replace_last_line(self, line: str) -> None:
        """The last line was a fragment shown when the output went quiet, and
        more of it came: show its new text in its place (LWSM-1608).

        In the errors-only view the change decides whether the line is shown at
        all, so it can come and go there. Only that line is touched: a slow
        progress line changes twice a second, and drawing the view again took
        the reader's place, selection and notice each time (LWSM-1637).
        """
        if self.errors_only.isChecked():
            if not self._last_line_shown:
                self.append_lines([line])
                return
            self._last_line_shown = self._matcher.matches(line)
        # A shorter line can put a paused view at the bottom, and a found line
        # that is the one replaced is let go of. Neither is the reader's doing.
        self._moving_view = True
        self._put_in_last_place(line)
        self._moving_view = False
        # Wrapped onto more rows, the line ends below what is in view.
        self._stay_at_the_end()

    def _put_in_last_place(self, line: str) -> None:
        cursor = QTextCursor(self.view.document().lastBlock())
        cursor.movePosition(
            QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor
        )
        if self.errors_only.isChecked() and not self._last_line_shown:
            cursor.removeSelectedText()
            # And the break before it; at the top there is none to delete.
            cursor.deletePreviousChar()
            return
        cursor.insertText(line)

    def _stay_at_the_end(self) -> None:
        """Go on to the end where new output is followed: the end has moved."""
        bar = self.view.verticalScrollBar()
        self._end = bar.maximum()
        if self._following:
            # Scrolling lays out more lines, so the end can move on meanwhile.
            # Drawing the view then brings this back (`_OutputView.laid_out`).
            self._moving_view = True
            bar.setValue(bar.maximum())
            self._moving_view = False

    def jump_to_last_error(self) -> None:
        """Select the last error line, show it, focus it and say it.

        Focus goes to the output because a magnifier follows focus, so the
        lens lands on the line; the announcement is the line itself, so a
        screen reader user hears what went wrong without reading for it.
        It pauses following, as a reader's own scroll does, so new output
        cannot pull the line away.
        """
        block = self._last_error()
        if block is None:
            self._say_no_errors()
            return
        cursor = QTextCursor(block)
        cursor.movePosition(
            QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor
        )
        line = block.text()
        self._show_found(
            cursor,
            Worded(
                lambda: _named(
                    QCoreApplication.translate("LogPanel", "Last error: %1"), line
                )
            ),
        )

    def copy_last_error(self) -> None:
        """Put the line the jump would find on the clipboard, and say so.

        Nothing moves: copying is for pasting elsewhere, and the reader's
        place in the output is kept.
        """
        block = self._last_error()
        if block is None:
            self._say_no_errors()
            return
        clipboard = QGuiApplication.clipboard()
        clipboard.setText(block.text())
        line = block.text()
        self._notice = Worded(
            lambda: _named(
                QCoreApplication.translate("LogPanel", "Copied the last error: %1"),
                line,
            )
        )
        self._show_status()
        _announce(self.view, self._notice)

    def find_next(self) -> None:
        self._find(backward=False)

    def find_previous(self) -> None:
        self._find(backward=True)

    def _find(self, *, backward: bool) -> None:
        """Select the next match of the find box's text, wrapping at the end.

        Case-insensitive, and searched in the view as shown, like the jump.
        On from a selection, so pressing again moves on; with nothing
        selected, from the top (the bottom, going back), since the cursor
        otherwise sits at the end of followed output and the first search
        would wrap at once.
        """
        needle = self.find_box.text()
        if not needle:
            self.find_box.setFocus(Qt.FocusReason.OtherFocusReason)
            return
        flags = (
            QTextDocument.FindFlag.FindBackward
            if backward
            else QTextDocument.FindFlag(0)
        )
        document = self.view.document()
        edge = QTextCursor(document)
        edge.movePosition(
            QTextCursor.MoveOperation.End
            if backward
            else QTextCursor.MoveOperation.Start
        )
        here = self.view.textCursor()
        continuing = here.hasSelection()
        found = document.find(needle, here if continuing else edge, flags)
        wrapped = continuing and found.isNull()
        if wrapped:
            found = document.find(needle, edge, flags)
        if found.isNull():
            self._notice = Worded(
                lambda: _named(
                    QCoreApplication.translate("LogPanel", "No match for %1."), needle
                )
            )
            self._show_status()
            _announce(self.view, self._notice)
            return
        line = found.block().text()

        def found_text() -> str:
            if not wrapped:
                template = QCoreApplication.translate("LogPanel", "Found: %1")
            elif backward:
                template = QCoreApplication.translate(
                    "LogPanel", "Searched from the bottom again. Found: %1"
                )
            else:
                template = QCoreApplication.translate(
                    "LogPanel", "Searched from the top again. Found: %1"
                )
            return _named(template, line)

        self._show_found(found, Worded(found_text))

    def _show_found(self, cursor: QTextCursor, notice: str) -> None:
        """Select `cursor`, centre it, move focus to it and say `notice`."""
        # Paused outright: a line near the end leaves the view at the bottom,
        # which otherwise counts as following.
        self._moving_view = True
        # Or the selection grows over what comes after the last line.
        cursor.setKeepPositionOnInsert(True)
        self.view.setTextCursor(cursor)
        self.view.centerCursor()
        self._moving_view = False
        self._following = False
        self._notice = notice
        self._show_status()
        self.view.setFocus(Qt.FocusReason.OtherFocusReason)
        _announce(self.view, self._notice)

    def _last_error(self) -> QTextBlock | None:
        """The last line `ErrorMatcher` calls an error, in the view as shown."""
        block = self.view.document().lastBlock()
        while block.isValid() and not self._matcher.matches(block.text()):
            block = block.previous()
        return block if block.isValid() else None

    def _say_no_errors(self) -> None:
        self._notice = Worded(
            lambda: QCoreApplication.translate(
                "LogPanel", "No error lines in this output."
            )
        )
        self._show_status()
        _announce(self.view, self._notice)

    def _redraw(self) -> None:
        """Show the whole ring again, or only its error lines."""
        lines = (
            self.feed.buffer.lines()
            if self.feed is not None
            else self.view.toPlainText().splitlines()
        )
        self._notice = ""
        self._following = True
        self.view.clear()
        self._last_line_shown = False
        self._apply_placeholder()
        self.append_lines(lines)
        self._show_status()

    def close_panel(self) -> None:
        self._stop_feed()
        self.hide()
        self.closed.emit()

    def shutdown(self) -> None:
        """Stop the follower without announcing a close; the window is going.

        Waits for every reader, or one could outlive the app.
        """
        self._stop_feed()
        while self._ending:
            feed = self._ending[0]
            feed.stop()
            self._forget(feed)

    def _stop_feed(self) -> None:
        feed, self.feed = self.feed, None
        if feed is not None:
            self._ending.append(feed)
            feed.stopped.connect(self._forget)
            feed.stop_soon()

    def _forget(self, feed: LogFeed) -> None:
        self._ending.remove(feed)
        feed.deleteLater()

    # -- status ----------------------------------------------------------

    def _on_scrolled(self, value: int) -> None:
        if self._moving_view or self.view.laying_out:
            return
        # The bar counts lines, so one line up is already a reader going back.
        # And a scroll to the end lays lines out, which can move the end on
        # before this hears of it: the reader still went there.
        end = min(self._end, self.view.verticalScrollBar().maximum())
        following = value >= end
        if following != self._following:
            self._set_following(following)

    def _set_following(self, following: bool) -> None:
        self._following = following
        if following:
            self._notice = ""
        self._show_status()

    def _on_selection_changed(self) -> None:
        """A found line let go of at the bottom, as Ctrl+End does there: nothing
        scrolls, so `_on_scrolled` is not told."""
        cursor = self.view.textCursor()
        if cursor.hasSelection():
            return
        if cursor.keepPositionOnInsert():
            cursor.setKeepPositionOnInsert(False)
            self.view.setTextCursor(cursor)
        self._on_scrolled(self.view.verticalScrollBar().value())

    def _on_failed(self, reason: str, detail: str) -> None:
        # What was said before this is old news, and would stand in front of it.
        self._notice = ""
        self._failure = Worded(lambda: self._failure_text(reason, detail))
        self._show_status()
        _announce(self.view, self._failure)

    @staticmethod
    def _failure_text(reason: str, detail: str) -> str:
        detail = _shown(display_message(detail))
        if reason == NO_JOURNAL:
            return QCoreApplication.translate(
                "LogPanel",
                "The system journal cannot be read here, so this service's "
                "output cannot be shown.",
            )
        if reason == NO_DOCKER:
            return QCoreApplication.translate(
                "LogPanel",
                "Docker cannot be run here, so this project's output cannot be shown.",
            )
        if reason == BAD_UNIT:
            template = QCoreApplication.translate(
                "LogPanel",
                "%1 is not a valid unit name, so its output cannot be shown.",
            )
        elif reason == JOURNAL_FAILED:
            template = QCoreApplication.translate(
                "LogPanel", "The journal reader failed: %1"
            )
        elif reason == JOURNAL_ENDED:
            template = QCoreApplication.translate(
                "LogPanel", "The journal reader stopped (exit %1)."
            )
        elif reason == COMPOSE_ENDED:
            template = QCoreApplication.translate(
                "LogPanel",
                "Docker has no more output to give (exit %1). Its containers "
                "have stopped, or Docker has.",
            )
        elif reason == COMPOSE_FAILED:
            template = QCoreApplication.translate(
                "LogPanel", "Docker's output cannot be read: %1"
            )
        else:
            template = QCoreApplication.translate(
                "LogPanel", "The log file cannot be read: %1"
            )
        return _named(template, detail)

    def _show_status(self) -> None:
        source = self._source
        if self._failure:
            text = _shown(self._failure)
        elif not source.readable:
            text = QCoreApplication.translate(
                "LogPanel", "There is no output to show for this project."
            )
        elif source.output_unavailable:
            text = QCoreApplication.translate(
                "LogPanel",
                "This server was not started by this app, so its output is "
                "not available here. Anything below is from earlier runs this "
                "app started.",
            )
        elif self._following:
            text = QCoreApplication.translate("LogPanel", "Following new output.")
        else:
            text = QCoreApplication.translate(
                "LogPanel",
                "Paused while you read earlier output. Press Ctrl+End to "
                "follow new output again.",
            )
        if self._notice:
            text = f"{clipped(_shown(self._notice), _NOTICE_SHOWN_CHARS)} {text}"
        if self.errors_only.isChecked():
            only = QCoreApplication.translate(
                "LogPanel", "Showing only the lines that look like errors."
            )
            text = f"{text} {only}"
        self.status.setText(text)
        # Read out when the output takes focus, so the state is heard as well
        # as seen (`§ O8` clause 3).
        self.view.setAccessibleDescription(text)

    # -- words and sizes ---------------------------------------------------

    def _retranslate(self) -> None:
        name = self._name
        self.title.setText(
            _named(QCoreApplication.translate("LogPanel", "Output of %1"), name)
        )
        self.view.setAccessibleName(
            _named(QCoreApplication.translate("LogPanel", "Output of %1"), name)
        )
        self.close_button.setText(QCoreApplication.translate("LogPanel", "Close"))
        self.close_button.setAccessibleName(
            _named(
                QCoreApplication.translate("LogPanel", "Close the output of %1"), name
            )
        )
        self.jump_button.setText(
            QCoreApplication.translate("LogPanel", "Jump to last &error")
        )
        self.jump_button.setAccessibleName(
            _named(
                QCoreApplication.translate(
                    "LogPanel", "Jump to the last error in the output of %1"
                ),
                name,
            )
        )
        self.copy_button.setText(
            QCoreApplication.translate("LogPanel", "&Copy last error")
        )
        self.copy_button.setAccessibleName(
            _named(
                QCoreApplication.translate(
                    "LogPanel", "Copy the last error in the output of %1"
                ),
                name,
            )
        )
        self.find_label.setText(QCoreApplication.translate("LogPanel", "F&ind:"))
        self.find_box.setAccessibleName(
            _named(
                QCoreApplication.translate("LogPanel", "Find in the output of %1"),
                name,
            )
        )
        self.find_next_button.setText(
            QCoreApplication.translate("LogPanel", "Find &next")
        )
        self.find_next_button.setAccessibleDescription(
            QCoreApplication.translate("LogPanel", "F3, or Enter in the find box")
        )
        self.find_previous_button.setText(
            QCoreApplication.translate("LogPanel", "Find &previous")
        )
        self.find_previous_button.setAccessibleDescription(
            QCoreApplication.translate("LogPanel", "Shift+F3")
        )
        self.errors_only.setText(QCoreApplication.translate("LogPanel", "Errors &only"))
        self.errors_only.setAccessibleDescription(
            QCoreApplication.translate(
                "LogPanel", "Hide every line that does not look like an error."
            )
        )
        self._apply_placeholder()
        self._show_status()

    def _apply_placeholder(self) -> None:
        self.view.setPlaceholderText(
            QCoreApplication.translate("LogPanel", "No error lines yet.")
            if self.errors_only.isChecked()
            else QCoreApplication.translate("LogPanel", "No output yet.")
        )

    def _apply_text_metrics(self) -> None:
        lines = self.view.fontMetrics().lineSpacing()
        self.view.setMinimumHeight(MIN_VISIBLE_LINES * lines)
        self.find_box.setFixedWidth(
            self.find_box.fontMetrics().horizontalAdvance("x") * FIND_BOX_CHARS
        )

    def event(self, event: QEvent) -> bool:
        """A longer language or a larger text in a narrow window cut the buttons'
        words off (LWSM-1660). Qt asks for a new layout when a word changes."""
        if event.type() in (QEvent.Type.Resize, QEvent.Type.LayoutRequest):
            width = self._layout.contentsRect().width()
            for row in self._rows:
                stack_where_narrow(row, width)
        return super().event(event)

    def changeEvent(self, event: QEvent) -> None:
        kind = event.type()
        if kind == QEvent.Type.LanguageChange:
            self._retranslate()
        elif kind == QEvent.Type.FontChange:
            self._apply_text_metrics()
        super().changeEvent(event)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Escape in the output or the find box closes the panel and goes back
        to the row; F3 and Shift+F3 search on from either.

        Filtered on the two widgets rather than handled by the window: the
        window's Escape clears the filter box, and a read-only text view and a
        line edit both let Escape through to it.
        """
        if (
            watched in (self.view, self.find_box)
            and event.type() == QEvent.Type.KeyPress
            and isinstance(event, QKeyEvent)
        ):
            if event.key() == Qt.Key.Key_Escape:
                self.close_panel()
                return True
            if event.key() == Qt.Key.Key_F3:
                backward = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
                self._find(backward=backward)
                return True
            if watched is self.view and event.matches(
                QKeySequence.StandardKey.MoveToEndOfDocument
            ):
                # Not left to `_on_scrolled`: a paused view can be at the end
                # already, where the key scrolls nothing.
                self._moving_view = True
                self.view.moveCursor(QTextCursor.MoveOperation.End)
                self._moving_view = False
                self._set_following(True)
                self._stay_at_the_end()
                return True
        return super().eventFilter(watched, event)
