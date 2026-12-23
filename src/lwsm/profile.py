"""The profile's second half: preferences, scan folders and the theme in use.

Core module, like `settings.py` and `scanroots.py`
(`docs/standards/coding-overrides.md § O1`).

A profile is a `projects.json` (`registry.export_profile`, LWSM-1148) with
three optional top-level keys, `preferences`, `scan_roots` and
`imported_theme`. They ride in the registry's `LoadResult.unknown`, so
`schema_version` stays 1 and an older build reads a newer profile as projects
only. This module writes those keys and reads them back; the window decides
what to do with them.

Contract: `docs/specs/LWSM-1558-profile-preferences.md`, and for the theme
`docs/specs/LWSM-1630-custom-themes.md` § 4.13.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from PySide6.QtCore import QT_TRANSLATE_NOOP

from lwsm import applog, boundedpath
from lwsm.configfile import quoted
from lwsm.message import Message, counted
from lwsm.registry import RegistryError
from lwsm.scanroots import scan_root_problem
from lwsm.settings import PORTABLE_KEYS, Settings, portable_payload, read_fields
from lwsm.themefile import ThemeFile, ThemeRefused, parse_theme, theme_payload

log = applog.get_logger(__name__)

PREFERENCES_KEY = "preferences"
SCAN_ROOTS_KEY = "scan_roots"
IMPORTED_THEME_KEY = "imported_theme"

# A bound on a hand-editable list: every entry becomes a folder a Rescan
# walks. Export refuses past it too, so it never writes what Import refuses.
MAX_PROFILE_SCAN_ROOTS = 64


@dataclass(frozen=True)
class ProfileExtras:
    """What a profile holds beside its projects.

    `None` is a key the file did not hold. `reasons` is empty when all read
    cleanly; when it is not, the import is refused whole (spec § 4.5).
    """

    preferences: Mapping[str, object] | None  # validated values, PORTABLE_KEYS only
    scan_roots: tuple[Path, ...] | None
    reasons: tuple[str, ...]
    # The theme `preferences` names, when that is one the user imported.
    theme: ThemeFile | None = None

    @property
    def held(self) -> bool:
        """Whether there is anything here to apply. A theme comes only with
        the preferences that name it, so it needs no asking about here."""
        return self.preferences is not None or self.scan_roots is not None


@dataclass(frozen=True)
class MergedRoots:
    """The union of the current folders and a profile's, and what it left out."""

    roots: tuple[Path, ...]  # the current folders first, then `added`
    added: tuple[Path, ...]
    skipped: tuple[Path, ...]  # missing on this machine, or unstorable
    unanswered: tuple[Path, ...]  # gave no answer in time, so nobody knows
    over_limit: tuple[Path, ...]  # usable, but past MAX_PROFILE_SCAN_ROOTS


def extras_payload(
    settings: Settings, roots: Sequence[Path], theme: ThemeFile | None = None
) -> tuple[tuple[str, str], ...]:
    """The keys as (key, JSON text) pairs, the shape `_encoded`'s `unknown` takes.

    `theme` is the imported theme `settings.theme` names, or None when that is
    a built-in one: then the key is not written.

    Raises `RegistryError`, naming the count, past `MAX_PROFILE_SCAN_ROOTS`
    folders: a profile its own import refuses is not worth writing.
    """
    if len(roots) > MAX_PROFILE_SCAN_ROOTS:
        raise RegistryError(
            Message(
                counted(
                    "Core",
                    "not exporting %1 scan folders; a profile holds at most %2",
                    None,
                    len(roots),
                ),
                len(roots),
                MAX_PROFILE_SCAN_ROOTS,
            )
        )
    # Not `canonical_json`, which sorts the keys: the file keeps
    # `PORTABLE_KEYS`' order, which is the order `settings.json` uses.
    pairs = (
        (PREFERENCES_KEY, json.dumps(portable_payload(settings), allow_nan=False)),
        (SCAN_ROOTS_KEY, json.dumps([str(root) for root in roots])),
    )
    if theme is None:
        return pairs
    return (*pairs, (IMPORTED_THEME_KEY, json.dumps(theme_payload(theme))))


def read_extras(unknown: tuple[tuple[str, str], ...]) -> ProfileExtras:
    """The three keys from a profile's `LoadResult.unknown`; other keys ignored.

    A refused key comes back as `None` with its reason, and the reasons
    refuse the import, so nothing half-read is ever applied.
    """
    found = dict(unknown)
    reasons: list[str] = []
    preferences: Mapping[str, object] | None = None
    roots: tuple[Path, ...] | None = None
    theme: ThemeFile | None = None
    if PREFERENCES_KEY in found:
        preferences, why = _preferences(json.loads(found[PREFERENCES_KEY]))
        reasons.extend(why)
    if SCAN_ROOTS_KEY in found:
        roots, reason = _scan_roots(json.loads(found[SCAN_ROOTS_KEY]))
        if reason is not None:
            reasons.append(reason)
    if IMPORTED_THEME_KEY in found:
        theme, why = _imported_theme(json.loads(found[IMPORTED_THEME_KEY]))
        reasons.extend(why)
    if theme is not None and (preferences or {}).get("theme") != theme.theme_id:
        # Only a hand edit gives this: export writes a theme with the
        # preferences that name it.
        log.info("the profile's theme %s is not the one it uses", quoted(theme.name))
        theme = None
    return ProfileExtras(preferences, roots, tuple(reasons), theme)


def _imported_theme(value: object) -> tuple[ThemeFile | None, list[str]]:
    """The theme a profile holds, checked as a theme file is, or the reasons not."""
    if value is None:
        return None, []
    try:
        theme, notes = parse_theme(value)
    except ThemeRefused as exc:
        return None, [
            Message(QT_TRANSLATE_NOOP("Core", "%1: %2"), IMPORTED_THEME_KEY, reason)
            for reason in exc.reasons
        ]
    for note in notes:
        log.info("%s: %s", IMPORTED_THEME_KEY, note)
    return theme, []


