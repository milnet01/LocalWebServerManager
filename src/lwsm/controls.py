"""The controls every window shares, and what a magnifier user needs of them.

UI module (LWSM-1637). Each rule here comes from
`docs/design-accessibility.md`: the wheel scrolls and never changes a value, a
target is never too small to hit, a list reports the focus only while it has
it, a message that appears away from the focus is also said, and a held Enter
acts once. A dialog's form scrolls where the screen is too small for it, and is
never cut (LWSM-1653). `Application` is here too, light enough for a second
launch that only hands over to the first.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import cast

from PySide6.QtCore import (
    QEvent,
    QItemSelectionModel,
    QObject,
    QPersistentModelIndex,
    QPoint,
    QSize,
    Qt,
    QTextBoundaryFinder,
)
from PySide6.QtGui import (
    QAccessible,
    QAccessibleAnnouncementEvent,
    QClipboard,
    QFocusEvent,
    QGuiApplication,
    QKeyEvent,
    QResizeEvent,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QBoxLayout,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QLabel,
    QLayout,
    QListWidget,
    QPlainTextEdit,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStyle,
    QStyleOptionButton,
    QWidget,
)

from lwsm.message import unmarked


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


def _unmark_clipboard(mode: QClipboard.Mode) -> None:
    clipboard = QGuiApplication.clipboard()
    # Another program's text is left as it is, and never read: that waits for the
    # program to hand it over.
    if not _is_ours(clipboard, mode):
        return
    copied = clipboard.text(mode)
    plain = unmarked(copied)
    # Setting it calls this again, when there is nothing left to take out.
    if plain != copied:
        clipboard.setText(plain, mode)


def _is_ours(clipboard: QClipboard, mode: QClipboard.Mode) -> bool:
    return (
        clipboard.ownsClipboard()
        if mode == QClipboard.Mode.Clipboard
        else clipboard.ownsSelection()
    )


def keep_marks_off_clipboard() -> None:
    """Whatever is copied out of the app holds none of `message.isolated`'s marks.

    A path pasted into a terminal with one in it names no file. Here rather than at
    each copy, because text selected in a label or a message box is copied by Qt.
    """
    QGuiApplication.clipboard().changed.connect(_unmark_clipboard)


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


def breakable(text: str) -> list[str]:
    """`text` in the pieces a line may be broken between."""
    finder = QTextBoundaryFinder(QTextBoundaryFinder.BoundaryType.Line, text)
    # Qt counts in UTF-16 units, where Python counts characters.
    units = text.encode("utf-16-le", "surrogatepass")
    pieces = []
    start = 0
    while (end := finder.toNextBoundary()) != -1:
        pieces.append(units[2 * start : 2 * end].decode("utf-16-le", "surrogatepass"))
        start = end
    return pieces


def wrapped(text: str, width: int, measure: Callable[[str], int]) -> str:
    """`text` with a line break wherever `width` pixels run out, by `measure`.

    Broken only where the script allows it, which in Chinese is between most
    letters. A piece wider than that keeps a line of its own, too wide.
    """
    lines = []
    for paragraph in text.split("\n"):
        line = ""
        for piece in breakable(paragraph):
            if line and measure((line + piece).rstrip()) > width:
                lines.append(line.rstrip())
                line = ""
            line += piece
        lines.append(line)
    return "\n".join(lines)


class WrappingCheckBox(QCheckBox):
    """A check box whose words take more lines where there is no room for one.

    Qt's draws one line and cuts it off (LWSM-1653). `text()` keeps the words
    as they were set.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        policy = self.sizePolicy()
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def _text_size(self, words: str) -> QSize:
        return self.fontMetrics().size(Qt.TextFlag.TextShowMnemonic, words)

    def _wrapped(self, width: int) -> str:
        return wrapped(self.text(), width, lambda words: self._text_size(words).width())

    def _beside_the_words(self) -> int:
        """The width the style adds for the box, the gap and the focus ring."""
        words = self._wrapped(1)
        return self._size_of(words).width() - self._text_size(words).width()

    def _size_of(self, words: str) -> QSize:
        option = QStyleOptionButton()
        super().initStyleOption(option)
        return self.style().sizeFromContents(
            QStyle.ContentsType.CT_CheckBox, option, self._text_size(words), self
        )

    def minimumSizeHint(self) -> QSize:
        """As narrow as the longest word. The height follows from the width."""
        return QSize(self._size_of(self._wrapped(1)).width(), self.sizeHint().height())

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._size_of(self._wrapped(width - self._beside_the_words())).height()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        # A form counts the lines in a row's height, but can leave the box in it
        # at the height of one.
        lines = self.heightForWidth(self.width())
        self.setMinimumHeight(max(MIN_TARGET_PX, lines))

    def initStyleOption(self, option: QStyleOptionButton) -> None:
        super().initStyleOption(option)
        option.text = self._wrapped(self.width() - self._beside_the_words())


