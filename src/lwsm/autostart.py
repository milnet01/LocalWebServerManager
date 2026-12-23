"""Start when I log in: the XDG autostart entry for this app (LWSM-1585).

Core module — of Qt, only `message.py`'s marker
(`docs/standards/coding-overrides.md § O1`).

**The entry's presence is the setting.** Nothing is stored in
`settings.json`, so the switch can never disagree with what the desktop will
actually do at login, including after the user removes the entry through the
desktop's own autostart settings.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QT_TRANSLATE_NOOP

from lwsm.applog import get_logger
from lwsm.configfile import (
    ConfigFileError,
    is_writable_text,
    quoted,
    read_bounded,
    write_atomically,
)
from lwsm.message import Message
from lwsm.registry import default_projects_path

log = get_logger(__name__)

OWNER_KEY = "X-LWSM-Login-Entry"
"""Written as `true` into every entry this app makes, so "ours" never depends
on matching `Exec` (which changes when the AppImage moves)."""

HIDDEN_OPTION = "--hidden"
"""The option the entry launches with: start in the tray, window hidden."""

# Prefix for `write_atomically`'s temporary, and its stale-temporary sweep:
# specific enough that nothing else in ~/.config/autostart matches it.
_TEMPORARY_PREFIX = ".lwsm-autostart-"


def default_entry_path(desktop_file_name: str) -> Path:
    """`$XDG_CONFIG_HOME/autostart/<name>.desktop`.

    Derived from `default_projects_path()`, so the XDG rule (an unset or
    relative variable falls back to ~/.config) is the one every config file
    here already follows. Raises `RegistryError` with no home directory.
    """
    return (
        default_projects_path().parent.parent
        / "autostart"
        / (f"{desktop_file_name}.desktop")
    )


def _keys(path: Path) -> dict[str, str] | None:
    """The `key=value` lines of its `[Desktop Entry]` group (last one wins), or
    `None` if unreadable. Another group's `Exec` starts nothing at login.

    Through `read_bounded`: this runs before the window exists, and a FIFO at
    the path would hold the app's start for ever.
    """
    try:
        text = read_bounded(path).decode("utf-8", errors="replace")
    except OSError:
        return None
    found: dict[str, str] = {}
    in_entry = False
    for line in text.splitlines():
        if line.startswith("["):
            in_entry = line.strip() == "[Desktop Entry]"
        elif in_entry:
            key, _, value = line.partition("=")
            found[key.strip()] = value.strip()
    return found


def _is_ours(keys: dict[str, str]) -> bool:
    return keys.get(OWNER_KEY, "").lower() == "true"


def is_enabled(path: Path) -> bool:
    """Whether the desktop will start THIS app at login from `path`.

    "Enabled" means the entry is ours, carrying `OWNER_KEY`, and not switched
    off. A same-named file without the marker (one the user made) is not ours
    and reads as off, so ticking the box replaces it and unticking leaves it
    alone. The launcher is deliberately not compared: an entry of ours that
    names an AppImage which has since moved is still the user's choice, and
    `refresh` repairs it at start-up (LWSM-1596).

    A file the desktop's own settings switched off — `Hidden=true`, or GNOME's
    `X-GNOME-Autostart-enabled=false` — is off, as the XDG autostart
    specification says. An unreadable file is off: it starts nothing.
    """
    keys = _keys(path)
    if keys is None or not _is_ours(keys):
        return False
    if keys.get("Hidden", "").lower() == "true":
        return False
    return keys.get("X-GNOME-Autostart-enabled", "").lower() != "false"


def exec_argument(launcher: str) -> str:
    """`launcher` as one quoted argument of a desktop entry's `Exec` key.

    Two layers, in the order the Desktop Entry specification applies them
    when reading: inside the double quotes `"`, `` ` ``, `$` and `\\` are
    backslash-escaped, and then the whole value is a string, whose own escape
    doubles every backslash again. `%` is a field code, so a literal one is
    `%%`. A control character has no representation and is refused, and so is a
    path that is not UTF-8, which the file is.
    """
    if not is_writable_text(launcher):
        raise ConfigFileError(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core",
                    "the app's path is not valid UTF-8, "
                    "which a login entry cannot name",
                )
            )
        )
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in launcher):
        raise ConfigFileError(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core",
                    "the app's path holds a control character, "
                    "which a login entry cannot name",
                )
            )
        )
    escaped = launcher.replace("%", "%%")
    for reserved in ("\\", '"', "`", "$"):
        escaped = escaped.replace(reserved, "\\" + reserved)
    return '"' + escaped.replace("\\", "\\\\") + '"'


def entry_text(launcher: str, name: str, icon: str) -> str:
    """The whole entry: run `launcher` hidden in the tray."""
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={name}\n"
        f"Exec={exec_argument(launcher)} {HIDDEN_OPTION}\n"
        f"Icon={icon}\n"
        "Terminal=false\n"
        "X-GNOME-Autostart-enabled=true\n"
        f"{OWNER_KEY}=true\n"
    )


def enable(path: Path, launcher: str, name: str, icon: str) -> None:
    """Write the entry, replacing any there. Raises `ConfigFileError`."""
    write_atomically(
        path,
        entry_text(launcher, name, icon).encode("utf-8"),
        prefix=_TEMPORARY_PREFIX,
    )
    log.info("login entry written: %s (launcher %s)", path, launcher)


def refresh(path: Path, launcher: str, name: str, icon: str) -> bool:
    """Point our enabled entry at `launcher` if it names something else.

    For start-up, after the AppImage was moved or renamed. Touches only an
    entry that `is_enabled` calls ours and on, so a file the user made or one
    the desktop switched off is left as it is. Returns whether it wrote.
    Raises `ConfigFileError`.
    """
    if not is_enabled(path):
        return False
    keys = _keys(path)
    if keys is not None and keys.get("Exec") == (
        f"{exec_argument(launcher)} {HIDDEN_OPTION}"
    ):
        return False
    enable(path, launcher, name, icon)
    return True


def disable(path: Path) -> None:
    """Remove our entry. Absent already is success; a file that is not ours is
    left alone. Raises `ConfigFileError`."""
    keys = _keys(path)
    if keys is not None and not _is_ours(keys):
        return
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        raise ConfigFileError(
            Message(
                QT_TRANSLATE_NOOP("Core", "%1: could not be removed (%2)"),
                quoted(str(path)),
                exc.strerror or exc,
            )
        ) from exc
    log.info("login entry removed: %s", path)
