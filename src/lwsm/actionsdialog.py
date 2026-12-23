"""The *Custom actions…* window: a project's own menu entries (LWSM-1029 § 4.8).

UI module. It edits a list of `actions.Action` and `actions.Broken` entries
and hands it back; `MainWindow.edit_custom_actions` saves it and confirms the
commands added or changed here. Every rule about what an entry may be is
`actions.parse`'s, which the form asks before it accepts.
"""

from __future__ import annotations

import json
import shlex
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import (
    QCoreApplication,
    QModelIndex,
    QPersistentModelIndex,
    QSignalBlocker,
    QSize,
    Qt,
)
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QPushButton,
    QStackedWidget,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from lwsm import actions
from lwsm.actions import (
    MAX_ACTIONS,
    MAX_ARG_CHARS,
    MAX_ARGV,
    Action,
    Broken,
    OpenFile,
    OpenUrl,
)
from lwsm.configfile import clean_display_text, display_message, display_text
from lwsm.controls import (
    FocusTrueList,
    FormScroller,
    WheelProofComboBox,
    WrappedLabel,
    WrappingCheckBox,
    act_once_on_enter,
    announce,
    hold_target_floor,
    open_within_screen,
)
from lwsm.message import isolated as _isolated
from lwsm.message import left_to_right as _left_to_right
from lwsm.message import shown as _shown
from lwsm.message import why
from lwsm.registry import split_command

# More than `shlex.join` makes of the longest command allowed, each character
# of which it may write as five.
MAX_COMMAND_TEXT = 5 * MAX_ARGV * (MAX_ARG_CHARS + 1)


def _named[W: QWidget](widget: W, text: str) -> W:
    """The accessible name is the visible text without its mnemonic."""
    widget.setAccessibleName(text.replace("&", ""))
    return widget