class WrappedLabel(QLabel):
    """A label whose words take as many lines as they need. Every such label is one.

    From right to left Qt draws each line but the last one space too far to the
    left, which cuts a letter at that side (Qt 6.12.1, LWSM-1660). It lays out a
    text that can be selected with other code, which does not. So there every
    label is one, and passes the mouse on to what is behind it, as Qt's does.

    `selectable` lets the user select and copy the text. Qt gives such a label
    focus by click only, so Tab passes it: text that must be copied without a
    mouse wants a Copy button too.
    """

    _selectable = False

    def __init__(
        self,
        text: str = "",
        parent: QWidget | None = None,
        *,
        selectable: bool = False,
    ) -> None:
        super().__init__(text, parent)
        self.setWordWrap(True)
        self._selectable = selectable
        if selectable:
            self.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
                | Qt.TextInteractionFlag.TextSelectableByKeyboard
            )
        else:
            self._draw_lines_whole()

    def _draw_lines_whole(self) -> None:
        right_to_left = self.isRightToLeft()
        self.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            if right_to_left
            else Qt.TextInteractionFlag.LinksAccessibleByMouse
        )
        self.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, right_to_left
        )

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.LayoutDirectionChange and not self._selectable:
            self._draw_lines_whole()


def _row_width(row: QBoxLayout) -> int:
    """The width `row` needs with all it holds side by side."""
    widths = []
    for place in range(row.count()):
        item = row.itemAt(place)
        if isinstance(item, QBoxLayout):
            widths.append(_row_width(item))
        elif item is not None and item.widget() is not None:
            widths.append(item.sizeHint().width())
    return sum(widths) + (len(widths) - 1) * row.spacing()


def stack_where_narrow(row: QBoxLayout, width: int) -> None:
    """Stand what `row` holds in a column if `width` is too narrow for a row."""
    fits = _row_width(row) <= width
    direction = (
        QBoxLayout.Direction.LeftToRight if fits else QBoxLayout.Direction.TopToBottom
    )
    if row.direction() != direction:
        row.setDirection(direction)


# How much of the screen a dialog may open over, so that its frame fits too.
SCREEN_SHARE = 0.9


class FormScroller(QScrollArea):
    """A dialog's form, which scrolls where the screen has no room for it.

    The buttons stay outside it, always in view. Whatever inside it takes the
    focus is brought into view: Qt does that for a Tab between two controls
    inside, and not for one that comes from the buttons, nor for a mnemonic.
    It takes no focus of its own; Page Up and Page Down in a field scroll it.
    """

    def __init__(self, body: QWidget) -> None:
        super().__init__()
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setWidgetResizable(True)
        self.setWidget(body)
        self.body = body
        app = QApplication.instance()
        if isinstance(app, QApplication):
            app.focusChanged.connect(self._follow)

    def sizeHint(self) -> QSize:
        """All of the form. Qt's own stops at a size it finds large."""
        return self.body.sizeHint()

    def _follow(self, _left: QWidget | None, entered: QWidget | None) -> None:
        if entered is not None and self.body.isAncestorOf(entered):
            self._scroll_to(entered)

    def make_room_for(self, *widgets: QWidget) -> None:
        """Show each of `widgets`, whose words have just changed.

        The window grows for them as far as the screen lets it, and then scrolls;
        the last is the one sure to be in view.
        """
        dialog = self.window()
        if isinstance(dialog, QDialog):
            _give_its_room(dialog)
        # Or the form keeps its old height until the next turn, with nowhere to
        # scroll to.
        QApplication.sendEvent(self, QEvent(QEvent.Type.LayoutRequest))
        self._scroll_to(*widgets)

    def _scroll_to(self, *widgets: QWidget) -> None:
        # Room for the label above a field.
        above = 2 * self.fontMetrics().lineSpacing()
        bar = self.verticalScrollBar()
        for widget in widgets:
            # Of a text box this shows the line the cursor is in, and no more.
            self.ensureWidgetVisible(widget, 0, 0)
            top = widget.mapTo(self.body, QPoint(0, 0)).y()
            view = self.viewport().height()
            if widget.height() + above <= view:
                lowest = top + widget.height() - view
                bar.setValue(max(lowest, min(bar.value(), top - above)))


