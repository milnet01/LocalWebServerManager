"""The user's own colour themes: the file format, its checks, and the app's folder.

Core module — no Qt at all (`docs/standards/coding-overrides.md § O1`).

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
_COLOUR = re.compile(r"\A#[0-9a-fA-F]{6}\Z")
_FILE_SUFFIX = ".json"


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
        return f"user-{digest[:16]}"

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
        return "The file is not saved as UTF-8 text."
    if isinstance(cause, json.JSONDecodeError):
        return (
            f"The file has a typing mistake near line {cause.lineno}, often a "
            "missing or extra comma or quote mark."
        )
    if refusal.stage == "unparseable":
        return "The file holds something no theme file needs."
    if refusal.stage == "not_object":
        return "This is not a theme file."
    return _cannot_be_read(cause)


def _cannot_be_read(cause: BaseException | None) -> str:
    why = cause.strerror if isinstance(cause, OSError) and cause.strerror else cause
    return f"The file cannot be read: {why}."


def _parse(
    document: object, repeated: tuple[str, ...]
) -> tuple[ThemeFile, tuple[str, ...]]:
    if not isinstance(document, dict) or not isinstance(document.get("colours"), dict):
        raise ThemeRefused(["This is not a theme file."])
    version = document.get("schema_version")
    # `type`, not `isinstance`: `true` is an `int` to Python.
    if type(version) is int and version > SCHEMA_VERSION:
        # Alone: what a later format means by the rest is not known here.
        raise ThemeRefused(["This theme was made for a newer version of this app."])

    refused = BoundedReasons(MAX_REASONS, "And {count} more problems.")
    notes = BoundedReasons(MAX_REASONS, "And {count} more were ignored.")
    for key in dict.fromkeys(repeated):
        refused.note(f"{_named(key)} is given twice.")
    if "schema_version" not in document:
        refused.note("“schema_version” is missing.")
    elif type(version) is not int or version != SCHEMA_VERSION:
        refused.note(f"“schema_version” must be the number {SCHEMA_VERSION}.")
    name = _read_name(document, refused)
    is_dark = document.get("is_dark")
    if "is_dark" not in document:
        refused.note("“is_dark” is missing.")
    elif type(is_dark) is not bool:
        refused.note("“is_dark” must be true or false, without quote marks.")
    colours = _read_colours(document["colours"], refused, notes)
    for key in document:
        if key not in _TOP_LEVEL_KEYS:
            notes.note(f"{_named(key)} is not part of a theme and was ignored.")

    reasons = refused.close()
    if reasons:
        raise ThemeRefused(reasons)
    return ThemeFile(name, bool(is_dark), colours), tuple(notes.close())


def _named(key: str) -> str:
    """A key as a reason shows it. The file chose it, so it is cleaned and cut."""
    return f"“{display_text(key)}”"


def _read_name(document: Mapping[str, object], refused: BoundedReasons) -> str:
    """The cleaned name, noting in `refused` why it cannot be used."""
    if "name" not in document:
        refused.note("“name” is missing.")
        return ""
    value = document["name"]
    if not isinstance(value, str):
        refused.note("“name” must be text in quote marks.")
        return ""
    name = unicodedata.normalize("NFC", " ".join(clean_display_text(value).split()))
    if not any(character.isalnum() for character in name):
        refused.note("“name” must hold at least one letter or digit.")
    # Refused, never cut: two cut names could become one theme.
    if len(name) > MAX_THEME_NAME_CHARS:
        refused.note(f"“name” is longer than {MAX_THEME_NAME_CHARS} characters.")
    return name


def _read_colours(
    given: Mapping[str, object], refused: BoundedReasons, notes: BoundedReasons
) -> dict[str, str]:
    """Each of `TOKENS` with its colour, in order, leaving out any refused."""
    read: dict[str, str] = {}
    for token in TOKENS:
        if token not in given:
            if token not in FALLBACKS:
                refused.note(f"The colour “{token}” is missing.")
            continue
        value = given[token]
        if isinstance(value, str) and _COLOUR.match(value):
            read[token] = value.lower()
            continue
        # Only a string is shown: `repr` of a deeply nested value can fail.
        what = f"is {quoted(value)}" if isinstance(value, str) else "is not text"
        refused.note(
            f"The colour “{token}” {what}; write it as # and six digits or "
            'letters a to f, in quote marks, such as "#1b2a44".'
        )
    for token, stand_in in FALLBACKS.items():
        if token not in given and stand_in in read:
            read[token] = read[stand_in]
            notes.note(f"The colour “{token}” is missing, so “{stand_in}” is used.")
    for key in given:
        if key not in TOKENS:
            notes.note(f"The colour {_named(key)} is not used and was ignored.")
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


class ThemeStore:
    """The imported themes, each in `<theme_id>.json` in one folder.

    Read once, when made. `save` and `remove` change the folder first and
    memory after, so a failure leaves the two agreeing.
    """

    def __init__(self, directory: Path) -> None:
        """Read the folder. Never raises: a broken theme must not stop the app."""
        self._directory = directory
        self.themes: dict[str, ThemeFile] = {}  # by theme_id
        self.refused: tuple[RefusedFile, ...] = ()
        try:
            names = self._file_names()
        except OSError as exc:
            log.warning("the themes folder could not be read: %s", exc)
            names = []
        self.not_read = max(0, len(names) - MAX_STORED_THEMES)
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
                reason = (
                    "Its name was changed by hand, or it was copied here; use "
                    "Import a theme."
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
        """Write `theme`, replacing the one of that name.

        Raises `ConfigFileError` when it was not written, and its subclass
        `ConfigFileNotDurable` when it was, with only a crash in doubt.
        """
        try:
            names = self._file_names()
        except OSError as exc:
            raise ConfigFileError(
                f"{quoted(str(self._directory))}: cannot be read "
                f"({exc.strerror or exc})"
            ) from exc
        if theme.file_name not in names and len(names) >= MAX_STORED_THEMES:
            raise ConfigFileError(
                f"there are already {len(names)} imported themes, and the most is "
                f"{MAX_STORED_THEMES}; remove one first"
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
        self.refused = tuple(
            entry for entry in self.refused if entry.file_name != file_name
        )

    def remove(self, file_name: str) -> None:
        """Delete one file of the folder; one already gone counts as deleted.

        A symlink is itself deleted, never what it points to.
        """
        if Path(file_name).name != file_name:
            raise ConfigFileError(f"{quoted(file_name)}: is not a file in the folder")
        try:
            os.unlink(self._directory / file_name)
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise ConfigFileError(
                f"{quoted(file_name)}: could not be deleted ({exc.strerror or exc})"
            ) from exc
        self.themes.pop(file_name.removesuffix(_FILE_SUFFIX), None)
        self._forget_refusal(file_name)
