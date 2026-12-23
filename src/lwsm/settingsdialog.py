"""The Preferences dialog (LWSM-1018).

UI layer — imports QtWidgets, so no core module may import it back
(`docs/standards/coding-overrides.md § O1`, enforced by `tests/test_layering.py`).

**LWSM-1018 gave it three fields, not the four its roadmap bullet filed**, and
both absences were settled with the user on 2026-08-21 rather than dropped
quietly (LWSM-1475 later added the single-key shortcuts switch, LWSM-1036 the
error markers, LWSM-1548 the start-up update check, offered only to an
installed copy, and LWSM-1554 the language, offered only once there is a
translation to choose):

- *Scan roots* are not moved into `settings.json`. They live in the `scan-roots`
  file (LWSM-1144), whose own docstring says this dialog owns the UI while that
  file is the setting. Editing it in place means one owner and no migration;
  copying it into `settings.json` would mean both, for no user-visible gain.
- There is no *slow-start threshold*. ADR-0004 § Slowness is not failure
  deleted the 15-second `starting` deadline on 2026-08-03, on the measured
  evidence of a healthy project that takes about 40 seconds to bind. A setting
  for it would re-introduce exactly the defect that ADR reversed.

**The dialog owns no I/O.** It is handed values and returns values; reading and
writing the two files is `__main__`'s, which is the only place a settings file
and a scan-roots file are both in scope. That is the same split
`MainWindow._save_theme` takes, and for the same reason: a widget that writes
to the developer's own config the moment a test constructs it is a widget no
test can exercise.

**`choose_directory` is injected** for the reason `MainWindow._confirm` is: a
real `QFileDialog.getExistingDirectory()` in a test blocks the event loop with
nothing to click, which is a hang rather than a failure.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from pathlib import Path

from PySide6.QtCore import (
    QCoreApplication,
    QEvent,
    QLocale,
    Qt,
)
from PySide6.QtGui import QAccessible, QAccessibleAnnouncementEvent
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from lwsm.controls import (
    MIN_TARGET_PX,
    FocusTrueList,
    FormScroller,
    WheelProofComboBox,
    WheelProofSpinBox,
    WrappedLabel,
    WrappingCheckBox,
    act_once_on_enter,
    open_within_screen,
)
from lwsm.language import ENGLISH, own_name
from lwsm.message import isolated as _isolated
from lwsm.message import shown
from lwsm.scanroots import scan_root_problem
from lwsm.settings import (
    DEFAULT_ERROR_MARKERS,
    MAX_ERROR_MARKER_CHARS,
    MAX_ERROR_MARKERS,
    MAX_LOG_MAX_MIB,
    MAX_POLL_INTERVAL_MS,
    MIN_LOG_MAX_MIB,
    MIN_POLL_INTERVAL_MS,
    clean_error_markers,
    error_marker_problem,
)

# Every user-visible string here goes through the one context "SettingsDialog",
# repeated as a literal because `pyside6-lupdate` skips a call whose context is
# not one — see mainwindow.py's note (LWSM-1304).

# The spinbox step for the poll interval. A quarter of a second, so the arrows
# walk the range in a sane number of presses rather than one millisecond at a
# time — the keyboard is a first-class way to drive this (`§ O8`).
POLL_STEP_MS = 250

# Where a mistake in a translation is reported.
CORRECTIONS_URL = "https://github.com/milnet01/LocalWebServerManager/issues"

# How many lines tall the error-markers box is, in lines rather than pixels
# (`§ O7`): enough to see the default set without scrolling.
MARKER_LINES = 5


class SettingsDialog(QDialog):
    """Language (where there is a choice), scan roots, poll interval, log cap,
    single-key shortcuts, update check and start at login (where offered), error
    markers."""

    def __init__(
        self,
        *,
        roots: Sequence[Path],
        poll_interval_ms: int,
        log_max_mib: int,
        single_key_shortcuts: bool = True,
        error_markers: Sequence[str] = DEFAULT_ERROR_MARKERS,
        update_check: bool | None = None,
        start_at_login: bool | None = None,
        language: str | None = None,
        languages: Sequence[str] = (ENGLISH,),
        choose_directory: Callable[[], str | None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._choose_directory = (
            choose_directory if choose_directory is not None else self._pick_directory
        )
        self.setModal(True)

        # LWSM-1554: `language` is the choice in use, None for the system's, and
        # `languages` those this build can show. With English alone there is
        # nothing to choose. First, because someone who cannot read the rest of
        # the window has to find it.
        self._language_in_use = language
        # In use, but not one this build can show.
        self._language_missing = language is not None and language not in languages
        self._language: WheelProofComboBox | None = None
        if len(languages) > 1:
            self._language = WheelProofComboBox()
            self._language.addItem("", "")
            for code in languages:
                self._language.addItem(own_name(code), code)
            if self._language_missing:
                # Kept as a choice, so that OK does not change it unasked.
                self._language.addItem("", language)
            self._language.setCurrentIndex(self._language.findData(language or ""))

        self._roots = FocusTrueList()
        # Folders read left to right in every language.
        self._roots.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        # The list is the one control here that can be empty and still be
        # correct: no roots means "scan the default", which is what
        # `default_scan_roots` falls back to. So there is no validation on it.
        for root in roots:
            self._roots.addItem(str(root))
        self._roots.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)

        self._add = QPushButton()
        self._add.clicked.connect(self._add_root)
        self._remove = QPushButton()
        self._remove.clicked.connect(self._remove_roots)
        for button in (self._add, self._remove):
            # The same floor `ProjectRow` puts under its buttons, and in the
            # source rather than only in a test: LWSM-1032 measured 25 px on
            # this machine and 22 px on the CI runner, so the ambient font
            # decides whether the floor is cleared and the suite cannot see it.
            button.setMinimumHeight(MIN_TARGET_PX)
            button.setMinimumWidth(MIN_TARGET_PX)

        self._poll = WheelProofSpinBox()
        self._poll.setRange(MIN_POLL_INTERVAL_MS, MAX_POLL_INTERVAL_MS)
        self._poll.setSingleStep(POLL_STEP_MS)
        self._poll.setValue(poll_interval_ms)

        self._log = WheelProofSpinBox()
        self._log.setRange(MIN_LOG_MAX_MIB, MAX_LOG_MAX_MIB)
        self._log.setValue(log_max_mib)

        # LWSM-1475, WCAG 2.1.4: `/` and the number keys act on one key press,
        # so speech input can trigger them by accident. A check box carries its
        # own text, so it needs no buddy label.
        self._shortcuts = WrappingCheckBox()
        self._shortcuts.setChecked(single_key_shortcuts)

        # LWSM-1548: `None` for a checkout, which never checks and so is not
        # offered the switch.
        self._update_check: WrappingCheckBox | None = None
        if update_check is not None:
            self._update_check = WrappingCheckBox()
            self._update_check.setChecked(update_check)

        # LWSM-1585: `None` where there is no launcher a login entry could
        # name, so the switch is not offered.
        self._start_at_login: WrappingCheckBox | None = None
        if start_at_login is not None:
            self._start_at_login = WrappingCheckBox()
            self._start_at_login.setChecked(start_at_login)

        # LWSM-1036: the lines the log panel counts as errors, one per line.
        # Tab moves on rather than typing a tab, or the box is a keyboard trap.
        self._markers_given = tuple(error_markers)
        self._markers = QPlainTextEdit()
        self._markers.setTabChangesFocus(True)
        self._markers.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        # As the log output they are looked for in.
        self._markers.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self._markers.setPlainText("\n".join(error_markers))
        self._markers_shown = self._markers.document().toRawText()
        # Both floors hold: the lines the box is for, and the target floor the
        # loop below puts under every other control.
        self._markers.setMinimumHeight(
            max(MIN_TARGET_PX, MARKER_LINES * self._markers.fontMetrics().lineSpacing())
        )
        self._markers.setMinimumWidth(MIN_TARGET_PX)
        # Says what Ok refused, beside the box it is about; hidden until then.
        self._roots_problem = WrappedLabel()
        self._roots_problem.setTextFormat(Qt.TextFormat.PlainText)
        self._roots_problem.hide()
        self._markers_problem = WrappedLabel()
        self._markers_problem.setTextFormat(Qt.TextFormat.PlainText)
        self._markers_problem.hide()
        # A complaint about text that has since changed is stale.
        self._markers.textChanged.connect(self._markers_problem_clear)

        self._buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        # The same floor, over every remaining control rather than the two
        # buttons above (LWSM-1206). A spinbox is dragged and clicked on its
        # arrows, and Ok and Cancel are the two most important targets in the
        # dialog; all four were under 24 px at a small system font.
        #
        # Asked of each BUTTON, never of `self._buttons`. The box is a
        # container, and `keyboard_focus_order` already records the same trap
        # for focus: its own policy is NoFocus while the buttons inside it are
        # focusable, so a property set or read on the box says nothing about
        # what the user actually clicks.
        for target in (
            self._poll,
            self._log,
            self._shortcuts,
            self._buttons.button(QDialogButtonBox.StandardButton.Ok),
            self._buttons.button(QDialogButtonBox.StandardButton.Cancel),
            *((self._update_check,) if self._update_check is not None else ()),
            *((self._start_at_login,) if self._start_at_login is not None else ()),
            *((self._language,) if self._language is not None else ()),
        ):
            target.setMinimumHeight(MIN_TARGET_PX)
            target.setMinimumWidth(MIN_TARGET_PX)
        self._buttons.accepted.connect(self.accept)
        self._buttons.rejected.connect(self.reject)

        self._language_label = QLabel()
        # Selectable, so that the address can be copied.
        self._language_note = WrappedLabel(selectable=True)
        self._language_note.setTextFormat(Qt.TextFormat.PlainText)
        # The note's label takes click focus only, so the keyboard's way to the
        # address is this button (LWSM-1696), as the port window's is.
        self._copy_address: QPushButton | None = None
        if self._language is not None:
            self._copy_address = QPushButton()
            self._copy_address.setMinimumHeight(MIN_TARGET_PX)
            self._copy_address.setMinimumWidth(MIN_TARGET_PX)
            self._copy_address.clicked.connect(
                lambda: QApplication.clipboard().setText(CORRECTIONS_URL)
            )
        if self._language is not None:
            self._language_label.setBuddy(self._language)
        self._roots_label = QLabel()
        self._roots_label.setBuddy(self._roots)
        self._poll_label = QLabel()
        self._poll_label.setBuddy(self._poll)
        self._log_label = QLabel()
        self._log_label.setBuddy(self._log)
        self._markers_label = WrappedLabel()
        self._markers_label.setBuddy(self._markers)

        buttons = QHBoxLayout()
        buttons.addWidget(self._add)
        buttons.addWidget(self._remove)
        buttons.addStretch(1)

        roots_column = QVBoxLayout()
        roots_column.addWidget(self._roots)
        roots_column.addWidget(self._roots_problem)
        roots_column.addLayout(buttons)

        body = QWidget()
        form = QFormLayout(body)
        form.setContentsMargins(0, 0, 0, 0)
        if self._language is not None:
            language_column = QVBoxLayout()
            language_column.addWidget(self._language)
            language_column.addWidget(self._language_note)
            if self._copy_address is not None:
                # Under the note, so large text takes no width from it.
                copy_row = QHBoxLayout()
                copy_row.addWidget(self._copy_address)
                copy_row.addStretch(1)
                language_column.addLayout(copy_row)
            form.addRow(self._language_label, language_column)
        form.addRow(self._roots_label, roots_column)
        form.addRow(self._poll_label, self._poll)
        form.addRow(self._log_label, self._log)
        form.addRow(self._shortcuts)
        if self._update_check is not None:
            form.addRow(self._update_check)
        if self._start_at_login is not None:
            form.addRow(self._start_at_login)
        markers_column = QVBoxLayout()
        markers_column.addWidget(self._markers)
        markers_column.addWidget(self._markers_problem)
        form.addRow(self._markers_label, markers_column)

        self._form = FormScroller(body)
        layout = QVBoxLayout(self)
        layout.addWidget(self._form)
        layout.addWidget(self._buttons)

        # Set here rather than at construction, so `changeEvent` has one place
        # to go on a language change — the rule `_retranslate_menus` follows.
        self._retranslate()
        act_once_on_enter(self)
        open_within_screen(self, self._buttons)
        self._opened_with = self._chosen()

    def _chosen(self) -> tuple[object, ...]:
        """Every setting as it stands in the window."""
        return (
            *self.values(),
            self.single_key_shortcuts(),
            self.error_markers(),
            self.update_check(),
            self.start_at_login(),
            self.language(),
        )

    def reject(self) -> None:
        """Cancel, Escape and the window's own close button all come here."""
        # Here, not above: the question is drawn with `mainwindow`, which this
        # module otherwise does not load.
        from lwsm.themedialog import discards_changes, leaves_without_asking

        if leaves_without_asking(self._opened_with, self._chosen()) or discards_changes(
            self
        ):
            super().reject()

    def _retranslate(self) -> None:
        """Every user-visible string, in one method (`§ O8` clause 1).

        Each label carries an `&` mnemonic and a buddy, so the form is
        keyboard-reachable without a mouse: Alt+S lands in the list, Alt+H and
        Alt+L in the two spinboxes, Alt+E in the error markers.
        """
        self.setWindowTitle(QCoreApplication.translate("SettingsDialog", "Preferences"))
        if self._language is not None:
            self._retranslate_language(self._language)
        self._roots_label.setText(
            QCoreApplication.translate("SettingsDialog", "&Scan these folders:")
        )
        self._poll_label.setText(
            QCoreApplication.translate("SettingsDialog", "Check &how often:")
        )
        self._log_label.setText(
            QCoreApplication.translate("SettingsDialog", "Keep at most this much &log:")
        )
        self._add.setText(QCoreApplication.translate("SettingsDialog", "&Add..."))
        self._remove.setText(QCoreApplication.translate("SettingsDialog", "&Remove"))
        self._shortcuts.setText(
            QCoreApplication.translate(
                "SettingsDialog", "Single-&key shortcuts: / to filter, 1 to 9 to jump"
            )
        )
        if self._update_check is not None:
            self._update_check.setText(
                QCoreApplication.translate(
                    "SettingsDialog", "Check for &updates when the app starts"
                )
            )
        if self._start_at_login is not None:
            self._start_at_login.setText(
                QCoreApplication.translate(
                    "SettingsDialog", "Start &when I log in, waiting in the tray"
                )
            )
        # A suffix rather than a unit baked into the label, so the value and
        # its unit are announced together by a screen reader.
        self._poll.setSuffix(QCoreApplication.translate("SettingsDialog", " ms"))
        self._log.setSuffix(QCoreApplication.translate("SettingsDialog", " MiB"))
        self._roots.setAccessibleName(
            QCoreApplication.translate("SettingsDialog", "Folders to scan for projects")
        )
        self._markers_label.setText(
            QCoreApplication.translate(
                "SettingsDialog", "Lines in the output that count as &errors:"
            )
        )
        self._markers.setAccessibleName(
            QCoreApplication.translate("SettingsDialog", "Error markers")
        )
        self._markers.setAccessibleDescription(
            QCoreApplication.translate(
                "SettingsDialog",
                "One per line. A line of output containing one, exactly as "
                "typed, counts as an error; so does a non-zero exit.",
            )
        )

    def _retranslate_language(self, box: WheelProofComboBox) -> None:
        """Its label and the entries that are not a language's own name."""
        self._language_label.setText(
            QCoreApplication.translate("SettingsDialog", "La&nguage:")
        )
        # No person has checked them, which the user decided to say (LWSM-1552).
        note = QCoreApplication.translate(
            "SettingsDialog",
            "The translations were made by a machine and may have mistakes. "
            "Please report one at %1",
        ).replace("%1", _isolated(CORRECTIONS_URL))
        self._language_note.setText(note)
        if self._copy_address is not None:
            self._copy_address.setText(
                QCoreApplication.translate("SettingsDialog", "Cop&y address")
            )
            # Which address, for someone who hears the button alone.
            self._copy_address.setAccessibleDescription(note)
        # The description: a combo box announces its current entry as its name.
        described = QCoreApplication.translate("SettingsDialog", "Language of the app")
        box.setAccessibleDescription(f"{described}. {note}")
        box.setItemText(
            0, QCoreApplication.translate("SettingsDialog", "Follow system")
        )
        if self._language_missing and self._language_in_use is not None:
            box.setItemText(
                box.count() - 1,
                QCoreApplication.translate(
                    "SettingsDialog", "%1 (not in this version)"
                ).replace("%1", _isolated(own_name(self._language_in_use))),
            )

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.LanguageChange:
            self._retranslate()
        super().changeEvent(event)

    def _pick_directory(self) -> str | None:
        """The real folder chooser, used whenever nothing was injected."""
        chosen = QFileDialog.getExistingDirectory(
            self,
            QCoreApplication.translate("SettingsDialog", "Choose a folder to scan"),
        )
        return chosen or None

    def _add_root(self) -> None:
        chosen = self._choose_directory()
        if not chosen:
            # Cancelled. Not an error, and nothing to report.
            return
        # Compared as text, which is what the list holds and what the file
        # stores. Resolving here would rewrite a path the user typed by hand
        # into one they may not recognise, and `scanner.scan` already resolves
        # for its own containment test.
        existing = {self._roots.item(row).text() for row in range(self._roots.count())}
        # Refused here, with the folder named: accepted, `save_scan_roots`
        # would refuse it after Ok and the whole roots edit would be lost
        # (LWSM-1598).
        problem = scan_root_problem(Path(chosen))
        if problem is not None:
            text = (
                QCoreApplication.translate("SettingsDialog", "%1 was not added: %2.")
                .replace("%1", _isolated(repr(chosen)))
                .replace("%2", _isolated(shown(problem)))
            )
            self._roots_problem.setText(text)
            self._roots_problem.show()
            self._form.make_room_for(self._roots_problem)
            QAccessible.updateAccessibility(
                QAccessibleAnnouncementEvent(self._roots, text)
            )
            return
        self._roots_problem.hide()
        if chosen not in existing:
            self._roots.addItem(chosen)

    def _remove_roots(self) -> None:
        # The row is looked up FRESH on each pass, which is the whole trick:
        # removing a row renumbers every row below it, and asking the item
        # where it is now gets the answer after that renumbering. Collecting
        # the indices up front and then deleting them is the version that
        # removes the wrong entries as soon as two are selected.
        #
        # An earlier draft also sorted bottom-up. A mutation flipping that sort
        # survived the suite, which is what showed the sort was doing nothing:
        # the fresh lookup already closes the hazard it was guarding.
        for item in self._roots.selectedItems():
            self._roots.takeItem(self._roots.row(item))

    def values(self) -> tuple[tuple[Path, ...], int, int]:
        """What the user chose: roots, poll interval in ms, log cap in MiB.

        Read after `exec()` returns `Accepted`. The spinboxes cannot report a
        value outside their range, so there is nothing to validate here — and
        `settings.load` re-checks the range anyway, because the file is
        hand-editable and this dialog is not the only way in.
        """
        roots = tuple(
            Path(self._roots.item(row).text()) for row in range(self._roots.count())
        )
        return roots, self._poll.value(), self._log.value()

    def accept(self) -> None:
        """Close on Ok, unless the markers are ones `settings.load` refuses.

        Saved anyway, they would be thrown out at the next start and the user
        would get the defaults back with no idea why; here the problem is
        shown beside the box, said aloud, and focus goes back into it.
        """
        problem = error_marker_problem(self.error_markers())
        if problem is None:
            self._markers_problem.hide()
            super().accept()
            return
        if problem == "too-many":
            text = QCoreApplication.translate(
                "SettingsDialog",
                "Keep it to %1 lines or fewer.",
                None,
                MAX_ERROR_MARKERS,
            ).replace("%1", _isolated(QLocale().toString(MAX_ERROR_MARKERS)))
        elif problem == "too-long":
            text = QCoreApplication.translate(
                "SettingsDialog",
                "Keep each line to %1 characters or fewer.",
                None,
                MAX_ERROR_MARKER_CHARS,
            ).replace("%1", _isolated(QLocale().toString(MAX_ERROR_MARKER_CHARS)))
        else:
            text = QCoreApplication.translate(
                "SettingsDialog", "A line has a tab or other control character in it."
            )
        self._markers_problem.setText(text)
        self._markers_problem.show()
        self._markers.setFocus(Qt.FocusReason.OtherFocusReason)
        self._form.make_room_for(self._markers, self._markers_problem)
        QAccessible.updateAccessibility(
            QAccessibleAnnouncementEvent(self._markers, text)
        )

    def _markers_problem_clear(self) -> None:
        self._markers_problem.hide()

    def error_markers(self) -> tuple[str, ...]:
        """The markers as typed, trimmed, without blanks or repeats (LWSM-1036), or
        as given where the box was not edited: the file may hold one with spaces."""
        # Not `toPlainText`, which turns a no-break space into a plain one
        # (LWSM-1696).
        text = self._markers.document().toRawText()
        if text == self._markers_shown:
            return self._markers_given
        # The raw text keeps both kinds of line end.
        return clean_error_markers(
            re.split("[\N{LINE SEPARATOR}\N{PARAGRAPH SEPARATOR}]", text)
        )

    def language(self) -> str | None:
        """The language chosen, None to follow the system (LWSM-1554)."""
        if self._language is None:
            return self._language_in_use
        return self._language.currentData() or None

    def single_key_shortcuts(self) -> bool:
        """Whether `/` and the number keys stay on (LWSM-1475).

        Its own accessor rather than a fourth element of `values()`, whose
        callers unpack three.
        """
        return self._shortcuts.isChecked()

    def update_check(self) -> bool | None:
        """The start-up check's switch, or `None` where it was not offered."""
        return None if self._update_check is None else self._update_check.isChecked()

    def start_at_login(self) -> bool | None:
        """The start-at-login switch, or `None` where it was not offered."""
        if self._start_at_login is None:
            return None
        return self._start_at_login.isChecked()


