"""LWSM-1029 INV-13 — the Custom actions window, and what its form accepts.

Contract: `docs/specs/LWSM-1029-custom-actions.md` § 4.8. Headless under
`QT_QPA_PLATFORM=offscreen`; no test here calls `exec()`, which would block.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget

from lwsm.actions import MAX_ACTIONS, Broken, OpenFile, OpenUrl, RunCommand, parse
from lwsm.actionsdialog import ActionForm, ActionsDialog

pytestmark = pytest.mark.gui

PROJECT = Path("/srv/a")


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
