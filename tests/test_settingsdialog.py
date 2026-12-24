"""LWSM-1018 — the Preferences dialog.

The dialog owns no I/O: it is handed values and returns values, and `__main__`
reads and writes the two files. So every test here is about what the widgets
do, and the round-trip through disk is `test_main.py`'s.

**`choose_directory` is injected in every test.** A real
`QFileDialog.getExistingDirectory()` blocks the event loop with nothing to
click it, which is a hang rather than a failure — the same reason
`MainWindow._confirm` is injected.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QGuiApplication, QKeyEvent
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QPushButton

import lwsm
from core_translator import in_capitals
from lwsm.mainwindow import MIN_TARGET_PX
from lwsm.settings import (
    DEFAULT_ERROR_MARKERS,
    MAX_LOG_MAX_MIB,
    MAX_POLL_INTERVAL_MS,
    MIN_LOG_MAX_MIB,
    MIN_POLL_INTERVAL_MS,
)
from lwsm.settingsdialog import SettingsDialog, keyboard_focus_order
from lwsm.themedialog import QuestionDialog

pytestmark = pytest.mark.gui


@pytest.fixture(autouse=True)
def _leaving_never_waits_for_an_answer(monkeypatch) -> None:
    """pytest-qt closes each window it was given, and one with changes in it
    would then ask, with nobody to answer."""
    monkeypatch.setattr(
        QuestionDialog, "exec", lambda self: QuestionDialog.DialogCode.Accepted
    )


def build(
    qtbot,
    roots=(),
    poll=1000,
    log=5,
    chooser=None,
    shortcuts=True,
    markers=None,
    update_check=None,
    language=None,
    languages=("en",),
    start_at_login=None,
) -> SettingsDialog:
    dialog = SettingsDialog(
        roots=[Path(root) for root in roots],
        poll_interval_ms=poll,
        log_max_mib=log,
        single_key_shortcuts=shortcuts,
        error_markers=markers if markers is not None else DEFAULT_ERROR_MARKERS,
        update_check=update_check,
        start_at_login=start_at_login,
        language=language,
        languages=languages,
        choose_directory=chooser if chooser is not None else (lambda: None),
    )
    qtbot.addWidget(dialog)
    return dialog


@pytest.mark.parametrize("base_point_size", [None, 6.0])
def test_every_control_in_the_dialog_clears_the_target_floor(
    qtbot, base_point_size
) -> None:
    """`design-accessibility.md` puts a 24x24 floor under every clickable
    target, and only Add and Remove had one — the two spinboxes and the Ok and
    Cancel buttons had none (LWSM-1206).

    Parametrised over the system font for LWSM-1032's reason, which is the
    same defect one dialog along: a control's height comes from the style,
    which derives it from the font, so this machine's default cleared the
    floor by a single pixel while the CI runner's smaller default did not.
    The ambient case cannot see that; 6 pt fails on any build with no explicit
    floor, whatever machine it runs on.

    The application font is restored by conftest's autouse
    `_restore_application_appearance`, so nothing here has to undo it.

    Ok and Cancel are asked individually and never through the
    `QDialogButtonBox` holding them. Its own geometry is the container's, and
    `keyboard_focus_order` already records the sibling trap: the box's own
    focusPolicy is NoFocus while the buttons inside it are focusable.
    """
    from PySide6.QtWidgets import QApplication, QDialogButtonBox

    if base_point_size is not None:
        app = QApplication.instance()
        assert app is not None
        font = app.font()
        font.setPointSizeF(base_point_size)
        app.setFont(font)

    dialog = build(
        qtbot,
        roots=("/srv/one",),
        languages=("en", "de"),
        update_check=True,
        start_at_login=False,
    )
    with qtbot.waitExposed(dialog):
        dialog.show()

    targets = {
        "language": dialog._language,
        "Copy address": dialog._copy_address,
        "update check": dialog._update_check,
        "start at login": dialog._start_at_login,
        "Add": dialog._add,
        "Remove": dialog._remove,
        "poll interval": dialog._poll,
        "log cap": dialog._log,
        "single-key shortcuts": dialog._shortcuts,
        "error markers": dialog._markers,
        "Ok": dialog._buttons.button(QDialogButtonBox.StandardButton.Ok),
        "Cancel": dialog._buttons.button(QDialogButtonBox.StandardButton.Cancel),
    }

    too_small = {
        name: (widget.width(), widget.height())
        for name, widget in targets.items()
        if widget.width() < MIN_TARGET_PX or widget.height() < MIN_TARGET_PX
    }

    assert not too_small, f"below {MIN_TARGET_PX}x{MIN_TARGET_PX}: {too_small}"


def test_what_goes_in_comes_back_out_untouched(qtbot, tmp_path: Path) -> None:
    """The dialog is a form, and a form that edits nothing changes nothing.

    Dies on any normalisation in `values()` — resolving the paths, sorting
    them, or de-duplicating a list the user already had.
    """
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    # A repeated folder and a linked one, for the two other breaks.
    roots = (
        "/srv/one",
        "/home/me/projects",
        "/srv/one/nested",
        str(link),
        "/srv/one",
    )

    dialog = build(qtbot, roots=roots, poll=2500, log=64)

    assert dialog.values() == (tuple(Path(r) for r in roots), 2500, 64)


@pytest.mark.parametrize("shortcuts", [True, False], ids=str)
def test_the_shortcuts_switch_comes_back_as_it_went_in_and_as_toggled(
    qtbot, shortcuts: bool
) -> None:
    """LWSM-1475. Both starting values, so a box hardwired either way fails
    one; then a Space press, the keyboard's way to flip it."""
    from PySide6.QtCore import Qt

    dialog = build(qtbot, shortcuts=shortcuts)
    assert dialog.single_key_shortcuts() is shortcuts

    qtbot.keyClick(dialog._shortcuts, Qt.Key.Key_Space)

    assert dialog.single_key_shortcuts() is (not shortcuts)
    assert "&" in dialog._shortcuts.text(), "the keyboard needs a mnemonic"


