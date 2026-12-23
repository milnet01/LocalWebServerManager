"""LWSM-1029 INV-13 — the Custom actions window, and what its form accepts.

Contract: `docs/specs/LWSM-1029-custom-actions.md` § 4.8. Headless under
`QT_QPA_PLATFORM=offscreen`; no test here calls `exec()`, which would block.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QAccessible, QKeyEvent
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QFileDialog,
    QLabel,
    QWidget,
)

from core_translator import in_capitals, marked
from lwsm import actionsdialog
from lwsm.actions import MAX_ACTIONS, Broken, OpenFile, OpenUrl, RunCommand, parse
from lwsm.actionsdialog import ActionForm, ActionsDialog
from lwsm.mainwindow import MIN_TARGET_PX
from lwsm.message import Message
from lwsm.themedialog import QuestionDialog

pytestmark = pytest.mark.gui

PROJECT = Path("/srv/a")


@pytest.fixture(autouse=True)
def _leaving_never_waits_for_an_answer(monkeypatch) -> None:
    """pytest-qt closes each window it was given, and one with changes in it
    would then ask, with nobody to answer."""
    monkeypatch.setattr(
        QuestionDialog, "exec", lambda self: QuestionDialog.DialogCode.Accepted
    )


def _walk(start: QWidget) -> list[QWidget]:
    """Every widget Tab reaches from `start`, in order, once round."""
    seen: list[QWidget] = []
    widget = start.nextInFocusChain()
    while widget is not start and widget not in seen:
        seen.append(widget)
        widget = widget.nextInFocusChain()
    return seen


def _controls(dialog: QWidget, kinds: tuple[type, ...]) -> list[QWidget]:
    return [w for w in dialog.findChildren(QWidget) if isinstance(w, kinds)]


def _interactive(dialog: QWidget) -> list[QWidget]:
    from PySide6.QtWidgets import (
        QAbstractButton,
        QComboBox,
        QLineEdit,
        QListWidget,
    )

    return _controls(dialog, (QAbstractButton, QComboBox, QLineEdit, QListWidget))


@pytest.mark.parametrize("which", ["window", "form"])
def test_every_control_is_reachable_by_tab_and_named(qtbot, which: str) -> None:
    """INV-13 of LWSM-1029."""
    if which == "window":
        dialog: QWidget = ActionsDialog(PROJECT, "a", (OpenFile("Notes", "n.md"),))
    else:
        dialog = ActionForm(PROJECT, None)
    qtbot.addWidget(dialog)
    reached = _walk(dialog)

    for control in _interactive(dialog):
        if control.parent() is not None and control.parent().inherits("QComboBox"):
            continue  # a combo box's own popup parts
        assert control.focusPolicy() & Qt.FocusPolicy.TabFocus, control
        assert control in reached, f"Tab never reaches {control.accessibleName()!r}"
        assert control.accessibleName(), f"{type(control).__name__} has no name"


def test_the_list_says_what_each_entry_does(qtbot) -> None:
    """§ 4.8: the window lists what each runs, since the menu has no hover text."""
    dialog = ActionsDialog(
        PROJECT,
        "a",
        (
            OpenFile("Notes", "prompts.md"),
            RunCommand("Refresh", ("python3", "refresh.py", "a b")),
            Broken("[]", "not a JSON object"),
        ),
    )
    qtbot.addWidget(dialog)

    texts = [dialog._list.item(row).text() for row in range(dialog._list.count())]

    assert texts == [
        "Notes — Opens prompts.md",
        "Refresh — Runs: python3 refresh.py 'a b'",
        "Not usable: not a JSON object",
    ]


def test_moving_and_removing_keep_broken_entries(qtbot) -> None:
    """INV-2 through the window: a broken entry moves and stays unless removed."""
    broken = Broken("[]", "not a JSON object")
    notes = OpenFile("Notes", "n.md", stored='{"x":1}')
    dialog = ActionsDialog(PROJECT, "a", (broken, notes))
    qtbot.addWidget(dialog)

    dialog._list.setCurrentRow(0)
    assert not dialog.edit_button.isEnabled(), "a broken entry offered Edit"
    dialog.move_selected(1)
    assert dialog.edited_entries() == (notes, broken)
    dialog.remove_selected()
    assert dialog.edited_entries() == (notes,)


def test_add_is_refused_at_the_limit(qtbot) -> None:
    dialog = ActionsDialog(PROJECT, "a", (OpenFile("x", "y"),) * MAX_ACTIONS)
    qtbot.addWidget(dialog)

    assert not dialog.add_button.isEnabled()


def test_the_form_refuses_ok_with_parse_s_reason(qtbot) -> None:
    """§ 4.8: OK is refused, the reason under the fields."""
    form = ActionForm(PROJECT, None)
    qtbot.addWidget(form)
    form.label_edit.setText("Admin")
    form.kind_box.setCurrentIndex(1)
    form.url_edit.setText("file:///etc/passwd")

    form.try_accept()

    assert form.result_action() is None
    assert "http" in form.error_label.text()


def test_the_form_builds_an_edited_command(qtbot) -> None:
    """§ 4.8: the command is split with `shlex.split`; the result is marked
    edited, so Save confirms it."""
    form = ActionForm(PROJECT, RunCommand("Old", ("true",), stored='{"x":1}'))
    qtbot.addWidget(form)
    assert form.command_edit.text() == "true"
    form.label_edit.setText("Refresh")
    form.command_edit.setText("python3 refresh.py 'a b'")

    form.try_accept()

    assert form.result_action() == RunCommand(
        "Refresh", ("python3", "refresh.py", "a b")
    )


@pytest.mark.parametrize(
    "current",
    [
        RunCommand("Old", ("sh", "-c", "a b"), stored='{"later":1}'),
        # Longer than a text field holds unless it is told to.
        RunCommand("Long", ("x" * 4000,) * 20, stored='{"later":1}'),
        OpenFile("Notes", "n.md", stored='{"later":1}'),
        OpenUrl("Site", "http://localhost/", stored='{"later":1}'),
    ],
    ids=["command", "long command", "file", "page"],
)
def test_ok_on_an_unchanged_form_edits_nothing(qtbot, current) -> None:
    """§§ 4.1 and 4.7: the entry comes back as it was, so Save confirms no
    command and drops no key a later version wrote."""
    form = ActionForm(PROJECT, current)
    qtbot.addWidget(form)

    form.try_accept()

    assert form.result_action() is current


def test_the_form_reads_back_a_page(qtbot) -> None:
    page = OpenUrl("Admin", "http://localhost/admin", with_port=True, needs_server=True)
    form = ActionForm(PROJECT, page)
    qtbot.addWidget(form)

    form.try_accept()

    assert form.result_action() == page
    assert parse(()) == ()


# --- LWSM-1637: the window under a magnifier ---------------------------------

FAR = OpenFile("Notes", "n.md")
RUN = RunCommand("Refresh", ("python3", "refresh.py"))
PAGE = OpenUrl("Admin", "http://localhost/admin")


def _shown(qtbot, dialog: QWidget) -> None:
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.activateWindow()
    qtbot.waitUntil(dialog.isActiveWindow, timeout=2000)


@pytest.mark.parametrize(
    ("kind", "field", "label"),
    [
        (0, "file_edit", "&File"),
        (1, "url_edit", "Web &address"),
        (2, "command_edit", "Co&mmand"),
    ],
    ids=["file", "page", "command"],
)
def test_each_kinds_field_has_a_visible_label_its_shortcut_reaches(
    qtbot, kind: int, field: str, label: str
) -> None:
    """The field was a bare box: its name was in the accessibility tree only,
    and Alt with its letter did nothing."""
    form = ActionForm(PROJECT, None)
    _shown(qtbot, form)
    form.kind_box.setCurrentIndex(kind)
    edit = getattr(form, field)

    visible = [w for w in form.findChildren(QLabel) if w.isVisible() and w.text()]
    assert [w.text() for w in visible if w.buddy() is edit] == [label]
    form.kind_box.setFocus()
    qtbot.keyClick(form, label[label.index("&") + 1], Qt.KeyboardModifier.AltModifier)
    assert form.focusWidget() is edit

    letters = [
        text[text.index("&") + 1].lower()
        for text in (
            *(w.text() for w in visible),
            *(b.text() for b in form.findChildren(QAbstractButton) if b.isVisible()),
        )
        if "&" in text
    ]
    assert len(letters) == len(set(letters)), f"two controls share a letter: {letters}"


@pytest.mark.parametrize(
    ("entry", "opened"),
    [(RUN, 1), (Broken("[]", "not a JSON object"), 0)],
    ids=["an-action", "not-usable"],
)
def test_enter_in_the_list_opens_the_entry_and_never_saves(
    qtbot, monkeypatch, entry, opened: int
) -> None:
    """Qt's list activates on Enter and then passes the key on, so it reached
    the dialog's default button: the window saved and closed under the user."""
    dialog = ActionsDialog(PROJECT, "a", (entry,))
    _shown(qtbot, dialog)
    forms: list[object] = []
    monkeypatch.setattr(dialog, "open_form", forms.append)
    dialog._list.setFocus()

    qtbot.keyClick(dialog._list, Qt.Key.Key_Return)

    assert len(forms) == opened
    assert dialog.isVisible(), "Enter in the list closed the window"
    assert dialog.result() != dialog.DialogCode.Accepted


