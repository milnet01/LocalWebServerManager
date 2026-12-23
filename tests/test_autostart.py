"""`autostart.py`: the login entry the start-at-login switch writes (LWSM-1585)."""

from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest

from core_translator import core_translated
from lwsm import autostart
from lwsm.configfile import ConfigFileError, quoted
from lwsm.message import shown, why

NAME = "io.github.milnet01.LocalWebServerManager"


def _exec_arguments(text: str) -> list[str]:
    """The `Exec` line's arguments, read as the Desktop Entry spec says: the
    string escapes first, then each quoted argument's backslash escapes."""
    (line,) = [line for line in text.splitlines() if line.startswith("Exec=")]
    value = line.removeprefix("Exec=").replace("\\\\", "\\")
    arguments: list[str] = []
    current, quoted, i = "", False, 0
    while i < len(value):
        char = value[i]
        if quoted and char == "\\" and value[i + 1] in '"`$\\':
            current += value[i + 1]
            i += 2
            continue
        if char == '"':
            quoted = not quoted
        elif char == " " and not quoted:
            arguments.append(current)
            current = ""
        else:
            current += char
        i += 1
    arguments.append(current)
    return arguments


def test_the_entry_lives_in_the_xdg_autostart_folder(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    assert autostart.default_entry_path(NAME) == (
        tmp_path / "config" / "autostart" / f"{NAME}.desktop"
    )


@pytest.mark.parametrize(
    "launcher",
    [
        "/home/a/Applications/LocalWebServerManager.AppImage",
        "/home/a/My Apps/LWSM.AppImage",
        '/home/a/odd "quote" $HOME `tick` \\back/x.AppImage',
    ],
    ids=["plain", "space", "reserved"],
)
def test_the_exec_line_names_the_launcher_as_one_argument(launcher: str) -> None:
    """The Desktop Entry rules for a quoted argument, undone the way a desktop
    reads them, give back exactly the path and the hidden option."""
    text = autostart.entry_text(launcher, "Local Web Server Manager", NAME)
    assert _exec_arguments(text) == [launcher, autostart.HIDDEN_OPTION]


def test_a_literal_percent_is_not_a_field_code() -> None:
    assert autostart.exec_argument("/a/100%/x") == '"/a/100%%/x"'


def test_a_backslash_is_four_in_the_file() -> None:
    """The spec's own example: one literal backslash is written as four."""
    assert autostart.exec_argument("/a\\b") == '"/a\\\\\\\\b"'


def test_a_control_character_in_the_path_is_refused() -> None:
    with pytest.raises(ConfigFileError):
        autostart.exec_argument("/a/new\nline")


def test_a_path_that_is_not_utf8_is_refused(tmp_path: Path) -> None:
    """LWSM-1672. The file is written as UTF-8, so it raised `UnicodeEncodeError`,
    which nothing caught: with the switch on, the app no longer opened."""
    with pytest.raises(ConfigFileError, match="not valid UTF-8"):
        autostart.enable(
            tmp_path / "a.desktop", os.fsdecode(b"/x/\xff.AppImage"), "LWSM", NAME
        )


def test_only_the_desktop_entry_group_is_read(tmp_path: Path) -> None:
    """LWSM-1672. An action added by hand has an `Exec` of its own."""
    path = tmp_path / f"{NAME}.desktop"
    autostart.enable(path, "/x/LWSM.AppImage", "LWSM", NAME)
    text = path.read_text("utf-8") + "[Desktop Action new]\nExec=/other\nHidden=true\n"
    path.write_text(text, "utf-8")

    assert autostart.is_enabled(path)
    assert not autostart.refresh(path, "/x/LWSM.AppImage", "LWSM", NAME)
    assert path.read_text("utf-8") == text


def test_enable_then_disable_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "autostart" / f"{NAME}.desktop"
    assert not autostart.is_enabled(path)

    autostart.enable(path, "/x/LWSM.AppImage", "Local Web Server Manager", NAME)
    assert autostart.is_enabled(path)
    text = path.read_text(encoding="utf-8")
    assert text.startswith("[Desktop Entry]\n")
    assert "Type=Application\n" in text

    autostart.disable(path)
    assert not path.exists()
    assert not autostart.is_enabled(path)
    autostart.disable(path)  # already gone is not an error


@pytest.mark.parametrize(
    "line", ["Hidden=true", "Hidden = True", "X-GNOME-Autostart-enabled=false"]
)
def test_an_entry_the_desktop_switched_off_reads_as_off(
    tmp_path: Path, line: str
) -> None:
    path = tmp_path / f"{NAME}.desktop"
    path.write_text(
        autostart.entry_text("/x/LWSM.AppImage", "L", NAME) + f"{line}\n",
        encoding="utf-8",
    )
    assert not autostart.is_enabled(path)


def test_a_same_named_file_without_our_marker_is_not_ours(tmp_path: Path) -> None:
    """LWSM-1596 (review 01.1): a file the user made is not ours to call
    enabled, and unticking must not delete it."""
    path = tmp_path / f"{NAME}.desktop"
    path.write_text(
        "[Desktop Entry]\nType=Application\nExec=/usr/bin/other\n", encoding="utf-8"
    )
    assert not autostart.is_enabled(path)
    autostart.disable(path)
    assert path.exists()

    autostart.enable(path, "/new/LWSM-2.AppImage", "Local Web Server Manager", NAME)
    assert autostart.is_enabled(path)


def test_a_moved_appimage_keeps_the_login_entry_working(tmp_path: Path) -> None:
    """The user ticked the box, then moved the AppImage: the entry stays on and
    start-up rewrites its Exec to the new path, logged as written."""
    path = tmp_path / f"{NAME}.desktop"
    autostart.enable(path, "/old/LWSM-1.AppImage", "Local Web Server Manager", NAME)
    assert autostart.is_enabled(path)

    new = "/new/LWSM-2.AppImage"
    assert autostart.refresh(path, new, "Local Web Server Manager", NAME)
    assert autostart.is_enabled(path)
    assert path.read_text(encoding="utf-8") == autostart.entry_text(
        new, "Local Web Server Manager", NAME
    )
    # Already current: nothing is written.
    assert not autostart.refresh(path, new, "Local Web Server Manager", NAME)


def test_refresh_leaves_what_is_not_ours_or_is_switched_off(tmp_path: Path) -> None:
    path = tmp_path / f"{NAME}.desktop"
    assert not autostart.refresh(path, "/x/A.AppImage", "N", NAME)  # absent
    assert not path.exists()

    foreign = "[Desktop Entry]\nType=Application\nExec=/usr/bin/other\n"
    path.write_text(foreign, encoding="utf-8")
    assert not autostart.refresh(path, "/x/A.AppImage", "N", NAME)
    assert path.read_text(encoding="utf-8") == foreign

    autostart.enable(path, "/old/A.AppImage", "N", NAME)
    off = path.read_text(encoding="utf-8") + "Hidden=true\n"
    path.write_text(off, encoding="utf-8")  # the desktop switched it off
    assert not autostart.refresh(path, "/x/A.AppImage", "N", NAME)
    assert path.read_text(encoding="utf-8") == off


def test_enable_and_disable_are_logged(tmp_path: Path, caplog) -> None:
    """LWSM-1596 (review 01.4): design.md § Observability — every config write."""
    path = tmp_path / f"{NAME}.desktop"
    with caplog.at_level("INFO", logger="lwsm.autostart"):
        autostart.enable(path, "/x/LWSM.AppImage", "Local Web Server Manager", NAME)
        autostart.disable(path)
    text = caplog.text
    assert "written" in text and "removed" in text and str(path) in text


def test_a_pipe_at_the_entry_s_path_does_not_hold_the_app(tmp_path) -> None:
    """LWSM-1638. Read before the window exists, so a FIFO there held the start
    for ever. It reads as off, like any file that cannot be read."""
    entry = tmp_path / f"{NAME}.desktop"
    os.mkfifo(entry)
    answers: list[bool] = []
    reader = threading.Thread(
        target=lambda: answers.append(autostart.is_enabled(entry)), daemon=True
    )
    reader.start()
    reader.join(timeout=5)
    if reader.is_alive():  # let it go before failing
        os.close(os.open(entry, os.O_WRONLY | os.O_NONBLOCK))
        reader.join(timeout=5)
        pytest.fail("reading the entry waited on the pipe")

    assert answers == [False]


@pytest.mark.gui
def test_a_refused_login_entry_is_told_in_the_users_language(
    qapp, tmp_path: Path, monkeypatch
) -> None:
    """LWSM-1478."""
    entry = tmp_path / "x.desktop"
    with pytest.raises(ConfigFileError) as unwritable:
        autostart.enable(entry, "/x/a\nb", "Name", NAME)

    def denied(self: Path, missing_ok: bool = False) -> None:
        raise PermissionError(13, "Permission denied")

    with monkeypatch.context() as patched:
        patched.setattr(Path, "unlink", denied)
        with pytest.raises(ConfigFileError) as kept:
            autostart.disable(entry)

    assert str(unwritable.value) == (
        "the app's path holds a control character, which a login entry cannot name"
    )
    assert str(kept.value) == (
        f"{quoted(str(entry))}: could not be removed (Permission denied)"
    )
    with core_translated():
        assert shown(why(unwritable.value)) == f"<{unwritable.value}>"
        assert shown(why(kept.value)) == f"<{kept.value}>"
