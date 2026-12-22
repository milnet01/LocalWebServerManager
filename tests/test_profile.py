"""LWSM-1558 — the profile's preferences and scan folders (`profile.py`).

Core: no QtWidgets here, as the module it tests (`coding-overrides.md` § O1).
"""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from pathlib import Path

import pytest

from lwsm import profile, registry, settings
from lwsm.registry import LoadResult, ProjectRecord
from lwsm.settings import Settings
from theme_samples import harbour, theme_of

# Every key `settings.json` writes that describes this machine or this install
# rather than a choice the user would carry (spec § 3).
NEVER_EXPORTED = {
    "x",
    "y",
    "width",
    "height",
    "maximized",
    "update_skip",
    "update_window_width",
    "update_window_height",
    "tray_notice_shown",
}


def every_key_set() -> Settings:
    """A session whose settings hold a non-default value in every key."""
    return replace(
        Settings(),
        theme="graphite",
        text_scale=150,
        poll_interval_ms=2000,
        log_max_mib=12,
        x=10,
        y=20,
        width=800,
        height=600,
        maximized=True,
        single_key_shortcuts=False,
        error_markers=("panic:",),
        update_check=False,
        update_skip="0.6.0",
        update_window_width=500,
        update_window_height=400,
        tray_notice_shown=True,
    )


def test_export_writes_exactly_the_portable_preferences_and_the_folders(
    tmp_path: Path,
) -> None:
    """INV-1. Dies on `extras_payload` serialising `_payload` whole."""
    path = tmp_path / "profile.json"
    roots = (Path("/home/user/Projects"), Path("/srv/sites"))
    registry.export_profile(
        path,
        [ProjectRecord(path=Path("/srv/a"), name="a")],
        load=LoadResult([], [], 0),
        extras=profile.extras_payload(every_key_set(), roots),
    )

    document = json.loads(path.read_text(encoding="utf-8"))

    assert list(document["preferences"]) == list(settings.PORTABLE_KEYS)
    assert document["preferences"] == {
        "theme": "graphite",
        "text_scale": 150,
        "poll_interval_ms": 2000,
        "log_max_mib": 12,
        "single_key_shortcuts": False,
        "error_markers": ["panic:"],
        "update_check": False,
    }
    assert document["scan_roots"] == ["/home/user/Projects", "/srv/sites"]
    assert not NEVER_EXPORTED & set(document)
    assert not NEVER_EXPORTED & set(document["preferences"])
    assert document["schema_version"] == 1


def test_the_portable_keys_are_every_written_key_but_the_machine_ones() -> None:
    """A key added to `settings.json` must be sorted into one side or the
    other, or it is silently never carried."""
    written = set(settings._payload(Settings())) - {"schema_version"}

    assert set(settings.PORTABLE_KEYS) == written - NEVER_EXPORTED


def test_an_export_refuses_more_folders_than_its_own_import_takes() -> None:
    """Export never writes a profile its own import refuses (spec § 4.4)."""
    too_many = tuple(
        Path(f"/srv/{n}") for n in range(profile.MAX_PROFILE_SCAN_ROOTS + 1)
    )

    with pytest.raises(registry.RegistryError, match=str(len(too_many))):
        profile.extras_payload(Settings(), too_many)
    assert profile.extras_payload(Settings(), too_many[:-1])


def extras_of(document: dict) -> profile.ProfileExtras:
    return profile.read_extras(
        tuple((key, json.dumps(value)) for key, value in document.items())
    )


def test_read_extras_round_trips_what_export_writes() -> None:
    roots = (Path("/home/user/Projects"),)
    chosen = every_key_set()

    extras = profile.read_extras(profile.extras_payload(chosen, roots))

    assert extras.reasons == ()
    assert extras.scan_roots == roots
    assert extras.preferences == {
        key: getattr(chosen, key) for key in settings.PORTABLE_KEYS
    }


def test_a_profile_without_the_keys_has_no_extras() -> None:
    """A 0.7.0 profile; any other top-level key is not ours to read."""
    extras = extras_of({"later_key": 1})

    assert extras == profile.ProfileExtras(None, None, ())


def test_a_null_preference_reads_as_absent() -> None:
    extras = extras_of({"preferences": {"theme": None, "text_scale": 150}})

    assert extras.reasons == ()
    assert extras.preferences == {"text_scale": 150}


@pytest.mark.parametrize(
    ("document", "fragment"),
    [
        ({"preferences": ["theme"]}, "not an object"),
        ({"preferences": {"geometry": 1}}, "geometry"),
        ({"preferences": {"x": 10}}, "x"),
        ({"preferences": {"text_scale": 130}}, "text_scale"),
        ({"scan_roots": "/srv"}, "not a list"),
        ({"scan_roots": ["/srv", 7]}, "not a list"),
        ({"scan_roots": ["relative/folder"]}, "relative/folder"),
        (
            {
                "scan_roots": [
                    f"/srv/{n}" for n in range(profile.MAX_PROFILE_SCAN_ROOTS + 1)
                ]
            },
            str(profile.MAX_PROFILE_SCAN_ROOTS),
        ),
    ],
    ids=repr,
)
def test_an_unusable_extra_is_refused_with_a_reason(
    document: dict, fragment: str
) -> None:
    """Spec § 4.3's refusals, each named."""
    extras = extras_of(document)

    assert extras.reasons
    assert fragment in extras.reasons[0]