@pytest.mark.parametrize(
    ("entries", "start", "button", "left"),
    [
        ((FAR, RUN), 0, "down_button", 1),
        ((FAR, RUN), 1, "up_button", 0),
        ((FAR,), 0, "remove_button", None),
    ],
    ids=["down-to-the-end", "up-to-the-top", "the-last-removed"],
)
def test_a_button_that_goes_dead_leaves_focus_in_the_list(
    qtbot, entries, start: int, button: str, left: int | None
) -> None:
    """Qt handed focus on to Save, so the next Space or Enter saved and closed."""
    dialog = ActionsDialog(PROJECT, "a", entries)
    _shown(qtbot, dialog)
    dialog._list.setCurrentRow(start)
    pressed = getattr(dialog, button)
    pressed.setFocus()

    qtbot.keyClick(pressed, Qt.Key.Key_Space)

    assert not pressed.isEnabled(), "precondition: the press disabled its button"
    assert dialog.focusWidget() is dialog._list
    assert dialog._list.currentRow() == (-1 if left is None else left)
    assert dialog.isVisible()


def test_a_button_that_stays_live_keeps_the_focus(qtbot) -> None:
    dialog = ActionsDialog(PROJECT, "a", (FAR, RUN, PAGE))
    _shown(qtbot, dialog)
    dialog._list.setCurrentRow(0)
    dialog.down_button.setFocus()

    qtbot.keyClick(dialog.down_button, Qt.Key.Key_Space)

    assert dialog.focusWidget() is dialog.down_button
    assert dialog.edited_entries() == (RUN, FAR, PAGE)
    qtbot.keyClick(dialog.down_button, Qt.Key.Key_Space)
    assert dialog.edited_entries() == (RUN, PAGE, FAR), "it lost the moved entry"


