"""The user's own choices, read from a hand-editable JSON file.

Core module — may import QtCore, never QtWidgets (`docs/standards/coding-overrides.md
§ O1`). `QtCore` only marks its sentences for translation.

**LWSM-1031 opened this file; LWSM-1018 grew it**, and the growth was a field
per row rather than a file format, which is what that split was for.

**Two of LWSM-1018's four filed fields are not here, and neither is missing.**
*Scan roots* live in the `scan-roots` file beside this one (LWSM-1144) and stay
there — the dialog edits that file, so there is one owner rather than a copy
and a migration. And there is no *slow-start threshold* to store: ADR-0004
§ Slowness is not failure deleted the 15-second `starting` deadline on
2026-08-03, on the measured evidence of a healthy project that takes about 40
seconds to bind, so a setting for it would re-introduce the defect that ADR
reversed. Both settled with the user on 2026-08-21.

**A bad settings file must never cost the user a window.** That is the one rule
that separates this module from `registry.py`: a project list nobody can parse
is a refusal the user has to see, because the alternative is inventing projects
(ADR-0005). A *preference* nobody can parse has an obvious right answer — the
default — so `load()` returns a `Settings` on every path and never raises. Every
refusal is still reported, in `reasons`, because silence and a clean file must
not read the same (`controller._flush_repeated_error`'s rule).
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from pathlib import Path

from PySide6.QtCore import QT_TRANSLATE_NOOP

from lwsm.configfile import (
    MAX_FILE_BYTES,
    BoundedReasons,
    ConfigFileError,
    ConfigFileNotDurable,
    JsonFileRefused,
    encode_each,
    is_writable_text,
    load_json_object,
    quoted,
    quoted_error,
    write_atomically,
)
from lwsm.language import LANGUAGE_CODE
from lwsm.message import Message, counted, joined, why
from lwsm.registry import default_projects_path
from lwsm.update import parse_version

SCHEMA_VERSION = 1

# The theme id is stored as an opaque string and is NOT checked against the
# theme registry here. `theme.py` holds the palettes and imports QtGui, so a
# core module may not import it (`coding-overrides.md § O1`, enforced by
# `tests/test_layering.py`) — but the split is worth having on its own terms:
# this module owns whether the file's SHAPE is usable, and `theme.theme_for_id`
# owns whether an id names something that exists. An id for a theme a later
# build removes is then a theme problem, resolved where the themes are.
DEFAULT_THEME = "midnight"

# A theme id is a short identifier. The bound is on the stored string because
# the file is hand-editable: without it a 50 MB `"theme"` value is read, held
# and written back, which is the class `registry.MAX_REASON_CHARS` closes for
# reasons and nothing closed for values.
MAX_THEME_ID_CHARS = 64

# And an identifier is not free text. Every id `theme.py` ships matches this,
# so the charset costs nothing and closes the case a bounded non-empty string
# still lets through: `"theme": "a\nb"` is stored, written back, and reaches a
# `log.warning` and the message banner, where the newline forges what reads as a
# second record. `configfile.quoted` escapes that at the point of USE and this
# refuses it at the point of ENTRY — LWSM-1078's lesson is that only the
# second one bounds what gets persisted.
THEME_ID_CHARSET = re.compile(r"\A[A-Za-z0-9_-]+\Z")

# The in-app text-size control's range (LWSM-1032), as a PERCENTAGE of the
# desktop's own font rather than a point size of our own. `design.md §
# Accessibility` is explicit that the control multiplies the desktop's setting
# and does not replace it, so 100 means "whatever the desktop already said" and
# a machine whose font is already large stays large.
MIN_TEXT_SCALE = 100
MAX_TEXT_SCALE = 200

TEXT_SIZE_STEPS = (MIN_TEXT_SCALE, 125, 150, 175, MAX_TEXT_SCALE)
"""The steps the text-size control offers, as percentages (LWSM-1032).

