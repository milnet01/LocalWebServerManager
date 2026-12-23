"""The user's own colour themes: the file format, its checks, and the app's folder.

Core module — QtCore alone, for the desktop's bin and for marking sentences
(`docs/standards/coding-overrides.md § O1`).

A theme file is something a user wrote by hand or was sent by a stranger, so
nothing in it is trusted. What leaves this module is a cleaned name, one bool
and "#rrggbb" strings that matched `_COLOUR`; every other value in the file is
ignored or refused, and never repeated unless it is a string. Whether the
colours can be READ together is `contrast.shortfalls`' question, which warns and
never refuses.

Contract: `docs/specs/LWSM-1630-custom-themes.md`.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QT_TRANSLATE_NOOP, QFile

from lwsm import applog
from lwsm.configfile import (
    BoundedReasons,
    ConfigFileError,
    ConfigFileNotDurable,
    JsonFileRefused,
    clean_display_text,
    display_text,
    load_json_object,
    quoted,
    write_atomically,
)
from lwsm.message import Message, counted
from lwsm.registry import default_projects_path

log = applog.get_logger(__name__)

SCHEMA_VERSION = 1
# Fits a menu entry at 200 % text.
MAX_THEME_NAME_CHARS = 40
# Keeps the Theme menu usable at 200 % text.
MAX_STORED_THEMES = 20
# How many problems, or ignored keys, one file reports.
MAX_REASONS = 20

# Every colour field of `theme.Theme`, in its order
# (`tests/test_theme.py` compares the two).
TOKENS: tuple[str, ...] = (
    "window",
    "base",
    "alt_base",
    "text",
    "muted_text",
    "accent",
    "accent_soft",
    "attention",
    "border",
    "state_running",
    "state_starting",
    "state_wrong_port",
    "state_foreign",
    "state_blocked",
    "state_failed",
    "state_stopped",
    "state_unknown",
)

# A token added to `TOKENS` after the first version, and the first-version token
# whose colour stands in for it in a file that lacks it. Without an entry here,
# every theme file already written would be refused.
FALLBACKS: Mapping[str, str] = {}

_TOP_LEVEL_KEYS = ("schema_version", "name", "is_dark", "colours")
# The spelling most people try first: named, never read.
_MISSPELT_COLOURS = "colors"
# One of these says a file was meant as a theme. `schema_version` does not:
# every file this app writes holds it.
_TELLING_KEYS = ("name", "is_dark", "colours", _MISSPELT_COLOURS)
# Unicode NFC joins at most four characters into one, so a longer name stays
# longer than `MAX_THEME_NAME_CHARS` once joined.
_MAX_UNJOINED_NAME_CHARS = 4 * MAX_THEME_NAME_CHARS
_COLOUR = re.compile(r"\A#[0-9a-fA-F]{6}\Z")
_FILE_SUFFIX = ".json"
# No built-in id starts with it.
IMPORTED_ID_PREFIX = "user-"


@dataclass(frozen=True)
class ThemeFile:
    """A theme as its file gives it, checked."""

    name: str
    is_dark: bool
    colours: Mapping[str, str]  # exactly TOKENS, each "#rrggbb" in lower case

    @property
    def theme_id(self) -> str:
        """The id the settings store: the same for one name on every computer.

        A digest, because a name may be in any script and an id may not
        (`settings.THEME_ID_CHARSET`).
        """
        digest = hashlib.sha256(self.name.casefold().encode("utf-8")).hexdigest()
        return IMPORTED_ID_PREFIX + digest[:16]

    @property
    def file_name(self) -> str:
        """The one name this theme is stored under in the themes folder."""
        return self.theme_id + _FILE_SUFFIX


class ThemeRefused(ConfigFileError):
    """A theme file that cannot be used, with a plain sentence per problem."""

    def __init__(self, reasons: Iterable[str]) -> None:
        self.reasons = tuple(reasons)  # never empty
        super().__init__(" ".join(self.reasons))


def parse_theme(document: object) -> tuple[ThemeFile, tuple[str, ...]]:
    """The theme and its notes, or `ThemeRefused` with every reason found.

    A note names something ignored or filled in. `document` is any value
    `json.loads` returns.
    """
    return _parse(document, repeated=())


def read_theme(path: Path) -> tuple[ThemeFile, tuple[str, ...]]:
    """`parse_theme` on the file at `path`, refusing a repeated key.

    Every failure, a missing file included, is `ThemeRefused`.
    """
    try:
        loaded = load_json_object(path)
    except JsonFileRefused as exc:
        raise ThemeRefused([_why_not_json(exc)]) from exc
    except (OSError, ValueError) as exc:
        # A missing file, or a path no file can have (one holding a NUL).
        raise ThemeRefused([_cannot_be_read(exc)]) from exc
    return _parse(loaded.data, repeated=loaded.duplicate_keys)


def _why_not_json(refusal: JsonFileRefused) -> str:
    """The sentence for a file `configfile.load_json_object` refused."""
    cause = refusal.cause
    if refusal.stage == "not_utf8":
        return Message(
            QT_TRANSLATE_NOOP("Core", "The file is not saved as UTF-8 text.")
        )
    if isinstance(cause, json.JSONDecodeError):
        # The reader notices a missing comma only at what follows it.
        if cause.lineno > 1:
            return Message(
                QT_TRANSLATE_NOOP(
                    "Core",
                    "The file has a typing mistake near line %1, or the line "
                    "above it, often a missing or extra comma or quote mark.",
                ),
                cause.lineno,
            )
        return Message(
            QT_TRANSLATE_NOOP(
                "Core",
                "The file has a typing mistake near line %1, often a missing "
                "or extra comma or quote mark.",
            ),
            cause.lineno,
        )
    if refusal.stage == "unparseable":
        return Message(
            QT_TRANSLATE_NOOP("Core", "The file holds something no theme file needs.")
        )
    if refusal.stage == "not_object":
        return Message(QT_TRANSLATE_NOOP("Core", "This is not a theme file."))
    return _cannot_be_read(cause)


def _cannot_be_read(cause: BaseException | None) -> str:
    why = cause.strerror if isinstance(cause, OSError) and cause.strerror else cause
    return Message(QT_TRANSLATE_NOOP("Core", "The file cannot be read: %1."), why)


def _parse(
    document: object, repeated: tuple[str, ...]
) -> tuple[ThemeFile, tuple[str, ...]]:
    if not isinstance(document, dict) or not any(
        key in document for key in _TELLING_KEYS
    ):
        raise ThemeRefused(
            [Message(QT_TRANSLATE_NOOP("Core", "This is not a theme file."))]
        )
    version = document.get("schema_version")
    # `type`, not `isinstance`: `true` is an `int` to Python.
    if type(version) is int and version > SCHEMA_VERSION:
        # Alone: what a later format means by the rest is not known here.
        raise ThemeRefused(
            [
                Message(
                    QT_TRANSLATE_NOOP(
                        "Core", "This theme was made for a newer version of this app."
                    )
                )
            ]
        )

    refused = BoundedReasons(
        MAX_REASONS, counted("Core", "And %1 more problem(s).", None, 0)
    )
    notes = BoundedReasons(
        MAX_REASONS, counted("Core", "And %1 more ignored.", None, 0)
    )
    # The file chose its keys, so each is cleaned and cut before it is shown.
    for key in dict.fromkeys(repeated):
        refused.note(
            Message(
                QT_TRANSLATE_NOOP("Core", "“%1” is given twice."), display_text(key)
            )
        )
    if "schema_version" not in document:
        refused.note(Message(QT_TRANSLATE_NOOP("Core", "“schema_version” is missing.")))
    elif type(version) is not int or version != SCHEMA_VERSION:
        refused.note(
            Message(
                QT_TRANSLATE_NOOP("Core", "“schema_version” must be the number %1."),
                SCHEMA_VERSION,
            )
        )
    name = _read_name(document, refused)
    is_dark = document.get("is_dark")
    if "is_dark" not in document:
        refused.note(Message(QT_TRANSLATE_NOOP("Core", "“is_dark” is missing.")))
    elif type(is_dark) is not bool:
        refused.note(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core", "“is_dark” must be true or false, without quote marks."
                )
            )
        )
    colours = _read_colours(_colours_object(document, refused), refused, notes)
    for key in document:
        if key not in _TOP_LEVEL_KEYS:
            notes.note(
                Message(
                    QT_TRANSLATE_NOOP(
                        "Core", "“%1” is not part of a theme and was ignored."
                    ),
                    display_text(key),
                )
            )

    reasons = refused.close()
    if reasons:
        raise ThemeRefused(reasons)
    return ThemeFile(name, bool(is_dark), colours), tuple(notes.close())


def _colours_object(
    document: Mapping[str, object], refused: BoundedReasons
) -> Mapping[str, object] | None:
    """The object holding the colours, or None, noting in `refused` what is wrong.

    A misspelt one is refused and still returned, so the mistakes inside it are
    named in the same go.
    """
    key = "colours"
    if key not in document:
        if _MISSPELT_COLOURS not in document:
            refused.note(Message(QT_TRANSLATE_NOOP("Core", "“colours” is missing.")))
            return None
        key = _MISSPELT_COLOURS
        refused.note(
            Message(
                QT_TRANSLATE_NOOP("Core", "“%1” must be spelled “colours” here."),
                _MISSPELT_COLOURS,
            )
        )
    value = document[key]
    if isinstance(value, dict):
        return value
    refused.note(
        Message(
            QT_TRANSLATE_NOOP("Core", "“%1” must hold the colours, between { and }."),
            key,
        )
    )
    return None


def _read_name(document: Mapping[str, object], refused: BoundedReasons) -> str:
    """The cleaned name, noting in `refused` why it cannot be used."""
    if "name" not in document:
        refused.note(Message(QT_TRANSLATE_NOOP("Core", "“name” is missing.")))
        return ""
    value = document["name"]
    if not isinstance(value, str):
        refused.note(
            Message(QT_TRANSLATE_NOOP("Core", "“name” must be text in quote marks."))
        )
        return ""
    name = " ".join(clean_display_text(value).split())
    # Refused, never cut: two cut names could become one theme. Bounded before
    # joining too, which some Python versions do slowly on a hostile name.
    if len(name) <= _MAX_UNJOINED_NAME_CHARS:
        name = unicodedata.normalize("NFC", name)
    if len(name) > MAX_THEME_NAME_CHARS:
        refused.note(
            Message(
                counted(
                    "Core",
                    "“name” is longer than %1 characters.",
                    None,
                    MAX_THEME_NAME_CHARS,
                ),
                MAX_THEME_NAME_CHARS,
            )
        )
    elif not any(character.isalnum() for character in name):
        refused.note(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core", "“name” must hold at least one letter or digit."
                )
            )
        )
    return name


def _read_colours(
    given: Mapping[str, object] | None, refused: BoundedReasons, notes: BoundedReasons
) -> dict[str, str]:
    """Each of `TOKENS` with its colour, in order, leaving out any refused."""
    read: dict[str, str] = {}
    if given is None:
        return read
    for token in TOKENS:
        if token not in given:
            if token not in FALLBACKS:
                refused.note(
                    Message(
                        QT_TRANSLATE_NOOP("Core", "The colour “%1” is missing."), token
                    )
                )
            continue
        value = given[token]
        if isinstance(value, str) and _COLOUR.match(value):
            read[token] = value.lower()
            continue
        # Only a string is shown: `repr` of a deeply nested value can fail.
        refused.note(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core",
                    "The colour “%1” is %2; write it as # and six digits or "
                    'letters a to f, in quote marks, such as "#1b2a44".',
                ),
                token,
                quoted(value),
            )
            if isinstance(value, str)
            else Message(
                QT_TRANSLATE_NOOP(
                    "Core",
                    "The colour “%1” is not text; write it as # and six digits "
                    'or letters a to f, in quote marks, such as "#1b2a44".',
                ),
                token,
            )
        )
    for token, stand_in in FALLBACKS.items():
        if token not in given and stand_in in read:
            read[token] = read[stand_in]
            notes.note(
                Message(
                    QT_TRANSLATE_NOOP(
                        "Core", "The colour “%1” is missing, so “%2” is used."
                    ),
                    token,
                    stand_in,
                )
            )
    for key in given:
        if key not in TOKENS:
            notes.note(
                Message(
                    QT_TRANSLATE_NOOP(
                        "Core", "The colour “%1” is not used and was ignored."
                    ),
                    display_text(key),
                )
            )
    return {token: read[token] for token in TOKENS if token in read}


def theme_payload(theme: ThemeFile) -> dict[str, object]:
    """The JSON object a theme file holds, in the order the guide shows."""
    return {
        "schema_version": SCHEMA_VERSION,
        "name": theme.name,
        "is_dark": theme.is_dark,
        "colours": {token: theme.colours[token] for token in TOKENS},
    }


def write_theme(path: Path, theme: ThemeFile, *, sweep_stale: bool = True) -> None:
    """Write `theme` at `path`, indented so a person can edit it.

    `sweep_stale=False` is for a folder the user chose
    (`configfile.write_atomically`).
    """
    text = json.dumps(theme_payload(theme), indent=2, ensure_ascii=False) + "\n"
    write_atomically(
        path, text.encode("utf-8"), prefix=".theme-", sweep_stale=sweep_stale
    )


def default_themes_path() -> Path:
    """The `themes` folder beside `projects.json`.

    Raises `RegistryError` on a machine with no home folder, as
    `settings.default_settings_path` does.
    """
    return default_projects_path().with_name("themes")


@dataclass(frozen=True)
class RefusedFile:
    """A file in the themes folder that is not used, and why."""

    file_name: str
    reason: str


@dataclass(frozen=True)
class Replaced:
    """What saving a theme would write over."""

    shown: str  # the theme's name, or the file's when it holds no usable theme
    is_theme: bool


class ThemeStore:
    """The imported themes, each in `<theme_id>.json` in one folder.

    Read once, when made. `save` and `remove` change the folder first and
    memory after, so a failure leaves the two agreeing. The user can change the
    folder meanwhile, so `replaced_by` and `may_be_only_copy` read it again.
    """

    def __init__(self, directory: Path) -> None:
        """Read the folder. Never raises: a broken theme must not stop the app."""
        self._directory = directory
        self.themes: dict[str, ThemeFile] = {}  # by theme_id
        self.refused: tuple[RefusedFile, ...] = ()
        # Why the folder could not be read, or None.
        self.unread: str | None = None
        try:
            names = self._file_names()
        except OSError as exc:
            log.warning("the themes folder could not be read: %s", exc)
            self.unread = Message(
                QT_TRANSLATE_NOOP(
                    "Core",
                    "The folder of your own themes, %1, could not be read, so they "
                    "are not in the list: %2",
                ),
                display_text(str(directory)),
                exc.strerror or exc,
            )
            names = []
        self.not_read = tuple(
            RefusedFile(
                name,
                Message(
                    counted(
                        "Core",
                        "It was not read: the app reads only %1 theme files.",
                        None,
                        MAX_STORED_THEMES,
                    ),
                    MAX_STORED_THEMES,
                ),
            )
            for name in names[MAX_STORED_THEMES:]
        )
        refused: list[RefusedFile] = []
        for name in names[:MAX_STORED_THEMES]:
            try:
                theme, _notes = read_theme(directory / name)
            except ThemeRefused as exc:
                refused.append(RefusedFile(name, exc.reasons[0]))
                for reason in exc.reasons:
                    log.warning("theme file %s: %s", quoted(name), reason)
                continue
            if name != theme.file_name:
                reason = Message(
                    QT_TRANSLATE_NOOP(
                        "Core",
                        "Its name was changed by hand, or it was copied here; "
                        "use Import a theme.",
                    )
                )
                refused.append(RefusedFile(name, reason))
                log.warning("theme file %s: %s", quoted(name), reason)
                continue
            self.themes[theme.theme_id] = theme
        self.refused = tuple(refused)

    def _file_names(self) -> list[str]:
        """The folder's theme files, sorted; none when there is no folder."""
        try:
            names = os.listdir(self._directory)
        except FileNotFoundError:
            return []
        return sorted(name for name in names if name.endswith(_FILE_SUFFIX))

    def save(self, theme: ThemeFile) -> None:
        """Write `theme`, replacing the one of that name. `replaced_by` says
        beforehand what that is.

        Raises `ConfigFileError` when it was not written, and its subclass
        `ConfigFileNotDurable` when it was, with only a crash in doubt.
        """
        try:
            names = self._file_names()
        except OSError as exc:
            raise ConfigFileError(
                Message(
                    QT_TRANSLATE_NOOP("Core", "%1: cannot be read (%2)"),
                    quoted(str(self._directory)),
                    exc.strerror or exc,
                )
            ) from exc
        if theme.file_name not in names and len(names) >= MAX_STORED_THEMES:
            too_many = len(names) - MAX_STORED_THEMES + 1
            raise ConfigFileError(
                Message(
                    counted(
                        "Core",
                        "The app keeps at most %1 theme files, and there are %2. "
                        "Remove one first, under Settings > Theme > Remove a theme.",
                        None,
                        MAX_STORED_THEMES,
                    ),
                    MAX_STORED_THEMES,
                    len(names),
                )
                if too_many == 1
                else Message(
                    counted(
                        "Core",
                        "The app keeps at most %1 theme files, and there are %2. "
                        "Remove %3 first, under Settings > Theme > Remove a theme.",
                        None,
                        MAX_STORED_THEMES,
                    ),
                    MAX_STORED_THEMES,
                    len(names),
                    too_many,
                )
            )
        try:
            write_theme(self._directory / theme.file_name, theme)
        except ConfigFileNotDurable:
            self._keep(theme)
            raise
        self._keep(theme)

    def _keep(self, theme: ThemeFile) -> None:
        self.themes[theme.theme_id] = theme
        self._forget_refusal(theme.file_name)

    def _forget_refusal(self, file_name: str) -> None:
        def others(entries: tuple[RefusedFile, ...]) -> tuple[RefusedFile, ...]:
            return tuple(entry for entry in entries if entry.file_name != file_name)

        self.refused = others(self.refused)
        self.not_read = others(self.not_read)

    def replaced_by(self, theme: ThemeFile) -> Replaced | None:
        """What saving `theme` would lose, or None: nothing, or the same theme."""
        kept = self.themes.get(theme.theme_id)
        path = self._directory / theme.file_name
        if not os.path.lexists(path):
            stored, unused = kept, False
        else:
            try:
                stored, notes = read_theme(path)
            except ThemeRefused:
                stored, notes = None, ()
            if stored is None or stored.theme_id != theme.theme_id:
                return Replaced(theme.file_name, is_theme=False)
            # A note is something the file holds that a save would drop.
            unused = bool(notes)
        if not unused and stored in (None, theme) and kept in (None, theme):
            return None
        # The menu shows the kept one, so its spelling is the one known.
        return Replaced((kept or stored or theme).name, is_theme=True)

    def may_be_only_copy(self, file_name: str) -> bool:
        """Whether a file holds anything but a theme the app wrote and uses.

        The user may have written it, or changed it since, so there may be no
        other copy of it.
        """
        path = self._directory / file_name
        if not os.path.lexists(path):
            return False
        kept = self.themes.get(file_name.removesuffix(_FILE_SUFFIX))
        try:
            return kept is None or read_theme(path) != (kept, ())
        except ThemeRefused:
            return True

    def remove(self, file_name: str) -> None:
        """Take one file out of the folder; one already gone counts as removed.

        A theme the app wrote is deleted. A file that may be the only copy goes
        to the desktop's bin, and stays where it is when the bin refuses it. A
        symlink is itself removed, never what it points to.
        """
        if Path(file_name).name != file_name:
            raise ConfigFileError(
                Message(
                    QT_TRANSLATE_NOOP("Core", "%1: is not a file in the folder"),
                    quoted(file_name),
                )
            )
        path = self._directory / file_name
        if self.may_be_only_copy(file_name):
            _move_to_bin(path)
        else:
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                raise ConfigFileError(
                    Message(
                        QT_TRANSLATE_NOOP("Core", "%1: could not be deleted (%2)"),
                        quoted(file_name),
                        exc.strerror or exc,
                    )
                ) from exc
        self.themes.pop(file_name.removesuffix(_FILE_SUFFIX), None)
        self._forget_refusal(file_name)


def _move_to_bin(path: Path) -> None:
    """Put `path` in the desktop's bin, or raise `ConfigFileError`."""
    moving = QFile(str(path))
    if not moving.moveToTrash():
        log.warning(
            "%s was not moved to the bin: %s", quoted(path.name), moving.errorString()
        )
        raise ConfigFileError(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core", "The desktop's bin did not take %1, so nothing was deleted."
                ),
                quoted(path.name),
            )
        )
