"""Each project's own menu entries: open a file, open a page, run a command.

Core module — `QtCore` only (for `QUrl`, `QMimeDatabase` and `message.py`'s
marker), never `QtWidgets` (`docs/standards/coding-overrides.md § O1`). Contract:
[`LWSM-1029`](../../docs/specs/LWSM-1029-custom-actions.md).

`registry.py` stores a record's `actions` opaquely, one canonical-JSON string
per element; this module gives those strings a meaning. `parse` reads them,
`store` writes them back, and an element that does not match the schema is
kept as a `Broken` entry rather than dropped, so a save erases nothing the user
wrote (INV-2). What can change between a save and a click — a file appearing,
a port moving — is checked when the entry is used, by `resolve_file` and
`build_url`.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import stat
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from PySide6.QtCore import QT_TRANSLATE_NOOP, QMimeDatabase, QUrl

from lwsm import boundedpath
from lwsm.configfile import canonical_json, quoted
from lwsm.message import Message, counted, why
from lwsm.trust import (
    LauncherRefused,
    as_node_finds,
    bounded_regular_bytes,
    deciding_files,
    environment_python,
    framed,
    refuse_two_readings,
    validate_launcher,
)

MAX_ACTIONS = 10
# Fixed, not a setting (spec § 3): a command needing longer is not what this
# feature is for.
ACTION_TIMEOUT_SECONDS = 60.0

MAX_LABEL_CHARS = 60
MAX_PATH_CHARS = 4096
MAX_URL_CHARS = 2048
MAX_ARGV = 64
MAX_ARG_CHARS = 4096

KINDS = ("open_file", "open_url", "run_command")


class ActionRefused(Exception):
    """An entry cannot be used now; the message is a sentence for the user."""


@dataclass(frozen=True)
class OpenFile:
    label: str
    path: str
    needs_server: bool = False
    # The element as read, written back unchanged while it is not edited. An
    # action the window built or edited has it empty (spec § 4.2).
    stored: str = ""


@dataclass(frozen=True)
class OpenUrl:
    label: str
    url: str
    with_port: bool = False
    needs_server: bool = False
    stored: str = ""


@dataclass(frozen=True)
class RunCommand:
    label: str
    argv: tuple[str, ...]
    needs_server: bool = False
    stored: str = ""


@dataclass(frozen=True)
class Broken:
    """An element that does not match the schema: kept, shown, never run."""

    stored: str
    reason: str


Action = OpenFile | OpenUrl | RunCommand


# --------------------------------------------------------------------------
# Reading and writing the stored shape (spec § 4.1)
# --------------------------------------------------------------------------


def parse(stored: tuple[str, ...]) -> tuple[Action | Broken, ...]:
    """One entry per stored element, in order. Never raises."""
    parsed: list[Action | Broken] = []
    for index, text in enumerate(stored):
        if index >= MAX_ACTIONS:
            parsed.append(
                Broken(
                    text,
                    Message(
                        counted(
                            "Core",
                            "more than %1 actions; only the first are used",
                            None,
                            MAX_ACTIONS,
                        ),
                        MAX_ACTIONS,
                    ),
                )
            )
            continue
        try:
            value = json.loads(text)
        except (TypeError, ValueError, RecursionError):
            parsed.append(
                Broken(text, Message(QT_TRANSLATE_NOOP("Core", "not valid JSON")))
            )
            continue
        try:
            parsed.append(_action(value, text))
        except _Invalid as refusal:
            parsed.append(Broken(text, why(refusal)))
    return tuple(parsed)


def store(actions: Sequence[Action | Broken]) -> tuple[str, ...]:
    """The canonical strings for `ProjectRecord.actions`. A `Broken` entry,
    and an action not edited since it was read, is written back as its
    `stored` text."""
    return tuple(action.stored or canonical_json(_fields(action)) for action in actions)


def at(stored: tuple[str, ...], index: int) -> Action | Broken | None:
    """The entry a menu `index` names, `Broken` ones counted; None when the
    list no longer reaches it (it changed under the click)."""
    parsed = parse(stored)
    return parsed[index] if 0 <= index < len(parsed) else None


def needs_server(action: Action) -> bool:
    """Whether the entry is usable only while the project is running."""
    return action.needs_server or (isinstance(action, OpenUrl) and action.with_port)


class _Invalid(Exception):
    pass


def _fields(action: Action | Broken) -> dict[str, object]:
    if isinstance(action, Broken):
        raise ValueError("a Broken entry is written back as its stored text")
    fields: dict[str, object] = {"label": action.label}
    if isinstance(action, OpenFile):
        fields.update(kind="open_file", path=action.path)
    elif isinstance(action, OpenUrl):
        fields.update(kind="open_url", url=action.url, with_port=action.with_port)
    else:
        fields.update(kind="run_command", argv=list(action.argv))
    fields["needs_server"] = action.needs_server
    return fields


def _action(value: object, text: str) -> Action:
    if not isinstance(value, dict):
        raise _Invalid(Message(QT_TRANSLATE_NOOP("Core", "not a JSON object")))
    label = _label(value.get("label"))
    kind = value.get("kind")
    if kind not in KINDS:
        raise _Invalid(
            Message(
                QT_TRANSLATE_NOOP("Core", "kind %1 is not one of %2"),
                quoted(kind),
                ", ".join(KINDS),
            )
        )
    server = _flag(value, "needs_server")
    if kind == "open_file":
        return OpenFile(
            label, _text(value.get("path"), "path", MAX_PATH_CHARS), server, text
        )
    if kind == "open_url":
        url = value.get("url")
        with_port = _flag(value, "with_port")
        reason = url_refusal(url, with_port)
        if reason is not None:
            raise _Invalid(reason)
        # `url_refusal` passed it, so it is text.
        return OpenUrl(label, str(url), with_port, server, text)
    argv = value.get("argv")
    if not isinstance(argv, list) or not 1 <= len(argv) <= MAX_ARGV:
        raise _Invalid(
            Message(
                counted(
                    "Core", "argv must be a list of 1 to %1 strings", None, MAX_ARGV
                ),
                MAX_ARGV,
            )
        )
    element = Message(QT_TRANSLATE_NOOP("Core", "an argv element"))
    return RunCommand(
        label,
        tuple(_text(arg, element, MAX_ARG_CHARS) for arg in argv),
        server,
        text,
    )


def _label(value: object) -> str:
    if not isinstance(value, str):
        raise _Invalid(
            Message(QT_TRANSLATE_NOOP("Core", "label is missing or not text"))
        )
    label = value.strip()
    if not 1 <= len(label) <= MAX_LABEL_CHARS:
        raise _Invalid(
            Message(
                counted(
                    "Core", "label must be 1 to %1 characters", None, MAX_LABEL_CHARS
                ),
                MAX_LABEL_CHARS,
            )
        )
    # A control character forges a line in the log's marker; a format
    # character can reverse what is drawn after it in the menu.
    if any(unicodedata.category(char) in ("Cc", "Cf") for char in label):
        raise _Invalid(
            Message(
                QT_TRANSLATE_NOOP("Core", "label holds a control or format character")
            )
        )
    return label


def _text(value: object, what: str, limit: int) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= limit:
        raise _Invalid(
            Message(
                counted("Core", "%1 must be text of 1 to %2 characters", None, limit),
                what,
                limit,
            )
        )
    if "\0" in value:
        raise _Invalid(
            Message(QT_TRANSLATE_NOOP("Core", "%1 holds a NUL character"), what)
        )
    return value


def _flag(value: dict[str, object], key: str) -> bool:
    flag = value.get(key, False)
    # `type`, not `isinstance`: the file is hand-editable, and 1 is not true.
    if type(flag) is not bool:
        raise _Invalid(
            Message(QT_TRANSLATE_NOOP("Core", "%1 must be true or false"), key)
        )
    return flag


def url_refusal(url: object, with_port: bool) -> str | None:
    """Why `url` is not a page an entry may open, or None (spec § 4.3)."""
    if not isinstance(url, str) or not 1 <= len(url) <= MAX_URL_CHARS:
        return Message(
            counted(
                "Core", "%1 must be text of 1 to %2 characters", None, MAX_URL_CHARS
            ),
            "url",
            MAX_URL_CHARS,
        )
    parsed = QUrl(url, QUrl.ParsingMode.StrictMode)
    if not parsed.isValid():
        return Message(QT_TRANSLATE_NOOP("Core", "url is not a valid web address"))
    if parsed.scheme().lower() not in ("http", "https"):
        return Message(
            QT_TRANSLATE_NOOP("Core", "url must start with http:// or https://")
        )
    if not parsed.host():
        return Message(QT_TRANSLATE_NOOP("Core", "url names no host"))
    if parsed.userName() or parsed.password():
        return Message(QT_TRANSLATE_NOOP("Core", "url carries a user name or password"))
    if with_port and parsed.port() != -1:
        return Message(
            QT_TRANSLATE_NOOP(
                "Core", "url names a port, and the project's port was asked for"
            )
        )
    return None


# --------------------------------------------------------------------------
# Using an entry (spec §§ 4.3, 4.4, 4.7)
# --------------------------------------------------------------------------


def build_url(action: OpenUrl, port: int | None) -> QUrl:
    """The page to open. The port is set with `QUrl.setPort`, never written
    into the text (INV-3). Raises `ActionRefused`."""
    reason = url_refusal(action.url, action.with_port)
    if reason is not None:
        raise ActionRefused(reason)
    url = QUrl(action.url, QUrl.ParsingMode.StrictMode)
    if action.with_port:
        if port is None:
            raise ActionRefused(
                Message(
                    QT_TRANSLATE_NOOP(
                        "Core", "the project has no port to open the page on"
                    )
                )
            )
        url.setPort(port)
    return url


def resolve_file(project: Path, action: OpenFile) -> Path:
    """The existing path inside the project to open; raises `ActionRefused`.

    The path returned is resolved, so the window opens what was checked: a
    symlink swapped after this reaches no file the check did not see. A path on a
    dead network share is refused too: the window's own thread waits for this.
    """
    try:
        return boundedpath.ask(
            f"{project}: {action.path}", lambda: _checked_target(project, action)
        )
    except TimeoutError:
        raise ActionRefused(
            Message(
                QT_TRANSLATE_NOOP("Core", "%1 did not answer in time"),
                quoted(action.path),
            )
        ) from None


def _checked_target(project: Path, action: OpenFile) -> Path:
    """`resolve_file`'s checks, with no time limit."""
    root = Path(project).resolve()
    written = Path(action.path)
    joined = written if written.is_absolute() else root / written
    shown = quoted(action.path)
    try:
        resolved = joined.resolve(strict=True)
    except (OSError, RuntimeError):
        raise ActionRefused(
            Message(QT_TRANSLATE_NOOP("Core", "%1 does not exist"), shown)
        ) from None
    if os.path.commonpath([root, resolved]) != str(root):
        raise ActionRefused(
            Message(QT_TRANSLATE_NOOP("Core", "%1 is outside the project"), shown)
        )
    try:
        mode = resolved.stat().st_mode
    except OSError as exc:
        raise ActionRefused(
            Message(
                QT_TRANSLATE_NOOP("Core", "%1 cannot be read (%2)"), shown, exc.strerror
            )
        ) from None
    if stat.S_ISDIR(mode):
        return resolved
    if not stat.S_ISREG(mode):
        raise ActionRefused(
            Message(
                QT_TRANSLATE_NOOP("Core", "%1 is neither a folder nor a regular file"),
                shown,
            )
        )
    # A desktop entry runs its Exec line when opened, and an executable file
    # may be run by the file manager: opening either is running it. A file
    # whose head cannot be read cannot be shown not to be a desktop entry.
    try:
        desktop_entry = _is_desktop_entry(resolved)
    except OSError as exc:
        raise ActionRefused(
            Message(
                QT_TRANSLATE_NOOP("Core", "%1 cannot be read (%2)"), shown, exc.strerror
            )
        ) from None
    if desktop_entry:
        raise ActionRefused(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core", "%1 is a desktop entry, which opening would run"
                ),
                shown,
            )
        )
    if mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH):
        raise ActionRefused(
            Message(
                QT_TRANSLATE_NOOP("Core", "%1 is executable, which opening could run"),
                shown,
            )
        )
    return resolved


