"""The "What's using a port?" window (LWSM-1041).

UI layer — imports QtWidgets, so no core module may import it back
(`docs/standards/coding-overrides.md § O1`, enforced by `tests/test_layering.py`).

**It owns no answer.** It is handed `lookup`, which is
`ProjectController.port_lookup`, and only parses the port and shows the
sentence that comes back. That keeps the wording testable without a display.

Not modal: it is a question asked while looking at the list, so the list stays
usable behind it.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QCoreApplication, QEvent, QLocale, QObject, Qt
from PySide6.QtGui import (
    QAccessible,
    QAccessibleAnnouncementEvent,
    QIntValidator,
    QKeyEvent,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from lwsm.mainwindow import MIN_TARGET_PX, _filled
from lwsm.message import shown

# Every user-visible string here goes through the one context
# "PortLookupDialog", repeated as a literal because `pyside6-lupdate` skips a
# call whose context is not one — see mainwindow.py's note (LWSM-1304).

MIN_PORT = 1
MAX_PORT = 65535


class PortLookupDialog(QDialog):
    """A port box and the answer under it."""

    def __init__(
        self, *, lookup: Callable[[int], str], parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._lookup = lookup

        self._port = QLineEdit()
        self._port.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self._validator = QIntValidator(MIN_PORT, MAX_PORT, self._port)
        self._port.setValidator(self._validator)
        self._port.setMinimumHeight(MIN_TARGET_PX)
        # Answered as the user types, so the box needs no button of its own.
        self._port.textChanged.connect(self._answer)
        # Enter asks again — the snapshot moves on every poll — and reads the
        # answer out. Typing alone does not announce, or a four-digit port
        # would be read out four times.
        self._port.returnPressed.connect(self._announce)
        # `returnPressed` fires only on input the validator accepts, so Enter
        # in an empty box, or one holding 0, would say nothing (LWSM-1612).
        self._port.installEventFilter(self)

        self._port_label = QLabel()
        self._port_label.setBuddy(self._port)

        self._result = QLabel()
        # PlainText: the answer interpolates a program path and a project name.
        self._result.setTextFormat(Qt.TextFormat.PlainText)
        self._result.setWordWrap(True)
        # Selectable, so a PID or a path can be copied out.
        self._result.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )

        self._buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close = self._buttons.button(QDialogButtonBox.StandardButton.Close)
        close.setMinimumHeight(MIN_TARGET_PX)
        close.setMinimumWidth(MIN_TARGET_PX)
        # Enter belongs to the port box, so Close must not be the default.
        close.setAutoDefault(False)
        self._buttons.rejected.connect(self.reject)
        # LWSM-1457. The label takes click focus only, so the keyboard's way to
        # copy the answer is this button. The label stays unfocusable, so a
        # screen reader still hears the answer through the box's description.
        self._copy = self._buttons.addButton("", QDialogButtonBox.ButtonRole.ActionRole)
        self._copy.setMinimumHeight(MIN_TARGET_PX)
        self._copy.setMinimumWidth(MIN_TARGET_PX)
        self._copy.setAutoDefault(False)
        self._copy.clicked.connect(
            lambda: QApplication.clipboard().setText(self._result.text())
        )

        form = QFormLayout()
        form.addRow(self._port_label, self._port)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self._result)
        layout.addWidget(self._buttons)
        # Every Qt button layout puts an action button left of Close, but the
        # focus chain follows creation order, and reparenting the box rebuilds
        # it, so this comes after the layout. Tab must follow what is seen.
        QWidget.setTabOrder(self._copy, close)

        self._retranslate()
        self._answer()

    def _retranslate(self) -> None:
        self.setWindowTitle(
            QCoreApplication.translate("PortLookupDialog", "What's using a port?")
        )
        self._port_label.setText(
            QCoreApplication.translate("PortLookupDialog", "&Port:")
        )
        self._copy.setText(
            QCoreApplication.translate("PortLookupDialog", "Copy &answer")
        )

    def _answer(self) -> None:
        """Show what holds the typed port, or what to type."""
        # The validator accepts the locale's group separator ("1,080"), which
        # int() refuses, so the number is read back through the same locale.
        port, ok = self._port.validator().locale().toInt(self._port.text())
        answered = ok and self._port.hasAcceptableInput()
        if answered:
            text = shown(self._lookup(port))
        else:
            text = _filled(
                QCoreApplication.translate(
                    "PortLookupDialog", "Type a port number from %1 to %2."
                ),
                QLocale().toString(MIN_PORT),
                QLocale().toString(MAX_PORT),
            )
        self._result.setText(text)
        # The hint under an empty box is not an answer worth copying.
        self._copy.setEnabled(answered)
        # The label is not focusable, so its text reaches a screen reader as
        # the box's description.
        self._port.setAccessibleDescription(text)

    def _announce(self) -> None:
        self._answer()
        QAccessible.updateAccessibility(
            QAccessibleAnnouncementEvent(self, self._result.text())
        )

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Enter on input the validator refuses: say what to type."""
        if (
            watched is self._port
            and event.type() == QEvent.Type.KeyPress
            and isinstance(event, QKeyEvent)
            and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            and not self._port.hasAcceptableInput()
        ):
            self._announce()
        return super().eventFilter(watched, event)

    def event(self, event: QEvent) -> bool:
        handled = super().event(event)
        # A new answer, larger text and another language all end in a layout
        # request; a narrower window wraps the answer onto more lines.
        if event.type() in (
            QEvent.Type.LayoutRequest,
            QEvent.Type.Resize,
            QEvent.Type.Show,
        ):
            self._fit_height()
        return handled

    def _fit_height(self) -> None:
        """Keep the window tall enough for the whole answer (LWSM-1649).

        Qt gives a word-wrapped label its height for a width only when the
        window is first shown; after that a longer answer is cut off.
        """
        layout = self.layout()
        if layout is None:
            return
        needed = layout.totalHeightForWidth(self.width())
        self.setMinimumHeight(min(needed, self.screen().availableGeometry().height()))

    def showEvent(self, event: QShowEvent) -> None:
        # The window is built once and shown again, and the snapshot moves on
        # every poll, so what a closed window kept may be false by now.
        self._answer()
        super().showEvent(event)

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.LanguageChange:
            # The box reads digits as they are written in the new language.
            self._port.setLocale(QLocale())
            self._validator.setLocale(QLocale())
            self._retranslate()
            # The hint under an empty box is translated too.
            self._answer()
        super().changeEvent(event)
