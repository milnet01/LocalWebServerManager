"""The *Start command…* window: the command a project is started with (LWSM-1314).

UI module. It shows the launcher the scan detected, takes the user's own
command, and offers to go back to the detected one; `MainWindow` saves the
answer. What a command may be is `registry.parse_start_command`'s rule, which
OK asks before it accepts.

Every string goes through the one context "StartCommandDialog", repeated as a
literal because `pyside6-lupdate` skips a call whose context is not one; a new
string must do the same or it is never offered for translation.
"""

from __future__ import annotations

import shlex
from functools import partial
from pathlib import Path

from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from lwsm import boundedpath, compose, registry, trust
from lwsm.actionsdialog import MAX_COMMAND_TEXT
from lwsm.configfile import display_text
from lwsm.controls import (
    FormScroller,
    WrappedLabel,
    announce,
    hold_target_floor,
    open_within_screen,
)
from lwsm.message import isolated as _isolated
from lwsm.message import shown, why


def _file_refusal(project: Path, argv: tuple[str, ...]) -> str | None:
    """Why `Supervisor.check_launcher` would refuse the files `argv` runs at
    every Start, or None. Whether the user has confirmed them is Start's own
    question. `project` is resolved."""
    try:
        if compose.is_compose_up(argv):
            trust.checked_compose_files(project)
        else:
            trust.checked_launcher(project, argv)
    except trust.LauncherRefused as exc:
        return why(exc)
    return None


def _judged(project: Path, argv: tuple[str, ...]) -> tuple[bool, str | None]:
    """Whether `argv` has a shape `Supervisor.check_launcher` can vouch for, and
    `_file_refusal` for one that has."""
    if trust.launcher_path(project, argv) is None and not trust.is_script_run(argv):
        return False, None
    return True, _file_refusal(project, argv)