class _RoomForMarks(QStyledItemDelegate):
    """Taller entries where the text holds direction marks.

    A font without them has a taller one draw them. Qt then found no room for an
    entry's last line, and drew an ellipsis in its place (measured, LWSM-1551).
    """

    def sizeHint(
        self, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex
    ) -> QSize:
        size = super().sizeHint(option, index)
        if option.direction == Qt.LayoutDirection.RightToLeft:
            size.setHeight(size.height() * 5 // 4)
        return size


class _EntryList(FocusTrueList):
    """The entries: each shown whole, and Enter opens one and does no more."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        # A command can be longer than the window is wide. Wrapped, all of it
        # can be read; scrolled by pixel, so can an entry taller than the list.
        self.setWordWrap(True)
        self.setItemDelegate(_RoomForMarks(self))
        self.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.setVerticalScrollMode(QListView.ScrollMode.ScrollPerPixel)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        super().keyPressEvent(event)
        # Qt activates the entry and then passes the key on, to the window's
        # default button: Enter saved and closed it (LWSM-1637).
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            event.accept()


class ActionsDialog(QDialog):
    """A project's custom actions: listed, added, edited, reordered, removed."""

    def __init__(
        self,
        project: Path,
        name: str,
        current: Sequence[Action | Broken],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._project = project
        self._actions: list[Action | Broken] = list(current)
        self._opened_with = tuple(current)
        self.setModal(True)
        self.setWindowTitle(
            QCoreApplication.translate(
                "ActionsDialog", "Custom actions for %1"
            ).replace("%1", _isolated(display_text(name)))
        )

        self._list = _EntryList(self)
        _named(
            self._list, QCoreApplication.translate("ActionsDialog", "Custom actions")
        )
        self._list.itemSelectionChanged.connect(self._sync_buttons)
        self._list.itemActivated.connect(lambda _item: self.edit_selected())

        self.add_button = _named(
            QPushButton(QCoreApplication.translate("ActionsDialog", "&Add…"), self),
            QCoreApplication.translate("ActionsDialog", "&Add…"),
        )
        self.edit_button = _named(
            QPushButton(QCoreApplication.translate("ActionsDialog", "&Edit…"), self),
            QCoreApplication.translate("ActionsDialog", "&Edit…"),
        )
        self.remove_button = _named(
            QPushButton(QCoreApplication.translate("ActionsDialog", "&Remove"), self),
            QCoreApplication.translate("ActionsDialog", "&Remove"),
        )
        self.up_button = _named(
            QPushButton(QCoreApplication.translate("ActionsDialog", "Move &up"), self),
            QCoreApplication.translate("ActionsDialog", "Move &up"),
        )
        self.down_button = _named(
            QPushButton(
                QCoreApplication.translate("ActionsDialog", "Move &down"), self
            ),
            QCoreApplication.translate("ActionsDialog", "Move &down"),
        )
        self.add_button.clicked.connect(self.add)
        self.edit_button.clicked.connect(self.edit_selected)
        self.remove_button.clicked.connect(self.remove_selected)
        self.up_button.clicked.connect(lambda: self.move_selected(-1))
        self.down_button.clicked.connect(lambda: self.move_selected(1))

        buttons = QVBoxLayout()
        for button in (
            self.add_button,
            self.edit_button,
            self.remove_button,
            self.up_button,
            self.down_button,
        ):
            buttons.addWidget(button)
        buttons.addStretch(1)
        across = QHBoxLayout()
        across.addWidget(self._list, 1)
        across.addLayout(buttons)

        self._box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        for button in self._box.buttons():
            button.setAccessibleName(button.text().replace("&", ""))
        self._box.accepted.connect(self.accept)
        self._box.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(across)
        layout.addWidget(self._box)
        hold_target_floor(
            self.add_button,
            self.edit_button,
            self.remove_button,
            self.up_button,
            self.down_button,
            *self._box.buttons(),
        )
        self._refresh(0 if self._actions else None)
        act_once_on_enter(self)

    def reject(self) -> None:
        """Cancel, Escape and the window's own close button all come here."""
        # Here, not above: `themedialog` imports `mainwindow`, which imports
        # this module.
        from lwsm.themedialog import discards_changes

        if self.edited_entries() == self._opened_with or discards_changes(self):
            super().reject()

    def edited_entries(self) -> tuple[Action | Broken, ...]:
        """The list as it stands, in order: what Save writes."""
        return tuple(self._actions)

    # -- the list ------------------------------------------------------------

    def _refresh(self, select: int | None) -> None:
        # Blocked, or the emptied list would disable every button for a moment
        # and take the focus from the one just pressed.
        with QSignalBlocker(self._list):
            self._list.clear()
            for entry in self._actions:
                self._list.addItem(_described(entry))
            if select is not None and self._actions:
                self._list.choose_row(max(0, min(select, len(self._actions) - 1)))
        self._sync_buttons()

    def _selected(self) -> int | None:
        # The selection, not the current row: `FocusTrueList`.
        chosen = self._list.selectedIndexes()
        return chosen[0].row() if chosen else None

    def _sync_buttons(self) -> None:
        index = self._selected()
        last = len(self._actions) - 1
        usable = {
            self.add_button: len(self._actions) < MAX_ACTIONS,
            self.edit_button: index is not None
            and not isinstance(self._actions[index], Broken),
            self.remove_button: index is not None,
            self.up_button: index is not None and index > 0,
            self.down_button: index is not None and index < last,
        }
        # A focused button that goes dead hands the focus to the next control,
        # which was Save: the next Space closed the window (LWSM-1637).
        if any(button.hasFocus() and not on for button, on in usable.items()):
            self._list.setFocus()
        for button, on in usable.items():
            button.setEnabled(on)

    def add(self) -> None:
        action = self.open_form(None)
        if action is not None:
            self._actions.append(action)
            self._refresh(len(self._actions) - 1)

    def edit_selected(self) -> None:
        index = self._selected()
        current = None if index is None else self._actions[index]
        if index is None or current is None or isinstance(current, Broken):
            return
        action = self.open_form(current)
        if action is not None:
            self._actions[index] = action
            self._refresh(index)

    def remove_selected(self) -> None:
        index = self._selected()
        if index is not None:
            del self._actions[index]
            self._refresh(index)

    def move_selected(self, delta: int) -> None:
        index = self._selected()
        if index is None or not 0 <= index + delta < len(self._actions):
            return
        moved = self._actions
        moved[index], moved[index + delta] = moved[index + delta], moved[index]
        self._refresh(index + delta)

    def open_form(self, current: Action | None) -> Action | None:
        """The *Add…* / *Edit…* form, modal; the new action, or None."""
        form = ActionForm(self._project, current, self)
        try:
            accepted = form.exec() == QDialog.DialogCode.Accepted
            return form.result_action() if accepted else None
        finally:
            form.deleteLater()


def _described(entry: Action | Broken) -> str:
    """One line saying what an entry does: the menu has no hover text, so the
    window is where a user reads what an entry will run (spec § 4.8)."""
    if isinstance(entry, Broken):
        return QCoreApplication.translate("ActionsDialog", "Not usable: %1").replace(
            "%1", _isolated(_shown(display_message(entry.reason, clean_display_text)))
        )
    if isinstance(entry, OpenFile):
        what = QCoreApplication.translate("ActionsDialog", "Opens %1")
        shown = entry.path
    elif isinstance(entry, OpenUrl):
        if entry.with_port:
            what = QCoreApplication.translate(
                "ActionsDialog", "Opens %1 on the project's port"
            )
        else:
            what = QCoreApplication.translate("ActionsDialog", "Opens %1")
        shown = entry.url
    else:
        what = QCoreApplication.translate("ActionsDialog", "Runs: %1")
        shown = shlex.join(entry.argv)
    what = what.replace("%1", _left_to_right(clean_display_text(shown)))
    return f"{_isolated(clean_display_text(entry.label))} — {what}"


class ActionForm(QDialog):
    """One action's fields. **OK** is refused with `actions.parse`'s reason."""

    def __init__(
        self, project: Path, current: Action | None, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._project = project
        self._current = current
        self._result: Action | None = None
        self.setModal(True)
        self.setWindowTitle(
            QCoreApplication.translate("ActionsDialog", "Edit action")
            if current
            else QCoreApplication.translate("ActionsDialog", "Add action")
        )

        self.label_edit = _named(
            QLineEdit(self), QCoreApplication.translate("ActionsDialog", "&Label")
        )
        self.kind_box = _named(
            WheelProofComboBox(self),
            QCoreApplication.translate("ActionsDialog", "&What it does"),
        )
        # The description too: a combo box announces its current entry as its name.
        self.kind_box.setAccessibleDescription(self.kind_box.accessibleName())

        self.file_edit = _named(
            QLineEdit(self), QCoreApplication.translate("ActionsDialog", "&File")
        )
        self.browse_button = _named(
            QPushButton(QCoreApplication.translate("ActionsDialog", "&Browse…"), self),
            QCoreApplication.translate("ActionsDialog", "&Browse…"),
        )
        self.browse_button.clicked.connect(self._browse)
        file_row = QHBoxLayout()
        file_row.addWidget(self.file_edit, 1)
        file_row.addWidget(self.browse_button)

        self.url_edit = _named(
            QLineEdit(self), QCoreApplication.translate("ActionsDialog", "Web &address")
        )
        self.with_port_box = _named(
            WrappingCheckBox(self),
            QCoreApplication.translate("ActionsDialog", "Use the project's &port"),
        )
        self.with_port_box.setText(
            QCoreApplication.translate("ActionsDialog", "Use the project's &port")
        )
        url_rows = QVBoxLayout()
        url_rows.addWidget(self.url_edit)
        url_rows.addWidget(self.with_port_box)

        # Typed left to right in every language, as the program reads them.
        for edit in (self.file_edit, self.url_edit):
            edit.setLayoutDirection(Qt.LayoutDirection.LeftToRight)

        # Not "&Command": Cancel's own shortcut is Alt+C on some desktops.
        self.command_edit = _named(
            QLineEdit(self), QCoreApplication.translate("ActionsDialog", "Co&mmand")
        )
        self.command_edit.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        # Qt's own limit cuts a command `actions.parse` accepts, unseen.
        self.command_edit.setMaxLength(MAX_COMMAND_TEXT)
        command_row = QHBoxLayout()
        command_row.addWidget(self.command_edit)

        # One tuple orders the choice and its page, each choice carrying its
        # `kind` as data, so the form cannot map a choice to another's fields.
        self._pages = QStackedWidget(self)
        self._page_edits = (self.file_edit, self.url_edit, self.command_edit)
        for kind, text, label, edit, row in (
            (
                "open_file",
                QCoreApplication.translate("ActionsDialog", "Open a file"),
                QCoreApplication.translate("ActionsDialog", "&File"),
                self.file_edit,
                file_row,
            ),
            (
                "open_url",
                QCoreApplication.translate("ActionsDialog", "Open a web page"),
                QCoreApplication.translate("ActionsDialog", "Web &address"),
                self.url_edit,
                url_rows,
            ),
            (
                "run_command",
                QCoreApplication.translate("ActionsDialog", "Run a command"),
                QCoreApplication.translate("ActionsDialog", "Co&mmand"),
                self.command_edit,
                command_row,
            ),
        ):
            self.kind_box.addItem(text, kind)
            page = QWidget(self)
            page_form = QFormLayout(page)
            page_form.setContentsMargins(0, 0, 0, 0)
            page_label = QLabel(label, page)
            page_label.setBuddy(edit)
            page_form.addRow(page_label, row)
            self._pages.addWidget(page)
        self.kind_box.currentIndexChanged.connect(self._pages.setCurrentIndex)

        self.needs_server_box = _named(
            WrappingCheckBox(self),
            QCoreApplication.translate(
                "ActionsDialog", "Only when the project is &running"
            ),
        )
        self.needs_server_box.setText(
            QCoreApplication.translate(
                "ActionsDialog", "Only when the project is &running"
            )
        )
        # Where OK's refusal is shown, under the fields.
        self.error_label = WrappedLabel(parent=self)
        self.error_label.setTextFormat(Qt.TextFormat.PlainText)

        body = QWidget(self)
        column = QVBoxLayout(body)
        column.setContentsMargins(0, 0, 0, 0)
        form = QFormLayout()
        self._label_label = QLabel(
            QCoreApplication.translate("ActionsDialog", "&Label"), self
        )
        self._label_label.setBuddy(self.label_edit)
        self._kind_label = QLabel(
            QCoreApplication.translate("ActionsDialog", "&What it does"), self
        )
        self._kind_label.setBuddy(self.kind_box)
        form.addRow(self._label_label, self.label_edit)
        form.addRow(self._kind_label, self.kind_box)
        form.addRow(self._pages)
        form.addRow(self.needs_server_box)

        self._box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        for button in self._box.buttons():
            button.setAccessibleName(button.text().replace("&", ""))
        self._box.accepted.connect(self.try_accept)
        self._box.rejected.connect(self.reject)

        column.addLayout(form)
        column.addWidget(self.error_label)
        column.addStretch(1)
        self._form = FormScroller(body)
        layout = QVBoxLayout(self)
        layout.addWidget(self._form)
        layout.addWidget(self._box)
        hold_target_floor(
            self.label_edit,
            self.kind_box,
            *self._page_edits,
            self.browse_button,
            self.with_port_box,
            self.needs_server_box,
            *self._box.buttons(),
        )
        self._fill(current)
        self._opened_with = self._fields()
        act_once_on_enter(self)
        open_within_screen(self, self._box)

    def _fields(self) -> tuple[object, ...]:
        """Every field as it stands, those of the kinds not chosen too."""
        return (
            self.label_edit.text(),
            self.kind_box.currentData(),
            *(edit.text() for edit in self._page_edits),
            self.with_port_box.isChecked(),
            self.needs_server_box.isChecked(),
        )

    def reject(self) -> None:
        # Here for `ActionsDialog.reject`'s reason.
        from lwsm.themedialog import discards_changes, leaves_without_asking

        if leaves_without_asking(self._opened_with, self._fields()) or discards_changes(
            self
        ):
            super().reject()

    def _fill(self, current: Action | None) -> None:
        if current is None:
            return
        self.label_edit.setText(current.label)
        self.needs_server_box.setChecked(current.needs_server)
        if isinstance(current, OpenFile):
            kind = "open_file"
            self.file_edit.setText(current.path)
        elif isinstance(current, OpenUrl):
            kind = "open_url"
            self.url_edit.setText(current.url)
            self.with_port_box.setChecked(current.with_port)
        else:
            kind = "run_command"
            self.command_edit.setText(shlex.join(current.argv))
        self.kind_box.setCurrentIndex(self.kind_box.findData(kind))

    def _browse(self) -> None:
        chosen, _filter = QFileDialog.getOpenFileName(
            self,
            QCoreApplication.translate("ActionsDialog", "Choose a file"),
            str(self._project),
        )
        if chosen:
            path = Path(chosen)
            shown = (
                path.relative_to(self._project)
                if path.is_relative_to(self._project)
                else path
            )
            self.file_edit.setText(str(shown))

    def _candidate(self) -> dict[str, object]:
        kind = self.kind_box.currentData()
        fields: dict[str, object] = {
            "label": self.label_edit.text(),
            "kind": kind,
            "needs_server": self.needs_server_box.isChecked(),
        }
        if kind == "open_file":
            fields["path"] = self.file_edit.text()
        elif kind == "open_url":
            fields["url"] = self.url_edit.text().strip()
            fields["with_port"] = self.with_port_box.isChecked()
        else:
            try:
                fields["argv"] = split_command(self.command_edit.text())
            except ValueError as exc:
                raise _Refused(
                    QCoreApplication.translate(
                        "ActionsDialog", "The command cannot be read: %1"
                    ).replace("%1", _isolated(_shown(why(exc))))
                ) from None
        return fields

    def _refuse(self, field: QWidget, text: str) -> None:
        """Keep the form open, and say why where the user is: on screen, aloud,
        and with focus in the field to correct (LWSM-1637)."""
        self.error_label.setText(text)
        field.setFocus()
        self._form.make_room_for(self.error_label, field)
        announce(self, text)

    def try_accept(self) -> None:
        """OK: accept only what `actions.parse` accepts, else show its reason."""
        shown_edit = self._page_edits[self._pages.currentIndex()]
        try:
            fields = self._candidate()
        except _Refused as refusal:
            self._refuse(shown_edit, str(refusal))
            return
        (parsed,) = actions.parse((json.dumps(fields),))
        if isinstance(parsed, Broken):
            # Each reason opens with the name of the field it is about.
            of_label = parsed.reason.startswith("label ")
            self._refuse(
                self.label_edit if of_label else shown_edit,
                QCoreApplication.translate("ActionsDialog", "Not saved: %1").replace(
                    "%1", _isolated(_shown(parsed.reason))
                ),
            )
            return
        # Empty `stored` marks it edited: written from its fields (spec § 4.2).
        edited = replace(parsed, stored="")
        current = self._current
        unchanged = current is not None and edited == replace(current, stored="")
        self._result = current if unchanged else edited
        self.accept()

    def result_action(self) -> Action | None:
        return self._result


class _Refused(Exception):
    pass
