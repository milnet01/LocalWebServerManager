"""Start when I log in: the XDG autostart entry for this app (LWSM-1585).

Core module — no Qt at all (`docs/standards/coding-overrides.md § O1`).

**The entry's presence is the setting.** Nothing is stored in
`settings.json`, so the switch can never disagree with what the desktop will
actually do at login, including after the user removes the entry through the
desktop's own autostart settings.
"""

from __future__ import annotations

from pathlib import Path

from lwsm.applog import get_logger
from lwsm.configfile import ConfigFileError, quoted, write_atomically
from lwsm.registry import default_projects_path

log = get_logger(__name__)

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


def is_enabled(path: Path, launcher: str) -> bool:
    """Whether the desktop will start THIS app, from `launcher`, at login.

    "Enabled" means the entry at `path` is ours: its `Exec` is exactly what
    `entry_text` writes for `launcher`. A same-named file with another `Exec`
    (one the user made, or ours from before the AppImage moved) is off, so
    ticking the box rewrites it and unticking leaves a file that is not ours
    alone (LWSM-1596).

    A file the desktop's own settings switched off — `Hidden=true`, or GNOME's
    `X-GNOME-Autostart-enabled=false` — is off, as the XDG autostart
    specification says. An unreadable file is off: it starts nothing.
    """
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    ours = False
    for line in text.splitlines():
        key, _, raw = line.partition("=")
        key, value = key.strip(), raw.strip().lower()
        if key == "Hidden" and value == "true":
            return False
        if key == "X-GNOME-Autostart-enabled" and value == "false":
            return False
        if key == "Exec":
            ours = raw.strip() == f"{exec_argument(launcher)} {HIDDEN_OPTION}"
    return ours


def exec_argument(launcher: str) -> str:
    """`launcher` as one quoted argument of a desktop entry's `Exec` key.

    Two layers, in the order the Desktop Entry specification applies them
    when reading: inside the double quotes `"`, `` ` ``, `$` and `\\` are
    backslash-escaped, and then the whole value is a string, whose own escape
    doubles every backslash again. `%` is a field code, so a literal one is
    `%%`. A control character has no representation and is refused.
    """
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in launcher):
        raise ConfigFileError(
            "the app's path holds a control character, which a login entry cannot name"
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
    )


def enable(path: Path, launcher: str, name: str, icon: str) -> None:
    """Write the entry, replacing any there. Raises `ConfigFileError`."""
    write_atomically(
        path,
        entry_text(launcher, name, icon).encode("utf-8"),
        prefix=_TEMPORARY_PREFIX,
    )
    log.info("login entry written: %s (launcher %s)", path, launcher)


def disable(path: Path) -> None:
    """Remove the entry. Absent already is success. Raises `ConfigFileError`."""
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        raise ConfigFileError(
            f"{quoted(str(path))}: could not be removed ({exc.strerror or exc})"
        ) from exc
    log.info("login entry removed: %s", path)