@pytest.mark.parametrize(
    ("kind", "fill", "field"),
    [
        (0, {}, "label_edit"),
        (0, {"label_edit": "x"}, "file_edit"),
        (1, {"label_edit": "x", "url_edit": "file:///etc/passwd"}, "url_edit"),
        (2, {"label_edit": "x", "command_edit": "run 'oops"}, "command_edit"),
        (2, {"label_edit": "x"}, "command_edit"),
    ],
    ids=["no-label", "no-file", "bad-address", "unclosed-quote", "no-command"],
)
def test_a_refused_ok_is_said_and_focus_goes_to_the_field(
    qtbot, spoken, kind: int, fill: dict[str, str], field: str
) -> None:
    form = ActionForm(PROJECT, None)
    _shown(qtbot, form)
    form.kind_box.setCurrentIndex(kind)
    for name, text in fill.items():
        getattr(form, name).setText(text)
    form._box.buttons()[0].setFocus()

    form.try_accept()

    assert form.error_label.text()
    assert spoken == [form.error_label.text()]
    assert form.focusWidget() is getattr(form, field)
    assert form.error_label.textFormat() == Qt.TextFormat.PlainText


def test_a_long_command_is_shown_whole(qtbot) -> None:
    """§ 4.8: the window is where a user reads what an entry runs. It was cut at
    120 characters, with the rest nowhere."""
    words = tuple(f"--option-{n}" for n in range(60))
    dialog = ActionsDialog(PROJECT, "a", (RunCommand("Long", ("run", *words)), FAR))
    _shown(qtbot, dialog)
    item = dialog._list.item(0)

    assert item.text().endswith(words[-1])
    # Wrapped rather than cut or run off the side, and all of it reachable.
    line = dialog._list.fontMetrics().height()
    assert dialog._list.visualItemRect(item).height() > 3 * line
    assert dialog._list.horizontalScrollBar().maximum() == 0
    dialog.resize(dialog.width() * 2, dialog.height())
    qtbot.waitUntil(
        lambda: (
            dialog._list.visualItemRect(item).width()
            > dialog._list.viewport().width() * 0.9
        ),
        timeout=2000,
    )
    dialog._list.verticalScrollBar().setValue(0)
    assert dialog._list.verticalScrollMode() == dialog._list.ScrollMode.ScrollPerPixel


