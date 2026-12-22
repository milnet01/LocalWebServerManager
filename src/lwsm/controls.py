"""The controls every window shares, and what a magnifier user needs of them.

UI module (LWSM-1637). Each rule here comes from
`docs/design-accessibility.md`: the wheel scrolls and never changes a value, a
target is never too small to hit, a list reports the focus only while it has
it, a message that appears away from the focus is also said, and a held Enter
acts once. `Application` is here too, light enough for a second launch that
only hands over to the first.
"""

from __future__ import annotations

from PySide6.QtCore import (
    QEvent,
    QItemSelectionModel,
    QObject,
    QPersistentModelIndex,
    Qt,
)
from PySide6.QtGui import (
    QAccessible,
    QAccessibleAnnouncementEvent,
    QFocusEvent,
    QKeyEvent,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QListWidget,
    QPlainTextEdit,
    QSpinBox,
    QWidget,
)


class Application(QApplication):
    """Knows when the end of the session is ending it (LWSM-1637)."""

    ending = False

    def event(self, event: QEvent) -> bool:
        """Qt sends `Quit` at a logout on X11, and asks each window to close.
        `MainWindow.request_quit` sends it too, with every dialog closed by then."""
        if event.type() != QEvent.Type.Quit:
            return super().event(event)
        self.ending = True
        try:
            return super().event(event)
        finally:
            self.ending = False


# The smallest a clickable target may be, in logical pixels at 100 % text
# (`design-accessibility.md` § Accessibility). A floor, never a size, so the
# target still grows with the text.
MIN_TARGET_PX = 24


def hold_target_floor(*targets: QWidget) -> None:
    """Keep each of `targets` at least `MIN_TARGET_PX` each way."""
    for target in targets:
        target.setMinimumHeight(MIN_TARGET_PX)
        target.setMinimumWidth(MIN_TARGET_PX)


def announce(widget: QWidget, text: str) -> None:
    """Say `text` to a screen reader now, whatever has focus."""
    QAccessible.updateAccessibility(QAccessibleAnnouncementEvent(widget, text))


def is_held_enter(event: QKeyEvent) -> bool:
    """Whether `event` is a repeat of an Enter still held down.

    The repeats outlast what the first press did, and would then act on
    whatever came of it.
    """
    return event.isAutoRepeat() and event.key() in (
        Qt.Key.Key_Return,
        Qt.Key.Key_Enter,
    )


class _HeldEnterFilter(QObject):
    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        return (
            event.type() == QEvent.Type.KeyPress
            and isinstance(event, QKeyEvent)
            and is_held_enter(event)
        )


def act_once_on_enter(window: QWidget) -> None:
    """Have a held Enter act once in `window`, whichever control has it.

    Called once every control is made. Each one is watched, not the window
    alone: a button takes the key before its window is asked. A box of several
    lines is not: there the repeats type.
    """
    repeats = _HeldEnterFilter(window)
    for widget in (window, *window.findChildren(QWidget)):
        if not isinstance(widget, QPlainTextEdit):
            widget.installEventFilter(repeats)


class WheelProofComboBox(QComboBox):
    """A combo box the mouse wheel scrolls past.

    Qt's changes its choice when the wheel turns with the pointer over it, so
    scrolling the list a box sits in changed whichever setting passed under the
    pointer. Ignored, the wheel goes to that list. While its own choices are
    open they take the wheel themselves, so they still scroll.
    """

    def wheelEvent(self, event: QWheelEvent) -> None:
        event.ignore()


class WheelProofSpinBox(QSpinBox):
    """`WheelProofComboBox`'s rule for a number."""

    def wheelEvent(self, event: QWheelEvent) -> None:
        event.ignore()


class FocusTrueList(QListWidget):
    """A list without Qt's false "focused" while something else has the focus.

    Qt's accessible list item reports FOCUSED when it is its view's current
    item, whether or not the view has the focus, so with another control
    focused the bus still said the current entry had it (LWSM-1505, measured
    on a private AT-SPI bus; the cause LWSM-1504 found in `BrowserPicker`).
    The current item is cleared when focus leaves and put back when it
    returns, so the keyboard resumes on the entry the user left. Qt's own
    `focusInEvent` does not put it back once it has been cleared.

    So the current item says where the keyboard is and the SELECTION says what
    the user chose: a button beside the list acts on the selection.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        # Where focus left from. The row is kept beside the index because
        # removing that entry invalidates the index; the keyboard then resumes
        # on the entry now in that row, or on the last one if the row went.
        self._left_at = QPersistentModelIndex()
        self._left_row = -1

    def choose_row(self, row: int) -> None:
        """Select `row` alone, and start the keyboard there."""
        self.setCurrentRow(row)
        if not self.hasFocus():
            self._leave_current()

    def _leave_current(self) -> None:
        current = self.currentIndex()
        self._left_at = QPersistentModelIndex(current)
        self._left_row = current.row()
        self.selectionModel().clearCurrentIndex()

    def focusOutEvent(self, event: QFocusEvent) -> None:
        super().focusOutEvent(event)
        self._leave_current()

    def focusInEvent(self, event: QFocusEvent) -> None:
        if not self.currentIndex().isValid() and self._left_row >= 0 and self.count():
            row = (
                self._left_at.row()
                if self._left_at.isValid()
                else min(self._left_row, self.count() - 1)
            )
            # NoUpdate: the selection is the user's, and the buttons act on it.
            self.selectionModel().setCurrentIndex(
                self.model().index(row, 0),
                QItemSelectionModel.SelectionFlag.NoUpdate,
            )
        super().focusInEvent(event)