def _room_on_screen(dialog: QDialog) -> QSize:
    screen = (dialog.parentWidget() or dialog).screen()
    return screen.availableGeometry().size() * SCREEN_SHARE


def _layout_of(dialog: QDialog) -> QLayout:
    # Every dialog here has one; Qt's own answer may be None.
    return cast(QLayout, dialog.layout())


def _sides(dialog: QDialog) -> int:
    margins = _layout_of(dialog).contentsMargins()
    return margins.left() + margins.right()


def stack_wide_buttons(dialog: QDialog, buttons: QDialogButtonBox | QBoxLayout) -> None:
    """Stand `dialog`'s buttons in a column if the screen is too narrow for a row."""
    if buttons.sizeHint().width() + _sides(dialog) <= _room_on_screen(dialog).width():
        return
    if isinstance(buttons, QDialogButtonBox):
        buttons.setOrientation(Qt.Orientation.Vertical)
        # A column would take the room of what is above it, and not its width.
        buttons.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    else:
        buttons.setDirection(QBoxLayout.Direction.TopToBottom)


def _measure_again(dialog: QDialog) -> None:
    """Have the sizes asked for next count what was changed just now.

    Qt does this at its next turn, and until then answers with the old ones.
    """
    # From the inside out, each asking those within it.
    for widget in (*reversed(dialog.findChildren(QWidget)), dialog):
        if (layout := widget.layout()) is not None:
            layout.invalidate()
            layout.activate()
        widget.updateGeometry()


def open_within_screen(dialog: QDialog, buttons: QDialogButtonBox) -> None:
    """Give `dialog` the room it asks for, as far as the screen has it.

    Left alone, Qt opens a window over no more than two thirds of the screen,
    whatever that cuts off (LWSM-1653). Where the screen is too narrow, each
    field stands under its label. Called once every word is in place.
    """
    stack_wide_buttons(dialog, buttons)
    form = dialog.findChild(FormScroller)
    _measure_again(dialog)
    narrow = dialog.sizeHint().width() > _room_on_screen(dialog).width()
    if form is not None and narrow:
        for rows in form.body.findChildren(QFormLayout):
            rows.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        for label in form.body.findChildren(QLabel):
            if label.buddy() is not None:
                # Qt draws a mnemonic's letter apart, without the kerning it
                # measured, so the last letter was cut.
                spare = label.fontMetrics().averageCharWidth()
                label.setMinimumWidth(label.sizeHint().width() + spare)
    dialog.resize(0, 0)
    _give_its_room(dialog)


def _give_its_room(dialog: QDialog) -> None:
    """Grow `dialog` to what it asks for, as far as the screen has it."""
    _measure_again(dialog)
    layout = _layout_of(dialog)
    room = _room_on_screen(dialog)
    sides = _sides(dialog)
    form = dialog.findChild(FormScroller)

    def height(width: int) -> int:
        whole = (
            layout.totalHeightForWidth(width)
            if layout.hasHeightForWidth()
            else layout.totalSizeHint().height()
        )
        if form is None:
            return whole
        inside = width - sides
        # Every form here has words that wrap, or this would answer -1.
        needed = form.body.heightForWidth(inside)
        return whole - form.sizeHint().height() + needed

    width = max(dialog.width(), dialog.sizeHint().width())
    want = QSize(min(width, room.width()), 0)
    want.setHeight(height(want.width()))
    if form is not None and want.height() > room.height():
        # Beside the form, not over it.
        bar = form.verticalScrollBar().sizeHint().width()
        want.setWidth(want.width() + bar)
    dialog.resize(want.boundedTo(room).expandedTo(dialog.size()))


class WheelProofComboBox(QComboBox):
    """A combo box the mouse wheel scrolls past.

    Qt's changes its choice when the wheel turns with the pointer over it, so
    scrolling the list a box sits in changed whichever setting passed under the
    pointer. Ignored, the wheel goes to that list. While its own choices are
    open they take the wheel themselves, so they still scroll.

    `StrongFocus`, because Qt's own policy for it gives it the keyboard on a turn
    of the wheel before `wheelEvent` can say no (LWSM-1665).
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def wheelEvent(self, event: QWheelEvent) -> None:
        event.ignore()


class WheelProofSpinBox(QSpinBox):
    """`WheelProofComboBox`'s rule for a number."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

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