def keyboard_focus_order(dialog: SettingsDialog) -> tuple[Qt.FocusPolicy, ...]:
    """The focus policy of each control, in tab order. Used by the tests.

    An accessor that names the contract rather than one that exposes the
    widgets: what `§ O8` requires is that every control can be reached from the
    keyboard, and that is a statement about focus policies, not about the
    widget tree.

    Ok and Cancel are listed individually rather than as the `QDialogButtonBox`
    holding them. The box is a container and its own focus policy is `NoFocus`,
    so asking it would report the two most important controls in the dialog as
    unreachable — measured, on the first run of the test that uses this.
    """
    return tuple(
        widget.focusPolicy()
        for widget in (
            *((dialog._language,) if dialog._language is not None else ()),
            *((dialog._copy_address,) if dialog._copy_address is not None else ()),
            dialog._roots,
            dialog._add,
            dialog._remove,
            dialog._poll,
            dialog._log,
            dialog._shortcuts,
            *((dialog._update_check,) if dialog._update_check is not None else ()),
            *((dialog._start_at_login,) if dialog._start_at_login is not None else ()),
            dialog._markers,
            dialog._buttons.button(QDialogButtonBox.StandardButton.Ok),
            dialog._buttons.button(QDialogButtonBox.StandardButton.Cancel),
        )
    )