def _preferences(value: object) -> tuple[Mapping[str, object] | None, list[str]]:
    """The preferences a profile holds, validated by `settings.read_fields`.

    A `null` value reads as absent, as it does in `settings.json`, and an
    object left holding nothing reads as no preferences at all, so there is
    nothing to ask about. A key outside `PORTABLE_KEYS` refuses the whole
    object: a newer app's key, or a machine's geometry, applied as a subset
    could leave a combination nobody wrote (spec § 6).
    """
    if value is None:
        return None, []
    if not isinstance(value, dict):
        return None, [
            Message(
                QT_TRANSLATE_NOOP("Core", "%1: %2 is not an object"),
                PREFERENCES_KEY,
                quoted(value),
            )
        ]
    foreign = sorted(key for key in value if key not in PORTABLE_KEYS)
    if foreign:
        return None, [
            Message(
                QT_TRANSLATE_NOOP(
                    "Core", "%1: holds keys this version does not carry (%2)"
                ),
                PREFERENCES_KEY,
                quoted(", ".join(foreign)),
            )
        ]
    given = {key: item for key, item in value.items() if item is not None}
    # No fallback in the reasons: a refused value refuses the import whole.
    read, why = read_fields(given, given, Settings(), say_fallback=False)
    if why:
        return None, [
            Message(QT_TRANSLATE_NOOP("Core", "%1: %2"), PREFERENCES_KEY, reason)
            for reason in why
        ]
    if not given:
        return None, []
    return {key: getattr(read, key) for key in PORTABLE_KEYS if key in given}, []


def _scan_roots(value: object) -> tuple[tuple[Path, ...] | None, str | None]:
    """Absolute folders, at most `MAX_PROFILE_SCAN_ROOTS`, or the reason not.

    A folder missing on this machine is not refused here: it is skipped when
    the folders are merged (spec § 4.5).
    """
    if value is None:
        return None, None
    if not isinstance(value, list) or any(type(item) is not str for item in value):
        return None, Message(
            QT_TRANSLATE_NOOP("Core", "%1: %2 is not a list of strings"),
            SCAN_ROOTS_KEY,
            quoted(value),
        )
    if len(value) > MAX_PROFILE_SCAN_ROOTS:
        return None, (
            Message(
                counted("Core", "%1: holds %2 folders, more than %3", None, len(value)),
                SCAN_ROOTS_KEY,
                len(value),
                MAX_PROFILE_SCAN_ROOTS,
            )
        )
    for item in value:
        if not Path(item).is_absolute():
            return None, Message(
                QT_TRANSLATE_NOOP("Core", "%1: %2 is not an absolute path"),
                SCAN_ROOTS_KEY,
                quoted(item),
            )
    return tuple(Path(item) for item in value), None


# How long an import waits for its folders. A sleeping disk needs some ten
# seconds to spin up. The import's worker waits, and `boundedpath.LIMITS_IN_ALL`
# of these are less than the window gives that worker.
FOLDER_SECONDS = 15.0


def folders_on_disk(roots: Iterable[Path]) -> dict[str, tuple[str, bool]]:
    """Each folder resolved, and whether it is one, by its path as written. A
    folder that did not answer in time is left out. Off the window's thread."""
    return boundedpath.ask_all(
        {str(root): partial(_on_disk, str(root)) for root in roots}, FOLDER_SECONDS
    )


def merged_scan_roots(
    current: Sequence[Path],
    imported: Sequence[Path],
    on_disk: Mapping[str, tuple[str, bool]],
) -> MergedRoots:
    """`current` in its order, then each imported folder not already there.

    A folder is added only when it is a directory on this machine and the
    scan-roots file can store it (`scanroots.scan_root_problem`); any other is
    skipped, and named by the caller, as one is that `on_disk`, the answer of
    `folders_on_disk`, does not hold. "Already there" compares resolved paths, so
    one folder spelled two ways is added, or skipped, once.

    The union stops at `MAX_PROFILE_SCAN_ROOTS`: past it the next export
    would refuse. The usable folders left out come back in `over_limit`, for
    the caller to name.
    """

    def identity_of(root: Path) -> str:
        """Its resolved path, or as written when it gave no answer."""
        return on_disk.get(str(root), (str(root), False))[0]

    seen = {identity_of(root) for root in current}
    room = MAX_PROFILE_SCAN_ROOTS - len(current)
    added: list[Path] = []
    skipped: list[Path] = []
    unanswered: list[Path] = []
    over_limit: list[Path] = []
    for root in imported:
        identity = identity_of(root)
        if identity in seen:
            continue
        seen.add(identity)
        if scan_root_problem(root) is not None:
            skipped.append(root)
        elif str(root) not in on_disk:
            unanswered.append(root)
        elif not on_disk[str(root)][1]:
            skipped.append(root)
        elif len(added) >= room:
            over_limit.append(root)
        else:
            added.append(root)
    return MergedRoots(
        tuple(current) + tuple(added),
        tuple(added),
        tuple(skipped),
        tuple(unanswered),
        tuple(over_limit),
    )


def _on_disk(root: str) -> tuple[str, bool]:
    """`root` resolved, and whether it is a folder. `os.path.isdir` because
    `Path.is_dir` raises on a folder it cannot stat (the `pathlib` trap in
    `docs/claude/traps.md`)."""
    try:
        return os.path.realpath(root), os.path.isdir(root)
    except TimeoutError:
        raise
    except (OSError, ValueError):  # a NUL, for one
        return root, False