def _is_desktop_entry(path: Path) -> bool:
    """By name, by the MIME database, and by content.

    The content check is not redundant: `QMimeDatabase` reads the system's
    shared-mime-info, and where that is missing or hidden (measured under the
    tests' pinned `XDG_DATA_DIRS`) an extensionless desktop entry reads as
    plain text. A desktop entry's first line that is neither blank nor a
    comment is its `[Desktop Entry]` group header. Raises `OSError` when the
    head cannot be read.
    """
    if path.name.lower().endswith(".desktop"):
        return True
    if QMimeDatabase().mimeTypeForFile(str(path)).inherits("application/x-desktop"):
        return True
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as file:
        # None from a pipe with nothing in it.
        head = file.read(_DESKTOP_HEAD_BYTES) or b""
    cut = len(head) == _DESKTOP_HEAD_BYTES
    lines = head.splitlines()
    for number, line in enumerate(lines, 1):
        text = line.strip()
        if text and not text.startswith(b"#"):
            if cut and number == len(lines):
                return _DESKTOP_HEADER.startswith(text)
            return text == _DESKTOP_HEADER
    # Comments as far as this looks: what follows them could be the header.
    return cut


_DESKTOP_HEADER = b"[Desktop Entry]"
_DESKTOP_HEAD_BYTES = 64 * 1024