class StartCommandDialog(QDialog):
    """OK saves the typed command; *Use the detected command* clears it."""

    def __init__(
        self,
        project: Path,
        name: str,
        detected: tuple[str, ...],
        current: str | None,
        unit: str | None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._project = project
        # None until answered; "" means the detected command (`chosen`).
        self._chosen: str | None = None
        self.setModal(True)
        self.setWindowTitle(
            QCoreApplication.translate(
                "StartCommandDialog", "Start command for %1"
            ).replace("%1", _isolated(display_text(name)))
        )

        # Read-only rather than a label, so it can be selected and copied, and a
        # magnifier user can Tab to it.
        self.detected_edit = QLineEdit(
            shlex.join(detected)
            if detected
            else QCoreApplication.translate("StartCommandDialog", "None found"),
            self,
        )
        self.detected_edit.setReadOnly(True)
        self.detected_edit.setAccessibleName(
            QCoreApplication.translate("StartCommandDialog", "Detected command")
        )
        self.command_edit = QLineEdit(self)
        # Before the text: Qt's own limit cuts a longer command, unseen.
        self.command_edit.setMaxLength(MAX_COMMAND_TEXT)
        self.command_edit.setText(current or "")
        self.command_edit.setAccessibleName(
            QCoreApplication.translate("StartCommandDialog", "Your command")
        )
        # A command reads left to right in every language; "None found" does not.
        self.command_edit.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        if detected:
            self.detected_edit.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.reset_button = QPushButton(
            QCoreApplication.translate(
                "StartCommandDialog", "&Use the detected command"
            ),
            self,
        )
        self.reset_button.clicked.connect(self.use_detected)

        detected_label = QLabel(
            QCoreApplication.translate("StartCommandDialog", "D&etected command"), self
        )
        detected_label.setBuddy(self.detected_edit)
        command_label = QLabel(
            QCoreApplication.translate("StartCommandDialog", "&Your command"), self
        )
        command_label.setBuddy(self.command_edit)
        form = QFormLayout()
        form.addRow(detected_label, self.detected_edit)
        form.addRow(command_label, self.command_edit)
        # Where OK's refusal is shown: beside the field to correct, so that both
        # are in view where the form has to scroll.
        self.error_label = WrappedLabel(parent=self)
        self.error_label.setTextFormat(Qt.TextFormat.PlainText)
        self.error_label.hide()

        explanation = WrappedLabel(
            QCoreApplication.translate(
                "StartCommandDialog",
                "Run in the project's folder without a shell; quotes group "
                "words, as in a terminal. It must run a file in the folder, "
                "as ./serve.sh or python3 app.py do, be npm start, npm run with a "
                "script name (or pnpm run, yarn run or bun run), be make with "
                "a target, or be a web framework's own serve command, "
                "such as python3 manage.py runserver, hugo server or "
                "php -S localhost:8000. For a project with a Docker Compose "
                "file it can be docker compose up. A port set with Change "
                "port… replaces the one in a php -S command.",
            ),
            self,
        )
        body = QWidget(self)
        column = QVBoxLayout(body)
        column.setContentsMargins(0, 0, 0, 0)
        column.addLayout(form)
        column.addWidget(self.error_label)
        column.addWidget(explanation)
        if unit is not None:
            # The service starts it until the user chooses a command (ADR-0005).
            self.unit_note = WrappedLabel(
                QCoreApplication.translate(
                    "StartCommandDialog",
                    "The service %1 starts this project. If you give a command "
                    "here, the app runs your command instead.",
                ).replace("%1", _isolated(display_text(unit))),
                self,
            )
            self.unit_note.setTextFormat(Qt.TextFormat.PlainText)
            column.addWidget(self.unit_note)
        column.addStretch(1)
        self._form = FormScroller(body)
        layout = QVBoxLayout(self)
        layout.addWidget(self._form)

        self._box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        self._box.addButton(self.reset_button, QDialogButtonBox.ButtonRole.ResetRole)
        # Every button's accessible name, the reset button's included: its
        # text without the mnemonic marker.
        for button in self._box.buttons():
            button.setAccessibleName(button.text().replace("&", ""))
        self._box.accepted.connect(self.try_accept)
        self._box.rejected.connect(self.reject)
        layout.addWidget(self._box)
        hold_target_floor(self.detected_edit, self.command_edit, *self._box.buttons())
        open_within_screen(self, self._box)

    def _refuse(self, text: str) -> None:
        """Keep the window open, and say why where the user is: on screen, aloud,
        and with focus back in the command to correct (LWSM-1637)."""
        self.error_label.setText(text)
        self.error_label.show()
        self.command_edit.setFocus()
        self._form.make_room_for(self.error_label, self.command_edit)
        announce(self, text)

    def _refuse_command(self, reason: str) -> None:
        # No full stop: the reason can end in a command to copy.
        self._refuse(
            QCoreApplication.translate(
                "StartCommandDialog", "The command cannot be used: %1"
            ).replace("%1", _isolated(shown(reason)))
        )

    def try_accept(self) -> None:
        """OK: accept a command every check before a Start accepts, else say why."""
        text = self.command_edit.text().strip()
        if not text:
            self._refuse(
                QCoreApplication.translate(
                    "StartCommandDialog",
                    "Type a command, or choose Use the detected command.",
                )
            )
            return
        try:
            argv = registry.parse_start_command(text)
        except ValueError as exc:
            self._refuse(
                QCoreApplication.translate(
                    "StartCommandDialog", "The command cannot be used: %1."
                ).replace("%1", _isolated(shown(why(exc))))
            )
            return
        try:
            project = boundedpath.resolve_folder(self._project)
            can_check, reason = boundedpath.ask_files(
                project, argv, partial(_judged, project, argv)
            )
        except TimeoutError as exc:
            self._refuse_command(why(exc))
            return
        # A shape no Start can check is refused at every one, so it is refused
        # here, where it can be fixed.
        if not can_check:
            self._refuse(
                QCoreApplication.translate(
                    "StartCommandDialog",
                    "The app can only run a command that names a file in the "
                    "project's folder, such as ./serve.sh or python3 app.py, "
                    "npm start, npm run, pnpm run, yarn run or bun run with a "
                    "script name, "
                    "make with a target where the folder holds a makefile, a web "
                    "framework's own serve command, such as python3 manage.py "
                    "runserver, or docker compose up where the folder holds a "
                    "Compose file. After python3 app.py, npm run dev or make "
                    "serve it takes no further options. For anything else, put "
                    "the command in a file called start.sh in the folder and "
                    "type ./start.sh here.",
                )
            )
            return
        if reason is not None:
            self._refuse_command(reason)
            return
        self._chosen = text
        self.accept()

    def use_detected(self) -> None:
        self._chosen = ""
        self.accept()

    def chosen(self) -> str | None:
        """The command to save, "" for the detected one, None if not answered."""
        return self._chosen