def test_the_error_markers_come_back_one_per_line_trimmed(qtbot) -> None:
    """LWSM-1036. In as the stored tuple, out as what the user left typed,
    without the blank lines and stray spaces an editor makes easy."""
    dialog = build(qtbot, markers=("ERROR", "panic:"))
    assert dialog._markers.toPlainText() == "ERROR\npanic:"
    assert dialog.error_markers() == ("ERROR", "panic:")

    dialog._markers.setPlainText("ERROR\n\n  npm ERR!  \nERROR\n")

    assert dialog.error_markers() == ("ERROR", "npm ERR!")


def test_tab_leaves_the_error_markers_box_instead_of_typing_a_tab(qtbot) -> None:
    """A text box that eats Tab is a keyboard trap (`§ O8` clause 2)."""
    from PySide6.QtCore import Qt

    dialog = build(qtbot)
    with qtbot.waitExposed(dialog):
        dialog.show()
    with qtbot.waitActive(dialog):
        dialog.activateWindow()
    dialog._markers.setFocus()

    qtbot.keyClick(dialog._markers, Qt.Key.Key_Tab)

    assert "\t" not in dialog._markers.toPlainText()
    assert not dialog._markers.hasFocus()
    assert "&" in dialog._markers_label.text(), "the keyboard needs a mnemonic"
    assert dialog._markers_label.buddy() is dialog._markers


def test_markers_the_settings_file_would_refuse_keep_the_dialog_open(qtbot) -> None:
    """Saving a list `settings.load` refuses would lose it at the next start,
    so Ok says what is wrong and stays, rather than accepting it."""
    from lwsm.settings import MAX_ERROR_MARKER_CHARS

    dialog = build(qtbot)
    with qtbot.waitExposed(dialog):
        dialog.show()
    dialog._markers.setPlainText("x" * (MAX_ERROR_MARKER_CHARS + 1))

    dialog.accept()

    assert dialog.result() != SettingsDialog.DialogCode.Accepted
    assert dialog.isVisible()
    assert str(MAX_ERROR_MARKER_CHARS) in dialog._markers_problem.text()
    assert dialog._markers_problem.isVisible()

    dialog._markers.setPlainText("ERROR")
    dialog.accept()
    assert dialog.result() == SettingsDialog.DialogCode.Accepted