Here rather than in `mainwindow.py` so `load()` can refuse a value off them
(LWSM-1281): a hand-edited 137 was applied with no menu entry checked.
"""

# How often the controller re-reads the socket table (LWSM-1018). This module
# owns the value and `controller.POLL_INTERVAL_MS` is an alias for it, rather
# than the other way round: `controller` imports QtCore and this one may not
# import `controller` back (`coding-overrides.md § O1`), so the settings file's default
# and the code's default can only be ONE constant if it lives here.
#
# The floor is not a taste. Measured probe time is 33.4 ms mean over 10 calls
# (`controller.STOP_WAIT_MS` records the measurement), so 250 ms leaves about
# 7x headroom; below that the app spends its time asking the kernel who holds
# which port. The ceiling is a minute, past which the display is stale enough
# that a user would read it as broken rather than as slow.
DEFAULT_POLL_INTERVAL_MS = 1000
MIN_POLL_INTERVAL_MS = 250
MAX_POLL_INTERVAL_MS = 60_000

# The cap each managed server's log is held to, in MEBIBYTES rather than bytes
# (LWSM-1018). The unit is the whole reason this field is not
# `supervisor.MAX_LOG_BYTES` spelled out: the dialog edits whole units, and a
# byte count a spinbox cannot express is one the next `save()` would silently
# round — which is the defect `_bounded_int_or_reason` refuses floats over.
# A user who writes 5 gets 5 back.
DEFAULT_LOG_MAX_MIB = 5
MIN_LOG_MAX_MIB = 1
MAX_LOG_MAX_MIB = 1024

# ADR-0007 stores the window's geometry as plain integers rather than a
# `saveGeometry()` blob, so that a user can fix a window they cannot reach by
# editing the file. That makes these bounds a security boundary as well as a
# sanity one: every value here is interpolated into a script KWin executes
# (`placement.kwin_script`), and `settings.json` is hand-editable by design.
#
# The range is the 16-bit one X11 window coordinates have always had. A screen
# further out than that does not exist, and a value outside it is a typo or a
# probe rather than a monitor.
MIN_WINDOW_COORD = -32768
MAX_WINDOW_COORD = 32767
# A window of zero width cannot be clicked back into existence, so 1 is the
# floor rather than 0. Qt's own minimum size is what actually decides how small
# the window gets; this only decides what is worth reading off disk.
MIN_WINDOW_PX = 1
MAX_WINDOW_PX = 32767

# The lines the log panel treats as errors (LWSM-1036): its "Jump to last
# error" and "Errors only". Plain substrings, matched as typed and case and
# all, never patterns: they are user input, a regex from a hand-edited file is
# one catastrophic-backtracking pattern away from a frozen window, and a user
# adding their runtime's word should not need to know regex. The non-zero exit
# line is not here: "non-zero" is a number test, so it is a built-in rule
# beside these (`logbuffer.ErrorMatcher`).
DEFAULT_ERROR_MARKERS = ("Traceback", "ERROR", "CRITICAL", "Exception")
# Bounds on a hand-editable list, so the panel's search over its 2000 lines
# stays quick: a marker longer than a line of interest is a paste accident.
MAX_ERROR_MARKERS = 50
MAX_ERROR_MARKER_CHARS = 200
# Every C0 control and DEL. A newline can never match one line, and an empty
# marker matches every line, so neither is a marker.
_MARKER_CONTROLS = re.compile(r"[\x00-\x1f\x7f]")

# The same bound `registry.MAX_REASONS` exists for, at the size this file is.
# A settings file has a fixed, small set of fields, so anything past a handful
# of complaints is a hostile file rather than a typo.
MAX_REASONS = 20


class SettingsError(ConfigFileError):
    """Saving the file failed: not written, or (`SettingsNotDurable`) written
    but not made durable. There is no read-side failure."""


class SettingsNotDurable(SettingsError):
    """The file WAS written; only the directory fsync failed (known-issue-047).

    `registry.RegistryNotDurable`'s analogue, so a caller can tell "written"
    from "not written" by type rather than by message text (L5-L4).
    """


@dataclass(frozen=True)
class Settings:
    """What the user chose. Defaults are what a first run gets."""

    theme: str = DEFAULT_THEME
    # A percentage, 100-200. See MIN_TEXT_SCALE on why it is not a point size.
    text_scale: int = MIN_TEXT_SCALE
    # Milliseconds between polls, 250-60000. See MIN_POLL_INTERVAL_MS.
    poll_interval_ms: int = DEFAULT_POLL_INTERVAL_MS
    # Mebibytes, 1-1024. See DEFAULT_LOG_MAX_MIB on why the unit is not bytes.
    log_max_mib: int = DEFAULT_LOG_MAX_MIB
    # The window's geometry (LWSM-1033, ADR-0007). `None` is the only honest
    # default: every other field here has a value a first run should get, and
    # there is no position a window has never been at. A default of 0 would be
    # a real coordinate, so the window would open in the top-left corner on a
    # clean machine and the code could not tell that from a user who put it
    # there. The four are read and written independently, so a file with three
    # of them is a file with three of them. `placement.pair_or_none` decides
    # what an incomplete set means, and `MainWindow._restore_size_and_state`
    # and `_restore_position` act on its answer, because that is a question
    # about windows.
    x: int | None = None
    y: int | None = None
    width: int | None = None
    height: int | None = None
    # Not `None`: a window either is maximised or is not, and a first run's
    # answer is "not".
    maximized: bool = False
    # `/` and the number keys (LWSM-1475). On, because they are a shipped
    # feature; the switch is for a speech-input user, for whom a spoken "one"
    # or "slash" moves the focus (WCAG 2.1.4). A file with no key had the keys.
    single_key_shortcuts: bool = True
    # The log panel's error markers (LWSM-1036). A file with no key gets the
    # usual set; an empty list leaves only the built-in exit-line rule.
    error_markers: tuple[str, ...] = DEFAULT_ERROR_MARKERS
    # Ask GitHub for a newer release at start-up (LWSM-1548). On by default,
    # the user's call (2026-11-11); only a running AppImage ever asks.
    update_check: bool = True
    # The version "Skip this version" stored, "X.Y.Z". Only that version is
    # silenced; a newer one is offered again.
    update_skip: str | None = None
    # The Update window's client size (LWSM-1582), stored once the user resizes
    # it. `None` until then, and the window opens at a share of the main
    # window's. Read and written as a pair, like `width` and `height`.
    update_window_width: int | None = None
    update_window_height: int | None = None
    # Whether the "still running in the tray" notice has been shown
    # (LWSM-1017). It is shown once, the first time a close hides the window.
    tray_notice_shown: bool = False
    # The language the app speaks (LWSM-1554), a `language.LANGUAGE_CODE`.
    # `None` follows the system. A code this build has no translation for is
    # kept: a newer build may have written it.
    language: str | None = None
    # Keys this build does not write, as sorted (key, canonical JSON) pairs,
    # handed back unchanged on save (LWSM-1289). `registry.ProjectRecord.unknown`
    # has the same job for the same reason: a preference added inside schema v1
    # was erased the first time an older build saved.
    unknown: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class LoadResult:
    """`settings` is always usable; `reasons` says what was ignored to get it.

    `document_refused` is `registry.LoadResult.rows_refused`'s analogue, and
    this docstring denied it had one until LWSM-1163. The denial reasoned that
    a file of fields has no rows to drop — true, and beside the point: what a
    whole-document refusal drops is the ENTIRE file, replaced by `Settings()`.

    It is carried separately from `reasons` for exactly the reason `registry`
    carries its own separately: `reasons` is non-empty for a single refused
    FIELD too, where writing the default back is correct. Only this flag
    distinguishes "one value was unusable" from "nothing in this file was
    read", and only a WRITER needs the distinction — which is why `load()`
    returning a usable `Settings` on every path is still right.
    """

    settings: Settings
    reasons: list[str]
    # False on the two paths that read the document: a clean file, and a
    # missing one. A first run has nothing to lose and must stay writable.
    document_refused: bool = False
    # Said to the user and never a reason to refuse a write. A file read
    # forward lost nothing, and its note sat in `reasons` until review-code
    # 2026-10-01 (L5-H1), where the save gate's any-reason rule (LWSM-1271)
    # made every such file unwritable.
    notes: list[str] = dataclass_field(default_factory=list)


def default_settings_path() -> Path:
    """`settings.json` beside `projects.json`, in the same XDG config dir.

    Derived from `registry.default_projects_path()` rather than recomputing the
    XDG rule, so the two files cannot end up in different directories when one
    of them is fixed — and so `$XDG_CONFIG_HOME` unset, or set to a relative
    path, resolves the same way for both (`coding-overrides.md § O3`).
    """
    return default_projects_path().with_name("settings.json")


def _theme_or_reason(value: object) -> tuple[str | None, str | None]:
    """A theme id is a bounded identifier. Whose id it is, is not asked.

    `type(v) is not str` follows `registry._is_int`'s convention, but the
    reasoning there does NOT carry over and it is worth saying so: that check
    exists because `isinstance(True, int)` is True, and there is no analogous
    bool-shaped str. Measured — swapping this one for `isinstance` kills no
    test, because JSON cannot produce a str subclass. It is here for
    consistency across the two loaders, not for a defect it closes.

    The charset is the check that does work; `THEME_ID_CHARSET` says why.
    """
    if value is None:
        return None, None
    if type(value) is not str:
        return None, Message(
            QT_TRANSLATE_NOOP("Core", "theme: %1 is not a string"), quoted(value)
        )
    if len(value) > MAX_THEME_ID_CHARS or not THEME_ID_CHARSET.match(value):
        return None, Message(
            QT_TRANSLATE_NOOP("Core", "theme: %1 is not a usable id"), quoted(value)
        )
    return value, None


def _bounded_int_or_reason(
    field: str, value: object, low: int, high: int, not_whole: str
) -> tuple[int | None, str | None]:
    """A whole number inside `low`..`high`, or the reason it was ignored.

    One helper for every bounded integer rather than one per field. LWSM-1032
    wrote the first; LWSM-1018 brought the third and fourth, which is
    `coding.md § 1.3`'s Rule of Three. `field` and `not_whole`,
    the template that says what the number counts, are parameters because they
    were the only things that differed between the copies.

    `type(value) is not int` rather than `isinstance`, and here the reasoning
    DOES carry over from `registry._is_int` where `_theme_or_reason`'s did not:
    `isinstance(True, int)` is True, `json.loads` produces a real `bool` for
    `true`, and this file is hand-editable — so `"text_scale": true` would
    otherwise be read as 1, fail the range check, and reach the user as a
    complaint about a number nobody wrote.

    A float is refused rather than rounded. JSON has one number type, so
    `150.0` is what a generator emits for an integral value and rounding it
    would be defensible — but a value this module cannot round-trip byte for
    byte is one the next `save()` silently rewrites, and a settings file that
    changes under a user who edited it is worse than one that says no.
    """
    if value is None:
        return None, None
    if type(value) is not int:
        return None, Message(not_whole, field, quoted(value))
    if not low <= value <= high:
        return None, Message(
            QT_TRANSLATE_NOOP("Core", "%1: %2 is outside %3-%4"),
            field,
            quoted(value),
            low,
            high,
        )
    return value, None


def _bool_or_reason(field: str, value: object) -> tuple[bool | None, str | None]:
    """A real `true` or `false`, or the reason it was ignored.

    `type(value) is not bool` where `_bounded_int_or_reason` needs the same
    check for the opposite reason: there a `bool` must not pass as an `int`,
    here an `int` must not pass as a `bool`. `1` is the value a hand-editor is
    most likely to write for "yes", and accepting it would mean `0` and `1`
    round-tripping as `false` and `true` — a file this module rewrites into
    something the user did not type, which is the objection the float case in
    `_bounded_int_or_reason` already makes.
    """
    if value is None:
        return None, None
    if type(value) is not bool:
        return None, Message(
            QT_TRANSLATE_NOOP("Core", "%1: %2 is not true or false"),
            field,
            quoted(value),
        )
    return value, None


def _skip_or_reason(value: object) -> tuple[str | None, str | None]:
    """A version `update.parse_version` accepts, or the reason it was ignored.

    `null` is the unset value and needs no reason. Anything else that does not
    parse is refused, so a malformed skip never reaches `update.offer`.
    """
    if value is None:
        return None, None
    if not isinstance(value, str) or parse_version(value) is None:
        return None, Message(
            QT_TRANSLATE_NOOP("Core", "update_skip: %1 is not a version such as 0.6.0"),
            quoted(value),
        )
    return value, None


def _language_or_reason(value: object) -> tuple[str | None, str | None]:
    """A language code, or the reason it was ignored; `null` follows the system.

    Its shape only: which translations exist is `language.available`'s answer.
    """
    if value is None:
        return None, None
    if type(value) is not str or not LANGUAGE_CODE.match(value):
        return None, Message(
            QT_TRANSLATE_NOOP(
                "Core", "language: %1 is not a language code such as de or pt_BR"
            ),
            quoted(value),
        )
    return value, None


def error_marker_problem(markers: tuple[str, ...] | list[str]) -> str | None:
    """What makes `markers` unusable, as a fact, or None when they are fine.

    One of "too-many", "empty", "control" or "too-long", so the dialog can
    put it into words of its own (translatable) and `load` into a reason.
    """
    if len(markers) > MAX_ERROR_MARKERS:
        return "too-many"
    for marker in markers:
        if not marker:
            return "empty"
        if _MARKER_CONTROLS.search(marker):
            return "control"
        if len(marker) > MAX_ERROR_MARKER_CHARS:
            return "too-long"
    return None


def clean_error_markers(lines: Iterable[str]) -> tuple[str, ...]:
    """Lines typed in Preferences, as markers: trimmed, blanks and repeats out.

    Trimmed because the editor shows no trailing space, so a stored one would
    be a marker the user cannot see they typed. Not bounded here:
    `error_marker_problem` says what is still wrong, and the dialog says so.
    """
    cleaned: list[str] = []
    for line in lines:
        marker = line.strip()
        if marker and marker not in cleaned:
            cleaned.append(marker)
    return tuple(cleaned)


def _markers_or_reason(value: object) -> tuple[tuple[str, ...] | None, str | None]:
    """A list of usable markers, or the reason the whole field was ignored.

    The whole field and not one entry, the way every field here is read: a
    reason stops the next save (LWSM-1271), so the user's list is left on
    disk for them to fix rather than rewritten without the entry.
    """
    if value is None:
        return None, None
    if type(value) is not list or any(type(item) is not str for item in value):
        return None, Message(
            QT_TRANSLATE_NOOP("Core", "error_markers: %1 is not a list of strings"),
            quoted(value),
        )
    # A lone surrogate passes every check below and then fails the writer's
    # UTF-8 encode, so every save raised naming no field (LWSM-1511).
    if not all(is_writable_text(item) for item in value):
        return None, Message(
            QT_TRANSLATE_NOOP(
                "Core", "error_markers has an entry that cannot be written as UTF-8"
            )
        )
    markers = tuple(value)
    problem = error_marker_problem(markers)
    if problem is not None:
        return None, {
            "too-many": Message(
                counted(
                    "Core",
                    "error_markers has more than %1 entries",
                    None,
                    MAX_ERROR_MARKERS,
                ),
                MAX_ERROR_MARKERS,
            ),
            "empty": Message(
                QT_TRANSLATE_NOOP(
                    "Core",
                    "error_markers has an empty entry, which would match every line",
                )
            ),
            "control": Message(
                QT_TRANSLATE_NOOP(
                    "Core", "error_markers has an entry with a control character"
                )
            ),
            "too-long": Message(
                counted(
                    "Core",
                    "error_markers has an entry longer than %1 characters",
                    None,
                    MAX_ERROR_MARKER_CHARS,
                ),
                MAX_ERROR_MARKER_CHARS,
            ),
        }[problem]
    return markers, None


# The keys a profile carries (LWSM-1558): the user's choices, never this
# machine's window geometry or this install's history, which describe a screen
# and an install the profile may never reach.
PORTABLE_KEYS: tuple[str, ...] = (
    "theme",
    "text_scale",
    "poll_interval_ms",
    "log_max_mib",
    "single_key_shortcuts",
    "error_markers",
    "update_check",
    "language",
)

_NOT_WHOLE_PIXELS = str(
    QT_TRANSLATE_NOOP("Core", "%1: %2 is not a whole number of pixels")
)
_NOT_WHOLE_COORDINATE = str(
    QT_TRANSLATE_NOOP("Core", "%1: %2 is not a whole coordinate")
)

# Every bounded integer `read_fields` reads, as (key, low, high, the template
# for a value that is no whole number).
_BOUNDED_FIELDS: tuple[tuple[str, int, int, str], ...] = (
    (
        "text_scale",
        MIN_TEXT_SCALE,
        MAX_TEXT_SCALE,
        str(QT_TRANSLATE_NOOP("Core", "%1: %2 is not a whole percentage")),
    ),
    (
        "poll_interval_ms",
        MIN_POLL_INTERVAL_MS,
        MAX_POLL_INTERVAL_MS,
        str(QT_TRANSLATE_NOOP("Core", "%1: %2 is not a whole number of milliseconds")),
    ),
    (
        "log_max_mib",
        MIN_LOG_MAX_MIB,
        MAX_LOG_MAX_MIB,
        str(QT_TRANSLATE_NOOP("Core", "%1: %2 is not a whole number of mebibytes")),
    ),
    # Geometry (ADR-0007). Coordinates may be negative — a second monitor
    # to the left of the primary one is at a negative x, and refusing that
    # would strand the window of anyone whose desk is arranged that way.
    ("x", MIN_WINDOW_COORD, MAX_WINDOW_COORD, _NOT_WHOLE_COORDINATE),
    ("y", MIN_WINDOW_COORD, MAX_WINDOW_COORD, _NOT_WHOLE_COORDINATE),
    ("width", MIN_WINDOW_PX, MAX_WINDOW_PX, _NOT_WHOLE_PIXELS),
    ("height", MIN_WINDOW_PX, MAX_WINDOW_PX, _NOT_WHOLE_PIXELS),
    ("update_window_width", MIN_WINDOW_PX, MAX_WINDOW_PX, _NOT_WHOLE_PIXELS),
    ("update_window_height", MIN_WINDOW_PX, MAX_WINDOW_PX, _NOT_WHOLE_PIXELS),
)

_DEFAULT_USED = Message(QT_TRANSLATE_NOOP("Core", "using the default"))

_BOOL_FIELDS = (
    "maximized",
    "single_key_shortcuts",
    "update_check",
    "tray_notice_shown",
)


def read_fields(
    document: Mapping[str, object],
    keys: Iterable[str],
    base: Settings,
    *,
    say_fallback: bool = True,
) -> tuple[Settings, list[str]]:
    """`base` with each of `keys` present in `document` read as `load` reads
    it; the reasons for every value refused.

    The one validator for `settings.json` and a profile's preferences
    (LWSM-1558), so a value one refuses the other refuses too. A key absent
    from `document`, or `null` there, leaves `base`'s value, and so does a
    refused one. A key no field here reads, such as `schema_version`, is
    ignored.

    Each field is read on its own and refused on its own: a document with one
    unusable value keeps every other, the shape `registry` already has where
    a bad port loses the field and not the row.

    Each reason ends with what the field falls back to ("; using the
    default"). `say_fallback=False` leaves that off, for a caller that
    refuses the whole document on any reason, as a profile's import does:
    nothing falls back there, because nothing is used.
    """
    wanted = frozenset(keys)
    reasons: list[str] = []
    settings = base

    def refuse(reason: str, fallback: str = _DEFAULT_USED) -> None:
        reasons.append(joined([reason, fallback]) if say_fallback else reason)

    def take(
        field: str,
        value: object,
        reason: str | None,
        fallback: str = _DEFAULT_USED,
    ) -> None:
        nonlocal settings
        if reason is not None:
            refuse(reason, fallback)
        if value is not None:
            settings = replace(settings, **{field: value})

    if "theme" in wanted:
        take("theme", *_theme_or_reason(document.get("theme")))
    for field, low, high, not_whole in _BOUNDED_FIELDS:
        if field in wanted:
            take(
                field,
                *_bounded_int_or_reason(
                    field, document.get(field), low, high, not_whole
                ),
            )

    # In range is not enough: the menu offers steps, and a value between them
    # was applied with no entry checked (LWSM-1281). Refused like a value out of
    # range, so the fallback and the reason are the ones the user already sees.
    if "text_scale" in wanted and settings.text_scale not in TEXT_SIZE_STEPS:
        refuse(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core", "text_scale %1 is not one of the offered sizes %2"
                ),
                settings.text_scale,
                ", ".join(str(step) for step in TEXT_SIZE_STEPS),
            ),
            Message(QT_TRANSLATE_NOOP("Core", "using %1"), base.text_scale),
        )
        settings = replace(settings, text_scale=base.text_scale)

    for field in _BOOL_FIELDS:
        if field in wanted:
            take(field, *_bool_or_reason(field, document.get(field)))

    if "error_markers" in wanted:
        take("error_markers", *_markers_or_reason(document.get("error_markers")))
    if "language" in wanted:
        take("language", *_language_or_reason(document.get("language")))
    if "update_skip" in wanted:
        take(
            "update_skip",
            *_skip_or_reason(document.get("update_skip")),
            Message(QT_TRANSLATE_NOOP("Core", "skipping nothing")),
        )
    return settings, reasons


def load(path: Path) -> LoadResult:
    """Read `path`, or return the defaults and say why.

    Never raises — including on the input classes that are not `ValueError`s.
    LWSM-1164 found that claim false for a deeply nested document, which is
    the one case where "the parser said no" arrives as a `RecursionError`.

    Every `except` here has a measured cause behind it in
    `registry.load_projects`, and the difference is only what happens next:
    there a `RegistryError` reaches the user as an empty window with a reason,
    here the same condition reaches them as the default theme and a log line.
    """
    reasons = BoundedReasons(
        MAX_REASONS,
        counted("Core", "and %1 more problem(s) in this file, not shown", None, 0),
    )
    notes: list[str] = []
    try:
        # The shared reader (LWSM-1357) brings the guards this file needed one
        # at a time: a BOM tolerated (LWSM-1182, since a refused document
        # blocks every later save), and nesting deep enough to raise
        # `RecursionError`, which killed the app on every launch (LWSM-1164).
        loaded = load_json_object(path)
    except FileNotFoundError:
        # First run. Not a refusal, so it earns no reason — a clean machine
        # must not report a problem it does not have.
        return LoadResult(Settings(), [])
    except JsonFileRefused as exc:
        return LoadResult(
            Settings(), [_refusal_reason(path, exc)], document_refused=True
        )
    document = loaded.data
    # A REASON, as `registry` reports it, and not a note: a reason stops
    # `save_field`, and a write after last-wins deletes the value the user
    # typed first (review-code 2026-11-04 L09).
    for key in loaded.duplicate_keys:
        reasons.note(
            Message(
                QT_TRANSLATE_NOOP("Core", "duplicate key %1; the last value was used"),
                quoted(key),
            )
        )

    version = document.get("schema_version")
    # `type(v) is int` and not `isinstance`, for `_theme_or_reason`'s reason:
    # the file is hand-editable and `isinstance(True, int)` is True.
    if type(version) is int and version > SCHEMA_VERSION:
        # The ONE version that must be refused, and ADR-0005 is why: a newer
        # app wrote this and may have re-used a key, so overwriting it destroys
        # preferences we cannot read. `document_refused` blocks that write.
        return LoadResult(
            Settings(),
            [
                Message(
                    QT_TRANSLATE_NOOP(
                        "Core",
                        "%1: schema_version is %2, newer than %3; using defaults "
                        "and not writing over it",
                    ),
                    quoted(str(path)),
                    quoted(version),
                    SCHEMA_VERSION,
                )
            ],
            document_refused=True,
        )
    # `type(...) is not int` again, and it earns its place a second time here:
    # `True == 1`, so a hand-written `"schema_version": true` would otherwise
    # match our version exactly and be read with nothing said about it.
    if type(version) is not int or version != SCHEMA_VERSION:
        # Older, absent, or not a version at all: read forward. Refusing these
        # too made the NEXT bump self-blocking -- every v1 file would be
        # refused, and a refused document blocks the write that would have
        # replaced it with a v2 one -- and lost every value in a hand-written
        # file that simply omits the line (LWSM-1235).
        #
        # Reading forward is safe here because each field below validates its
        # own value and falls back to its default, and an unknown key is
        # ignored. A real v0 -> v1 rename would go HERE, before the field
        # reads, rather than in a second parser.
        notes.append(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core", "%1: schema_version is %2, not %3; read as version %3"
                ),
                quoted(str(path)),
                quoted(version),
                SCHEMA_VERSION,
            )
        )

    # Every key this build writes, through the reader a profile uses too
    # (LWSM-1558), so the two documents cannot accept different values.
    known = _payload(Settings()).keys()
    settings, field_reasons = read_fields(document, known, Settings())
    for reason in field_reasons:
        reasons.note(reason)

    # Read the way every field here is read: one that will not re-serialise
    # loses only itself, with a reason. Nothing is interpreted.
    # One key at a time: encoded together, one refused value lost them all
    # (LWSM-1467).
    kept, lost = encode_each(
        document, sorted(key for key in document if key not in known)
    )
    if lost:
        reasons.note(
            Message(
                QT_TRANSLATE_NOOP("Core", "unrecognised keys could not be kept (%1)"),
                quoted(", ".join(lost)),
            )
        )
    settings = replace(settings, unknown=kept)

    return LoadResult(settings, reasons.close(), notes=notes)


def _refusal_reason(path: Path, refused: JsonFileRefused) -> str:
    """This file's wording for each way `load_json_object` refuses it.

    Every parse failure reads as "is not valid JSON", with the cause quoted:
    it interpolates a fragment of the hostile file, newlines included.
    """
    where = quoted(str(path))
    cause = refused.cause
    if refused.stage == "unreadable" and isinstance(cause, OSError):
        return Message(
            QT_TRANSLATE_NOOP("Core", "%1: cannot be read (%2)"),
            where,
            cause.strerror or cause,
        )
    if refused.stage == "not_object" or cause is None:
        return Message(
            QT_TRANSLATE_NOOP("Core", "%1: is %2, not an object"), where, refused.found
        )
    return Message(
        QT_TRANSLATE_NOOP("Core", "%1: is not valid JSON (%2)"),
        where,
        quoted_error(cause),
    )


def _payload(settings: Settings) -> dict[str, object]:
    """Every key this build writes, in the order it writes them.

    One function for the writer and the loader both, so a key added here is
    written and is never mistaken for an unknown one (LWSM-1289).
    """
    return {
        "schema_version": SCHEMA_VERSION,
        "theme": settings.theme,
        # Written even at its default. A key that appears only when it
        # differs is one the next reader has to guess about, and this file
        # is meant to be hand-editable.
        "text_scale": settings.text_scale,
        "poll_interval_ms": settings.poll_interval_ms,
        "log_max_mib": settings.log_max_mib,
        # Written as `null` until the window has been closed once. The key
        # being present is what tells a reader of the file that geometry is
        # something this app stores, which an absent key does not.
        "x": settings.x,
        "y": settings.y,
        "width": settings.width,
        "height": settings.height,
        "maximized": settings.maximized,
        "single_key_shortcuts": settings.single_key_shortcuts,
        "error_markers": list(settings.error_markers),
        "update_check": settings.update_check,
        # `null` while unset, so the key is known and never kept as unknown.
        "update_skip": settings.update_skip,
        # `null` until the user resizes the Update window.
        "update_window_width": settings.update_window_width,
        "update_window_height": settings.update_window_height,
        "tray_notice_shown": settings.tray_notice_shown,
        # `null` follows the system.
        "language": settings.language,
    }


def portable_payload(settings: Settings) -> dict[str, object]:
    """`_payload` restricted to PORTABLE_KEYS, in its order (LWSM-1558).

    Without `language` when none was chosen: 0.8.0 does not know the key, and
    refuses every preference of a profile that holds it.
    """
    payload = _payload(settings)
    if settings.language is None:
        del payload["language"]
    return {key: payload[key] for key in PORTABLE_KEYS if key in payload}


def save(path: Path, settings: Settings) -> None:
    """Write atomically, or raise `SettingsError` naming why it refused.

    **The gate belongs to the caller, and this function cannot hold it.** It
    is handed a `Settings`, so it cannot tell one built from a file that was
    read from one built from a file that was refused — `LoadResult` is where
    that is known, and `__main__.save_field` is the one place both it and the
    write are in scope. Until LWSM-1163 this docstring argued no gate was
    needed at all, on the grounds that a refusal here drops no data. That
    holds for a refused FIELD and fails completely for a refused DOCUMENT,
    which is every value in the file at once.

    **LAST WRITER WINS ACROSS PROCESSES, and that is a stated limit rather than
    a defect** (LWSM-1276). Every caller read-modify-writes: it loads the file,
    changes a field, and hands the whole `Settings` back here, where
    `write_atomically` replaces the file. So two instances of the app that
    both have preferences open will each write the whole document, and the
    loser's change disappears with no message.

    It is NOT an ADR-0005 breach — that decision is about never inventing a
    project, and no project list is involved. The exposure is a preference,
    the window is the seconds between two dialogs being open at once, and the
    recovery is to set it again. Locking would mean a lock file with its own
    staleness problem on a value nobody loses twice.

    `projects.json` is the file where this WOULD matter, and it is guarded
    differently: `registry.save_projects` is gated on the `LoadResult` the
    caller read, so a write built on a refused read is refused.
    """
    payload = _payload(settings)
    # Carried keys only where this build wrote nothing, so a stale copy of a
    # known key can never win over the value just chosen (LWSM-1289).
    for key, encoded in settings.unknown:
        if key not in payload:
            payload[key] = json.loads(encoded)
    try:
        # allow_nan=False, as `registry._encoded` has: bare `NaN` is not JSON
        # and another tool reading the file refuses it (L5-M2).
        text = json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
        data = text.encode("utf-8")
        if len(data) > MAX_FILE_BYTES:
            # Indenting can grow a file that loaded about threefold, and then
            # every save was refused; compact, it fits again (review 04.3).
            text = json.dumps(
                payload, separators=(",", ":"), ensure_ascii=False, allow_nan=False
            )
            data = (text + "\n").encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise SettingsError(
            Message(
                QT_TRANSLATE_NOOP("Core", "%1: cannot be serialised (%2: %3)"),
                quoted(str(path)),
                type(exc).__name__,
                quoted_error(exc),
            )
        ) from exc

    try:
        write_atomically(path, data, prefix=".settings-")
    except ConfigFileNotDurable as exc:
        raise SettingsNotDurable(why(exc)) from exc
    except ConfigFileError as exc:
        # Whole, like `registry`'s sibling converter. The clip that used to be
        # here bounded nothing hostile — the only attacker-controlled part of a
        # writer message is the path, and `quoted()` has already bounded that —
        # while the fixed prefix on the default path runs to about 115 of the
        # 120 characters, so what the clip removed was the errno saying why the
        # write failed (LWSM-1237).
        raise SettingsError(why(exc)) from exc