@pytest.mark.parametrize("which", ["window", "form"])
def test_every_control_clears_the_target_floor(qtbot, which: str) -> None:
    """At a small system font, as `test_settingsdialog` measures its own."""
    app = QApplication.instance()
    assert app is not None
    font = app.font()
    font.setPointSizeF(6)
    app.setFont(font)
    dialogs = (
        [ActionsDialog(PROJECT, "a", (FAR,))]
        if which == "window"
        else [ActionForm(PROJECT, action) for action in (FAR, PAGE, RUN)]
    )
    too_small = {}
    for dialog in dialogs:
        _shown(qtbot, dialog)
        too_small.update(
            {
                control.accessibleName(): (control.width(), control.height())
                for control in _interactive(dialog)
                if control.isVisible()
                and min(control.width(), control.height()) < MIN_TARGET_PX
            }
        )

    assert not too_small


def test_an_action_reports_focused_only_while_the_list_has_focus(
    qtbot, request
) -> None:
    """LWSM-1505's defect in this window's list, and the buttons must go on
    acting on the chosen entry while they hold the focus."""
    # Without a reader attached, Qt keeps the old entries of a refilled list.
    was_active = QAccessible.isActive()
    QAccessible.setActive(True)
    request.addfinalizer(lambda: QAccessible.setActive(was_active))
    dialog = ActionsDialog(PROJECT, "a", (FAR, RUN))
    _shown(qtbot, dialog)

    def focused() -> list[str]:
        shown = QAccessible.queryAccessibleInterface(dialog._list)
        items = [shown.child(i) for i in range(shown.childCount())]
        assert all(i.text(QAccessible.Text.Name) for i in items), "a stale entry"
        return [i.text(QAccessible.Text.Name) for i in items if i.state().focused]

    dialog._list.setFocus()
    dialog._list.setCurrentRow(1)
    assert focused() == ["Refresh — Runs: python3 refresh.py"]

    dialog.remove_button.setFocus()
    assert focused() == []
    assert dialog.up_button.isEnabled(), "the buttons forgot the chosen entry"
    dialog.up_button.click()
    assert dialog.edited_entries() == (RUN, FAR)
    assert focused() == []

    dialog._list.setFocus()
    assert dialog._list.currentRow() == 0, "focus came back to another entry"


def test_the_wheel_does_not_change_what_an_action_does(qtbot, turn_wheel) -> None:
    form = ActionForm(PROJECT, None)
    _shown(qtbot, form)

    turn_wheel(form.kind_box)

    assert form.kind_box.currentIndex() == 0


# --- LWSM-1637: leaving with unsaved changes, and a held Enter ---------------


def _answer(monkeypatch, *, discard: bool) -> list[QuestionDialog]:
    """Answer the question without showing it; what was asked is returned."""
    asked: list[QuestionDialog] = []

    def answer(dialog: QuestionDialog) -> int:
        asked.append(dialog)
        code = QuestionDialog.DialogCode
        return code.Accepted if discard else code.Rejected

    monkeypatch.setattr(QuestionDialog, "exec", answer)
    return asked


@pytest.mark.parametrize("way", ["escape", "cancel", "close"])
@pytest.mark.parametrize("discard", [False, True], ids=["keep", "discard"])
def test_leaving_with_unsaved_changes_asks_first(
    qtbot, monkeypatch, way: str, discard: bool
) -> None:
    """Escape threw away every change to the list, with no way back."""
    asked = _answer(monkeypatch, discard=discard)
    dialog = ActionsDialog(PROJECT, "a", (FAR, RUN, PAGE))
    _shown(qtbot, dialog)
    dialog._list.choose_row(0)
    dialog.remove_selected()

    if way == "escape":
        qtbot.keyClick(dialog._list, Qt.Key.Key_Escape)
    elif way == "cancel":
        dialog._box.button(dialog._box.StandardButton.Cancel).click()
    else:
        dialog.close()

    assert len(asked) == 1
    assert asked[0].reject_button.text() == "Keep editing"
    assert asked[0].reject_button.isDefault()
    assert dialog.isVisible() is not discard
    assert dialog.edited_entries() == (RUN, PAGE)


def test_leaving_with_nothing_changed_does_not_ask(qtbot, monkeypatch) -> None:
    asked = _answer(monkeypatch, discard=False)
    dialog = ActionsDialog(PROJECT, "a", (FAR, RUN))
    _shown(qtbot, dialog)
    dialog._list.choose_row(0)
    dialog.move_selected(1)
    dialog.move_selected(-1)

    dialog.reject()

    assert not asked
    assert not dialog.isVisible()