def test_the_markers_box_keeps_its_line_floor(qtbot) -> None:
    """LWSM-1572: the 24 px target floor replaced the five-line floor, so the
    box could shrink to about one line. Both floors hold."""
    from lwsm.settingsdialog import MARKER_LINES

    dialog = build(qtbot)

    assert (
        dialog._markers.minimumHeight()
        >= MARKER_LINES * dialog._markers.fontMetrics().lineSpacing()
    )
    assert dialog._markers.minimumHeight() >= MIN_TARGET_PX


def test_fixing_the_markers_clears_the_old_complaint(qtbot) -> None:
    """LWSM-1572: the complaint hid only when Ok succeeded, so it stayed on
    screen, beside text that no longer earned it, until Ok was pressed again."""
    from lwsm.settings import MAX_ERROR_MARKER_CHARS

    dialog = build(qtbot)
    with qtbot.waitExposed(dialog):
        dialog.show()
    dialog._markers.setPlainText("x" * (MAX_ERROR_MARKER_CHARS + 1))
    dialog.accept()
    assert dialog._markers_problem.isVisible()

    dialog._markers.setPlainText("ERROR")

    assert not dialog._markers_problem.isVisible()


def test_the_marker_limits_are_written_in_the_locale_s_digits(qtbot) -> None:
    """LWSM-1531 point 2. `.replace("%1", str(limit))` wrote ASCII digits where
    the window's numbers use the locale's (L09-L1). Under an Arabic locale the
    limits must read as that locale writes them."""
    from PySide6.QtCore import QLocale

    from lwsm.settings import MAX_ERROR_MARKER_CHARS, MAX_ERROR_MARKERS

    previous = QLocale()
    QLocale.setDefault(QLocale("ar_EG"))
    try:
        dialog = build(qtbot)
        dialog._markers.setPlainText("\n".join(f"m{i}" for i in range(80)))
        dialog.accept()
        many = dialog._markers_problem.text()
        dialog._markers.setPlainText("x" * (MAX_ERROR_MARKER_CHARS + 1))
        dialog.accept()
        long = dialog._markers_problem.text()
        want_many = QLocale().toString(MAX_ERROR_MARKERS)
        want_long = QLocale().toString(MAX_ERROR_MARKER_CHARS)
    finally:
        QLocale.setDefault(previous)

    assert want_many != str(MAX_ERROR_MARKERS), "the locale does not change digits"
    assert want_many in many and str(MAX_ERROR_MARKERS) not in many, many
    assert want_long in long and str(MAX_ERROR_MARKER_CHARS) not in long, long


def test_the_order_of_the_roots_is_the_order_they_are_scanned_in(qtbot) -> None:
    """`default_scan_roots` keeps file order because it is the walk order.

    So the dialog must not sort. Dies on a `sorted()` anywhere in `values()`
    or in the constructor's fill loop.
    """
    dialog = build(qtbot, roots=("/z-last", "/a-first"))

    assert dialog.values()[0] == (Path("/z-last"), Path("/a-first"))


def test_choosing_a_folder_adds_it(qtbot) -> None:
    dialog = build(qtbot, roots=("/srv/one",), chooser=lambda: "/srv/two")

    dialog._add_root()

    assert dialog.values()[0] == (Path("/srv/one"), Path("/srv/two"))


def test_cancelling_the_folder_chooser_adds_nothing(qtbot) -> None:
    """A cancelled chooser returns None, and that is not an error.

    Dies on dropping the `if not chosen: return` guard, which would add an
    empty string and, through `Path("")`, a root reading as the current
    directory.
    """
    dialog = build(qtbot, roots=("/srv/one",), chooser=lambda: None)

    dialog._add_root()

    assert dialog.values()[0] == (Path("/srv/one"),)


def test_choosing_a_folder_already_in_the_list_does_not_duplicate_it(qtbot) -> None:
    """Two identical roots would make the scanner walk the same tree twice."""
    dialog = build(qtbot, roots=("/srv/one",), chooser=lambda: "/srv/one")

    dialog._add_root()

    assert dialog.values()[0] == (Path("/srv/one"),)


