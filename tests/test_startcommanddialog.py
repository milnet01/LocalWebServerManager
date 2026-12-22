"""LWSM-1314 — the Start command… window, and what OK accepts.

Headless under `QT_QPA_PLATFORM=offscreen`; no test here calls `exec()`,
which would block.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtWidgets import QAbstractButton, QLineEdit, QWidget

from lwsm.startcommanddialog import StartCommandDialog

pytestmark = pytest.mark.gui


PROJECT = Path("/srv/site")


def _dialog(qtbot, current: str | None = None, unit: str | None = None):
    dialog = StartCommandDialog(
        PROJECT, "site", ("./start.sh", "my dir"), current, unit
    )
    qtbot.addWidget(dialog)
    return dialog


def test_it_shows_the_detected_command_read_only_and_the_users_own(qtbot) -> None:
    dialog = _dialog(qtbot, current="node app.js")

    assert dialog.detected_edit.text() == "./start.sh 'my dir'"
    assert dialog.detected_edit.isReadOnly()
    assert dialog.command_edit.text() == "node app.js"
    assert not dialog.command_edit.isReadOnly()
    assert dialog.windowTitle() == "Start command for site"


def test_with_nothing_detected_it_says_so(qtbot) -> None:
    dialog = StartCommandDialog(PROJECT, "site", (), None, None)
    qtbot.addWidget(dialog)

    assert dialog.detected_edit.text() == "None found"


def test_ok_accepts_a_command_that_splits(qtbot) -> None:
    dialog = _dialog(qtbot)
    dialog.command_edit.setText("  python3 serve.py  ")

    dialog.try_accept()

    assert dialog.result() == dialog.DialogCode.Accepted
    assert dialog.chosen() == "python3 serve.py"


@pytest.mark.parametrize(
    "typed",
    [
        "./serve.sh --port 9000 'my site'",
        "node app.mjs",
        "npm run dev",
        "yarn run dev",
        "python3 manage.py runserver 8001",
        "go run .",
        "php -S localhost:8000 -t public",
    ],
)
def test_ok_accepts_each_shape_the_trust_gate_can_check(qtbot, typed) -> None:
    dialog = _dialog(qtbot)
    dialog.command_edit.setText(typed)

    dialog.try_accept()

    assert dialog.chosen() == typed


def test_ok_accepts_docker_compose_up_only_beside_a_compose_file(
    qtbot, tmp_path: Path
) -> None:
    """LWSM-1628 § 4.4: without one, Compose would search the parent folders."""
    dialog = StartCommandDialog(tmp_path, "site", (), None, None)
    qtbot.addWidget(dialog)
    dialog.command_edit.setText("docker compose up --build")

    dialog.try_accept()
    assert dialog.chosen() is None
    assert "holds a Compose file" in dialog.error_label.text()

    (tmp_path / "compose.yaml").touch()
    dialog.try_accept()
    assert dialog.chosen() == "docker compose up --build"


@pytest.mark.parametrize(
    ("typed", "shown"),
    [
        ('run "oops', "The command cannot be used: it cannot be read"),
        ("   ", "Type a command, or choose Use the detected command."),
        ("python3 -m http.server", "The app can only run a command that names"),
        ("bash -x start.sh", "The app can only run a command that names"),
        ("php -S localhost", "The app can only run a command that names"),
        ("yarn dev", "The app can only run a command that names"),
    ],
    ids=[
        "unclosed-quote",
        "blank",
        "no-file",
        "wrapped-file",
        "php-no-port",
        "short-form",
    ],
)
def test_ok_refuses_what_cannot_run_and_says_why(qtbot, typed, shown) -> None:
    dialog = _dialog(qtbot)
    dialog.command_edit.setText(typed)

    dialog.try_accept()

    assert dialog.result() != dialog.DialogCode.Accepted
    assert dialog.chosen() is None
    assert dialog.error_label.text().startswith(shown)


def test_use_detected_answers_with_the_empty_command(qtbot) -> None:
    """The empty string is the window's word for "remove the override"."""
    dialog = _dialog(qtbot, current="node app.js")

    dialog.reset_button.click()

    assert dialog.result() == dialog.DialogCode.Accepted
    assert dialog.chosen() == ""


def test_cancel_answers_nothing(qtbot) -> None:
    dialog = _dialog(qtbot, current="node app.js")
    dialog.command_edit.setText("node other.js")

    dialog.reject()

    assert dialog.chosen() is None


@pytest.mark.parametrize("unit", [None, "site.service"])
def test_a_service_project_is_told_the_command_is_not_used_by_systemd(
    qtbot, unit
) -> None:
    dialog = _dialog(qtbot, unit=unit)

    note = getattr(dialog, "unit_note", None)
    if unit is None:
        assert note is None
    else:
        assert "site.service" in note.text()
        assert "when the app starts the project itself" in note.text()


def test_every_control_is_named_and_reachable_by_tab(qtbot) -> None:
    dialog = _dialog(qtbot)
    reached: list[QWidget] = []
    widget = dialog.nextInFocusChain()
    while widget is not dialog and widget not in reached:
        reached.append(widget)
        widget = widget.nextInFocusChain()

    for control in dialog.findChildren(QWidget):
        if isinstance(control, (QLineEdit, QAbstractButton)):
            assert control.accessibleName(), control
            assert control in reached, control.accessibleName()
