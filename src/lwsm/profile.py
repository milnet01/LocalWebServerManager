"""The profile's second half: preferences and scan folders (LWSM-1558).

Core module — no Qt at all, like `settings.py` and `scanroots.py`
(`docs/standards/coding-overrides.md § O1`).

A profile is a `projects.json` (`registry.export_profile`, LWSM-1148) with
two optional top-level keys, `preferences` and `scan_roots`. They ride in
the registry's `LoadResult.unknown`, so `schema_version` stays 1 and an older
build reads a newer profile as projects only. This module writes those two
keys and reads them back; the window decides what to do with them.

Contract: `docs/specs/LWSM-1558-profile-preferences.md`.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from lwsm.configfile import quoted
from lwsm.registry import RegistryError
from lwsm.scanroots import scan_root_problem
from lwsm.settings import PORTABLE_KEYS, Settings, portable_payload, read_fields

PREFERENCES_KEY = "preferences"
SCAN_ROOTS_KEY = "scan_roots"

# A bound on a hand-editable list: every entry becomes a folder a Rescan
# walks. Export refuses past it too, so it never writes what Import refuses.
MAX_PROFILE_SCAN_ROOTS = 64


@dataclass(frozen=True)
class ProfileExtras:
    """What a profile holds beside its projects.

    `None` is a key the file did not hold. `reasons` is empty when both read
    cleanly; when it is not, the import is refused whole (spec § 4.5).
    """

    preferences: Mapping[str, object] | None  # validated values, PORTABLE_KEYS only
    scan_roots: tuple[Path, ...] | None
    reasons: tuple[str, ...]

    @property
    def held(self) -> bool:
        """Whether the file held either key."""
        return self.preferences is not None or self.scan_roots is not None


@dataclass(frozen=True)
class MergedRoots:
    """The union of the current folders and a profile's, and what it left out."""

    roots: tuple[Path, ...]  # the current folders first, then `added`
    added: tuple[Path, ...]
    skipped: tuple[Path, ...]  # missing on this machine, or unstorable
    over_limit: tuple[Path, ...]  # usable, but past MAX_PROFILE_SCAN_ROOTS


def extras_payload(
    settings: Settings, roots: Sequence[Path]
) -> tuple[tuple[str, str], ...]:
    """The two keys as (key, JSON text) pairs, the shape `_encoded`'s `unknown` takes.

    Raises `RegistryError`, naming the count, past `MAX_PROFILE_SCAN_ROOTS`
    folders: a profile its own import refuses is not worth writing.
    """
    if len(roots) > MAX_PROFILE_SCAN_ROOTS:
        raise RegistryError(
            f"not exporting {len(roots)} scan folders; a profile holds at most "
            f"{MAX_PROFILE_SCAN_ROOTS}"
        )
    # Not `canonical_json`, which sorts the keys: the file keeps
    # `PORTABLE_KEYS`' order, which is the order `settings.json` uses.
    return (
        (PREFERENCES_KEY, json.dumps(portable_payload(settings), allow_nan=False)),
        (SCAN_ROOTS_KEY, json.dumps([str(root) for root in roots])),
    )


def read_extras(unknown: tuple[tuple[str, str], ...]) -> ProfileExtras:
    """The two keys from a profile's `LoadResult.unknown`; other keys ignored.

    A refused key comes back as `None` with its reason, and the reasons
    refuse the import, so nothing half-read is ever applied.
    """
    found = dict(unknown)
    reasons: list[str] = []
    preferences: Mapping[str, object] | None = None
    roots: tuple[Path, ...] | None = None
    if PREFERENCES_KEY in found:
        preferences, why = _preferences(json.loads(found[PREFERENCES_KEY]))
        reasons.extend(why)
    if SCAN_ROOTS_KEY in found:
        roots, reason = _scan_roots(json.loads(found[SCAN_ROOTS_KEY]))
        if reason is not None:
            reasons.append(reason)
    return ProfileExtras(preferences, roots, tuple(reasons))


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
        return None, [f"{PREFERENCES_KEY}: {quoted(value)} is not an object"]
    foreign = sorted(key for key in value if key not in PORTABLE_KEYS)
    if foreign:
        return None, [
            f"{PREFERENCES_KEY}: holds keys this version does not carry "
            f"({quoted(', '.join(foreign))})"
        ]
    given = {key: item for key, item in value.items() if item is not None}
    # No fallback in the reasons: a refused value refuses the import whole.
    read, why = read_fields(given, given, Settings(), say_fallback=False)
    if why:
        return None, [f"{PREFERENCES_KEY}: {reason}" for reason in why]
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
        return None, f"{SCAN_ROOTS_KEY}: {quoted(value)} is not a list of strings"
    if len(value) > MAX_PROFILE_SCAN_ROOTS:
        return None, (
            f"{SCAN_ROOTS_KEY}: holds {len(value)} folders, more than "
            f"{MAX_PROFILE_SCAN_ROOTS}"
        )
    for item in value:
        if not Path(item).is_absolute():
            return None, f"{SCAN_ROOTS_KEY}: {quoted(item)} is not an absolute path"
    return tuple(Path(item) for item in value), None


def merged_scan_roots(current: Sequence[Path], imported: Sequence[Path]) -> MergedRoots:
    """`current` in its order, then each imported folder not already there.

    A folder is added only when it is a directory on this machine and the
    scan-roots file can store it (`scanroots.scan_root_problem`); any other is
    skipped, and named by the caller. "Already there" compares resolved paths,
    so one folder spelled two ways is added, or skipped, once.

    The union stops at `MAX_PROFILE_SCAN_ROOTS`: past it the next export
    would refuse. The usable folders left out come back in `over_limit`, for
    the caller to name.
    """
    seen = {_identity(root) for root in current}
    room = MAX_PROFILE_SCAN_ROOTS - len(current)
    added: list[Path] = []
    skipped: list[Path] = []
    over_limit: list[Path] = []
    for root in imported:
        identity = _identity(root)
        if identity in seen:
            continue
        seen.add(identity)
        if scan_root_problem(root) is not None or not _is_dir(root):
            skipped.append(root)
        elif len(added) >= room:
            over_limit.append(root)
        else:
            added.append(root)
    return MergedRoots(
        tuple(current) + tuple(added),
        tuple(added),
        tuple(skipped),
        tuple(over_limit),
    )


def _identity(root: Path) -> Path:
    """`root` resolved, or as written when it cannot be resolved."""
    try:
        return root.resolve()
    except (OSError, RuntimeError):
        return root


def _is_dir(root: Path) -> bool:
    """`Path.is_dir` raises on a folder it cannot stat (the `pathlib` trap in
    `docs/claude/traps.md`); such a folder is skipped like a missing one."""
    try:
        return root.is_dir()
    except (OSError, ValueError):
        return False