def test_removing_two_selected_rows_removes_those_two(qtbot) -> None:
    """The one that needs more than one row selected, deliberately.

    Removing a row renumbers every row below it, so a top-down loop deletes the
    wrong entries the moment two are selected — and with a single selection it
    is indistinguishable from the correct version. This is CLAUDE.md's
    one-row-fixture trap: a fixture that cannot express the hazard cannot catch
    it.

    Dies on dropping `reverse=True` from `_remove_roots`.
    """
    dialog = build(qtbot, roots=("/a", "/b", "/c", "/d"))
    for row in (0, 2):
        dialog._roots.item(row).setSelected(True)

    dialog._remove_roots()

    assert dialog.values()[0] == (Path("/b"), Path("/d"))


def test_removing_nothing_selected_removes_nothing(qtbot) -> None:
    dialog = build(qtbot, roots=("/a", "/b"))

    dialog._remove_roots()

    assert dialog.values()[0] == (Path("/a"), Path("/b"))


def test_an_empty_list_is_a_legitimate_answer(qtbot) -> None:
    """No roots means "scan the default", which `default_scan_roots` handles.

    So there is no validation forbidding it, and this test says that is on
    purpose rather than an omission.
    """
    dialog = build(qtbot, roots=("/a",))
    dialog._roots.item(0).setSelected(True)

    dialog._remove_roots()

    assert dialog.values()[0] == ()


@pytest.mark.parametrize(
    ("attribute", "low", "high"),
    [
        ("_poll", MIN_POLL_INTERVAL_MS, MAX_POLL_INTERVAL_MS),
        ("_log", MIN_LOG_MAX_MIB, MAX_LOG_MAX_MIB),
    ],
)
def test_a_spinbox_cannot_offer_a_value_the_loader_would_refuse(
    qtbot, attribute: str, low: int, high: int
) -> None:
    """The dialog's range is `settings.py`'s range, and one fixture per box.

    A value the file's loader would refuse must not be reachable through the
    UI, or the user sets something, sees it accepted, and finds it gone on the
    next launch. Both boxes are covered because the code branches on a closed
    set of two and one wired to the wrong constant would otherwise pass.

    Dies on any change to either `setRange` call.
    """
    # The dialog is held in a name, not inlined into the `getattr`: dropping
    # the last Python reference lets PySide delete the C++ object, and the
    # spinbox then raises RuntimeError rather than failing an assertion.
    dialog = build(qtbot)
    box = getattr(dialog, attribute)

    box.setValue(low - 1)
    assert box.value() == low
    box.setValue(high + 1)
    assert box.value() == high


def test_every_control_can_be_reached_from_the_keyboard(qtbot) -> None:
    """`§ O8` clause 2 — the form is operable with no mouse.

    Asserted through `keyboard_focus_order`, which names the contract, rather
    than by reaching into the widget tree.
    """
    from PySide6.QtCore import Qt

    tab = Qt.FocusPolicy.TabFocus.value
    for languages in (("en",), ("en", "de")):
        dialog = build(
            qtbot, languages=languages, update_check=True, start_at_login=False
        )
        for policy in keyboard_focus_order(dialog):
            # Click focus alone is not NoFocus either, and Tab passes it by.
            assert policy.value & tab, policy


def test_every_label_carries_a_mnemonic(qtbot) -> None:
    """A buddy label with no `&` is a label the keyboard cannot jump to."""
    dialog = build(qtbot, languages=("en", "de"))

    for label, control in (
        (dialog._language_label, dialog._language),
        (dialog._roots_label, dialog._roots),
        (dialog._poll_label, dialog._poll),
        (dialog._log_label, dialog._log),
    ):
        assert "&" in label.text(), f"{label.text()!r} has no mnemonic"
        assert label.buddy() is control, f"{label.text()!r} has the wrong buddy"


def test_a_language_change_retranslates_the_form(qtbot) -> None:
    """One method answers LanguageChange, the rule `_retranslate_menus` sets.

    Sent by hand: `installTranslator` only broadcasts once the event loop is
    running, and even then Qt was measured not to deliver it to a window in
    this shape (CLAUDE.md). So this proves the handler is wired and does NOT
    prove a real translator reaches it.
    """
    from PySide6.QtCore import QEvent

    dialog = build(qtbot)
    dialog._roots_label.setText("stale")

    dialog.changeEvent(QEvent(QEvent.Type.LanguageChange))

    assert dialog._roots_label.text() != "stale"