def command_fingerprint(project: Path, argv: tuple[str, ...]) -> str:
    """What confirming a command binds to: the exact argv, the bytes of every
    argument that names a file of the project, and those of the files that
    decide what it runs without being named (`trust.deciding_files`).

    Those are taken whole, unlike a launcher's `package.json`: a command may be
    `npm start` or `npm run x -- --all`, and a question more costs less than
    reading npm's arguments wrongly.

    Each file meets `validate_launcher`'s refusals first, so a script
    another account can rewrite is refused (`LauncherRefused`), never
    fingerprinted. The one link allowed out of the project is the `python` of an
    environment inside it, as the program (`trust.environment_python`).
    `trust.launcher_confirmation` is not reused: it hashes a file only for
    `./script` and `<interpreter> <file>`, so `python3 refresh.py --all` would
    bind to its argv alone.
    """
    digest = hashlib.sha256()
    for argument in argv:
        digest.update(argument.encode("utf-8", "surrogateescape"))
        digest.update(b"\0")
    refuse_two_readings(project, argv)
    program = Path(argv[0]).name
    for index, argument in enumerate(argv):
        named = _own_file(project, as_node_finds(project, program, argument))
        environment = (
            environment_python(project, named)
            if index == 0 and named is not None
            else None
        )
        if environment is not None:
            settings, interpreter = environment
            digest.update(framed(b"environment", interpreter))
            digest.update(framed(b"settings", _checked(project, settings)))
        elif named is not None:
            digest.update(framed(f"file {index}".encode(), _checked(project, named)))
    for name in deciding_files(project, argv):
        named = _own_file(project, name)
        marker = os.fsencode(name)
        if named is not None:
            digest.update(framed(marker, _checked(project, named)))
        else:
            digest.update(framed(b"no " + marker, b""))
    return digest.hexdigest()