def test_imported_folders_are_added_after_the_current_ones(tmp_path: Path) -> None:
    """INV-7. Dies on the union replacing the list, or comparing unresolved
    strings: `dup` is spelled through `..` and must still count as present."""
    current_a = tmp_path / "a"
    current_b = tmp_path / "b"
    new_1 = tmp_path / "new1"
    new_2 = tmp_path / "new2"
    for folder in (current_a, current_b, new_1, new_2):
        folder.mkdir()
    duplicate = tmp_path / "b" / ".." / "a"
    missing = tmp_path / "missing"

    merged = profile.merged_scan_roots(
        (current_a, current_b), (new_1, duplicate, missing, new_2)
    )

    assert merged.roots == (current_a, current_b, new_1, new_2)
    assert merged.added == (new_1, new_2)
    assert merged.skipped == (missing,)


def test_a_folder_the_scan_roots_file_cannot_hold_is_skipped(tmp_path: Path) -> None:
    """INV-7's `scan_root_problem` half: a directory whose name ends in a
    space exists and is absolute, and would come back as another folder."""
    odd = tmp_path / "trailing "
    odd.mkdir()

    merged = profile.merged_scan_roots((), (odd,))

    assert merged.added == ()
    assert merged.skipped == (odd,)


def test_the_merge_stops_at_the_profile_limit_and_names_the_rest(
    tmp_path: Path,
) -> None:
    """INV-10 (review 2026-12-07 F4): the union, not only the file's list, stays within
    `MAX_PROFILE_SCAN_ROOTS`, so the next export is not refused. The folders
    past it are named, never dropped silently."""
    limit = profile.MAX_PROFILE_SCAN_ROOTS
    current = tuple(tmp_path / f"current{n}" for n in range(limit - 2))
    imported = tuple(tmp_path / f"new{n}" for n in range(5))
    for folder in current + imported:
        folder.mkdir()

    merged = profile.merged_scan_roots(current, imported)

    assert len(merged.roots) == limit
    assert merged.added == imported[:2]
    assert merged.over_limit == imported[2:]
    assert merged.skipped == ()
    assert profile.extras_payload(Settings(), merged.roots)


def test_a_skipped_folder_is_named_once(tmp_path: Path) -> None:
    """Review 2026-12-07 F10: one missing folder spelled two ways is one
    folder, skipped or added."""
    missing = tmp_path / "missing"

    merged = profile.merged_scan_roots((), (missing, tmp_path / "x" / ".." / "missing"))

    assert merged.skipped == (missing,)


# --- LWSM-1630: the theme in use, when the user imported it -------------------


def test_an_imported_theme_travels_with_the_preferences_that_name_it() -> None:
    theme = theme_of(harbour())
    chosen = replace(Settings(), theme=theme.theme_id)

    pairs = profile.extras_payload(chosen, (), theme)
    extras = profile.read_extras(pairs)

    assert [key for key, _ in pairs] == [
        "preferences",
        "scan_roots",
        profile.IMPORTED_THEME_KEY,
    ]
    assert extras.reasons == ()
    assert extras.theme == theme


def test_a_built_in_theme_adds_no_key() -> None:
    """So a profile without an imported theme stays what 0.8.0 wrote before."""
    keys = [key for key, _ in profile.extras_payload(Settings(), ())]

    assert keys == ["preferences", "scan_roots"]


def test_a_refused_theme_refuses_the_profile() -> None:
    """LWSM-1558 INV-4, for the third key: every reason, each naming it."""
    document = harbour(name=7)
    document["colours"]["accent"] = "gold"
    pairs = (
        ("preferences", json.dumps({"theme": "midnight"})),
        ("imported_theme", json.dumps(document)),
    )

    extras = profile.read_extras(pairs)

    assert extras.theme is None
    assert len(extras.reasons) == 2
    assert all(reason.startswith("imported_theme: ") for reason in extras.reasons)


@pytest.mark.parametrize(
    "preferences", [None, {"theme": "midnight"}, {"text_scale": 125}]
)
def test_a_theme_its_preferences_do_not_name_is_dropped(
    preferences: dict | None, caplog
) -> None:
    pairs = [("imported_theme", json.dumps(harbour()))]
    if preferences is not None:
        pairs.append(("preferences", json.dumps(preferences)))

    with caplog.at_level(logging.INFO, logger="lwsm.profile"):
        extras = profile.read_extras(tuple(pairs))

    assert extras.theme is None
    assert extras.reasons == ()
    assert "Harbour" in caplog.text


def test_a_null_theme_reads_as_absent() -> None:
    extras = profile.read_extras((("imported_theme", "null"),))

    assert (extras.theme, extras.reasons, extras.held) == (None, (), False)


# --- LWSM-1638: folders that do not answer, and text no disk accepts ---------


def test_a_dead_scan_folder_does_not_hold_the_window(dead_mount, tmp_path) -> None:
    """The merge runs on the window's thread. A dead folder of the user's stays
    as written, a dead imported one is named as skipped, and the rest is added."""
    kept = Path(dead_mount.path) / "mine"
    offered = Path(dead_mount.path) / "theirs"

    merged = profile.merged_scan_roots((kept,), (offered, kept, tmp_path))

    assert dead_mount.held == [], "the window's thread asked the dead mount"
    assert merged.roots == (kept, tmp_path)
    assert merged.skipped == (offered,)


def test_an_imported_folder_holding_a_nul_is_skipped_and_named(tmp_path) -> None:
    """INV-7: such a folder is just not added. It raised, after the projects were
    already in, and no preference or folder of the profile was applied."""
    odd = Path("/srv/a\x00b")

    merged = profile.merged_scan_roots((), (odd, tmp_path))

    assert merged.added == (tmp_path,)
    assert merged.skipped == (odd,)