def _roots_reporting_focus(dialog: SettingsDialog) -> list[str]:
    """The folders whose accessible state says FOCUSED."""
    from PySide6.QtGui import QAccessible

    roots = QAccessible.queryAccessibleInterface(dialog._roots)
    focused = []
    for i in range(roots.childCount()):
        item = roots.child(i)
        if item.state().focused:
            focused.append(item.text(QAccessible.Text.Name))
    return focused


def test_a_folder_reports_focused_only_while_the_list_has_focus(qtbot) -> None:
    """LWSM-1505. Qt marks a list's CURRENT item focused whether or not the
    list has focus, so with the poll box focused the bus still said "/srv/a"
    had the focus (measured on a private AT-SPI bus, 2026-11-05) — the same
    cause as LWSM-1504's browser picker. Coming back must land on the folder
    the user left, not the first one, with the selection untouched; and when
    the folders removed include the last one, on the new last folder."""
    from PySide6.QtCore import Qt

    dialog = build(qtbot, roots=("/srv/a", "/srv/b", "/srv/c", "/srv/d"))
    dialog.show()
    dialog.activateWindow()
    qtbot.waitUntil(lambda: dialog.isActiveWindow())
    roots = dialog._roots

    roots.setFocus(Qt.FocusReason.TabFocusReason)
    roots.setCurrentRow(3)
    roots.item(2).setSelected(True)
    assert roots.hasFocus()
    assert _roots_reporting_focus(dialog) == ["/srv/d"]

    dialog._poll.setFocus(Qt.FocusReason.TabFocusReason)
    assert not roots.hasFocus()
    assert _roots_reporting_focus(dialog) == []

    roots.setFocus(Qt.FocusReason.BacktabFocusReason)
    assert roots.currentRow() == 3, "coming back lost the folder the user left"
    assert _roots_reporting_focus(dialog) == ["/srv/d"]
    # Remove acts on the selection, so coming back must not change it.
    assert sorted(item.text() for item in roots.selectedItems()) == [
        "/srv/c",
        "/srv/d",
    ]

    # Read from the view, not the accessible children: with no screen reader
    # attached, Qt's cached cells still name the removed rows (measured).
    # Qt's own fallback is the FIRST folder, which is what this tells apart.
    dialog._remove.setFocus(Qt.FocusReason.TabFocusReason)
    dialog._remove_roots()
    roots.setFocus(Qt.FocusReason.BacktabFocusReason)
    assert roots.currentItem() is not None, "nowhere for the keyboard to start"
    assert roots.currentItem().text() == "/srv/b", "not the new last folder"


# --- LWSM-1548: the update check's switch, an AppImage's only ---------------


def test_a_checkout_is_not_offered_the_update_switch(qtbot) -> None:
    dialog = build(qtbot)
    assert dialog.update_check() is None
    assert dialog._update_check is None


@pytest.mark.parametrize("checked", [True, False])
def test_the_update_switch_comes_back_as_it_went_in_and_as_toggled(
    qtbot, checked: bool
) -> None:
    from PySide6.QtCore import Qt

    dialog = build(qtbot, update_check=checked)
    assert dialog.update_check() is checked

    assert dialog._update_check is not None
    qtbot.keyClick(dialog._update_check, Qt.Key.Key_Space)

    assert dialog.update_check() is (not checked)
    assert "&" in dialog._update_check.text(), "the keyboard needs a mnemonic"
    assert (
        len(keyboard_focus_order(dialog)) == len(keyboard_focus_order(build(qtbot))) + 1
    )


def test_the_login_switch_is_not_offered_without_a_launcher(qtbot) -> None:
    """LWSM-1585: a checkout has no launcher a login entry could name."""
    dialog = build(qtbot)
    assert dialog.start_at_login() is None
    assert dialog._start_at_login is None


@pytest.mark.parametrize("checked", [True, False])
def test_the_login_switch_comes_back_as_it_went_in_and_as_toggled(
    qtbot, checked: bool
) -> None:
    from PySide6.QtCore import Qt

    dialog = SettingsDialog(
        roots=[], poll_interval_ms=1000, log_max_mib=5, start_at_login=checked
    )
    qtbot.addWidget(dialog)
    assert dialog.start_at_login() is checked

    assert dialog._start_at_login is not None
    qtbot.keyClick(dialog._start_at_login, Qt.Key.Key_Space)

    assert dialog.start_at_login() is (not checked)
    assert "&" in dialog._start_at_login.text(), "the keyboard needs a mnemonic"
    assert dialog._start_at_login.minimumHeight() >= MIN_TARGET_PX
    assert (
        len(keyboard_focus_order(dialog)) == len(keyboard_focus_order(build(qtbot))) + 1
    )


