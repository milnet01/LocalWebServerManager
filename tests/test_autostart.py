"""`autostart.py`: the login entry the start-at-login switch writes (LWSM-1585)."""

from __future__ import annotations

from pathlib import Path

import pytest

from lwsm import autostart
from lwsm.configfile import ConfigFileError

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


def test_enable_then_disable_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "autostart" / f"{NAME}.desktop"
    assert not autostart.is_enabled(path, "/x/LWSM.AppImage")

    autostart.enable(path, "/x/LWSM.AppImage", "Local Web Server Manager", NAME)
    assert autostart.is_enabled(path, "/x/LWSM.AppImage")
    text = path.read_text(encoding="utf-8")
    assert text.startswith("[Desktop Entry]\n")
    assert "Type=Application\n" in text

    autostart.disable(path)
    assert not path.exists()
    assert not autostart.is_enabled(path, "/x/LWSM.AppImage")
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
    assert not autostart.is_enabled(path, "/x/LWSM.AppImage")


def test_an_entry_naming_another_launcher_is_not_ours_to_call_enabled(
    tmp_path: Path,
) -> None:
    """LWSM-1596 (review 01.1): a stale Exec after the AppImage moved, or a
    same-named file the user made, reads as off, so ticking the box rewrites it."""
    path = tmp_path / f"{NAME}.desktop"
    autostart.enable(path, "/old/LWSM-1.AppImage", "Local Web Server Manager", NAME)
    assert not autostart.is_enabled(path, "/new/LWSM-2.AppImage")

    path.write_text(
        "[Desktop Entry]\nType=Application\nExec=/usr/bin/other\n", encoding="utf-8"
    )
    assert not autostart.is_enabled(path, "/new/LWSM-2.AppImage")

    autostart.enable(path, "/new/LWSM-2.AppImage", "Local Web Server Manager", NAME)
    assert autostart.is_enabled(path, "/new/LWSM-2.AppImage")


def test_enable_and_disable_are_logged(tmp_path: Path, caplog) -> None:
    """LWSM-1596 (review 01.4): design.md § Observability — every config write."""
    path = tmp_path / f"{NAME}.desktop"
    with caplog.at_level("INFO", logger="lwsm.autostart"):
        autostart.enable(path, "/x/LWSM.AppImage", "Local Web Server Manager", NAME)
        autostart.disable(path)
    text = caplog.text
    assert "written" in text and "removed" in text and str(path) in text
