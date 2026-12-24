"""LWSM-1314 — the Start command… window, and what OK accepts.

Headless under `QT_QPA_PLATFORM=offscreen`; no test here calls `exec()`,
which would block.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractButton, QApplication, QLineEdit, QWidget

from core_translator import in_capitals
from lwsm import startcommanddialog, trust
from lwsm.mainwindow import MIN_TARGET_PX
from lwsm.message import Message
from lwsm.startcommanddialog import StartCommandDialog

pytestmark = pytest.mark.gui


PROJECT = Path("/srv/site")


def _in_folder(qtbot, folder: Path) -> StartCommandDialog:
    dialog = StartCommandDialog(folder, "site", (), None, None)
    qtbot.addWidget(dialog)
    return dialog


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


def test_ok_accepts_a_command_that_splits(qtbot, tmp_path: Path) -> None:
    (tmp_path / "serve.py").touch()
    dialog = _in_folder(qtbot, tmp_path)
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
def test_ok_accepts_each_shape_the_trust_gate_can_check(
    qtbot, tmp_path: Path, typed: str
) -> None:
    (tmp_path / "public").mkdir()
    for name in (
        "serve.sh",
        "app.mjs",
        "manage.py",
        "go.mod",
        "main.go",
        "index.php",
        "public/index.php",
    ):
        (tmp_path / name).touch()
    (tmp_path / "package.json").write_text('{"scripts": {"dev": "vite"}}')
    dialog = _in_folder(qtbot, tmp_path)
    dialog.command_edit.setText(typed)

    dialog.try_accept()

    assert dialog.chosen() == typed


def test_ok_accepts_npm_start_only_where_the_script_exists(
    qtbot, tmp_path: Path
) -> None:
    """LWSM-1641. npm itself would run `server.js` without one, a file the
    question before a Start never names."""
    manifest = tmp_path / "package.json"
    manifest.write_text('{"scripts": {"dev": "vite"}}')
    (tmp_path / "server.js").touch()
    dialog = _in_folder(qtbot, tmp_path)
    dialog.command_edit.setText("npm start")

    dialog.try_accept()
    assert dialog.chosen() is None
    assert "no readable `start` script" in dialog.error_label.text()

    manifest.write_text('{"scripts": {"start": "node server.js"}}')
    dialog.try_accept()
    assert dialog.chosen() == "npm start"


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
def test_a_service_project_is_told_that_the_command_replaces_the_service(
    qtbot, unit
) -> None:
    dialog = _dialog(qtbot, unit=unit)

    note = getattr(dialog, "unit_note", None)
    if unit is None:
        assert note is None
    else:
        assert "site.service" in note.text()
        assert "runs your command instead" in note.text()


def test_every_control_is_named_and_reachable_by_tab(qtbot) -> None:
    dialog = _dialog(qtbot)
    # The chain links every widget of the window; Tab stops only at these.
    reached: list[QWidget] = []
    widget = dialog.nextInFocusChain()
    while widget is not dialog:
        if widget.focusPolicy() & Qt.FocusPolicy.TabFocus:
            reached.append(widget)
        widget = widget.nextInFocusChain()

    for control in dialog.findChildren(QWidget):
        if isinstance(control, (QLineEdit, QAbstractButton)):
            assert control.accessibleName(), control
            assert control in reached, control.accessibleName()


# --- LWSM-1637 ----------------------------------------------------------------


@pytest.mark.parametrize("typed", ["", "run 'oops", "bash -x start.sh", "./gone.sh"])
def test_a_refused_ok_is_said_and_focus_goes_to_the_command(
    qtbot, spoken, tmp_path: Path, typed: str
) -> None:
    dialog = _in_folder(qtbot, tmp_path)
    dialog.command_edit.setText(typed)
    dialog._box.buttons()[0].setFocus()

    dialog.try_accept()

    assert dialog.error_label.text()
    assert spoken == [dialog.error_label.text()]
    assert dialog.focusWidget() is dialog.command_edit
    assert dialog.error_label.textFormat() == Qt.TextFormat.PlainText


@pytest.mark.parametrize(
    ("typed", "reason"),
    [
        ("./serv.sh", "No such file"),
        ("python3 serv.py", "No such file"),
        ("/usr/bin/env", "outside the project directory"),
        ("./folder", "not a regular file"),
        ("npm run dev", "No such file"),
        ("yarn run dev", "No such file"),
    ],
    ids=["typo", "script-typo", "outside", "a-folder", "no-package-json", "yarn"],
)
def test_ok_refuses_a_file_every_start_would_refuse(
    qtbot, tmp_path: Path, typed: str, reason: str
) -> None:
    """Saved, it read "uses your command" and then failed at every Start."""
    (tmp_path / "serve.sh").touch(mode=0o755)
    (tmp_path / "folder").mkdir()
    dialog = _in_folder(qtbot, tmp_path)
    dialog.command_edit.setText(typed)

    dialog.try_accept()

    assert dialog.chosen() is None
    assert reason in dialog.error_label.text()

    dialog.command_edit.setText("./serve.sh")
    dialog.try_accept()
    assert dialog.chosen() == "./serve.sh"


def test_ok_refuses_a_path_that_programs_read_in_two_ways(
    qtbot, tmp_path: Path
) -> None:
    """Every Start refuses it (LWSM-1636), so OK says so first."""
    (tmp_path / "far" / "sub").mkdir(parents=True)
    (tmp_path / "x").symlink_to("far/sub")
    for folder in (tmp_path, tmp_path / "far"):
        (folder / "app.js").touch()
    dialog = _in_folder(qtbot, tmp_path)
    dialog.command_edit.setText("node x/../app.js")

    dialog.try_accept()

    assert dialog.result() != dialog.DialogCode.Accepted
    assert "two different files" in dialog.error_label.text()


def test_a_refusal_that_ends_in_a_command_can_be_copied(qtbot, tmp_path: Path) -> None:
    """The reason says what to run; a full stop after it became part of the path."""
    script = tmp_path / "serve.sh"
    script.touch()
    script.chmod(0o775)
    dialog = _in_folder(qtbot, tmp_path)
    dialog.command_edit.setText("./serve.sh")

    dialog.try_accept()

    assert dialog.chosen() is None
    assert dialog.error_label.text().endswith(f"chmod go-w {script}")


def test_every_control_clears_the_target_floor(qtbot) -> None:
    app = QApplication.instance()
    assert app is not None
    font = app.font()
    font.setPointSizeF(6)
    app.setFont(font)
    dialog = _dialog(qtbot)
    with qtbot.waitExposed(dialog):
        dialog.show()

    too_small = {
        control.accessibleName(): (control.width(), control.height())
        for control in dialog.findChildren(QWidget)
        if isinstance(control, (QLineEdit, QAbstractButton))
        and min(control.width(), control.height()) < MIN_TARGET_PX
    }

    assert not too_small


@pytest.mark.parametrize("tool", ["npm", "yarn"])
@pytest.mark.parametrize(
    "manifest",
    ['{"scripts": {"start": "vite"}}', "{}", "not json"],
    ids=["another script", "none", "unreadable"],
)
def test_ok_refuses_a_script_package_json_does_not_have(
    qtbot, tmp_path: Path, tool: str, manifest: str
) -> None:
    """LWSM-1637: saved, it failed at every Start, with this same reason."""
    (tmp_path / "package.json").write_text(manifest)
    dialog = _in_folder(qtbot, tmp_path)
    dialog.command_edit.setText(f"{tool} run dev")

    dialog.try_accept()

    assert dialog.chosen() is None
    assert "has no readable `dev` script" in dialog.error_label.text()


# --- LWSM-1478: what the window shows is translated -------------------------


def test_why_a_command_cannot_be_read_is_translated(qtbot) -> None:
    dialog = _dialog(qtbot)
    dialog.command_edit.setText('run "oops')

    with in_capitals():
        dialog.try_accept()

    assert dialog.error_label.text() == (
        "The command cannot be used: "
        "IT CANNOT BE READ (A QUOTATION MARK IS NOT CLOSED)."
    )


def test_a_very_long_command_is_not_cut(qtbot) -> None:
    """LWSM-1672. Qt cut it at 32767 characters, and OK saved what was left."""
    command = "./start.sh " + "x" * 40_000

    assert _dialog(qtbot, command).command_edit.text() == command


def test_why_a_file_is_refused_is_translated(
    qtbot, tmp_path: Path, monkeypatch
) -> None:
    (tmp_path / "serve.py").touch()
    dialog = _in_folder(qtbot, tmp_path)
    dialog.command_edit.setText("python3 serve.py")

    def refuse(*_args):
        raise trust.LauncherRefused(Message("%1 is refused", "serve.py"))

    monkeypatch.setattr(trust, "refuse_two_readings", refuse)
    with in_capitals():
        dialog.try_accept()

    assert dialog.error_label.text() == (
        "The command cannot be used: serve.py IS REFUSED"
    )


def test_a_file_that_start_would_refuse_is_refused_here_too(tmp_path: Path) -> None:
    """LWSM-1664. OK took a command whose named file another account may change, and
    every Start then refused it."""
    tool = tmp_path / "start.sh"
    tool.write_text("#!/bin/sh\n", encoding="utf-8")
    tool.chmod(0o755)
    named = tmp_path / "server.js"
    named.write_text("", encoding="utf-8")
    argv = ("./start.sh", "server.js")
    assert startcommanddialog._file_refusal(tmp_path, argv) is None

    named.chmod(0o666)

    assert startcommanddialog._file_refusal(tmp_path, argv) is not None


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a file whatever its mode")
def test_ok_refuses_a_file_that_can_be_run_but_not_read(tmp_path: Path) -> None:
    """LWSM-1670. Every Start refuses it: a change to it could not be noticed."""
    tool = tmp_path / "tool"
    tool.touch(mode=0o111)

    refusal = startcommanddialog._file_refusal(tmp_path, ("./tool",))

    assert refusal is not None
    assert "is unreadable" in refusal


def test_ok_on_a_dead_mount_is_refused_and_does_not_hang(qtbot, dead_mount) -> None:
    """LWSM-1672. OK looks at the project's files on the window's own thread."""
    dialog = _in_folder(qtbot, Path(dead_mount.path) / "site")
    dialog.command_edit.setText("./start.sh")

    dialog.try_accept()

    assert dialog.chosen() is None
    assert "its folder did not answer in time" in dialog.error_label.text()
    assert dead_mount.held == []


def test_ok_on_a_file_linked_to_a_dead_mount_does_not_hang(
    qtbot, tmp_path: Path, dead_mount
) -> None:
    """LWSM-1695. The project's folder answers, and the file named does not."""
    (tmp_path / "start.sh").symlink_to(f"{dead_mount.path}/start.sh")
    dialog = _in_folder(qtbot, tmp_path)
    dialog.command_edit.setText("./start.sh")

    dialog.try_accept()

    assert dialog.chosen() is None
    said = "a file or folder it uses did not answer in time"
    assert said in dialog.error_label.text()
    assert dead_mount.held == []