def test_a_folder_the_scan_roots_file_cannot_store_is_refused_when_added(
    qtbot,
) -> None:
    """LWSM-1598 (review 16.1): accepted here, `save_scan_roots` refused it and
    the whole roots edit was lost after Ok. Refused at the chooser instead, with
    the folder named, so the rest of the edit survives."""
    folders = iter(["/srv/ok", "/srv/bad ", "/srv/two"])
    dialog = build(qtbot, roots=("/srv/one",), chooser=lambda: next(folders))
    dialog.show()

    dialog._add_root()
    assert not dialog._roots_problem.isVisible()

    dialog._add_root()
    assert dialog.values()[0] == (Path("/srv/one"), Path("/srv/ok"))
    assert dialog._roots_problem.isVisible()
    assert "/srv/bad " in dialog._roots_problem.text()

    dialog._add_root()
    assert not dialog._roots_problem.isVisible()
    assert dialog.values()[0][-1] == Path("/srv/two")


def test_the_wheel_changes_no_number(qtbot, turn_wheel) -> None:
    """LWSM-1637: a wheel turned with the pointer over a box, focused or not."""
    dialog = build(qtbot, poll=1000, log=5)
    dialog.show()

    for box in (dialog._poll, dialog._log):
        turn_wheel(box)
        box.setFocus()
        turn_wheel(box)

    assert dialog.values()[1:] == (1000, 5)


def test_leaving_asks_once_more_than_one_setting_changed(qtbot, monkeypatch) -> None:
    """LWSM-1637: Escape threw away every change with no way back."""
    asked: list[QuestionDialog] = []

    def keep(question: QuestionDialog) -> int:
        asked.append(question)
        return QuestionDialog.DialogCode.Rejected

    monkeypatch.setattr(QuestionDialog, "exec", keep)
    dialog = SettingsDialog(roots=[], poll_interval_ms=1000, log_max_mib=5)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog._log.setValue(6)
    dialog._poll.setValue(2000)

    dialog.reject()
    assert len(asked) == 1
    assert dialog.isVisible()

    dialog._poll.setValue(1000)
    dialog.reject()
    assert len(asked) == 1
    assert not dialog.isVisible()


_ENDED_BY_THE_SESSION = """
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QWidget
from lwsm import controls, themedialog
from lwsm.settingsdialog import SettingsDialog

app = controls.Application(["lwsm"])
app.setQuitOnLastWindowClosed(False)
asked = []
themedialog.QuestionDialog.exec = lambda question: asked.append(question) or 0
window = QWidget()
window.show()
dialog = SettingsDialog(roots=[], poll_interval_ms=1000, log_max_mib=5, parent=window)
dialog._log.setValue(6)
dialog._poll.setValue(2000)

def end():
    dialog.reject()
    print("escape", len(asked), dialog.isVisible())
    app.quit()

QTimer.singleShot(0, dialog.exec)
QTimer.singleShot(50, end)
QTimer.singleShot(10000, lambda: app.exit(3))
code = app.exec()
print("end", len(asked), code, app.ending)
"""