def command_fingerprints(
    project: Path, commands: Iterable[tuple[str, ...]]
) -> dict[tuple[str, ...], str]:
    """`command_fingerprint` of each of `commands`, asked together within a time
    limit. One that is refused, or whose files did not answer, is left out."""

    def asked(argv: tuple[str, ...]) -> str | None:
        try:
            return command_fingerprint(project, argv)
        except (LauncherRefused, OSError):
            return None

    questions = {boundedpath.files_question(project, argv): argv for argv in commands}
    answers = boundedpath.ask_all(
        {about: partial(asked, argv) for about, argv in questions.items()},
        boundedpath.FILES_SECONDS,
    )
    return {questions[about]: found for about, found in answers.items() if found}


def _own_file(project: Path, argument: str) -> Path | None:
    """The regular file `argument` names from the project's folder, where it is
    the project's: written inside it, or found inside it once links are
    followed. As the system finds it, so a `..` is applied after a link."""
    root = project.resolve()
    named = root / argument
    try:
        if not stat.S_ISREG(os.stat(named).st_mode):
            return None
    except OSError as exc:
        # Not a path, or the path of nothing. Long text is an argument like
        # any other, and is over the limit of a path.
        if exc.errno in (
            errno.ENOENT,
            errno.ENOTDIR,
            errno.ELOOP,
            errno.ENAMETOOLONG,
        ):
            return None
        raise
    written = Path(os.path.normpath(named))
    places = ((written, root), (written, project), (named.resolve(), root))
    return named if any(path.is_relative_to(base) for path, base in places) else None


def _checked(project: Path, path: Path) -> bytes:
    """The bytes of a file a confirmation covers; raises `LauncherRefused`."""
    target = validate_launcher(project, path)
    content = bounded_regular_bytes(target)
    if content is None:
        raise LauncherRefused(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core",
                    "%1 is unreadable, so a change to it could not re-arm "
                    "the confirmation",
                ),
                target,
            )
        )
    return content