def test_leaving_the_form_asks_once_more_than_one_field_changed(
    qtbot, monkeypatch
) -> None:
    asked = _answer(monkeypatch, discard=False)
    form = ActionForm(PROJECT, RUN)
    _shown(qtbot, form)
    form.label_edit.setText("Other")
    form.needs_server_box.toggle()

    form.reject()
    assert len(asked) == 1
    assert form.isVisible()

    form.needs_server_box.toggle()
    form.reject()
    assert len(asked) == 1, "one field is quicker typed again than asked about"
    assert not form.isVisible()


@pytest.mark.parametrize("button", ["add_button", "down_button", "remove_button", "ok"])
def test_a_held_enter_does_nothing_on_the_windows_buttons(
    qtbot, monkeypatch, button: str
) -> None:
    """Its repeats pressed the button again: Remove emptied the list, and Add
    opened a form each time the last one closed."""
    opened: list[object] = []
    dialog = ActionsDialog(PROJECT, "a", (FAR, RUN, PAGE))
    monkeypatch.setattr(dialog, "open_form", opened.append)
    _shown(qtbot, dialog)
    dialog._list.choose_row(0)
    target = (
        dialog._box.button(dialog._box.StandardButton.Save)
        if button == "ok"
        else getattr(dialog, button)
    )
    target.setFocus()

    for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
        for where in (target, dialog):
            QApplication.sendEvent(
                where,
                QKeyEvent(
                    QEvent.Type.KeyPress,
                    key,
                    Qt.KeyboardModifier.NoModifier,
                    "\r",
                    True,
                ),
            )

    assert not opened
    assert dialog.isVisible()
    assert dialog.edited_entries() == (FAR, RUN, PAGE)


def test_the_kind_box_says_what_it_asks(qtbot) -> None:
    """LWSM-1672 (19.5). A combo box gives its entry as its name
    (`docs/claude/traps.md`), so its question has to be the description. Read as a
    screen reader does."""
    form = ActionForm(PROJECT, RUN)
    _shown(qtbot, form)

    heard = QAccessible.queryAccessibleInterface(form.kind_box)

    assert heard.text(QAccessible.Text.Name) == "Run a command"
    assert heard.text(QAccessible.Text.Description) == "What it does"


def test_a_held_enter_does_not_answer_the_form_it_opened(qtbot, monkeypatch) -> None:
    chosen: list[object] = []

    def choose(*_args) -> tuple[str, str]:
        chosen.append(_args)
        return "", ""

    monkeypatch.setattr(QFileDialog, "getOpenFileName", choose)
    form = ActionForm(PROJECT, RUN)
    _shown(qtbot, form)

    for where in (form.label_edit, form, form.browse_button):
        QApplication.sendEvent(
            where,
            QKeyEvent(
                QEvent.Type.KeyPress,
                Qt.Key.Key_Return,
                Qt.KeyboardModifier.NoModifier,
                "\r",
                True,
            ),
        )

    assert form.isVisible()
    assert not chosen


def test_why_an_entry_is_refused_is_drawn_translated(qtbot, monkeypatch) -> None:
    """LWSM-1478. The field to correct is still found from the English reason."""
    broken = Broken("[]", Message("label is over %1 characters", 9))
    monkeypatch.setattr(actionsdialog.actions, "parse", lambda _stored: (broken,))

    with marked():
        dialog = ActionsDialog(PROJECT, "a", (broken,))
        qtbot.addWidget(dialog)
        assert dialog._list.item(0).text() == (
            "Not usable: «label is over 9 characters»"
        )

        form = ActionForm(PROJECT, None)
        qtbot.addWidget(form)
        refused: list[QWidget] = []
        real = form._refuse
        monkeypatch.setattr(
            form,
            "_refuse",
            lambda field, text: (refused.append(field), real(field, text)),
        )
        form.try_accept()

    assert form.error_label.text() == "Not saved: «label is over 9 characters»"
    assert refused == [form.label_edit]


@pytest.mark.parametrize(
    ("typed", "reason"),
    [
        ('run "oops', "A QUOTATION MARK IS NOT CLOSED"),
        ("run \\", "IT ENDS IN A BACKSLASH"),
    ],
)
def test_why_a_command_cannot_be_read_is_translated(
    qtbot, typed: str, reason: str
) -> None:
    """LWSM-1672. The library's English stood inside the translated sentence."""
    form = ActionForm(PROJECT, None)
    qtbot.addWidget(form)
    form.kind_box.setCurrentIndex(2)
    form.command_edit.setText(typed)

    with in_capitals():
        form.try_accept()

    assert form.error_label.text() == f"The command cannot be read: {reason}"