@pytest.mark.integration
def test_the_end_of_the_session_asks_nothing() -> None:
    """The app ends whatever is answered, and the question held up the logout. In
    a process of its own: the suite's application is not this one."""
    ran = subprocess.run(
        [sys.executable, "-c", _ENDED_BY_THE_SESSION],
        env={
            **os.environ,
            "QT_QPA_PLATFORM": "offscreen",
            # The copy of `lwsm` under test, not whichever one is installed.
            "PYTHONPATH": str(Path(lwsm.__file__).resolve().parents[1]),
        },
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert ran.stdout.splitlines() == ["escape 1 True", "end 1 0 False"], ran.stderr


@pytest.mark.parametrize("which", ["folders", "markers"])
def test_leaving_always_asks_where_a_list_changed(qtbot, monkeypatch, which) -> None:
    """A list counts as one setting, and its several edits went unasked."""
    asked: list[QuestionDialog] = []

    def keep(question: QuestionDialog) -> int:
        asked.append(question)
        return QuestionDialog.DialogCode.Rejected

    monkeypatch.setattr(QuestionDialog, "exec", keep)
    dialog = build(qtbot, roots=[Path("/srv/one"), Path("/srv/two")])
    dialog.show()
    if which == "folders":
        dialog._roots.clear()
    else:
        dialog._markers.setPlainText("one\ntwo")

    dialog.reject()

    assert len(asked) == 1
    assert dialog.isVisible()


def _hold_enter(where) -> None:
    for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
        QApplication.sendEvent(
            where,
            QKeyEvent(
                QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier, "\r", True
            ),
        )


def test_a_held_enter_acts_once_in_preferences(qtbot) -> None:
    """Held on a button that opened something, it went on to press OK."""
    chosen: list[None] = []
    dialog = build(qtbot, roots=[Path("/srv/one")], chooser=lambda: chosen.append(None))
    with qtbot.waitExposed(dialog):
        dialog.show()
    dialog._roots.setCurrentRow(0)
    ok = dialog._buttons.button(QDialogButtonBox.StandardButton.Ok)
    qtbot.keyClick(dialog._add, Qt.Key.Key_Return)
    assert len(chosen) == 1, "a first press of Enter did nothing"

    for where in (dialog._add, dialog._remove, dialog._poll, ok, dialog):
        _hold_enter(where)

    assert len(chosen) == 1
    assert dialog._roots.count() == 1
    assert dialog.isVisible()


def test_a_held_enter_still_types_lines_in_the_markers(qtbot) -> None:
    """There it is typing, as any held key is."""
    dialog = build(qtbot)
    before = dialog._markers.blockCount()

    _hold_enter(dialog._markers)

    assert dialog._markers.blockCount() == before + 2


# --- LWSM-1478: what the window shows is translated -------------------------


def test_why_a_folder_was_not_added_is_translated(qtbot) -> None:
    dialog = build(qtbot, chooser=lambda: "/srv/bad ")

    with in_capitals():
        dialog._add_root()

    assert dialog._roots_problem.text() == (
        "'/srv/bad ' was not added: A SCAN ROOT CANNOT START OR END WITH "
        "WHITESPACE, OR CONTAIN A LINE BREAK."
    )


# --- LWSM-1554: the language --------------------------------------------------


def _languages_shown(dialog: SettingsDialog) -> list[str]:
    box = dialog._language
    return [] if box is None else [box.itemText(i) for i in range(box.count())]


def test_no_language_is_offered_while_there_is_only_english(qtbot) -> None:
    """And the stored one comes back, so OK does not lose it."""
    dialog = build(qtbot, language="de", languages=("en",))

    assert dialog._language is None
    assert not dialog._language_label.isVisibleTo(dialog)
    assert dialog.language() == "de"


def test_the_languages_are_named_in_themselves_after_the_system_s(qtbot) -> None:
    dialog = build(qtbot, languages=("en", "de", "pt_BR"))

    assert _languages_shown(dialog) == [
        "Follow system",
        "English",
        "Deutsch",
        "português (Brasil)",
    ]
    assert dialog.language() is None


@pytest.mark.parametrize("stored", [None, "en", "de", "fr"])
def test_the_language_comes_back_as_it_went_in(qtbot, stored) -> None:
    """`fr` is not in this build: another build wrote it, and OK must not
    replace it."""
    dialog = build(qtbot, language=stored, languages=("en", "de"))

    assert dialog.language() == stored
    if stored == "fr":
        assert _languages_shown(dialog)[-1] == "français (not in this version)"


def test_the_language_is_chosen_by_keyboard(qtbot) -> None:
    dialog = build(qtbot, languages=("en", "de"))
    with qtbot.waitExposed(dialog):
        dialog.show()

    qtbot.keyClick(dialog, Qt.Key.Key_N, Qt.KeyboardModifier.AltModifier)
    assert dialog._language is not None
    assert dialog._language.hasFocus()
    qtbot.keyClick(dialog._language, Qt.Key.Key_Down)
    qtbot.keyClick(dialog._language, Qt.Key.Key_Down)

    assert dialog.language() == "de"


def test_the_translations_are_said_to_be_a_machine_s(qtbot) -> None:
    """Under the language box, with where to report a mistake (LWSM-1552)."""
    from lwsm.settingsdialog import CORRECTIONS_URL

    dialog = build(qtbot, languages=("en", "de"))
    note = dialog._language_note

    assert note.isVisibleTo(dialog)
    assert "made by a machine" in note.text()
    assert CORRECTIONS_URL in note.text()
    assert dialog._language is not None
    assert "made by a machine" in dialog._language.accessibleDescription()


def test_nothing_is_said_of_translations_while_there_are_none(qtbot) -> None:
    dialog = build(qtbot, languages=("en",))

    assert not dialog._language_note.isVisibleTo(dialog)


def test_a_screen_reader_is_told_what_the_language_box_is(qtbot) -> None:
    from PySide6.QtGui import QAccessible

    dialog = build(qtbot, languages=("en", "de"))
    assert dialog._language is not None
    told = QAccessible.queryAccessibleInterface(dialog._language)

    # On Linux a combo box's name is its current entry, and its label is a relation.
    assert told.text(QAccessible.Text.Name) == "Follow system"
    assert [
        label.text(QAccessible.Text.Name)
        for label, _ in told.relations(QAccessible.RelationFlag.Label)
    ] == ["Language:"]
    assert told.text(QAccessible.Text.Description).startswith("Language of the app. ")


def test_leaving_counts_a_changed_language_as_a_change(qtbot) -> None:
    dialog = build(qtbot, languages=("en", "de"))
    before = dialog._chosen()
    assert dialog._language is not None

    dialog._language.setCurrentIndex(2)

    assert [a != b for a, b in zip(before, dialog._chosen(), strict=True)].count(
        True
    ) == 1


# A no-break space, as French puts before a colon.
_KEPT = "Erreur\N{NO-BREAK SPACE}:"


def test_an_untouched_marker_comes_back_exactly(qtbot) -> None:
    """LWSM-1696. Ok gave back a plain space, so the lines stopped being marked.

    Dies on reading the box with `toPlainText`."""
    given = (_KEPT, "two\N{LINE SEPARATOR}parts", " spaced ")

    assert build(qtbot, markers=given).error_markers() == given


def test_a_no_break_space_survives_an_edit(qtbot) -> None:
    """Kept in the line it was in, and typed into a new one. A soft line break
    still ends a line."""
    dialog = build(qtbot, markers=(_KEPT,))
    cursor = dialog._markers.textCursor()
    cursor.movePosition(cursor.MoveOperation.End)

    cursor.insertText("\nfail\N{NO-BREAK SPACE}here\N{LINE SEPARATOR}last")

    assert dialog.error_markers() == (_KEPT, "fail\N{NO-BREAK SPACE}here", "last")


def test_the_address_for_a_translation_mistake_is_copied_by_keyboard(qtbot) -> None:
    """LWSM-1696. The note's label takes click focus only, so Tab passed it.

    Dies on a note with no button, and on one outside the tab order."""
    from lwsm.settingsdialog import CORRECTIONS_URL

    if QGuiApplication.platformName() != "offscreen":
        pytest.skip("it would overwrite the real clipboard")
    dialog = build(qtbot, languages=("en", "de"))
    with qtbot.waitExposed(dialog):
        dialog.show()
    assert dialog._language is not None
    dialog._language.setFocus()
    QApplication.clipboard().clear()

    qtbot.keyClick(dialog._language, Qt.Key.Key_Tab)
    button = QApplication.focusWidget()
    assert isinstance(button, QPushButton)
    assert button.text() == "Cop&y address"
    qtbot.keyClick(button, Qt.Key.Key_Space)

    assert QApplication.clipboard().text() == CORRECTIONS_URL
    qtbot.keyClick(button, Qt.Key.Key_Tab)
    assert QApplication.focusWidget() is dialog._roots


def test_there_is_no_address_to_copy_while_there_are_no_translations(qtbot) -> None:
    dialog = build(qtbot, languages=("en",))

    assert not [
        button
        for button in dialog.findChildren(QPushButton)
        if button.text() == "Cop&y address"
    ]
