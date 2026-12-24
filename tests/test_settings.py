"""LWSM-1031 — settings.json, the file the theme choice survives a restart in.

The rule this file exists to hold is the one that separates `settings.py` from
`registry.py`: **a bad settings file must never cost the user a window.** Every
test below that feeds `load()` something hostile asserts two things — the
defaults came back, and a reason says why — because returning the defaults
silently is the same failure as raising.
"""

from __future__ import annotations

import json
import os
import stat
from dataclasses import replace
from pathlib import Path

import pytest

from core_translator import in_capitals
from lwsm import configfile, settings
from lwsm.configfile import ConfigFileError, ConfigFileNotDurable
from lwsm.message import Message, shown, why
from lwsm.settings import Settings, SettingsError, SettingsNotDurable


def write(path: Path, document: object) -> Path:
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


# --- where the file lives -----------------------------------------------------


def test_settings_sits_beside_projects_json(monkeypatch: pytest.MonkeyPatch) -> None:
    """Derived from `registry.default_projects_path`, never recomputed, so the
    two files cannot land in different directories when one is fixed."""
    monkeypatch.setenv("XDG_CONFIG_HOME", "/xdg")

    from lwsm.registry import default_projects_path

    assert settings.default_settings_path() == Path(
        "/xdg/localwebservermanager/settings.json"
    )
    assert settings.default_settings_path().parent == default_projects_path().parent


# --- load: never raises, always says why --------------------------------------


@pytest.mark.parametrize(
    ("body", "why"),
    [
        ('{"schema_version": 1, "theme": "emerald",}', "a JSON typo"),
        ("[1, 2, 3]", "a non-object root"),
        ('{"schema_version": 2, "theme": "emerald"}', "an unknown schema_version"),
    ],
)
def test_a_refused_document_says_so_and_not_only_why(
    tmp_path: Path, body: str, why: str
) -> None:
    """The analogue of `registry.rows_refused` (LWSM-1163).

    `load()` is total, so a whole-document refusal and a first run both come
    back as `Settings()` — and the difference matters enormously to a WRITER,
    because writing the defaults back over the first is data loss and over the
    second is correct. A reason string cannot carry that: `reasons` is also
    non-empty when a single field was refused, where writing IS correct.
    """
    path = tmp_path / "settings.json"
    path.write_text(body, encoding="utf-8")

    result = settings.load(path)
    assert result.settings == Settings(), why
    assert result.reasons, why
    assert result.document_refused is True, why


@pytest.mark.parametrize(
    ("body", "why"),
    [
        ("", "a missing file"),
        ('{"schema_version": 1, "theme": "emerald"}', "a clean file"),
        ('{"schema_version": 1, "text_scale": 9999}', "one refused field"),
    ],
)
def test_a_document_that_was_read_is_not_reported_as_refused(
    tmp_path: Path, body: str, why: str
) -> None:
    """The other half, and the half that keeps the flag from being useless.

    A first run has nothing to lose and must still be writable, and a file
    whose SHAPE was fine keeps every field it could parse — so writing the
    default back over the one it could not is what the user asked for.
    """
    path = tmp_path / "settings.json"
    if body:
        path.write_text(body, encoding="utf-8")

    assert settings.load(path).document_refused is False, why


def test_a_missing_file_is_the_defaults_and_is_not_a_complaint(tmp_path: Path) -> None:
    """First run. A clean machine must not report a problem it does not have,
    which is why this is the one refusal-free path that returns defaults."""
    result = settings.load(tmp_path / "settings.json")

    assert result.settings == Settings()
    assert result.reasons == []


@pytest.mark.parametrize(
    ("document", "fragment"),
    [
        ({"schema_version": 1, "theme": 7}, "is not a string"),
        ({"schema_version": 1, "theme": True}, "is not a string"),
        ({"schema_version": 1, "theme": ""}, "is not a usable id"),
        ({"schema_version": 1, "theme": "x" * 65}, "is not a usable id"),
        ({"schema_version": 2, "theme": "emerald"}, "schema_version"),
        ([1, 2, 3], "not an object"),
    ],
)
def test_a_hostile_field_yields_the_default_and_a_reason(
    tmp_path: Path, document: object, fragment: str
) -> None:
    """`type(v) is not str` rather than `isinstance`, so `"theme": true` is
    refused — `isinstance(True, int)` is the reason `registry._is_int` exists
    and the same hand-edited file reaches here.

    The schema_version rows are ADR-0005's rule applied to preferences: a v2
    file may have re-used a key, so a version we do not know is not partially
    parsed.
    """
    path = write(tmp_path / "settings.json", document)

    result = settings.load(path)

    assert result.settings == Settings()
    assert len(result.reasons) == 1
    assert fragment in result.reasons[0]


@pytest.mark.parametrize(
    ("document", "why"),
    [
        ({"theme": "emerald"}, "no schema_version at all"),
        ({"schema_version": 0, "theme": "emerald"}, "an older version"),
        ({"schema_version": None, "theme": "emerald"}, "not a version at all"),
        # `type(v) is int` and not `isinstance`, for `_theme_or_reason`'s
        # reason: the file is hand-editable and `isinstance(True, int)` is True.
        ({"schema_version": True, "theme": "emerald"}, "a bool, not a version"),
    ],
)
def test_a_document_that_is_not_newer_is_read_forward_and_stays_writable(
    tmp_path: Path, document: object, why: str
) -> None:
    """Refusing everything that is not exactly our version made the NEXT bump
    self-blocking: every v1 file would be refused, and a refused document
    blocks the write that would have replaced it with a v2 one. It also lost
    every value in a hand-written file that simply omits the line (LWSM-1235).

    So the refusal narrows to a version NEWER than ours, which is the one case
    where overwriting destroys settings we cannot read. Anything else is read
    with the current field readers -- each of which validates its own value --
    and says so.
    """
    path = write(tmp_path / "settings.json", document)

    result = settings.load(path)

    assert result.settings.theme == "emerald", why
    # Said, and as a note rather than a reason: the save gate refuses on any
    # reason, so a reason here made the file unwritable (L5-H1).
    assert result.notes, why
    assert result.reasons == [], why
    assert result.document_refused is False, why


@pytest.mark.parametrize("version", [2, 99])
def test_a_document_newer_than_ours_is_still_refused(
    tmp_path: Path, version: int
) -> None:
    """The half that must NOT change. A newer app wrote this file, so it may
    have re-used a key (ADR-0005) and overwriting it destroys preferences we
    cannot understand. Defaults, and no writing over it."""
    path = write(
        tmp_path / "settings.json", {"schema_version": version, "theme": "emerald"}
    )

    result = settings.load(path)

    assert result.settings == Settings()
    assert result.reasons
    assert result.document_refused is True


def test_a_file_that_is_not_json_yields_the_defaults(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_bytes(b"{not json at all")

    result = settings.load(path)

    assert result.settings == Settings()
    assert "is not valid JSON" in result.reasons[0]


def test_a_reason_cannot_forge_a_second_log_record(tmp_path: Path) -> None:
    """Every reason interpolates a fragment of a hand-edited file, so it goes
    through `configfile.quoted` — which escapes a newline (LWSM-1078). A
    rejection reason reaches both the app log and the banner.
    """
    path = write(tmp_path / "settings.json", {"schema_version": 1, "theme": "a\nb"})

    result = settings.load(path)

    assert result.reasons
    assert "\n" not in result.reasons[0]


def test_a_fifo_at_the_path_does_not_hang_the_load(tmp_path: Path) -> None:
    """`configfile.read_bounded` opens O_NONBLOCK and refuses a non-regular
    file. Without it `Path.read_bytes()` blocks forever — no window, no error,
    no log line (LWSM-1104, measured on projects.json)."""
    path = tmp_path / "settings.json"
    os.mkfifo(path)

    result = settings.load(path)

    assert result.settings == Settings()
    assert "cannot be read" in result.reasons[0]
    assert result.document_refused is True, (
        "an unreadable file must not be written back as defaults (LWSM-1163)"
    )


def test_a_directory_at_the_path_is_a_reason_and_not_a_first_run(
    tmp_path: Path,
) -> None:
    """The two default-returning paths must stay distinguishable.

    A missing file is first run and earns no reason; anything else that cannot
    be read earns one. Folding the second into the first is a one-word edit
    (`except (FileNotFoundError, IsADirectoryError)`) that no other test here
    could see — it survived the mutation probe, which is why this exists.
    """
    path = tmp_path / "settings.json"
    path.mkdir()

    result = settings.load(path)

    assert result.settings == Settings()
    assert result.reasons, "a path that cannot be read must not read as a first run"
    assert "cannot be read" in result.reasons[0]
    assert result.document_refused is True, (
        "an unreadable file must not be written back as defaults (LWSM-1163)"
    )


def test_an_editor_added_bom_does_not_refuse_the_file(tmp_path: Path) -> None:
    """LWSM-1182 — `registry` decodes `utf-8-sig` and this decoded `utf-8`.

    `registry.py`'s own comment states the reasoning and it applies here word
    for word: a BOM is invisible in the editor that added it, and refusing the
    whole file reports a problem at byte 0 that the user cannot see.

    LWSM-1163 turned that from cosmetic into permanent. Before the gate a BOM
    meant defaults and the next save rewrote the file clean; with it, every
    write refuses, so no preference persists for as long as the BOM is there.
    So the assertion that matters is `document_refused`, not just the value.
    """
    path = tmp_path / "settings.json"
    path.write_text('{"schema_version": 1, "theme": "emerald"}', encoding="utf-8-sig")

    result = settings.load(path)

    assert result.settings.theme == "emerald"
    assert result.reasons == []
    assert result.document_refused is False, (
        "a BOM must not make settings.json permanently un-writable"
    )


def test_a_repeated_key_is_a_reason_so_the_next_save_cannot_delete_it(
    tmp_path: Path,
) -> None:
    """review-code 2026-11-04 L09: the shared reader reports repeated keys
    and this loader threw the report away, where `registry` says each one
    (LWSM-1357 built the reader to end exactly that drift). A hand-edited
    `"theme"` twice loaded the second with nothing said, `save_field`'s
    any-reason gate passed, and the next window close deleted the first.

    A REASON, not a note: notes never stop a write, and stopping the write is
    the point.
    """
    path = tmp_path / "settings.json"
    path.write_text(
        '{"schema_version": 1, "theme": "emerald", "theme": "amber"}',
        encoding="utf-8",
    )

    result = settings.load(path)

    assert result.settings.theme == "amber", "precondition: last one wins"
    assert any("theme" in reason for reason in result.reasons), (
        f"a repeated key was dropped without a reason: {result.reasons!r}"
    )


def test_reasons_cut_at_the_cap_say_how_many_were_not_shown(tmp_path: Path) -> None:
    """LWSM-1530: a cap with no tail reads exactly like completeness.

    25 repeated keys made 25 reasons and `load` kept 20 with no sign of the
    other 5 (`BoundedReasons` exists so that never happens).
    """
    path = tmp_path / "settings.json"
    keys = [f"k{n:02d}" for n in range(25)]
    body = ", ".join(f'"{key}": 1, "{key}": 2' for key in keys)
    path.write_text("{" + body + "}", encoding="utf-8")

    result = settings.load(path)

    assert len(result.reasons) == settings.MAX_REASONS + 1
    assert result.reasons[-1] == "and 5 more problem(s) in this file, not shown"


def test_reasons_under_the_cap_get_no_tail(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text('{"a": 1, "a": 2}', encoding="utf-8")

    result = settings.load(path)

    assert len(result.reasons) == 1
    assert "more problem" not in result.reasons[0]


def test_a_deeply_nested_document_is_a_reason_and_not_a_crash(tmp_path: Path) -> None:
    """`RecursionError` is not a `ValueError`, so it escaped by itself.

    LWSM-1164, and LWSM-1116's shape exactly: the guard exists next door and
    is missing here. `registry.py` catches `(ValueError, RecursionError)` with
    a comment saying why — `RecursionError` -> `RuntimeError` -> `Exception`,
    so it needs naming whatever `except ValueError` would catch — and
    `settings.load()` named only `(UnicodeDecodeError, ValueError)`.

    40 KB, well inside `MAX_FILE_BYTES`, so the size cap never sees it. It
    propagated out of `build_window`, whose `try` catches only `RegistryError`,
    and out of `main()`: the app died with a traceback and no window, every
    launch, until someone deleted the file by hand. Three passages promised
    this could not happen — `load()`'s docstring, the module docstring, and
    `build_window`'s comment.
    """
    path = tmp_path / "settings.json"
    path.write_text("[" * 20_000 + "]" * 20_000, encoding="utf-8")

    result = settings.load(path)

    assert result.settings == Settings()
    assert result.reasons
    assert result.document_refused is True


def test_an_oversized_file_is_refused_rather_than_read(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_bytes(b"x" * ((1 << 20) + 1))

    result = settings.load(path)

    assert result.settings == Settings()
    assert "cannot be read" in result.reasons[0]
    assert result.document_refused is True, (
        "an unreadable file must not be written back as defaults (LWSM-1163)"
    )


def test_a_good_file_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"

    settings.save(path, Settings(theme="emerald"))

    result = settings.load(path)
    assert result.settings.theme == "emerald"
    assert result.reasons == []


def test_an_unknown_theme_id_is_stored_and_not_second_guessed(
    tmp_path: Path,
) -> None:
    """Membership is `theme.theme_for_id`'s question, not this module's — a
    core module may not import the theme layer (`coding-overrides.md § O1`). This test
    pins that split: the id is carried through, shape-checked only.
    """
    path = write(
        tmp_path / "settings.json", {"schema_version": 1, "theme": "solarized"}
    )

    result = settings.load(path)

    assert result.settings.theme == "solarized"
    assert result.reasons == []


# --- save ---------------------------------------------------------------------


def test_the_file_is_written_at_0600_in_a_0700_directory(tmp_path: Path) -> None:
    """The mode comes from `mkstemp` and `prepare_config_dir`, not from the
    umask — `Path.write_text` creates at `0666 & ~umask`, which is how a config
    file gets a mode nobody chose."""
    path = tmp_path / "cfg" / "settings.json"

    settings.save(path, Settings(theme="ledger"))

    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_a_symlink_at_the_target_is_refused_rather_than_destroyed(
    tmp_path: Path,
) -> None:
    """`os.replace` replaces the *symlink*, not its target, so the user's
    deliberate indirection becomes a plain file. Measured on Python 3.13 for
    projects.json; `settings.json` reaches the same writer."""
    real = tmp_path / "real.json"
    real.write_text("{}", encoding="utf-8")
    link = tmp_path / "settings.json"
    link.symlink_to(real)

    with pytest.raises(SettingsError, match="symlink"):
        settings.save(link, Settings(theme="mint"))

    assert link.is_symlink()
    assert real.read_text(encoding="utf-8") == "{}"


def test_a_write_failure_raises_settings_error_not_config_file_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`SettingsError` subclasses `ConfigFileError`, so a caller catching the
    narrow type must actually receive the narrow type — the same conversion
    `registry.save_projects` makes and for the same reason."""

    def refuse(*args: object, **kwargs: object) -> None:
        raise ConfigFileError("could not be written (read-only file system)")

    monkeypatch.setattr(settings, "write_atomically", refuse)

    with pytest.raises(SettingsError, match="read-only"):
        settings.save(tmp_path / "settings.json", Settings())


def test_the_saved_document_carries_its_schema_version(tmp_path: Path) -> None:
    """LWSM-1018 grows this file with its own fields. Without the version, the
    day it changes shape there is nothing to branch on."""
    path = tmp_path / "settings.json"

    settings.save(path, Settings(theme="graphite"))

    document = json.loads(path.read_text(encoding="utf-8"))
    assert document == {
        "schema_version": settings.SCHEMA_VERSION,
        "theme": "graphite",
        # Every field, written even at its default (LWSM-1032). A key that
        # appears only when it differs is one a hand-editor has to guess about.
        # This is the one place the whole document shape is asserted, so a
        # field added without a decision about that lands here as a failure.
        "text_scale": 100,
        # LWSM-1018's two. Scan roots are deliberately NOT here: they stay in
        # the `scan-roots` file (LWSM-1144), and this assertion is what would
        # catch someone quietly copying them in.
        "poll_interval_ms": 1000,
        "log_max_mib": 5,
        # LWSM-1033's five, and the decision this assertion demands is
        # ADR-0007: plain integers and a boolean, never a `saveGeometry()`
        # blob, so a user who cannot reach the window can fix it by editing
        # the file. `null` until the window has been closed once — there is no
        # position a window has never been at, and 0 is a real coordinate.
        "x": None,
        "y": None,
        "width": None,
        "height": None,
        "maximized": False,
        # LWSM-1475. On by default: the keys are a shipped feature, and the
        # switch exists for the speech-input user who needs them off.
        "single_key_shortcuts": True,
        # LWSM-1036. A list of plain strings, so a user whose runtime shouts
        # differently can add its word by hand.
        "error_markers": ["Traceback", "ERROR", "CRITICAL", "Exception"],
        # LWSM-1548. Inside schema v1: an older build keeps both through
        # `Settings.unknown`. The skip is `null` until a version is skipped.
        "update_check": True,
        "update_skip": None,
        # LWSM-1582. `null` until the user resizes the Update window, so its
        # default keeps following the main window's size.
        "update_window_width": None,
        "update_window_height": None,
        # LWSM-1017. False until the first close hides the window in the tray.
        "tray_notice_shown": False,
        # LWSM-1554. `null` follows the system's language.
        "language": None,
    }


# --- LWSM-1032: the text-size setting -----------------------------------------


def test_the_text_scale_defaults_to_a_hundred_percent(tmp_path: Path) -> None:
    """A first run must not be magnified. The control multiplies the desktop's
    own font (`design-accessibility.md § Accessibility`), so 100 % means "whatever the
    desktop already said" rather than a size of our choosing."""
    assert Settings().text_scale == 100
    assert settings.load(tmp_path / "absent.json").settings.text_scale == 100


def test_a_stored_text_scale_survives_the_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"

    # The largest size, which a narrowed limit would refuse.
    chosen = Settings(theme="graphite", text_scale=settings.MAX_TEXT_SCALE)

    settings.save(path, chosen)

    result = settings.load(path)
    assert result.reasons == []
    assert result.settings == chosen


@pytest.mark.parametrize(
    "stored",
    [
        99,  # below the floor
        201,  # above the ceiling
        137,  # in range but not a step the menu offers (LWSM-1281)
        0,
        -100,
        "150",  # the shape a hand-editor most plausibly writes
        150.0,  # JSON has one number type and a float is not an int here
        True,  # `isinstance(True, int)` is True, and the file is hand-editable
        None,
        [150],
    ],
)
def test_an_unusable_text_scale_falls_back_and_says_so(tmp_path: Path, stored) -> None:
    """The whole file is still usable — `load()` never raises — but the user is
    told which field was ignored.

    `None` is in the list deliberately, and it is the one that is NOT a
    refusal: `_theme_or_reason` treats a missing key and an explicit `null`
    alike, and this field follows it rather than inventing a second rule.
    """
    path = write(
        tmp_path / "settings.json", {"schema_version": 1, "text_scale": stored}
    )

    result = settings.load(path)

    assert result.settings.text_scale == 100
    if stored is None:
        assert result.reasons == [], "an absent field is not a complaint"
    else:
        assert len(result.reasons) == 1
        assert "text_scale" in result.reasons[0]


def test_a_bad_text_scale_does_not_cost_the_theme(tmp_path: Path) -> None:
    """The two fields are independent. A file with one unusable field must keep
    the other — the shape `registry`'s "a bad port loses the field, not the
    row" already has, one file along."""
    path = write(
        tmp_path / "settings.json",
        {"schema_version": 1, "theme": "graphite", "text_scale": 5000},
    )

    result = settings.load(path)

    assert result.settings.theme == "graphite"
    assert result.settings.text_scale == 100
    assert len(result.reasons) == 1


# --- LWSM-1018's two numbers --------------------------------------------------
#
# Parametrised over BOTH fields rather than written once for one of them. The
# code branches on a closed set of bounded integers, and CLAUDE.md's
# one-row-fixture trap is explicit that a closed set needs a fixture per member:
# a helper that read the wrong bound for one field would otherwise pass.

BOUNDED = [
    ("poll_interval_ms", settings.MIN_POLL_INTERVAL_MS, settings.MAX_POLL_INTERVAL_MS),
    ("log_max_mib", settings.MIN_LOG_MAX_MIB, settings.MAX_LOG_MAX_MIB),
    # LWSM-1033's four. Two bounds, not one: a coordinate may be negative,
    # because a second monitor to the left of the primary one is at a negative
    # x, and a size may not. Listed here rather than given tests of their own
    # for the reason the comment above gives — a helper reading the wrong
    # bound for one field passes every test written for another.
    ("x", settings.MIN_WINDOW_COORD, settings.MAX_WINDOW_COORD),
    ("y", settings.MIN_WINDOW_COORD, settings.MAX_WINDOW_COORD),
    ("width", settings.MIN_WINDOW_PX, settings.MAX_WINDOW_PX),
    ("height", settings.MIN_WINDOW_PX, settings.MAX_WINDOW_PX),
]


@pytest.mark.parametrize(("field", "low", "high"), BOUNDED)
def test_a_bounded_number_survives_a_round_trip(
    tmp_path: Path, field: str, low: int, high: int
) -> None:
    """Saved, re-read, and the same value comes back with no complaint. The two
    limits themselves, which the dialog offers."""
    path = tmp_path / "settings.json"
    for chosen in (low, high):
        settings.save(path, replace(Settings(), **{field: chosen}))
        result = settings.load(path)

        assert getattr(result.settings, field) == chosen
        assert result.reasons == []


@pytest.mark.parametrize(("field", "low", "high"), BOUNDED)
@pytest.mark.parametrize("offset", [-1, 1], ids=["below", "above"])
def test_a_number_outside_its_range_is_refused_with_a_reason(
    tmp_path: Path, field: str, low: int, high: int, offset: int
) -> None:
    """Both ends, because a one-sided bound is a bound nobody checked.

    Dies on widening either comparison in `_bounded_int_or_reason` to `<`/`>`.
    """
    out_of_range = low - 1 if offset < 0 else high + 1
    path = write(
        tmp_path / "settings.json",
        {
            "schema_version": settings.SCHEMA_VERSION,
            field: out_of_range,
        },
    )

    result = settings.load(path)

    assert getattr(result.settings, field) == getattr(Settings(), field)
    assert any(field in reason and "outside" in reason for reason in result.reasons), (
        f"{field}={out_of_range} was defaulted with no reason saying why"
    )


@pytest.mark.parametrize(("field", "low", "high"), BOUNDED)
@pytest.mark.parametrize("value", [True, 1.5, "1000", None, [], {}], ids=str)
def test_a_number_that_is_not_a_whole_number_is_refused(
    tmp_path: Path, field: str, low: int, high: int, value: object
) -> None:
    """`True` and `1.5` are the two that matter, and both are live cases.

    `isinstance(True, int)` is True and `json.loads` produces a real `bool`, so
    without the `type(...) is int` check `true` reads as 1 — inside no range
    here, but the complaint the user would get names a number nobody wrote. A
    float is refused rather than rounded, because a value `save()` cannot
    round-trip is one it would silently rewrite under a user who hand-edited it.

    `None` is the exception and is asserted as such: a missing key and an
    explicit `null` both mean "not set", so neither earns a reason.
    """
    path = write(
        tmp_path / "settings.json",
        {
            "schema_version": settings.SCHEMA_VERSION,
            field: value,
        },
    )

    result = settings.load(path)

    assert getattr(result.settings, field) == getattr(Settings(), field)
    if value is None:
        assert result.reasons == [], "an explicit null is not a refusal"
    else:
        assert any(field in reason for reason in result.reasons)


@pytest.mark.parametrize(("field", "low", "high"), BOUNDED)
def test_a_bad_field_keeps_every_other_field(
    tmp_path: Path, field: str, low: int, high: int
) -> None:
    """One unusable value must not drag the rest back to their defaults.

    This is `registry`'s rule — a bad port loses the field, not the row —
    applied to the settings file. Dies on any `return LoadResult(Settings(), ...)`
    added to the per-field loop.
    """
    document: dict[str, object] = {
        "schema_version": settings.SCHEMA_VERSION,
        "theme": "graphite",
        "text_scale": 150,
        field: "not a number",
    }
    for name, name_low, _ in BOUNDED:
        if name != field:
            document[name] = name_low
    path = write(tmp_path / "settings.json", document)

    result = settings.load(path)

    assert result.settings.theme == "graphite", "a bad number lost the theme"
    assert result.settings.text_scale == 150, "a bad number lost the text scale"
    for name, name_low, _ in BOUNDED:
        if name != field:
            assert getattr(result.settings, name) == name_low, (
                f"a bad {field} lost {name}"
            )
    assert len(result.reasons) == 1, result.reasons


# --- LWSM-1033: `maximized`, the file's one boolean ---------------------------


@pytest.mark.parametrize("stored", [1, 0, "true", "yes", 1.0, None, [], {}], ids=str)
def test_a_maximised_flag_that_is_not_a_boolean_is_refused(
    tmp_path: Path, stored: object
) -> None:
    """`1` is the case that matters, and it is the mirror of the bool-as-int
    check the numbers make.

    A hand-editor writing `1` for "yes" is entirely plausible — this file is
    meant to be edited — and accepting it would mean `0` and `1` round-tripping
    back out as `false` and `true`. A settings file that changes under a user
    who edited it is the objection `_bounded_int_or_reason` already makes about
    rounding a float, applied to the other type.

    `None` is in the list and is the one value that is NOT a complaint: an
    absent key is a first run, not a refusal, which is why the assertion below
    is about the value rather than about the reason.
    """
    path = write(
        tmp_path / "settings.json",
        {"schema_version": settings.SCHEMA_VERSION, "maximized": stored},
    )

    result = settings.load(path)

    assert result.settings.maximized is False
    if stored is not None:
        assert any("maximized" in reason for reason in result.reasons), (
            f"maximized={stored!r} was defaulted with no reason saying why"
        )
    else:
        assert result.reasons == []


@pytest.mark.parametrize("stored", [True, False], ids=str)
def test_a_real_boolean_survives_the_round_trip(tmp_path: Path, stored: bool) -> None:
    """Both values, because a check that only ever sees `True` cannot tell a
    working flag from one hardcoded to the value it was given."""
    path = tmp_path / "settings.json"

    settings.save(path, replace(Settings(), maximized=stored))
    result = settings.load(path)

    assert result.settings.maximized is stored
    assert result.reasons == []


# --- LWSM-1475: the single-key shortcuts switch -------------------------------


def test_single_key_shortcuts_are_on_unless_the_file_says_otherwise(
    tmp_path: Path,
) -> None:
    """A file from before the switch existed has no key, and its user had the
    keys; turning them off on upgrade would take a feature away unasked."""
    path = write(
        tmp_path / "settings.json", {"schema_version": settings.SCHEMA_VERSION}
    )

    result = settings.load(path)

    assert result.settings.single_key_shortcuts is True
    assert result.reasons == []


@pytest.mark.parametrize("stored", [True, False], ids=str)
def test_the_single_key_shortcuts_switch_survives_the_round_trip(
    tmp_path: Path, stored: bool
) -> None:
    path = tmp_path / "settings.json"

    settings.save(path, replace(Settings(), single_key_shortcuts=stored))
    result = settings.load(path)

    assert result.settings.single_key_shortcuts is stored
    assert result.reasons == []


@pytest.mark.parametrize("stored", [0, "false", None], ids=str)
def test_a_shortcuts_switch_that_is_not_a_boolean_is_refused(
    tmp_path: Path, stored: object
) -> None:
    """`0` is the hand-editor's "no", and it is refused as `maximized`'s `1`
    is; `None` is an absent key, which is not a complaint."""
    path = write(
        tmp_path / "settings.json",
        {"schema_version": settings.SCHEMA_VERSION, "single_key_shortcuts": stored},
    )

    result = settings.load(path)

    assert result.settings.single_key_shortcuts is True
    if stored is not None:
        assert any("single_key_shortcuts" in reason for reason in result.reasons)
    else:
        assert result.reasons == []


# --- LWSM-1036: the lines that count as errors in the log panel --------------


def test_a_file_with_no_error_markers_gets_the_usual_set(tmp_path: Path) -> None:
    """Every file written before LWSM-1036 has no key; its user gets the
    defaults, with nothing to complain about."""
    path = write(
        tmp_path / "settings.json", {"schema_version": settings.SCHEMA_VERSION}
    )

    result = settings.load(path)

    assert result.settings.error_markers == settings.DEFAULT_ERROR_MARKERS
    assert result.reasons == []


@pytest.mark.parametrize(
    "stored", [(), ("npm ERR!",), ("panic:", "FATAL", "a.b(")], ids=repr
)
def test_error_markers_survive_the_round_trip(
    tmp_path: Path, stored: tuple[str, ...]
) -> None:
    """An empty list is a choice too: only the built-in exit-line rule."""
    path = tmp_path / "settings.json"

    settings.save(path, replace(Settings(), error_markers=stored))
    result = settings.load(path)

    assert result.settings.error_markers == stored
    assert result.reasons == []


@pytest.mark.parametrize(
    "stored",
    [
        "ERROR",
        {"ERROR": True},
        ["ERROR", 7],
        ["ERROR", ""],
        ["ERROR", "two\nlines"],
        ["x" * (settings.MAX_ERROR_MARKER_CHARS + 1)],
        [f"m{n}" for n in range(settings.MAX_ERROR_MARKERS + 1)],
        ["ERROR", "\ud800"],
    ],
    ids=[
        "a-string",
        "an-object",
        "a-number",
        "empty",
        "newline",
        "long",
        "many",
        "lone-surrogate",
    ],
)
def test_unusable_error_markers_fall_back_to_the_defaults_and_say_why(
    tmp_path: Path, stored: object
) -> None:
    """Whole field, like every other here: one bad entry is a reason, which
    stops the next save from rewriting what the user typed (LWSM-1271). An
    empty marker would match every line, and a newline none. A lone surrogate
    passed with no reason, then failed every save naming no field (LWSM-1511)."""
    path = write(
        tmp_path / "settings.json",
        {"schema_version": settings.SCHEMA_VERSION, "error_markers": stored},
    )

    result = settings.load(path)

    assert result.settings.error_markers == settings.DEFAULT_ERROR_MARKERS
    assert any("error_markers" in reason for reason in result.reasons)


def test_markers_typed_in_the_dialog_are_trimmed_and_deduplicated() -> None:
    """The editor shows no trailing space, so a stored one would be a marker
    the user cannot see they typed."""
    assert settings.clean_error_markers(
        ["  ERROR ", "", "ERROR", "\tpanic:", "   "]
    ) == ("ERROR", "panic:")


# --- LWSM-1237: the clip ate the cause, not the hostile input -----------------


def test_a_write_failure_keeps_the_reason_it_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The converter clipped the whole message to 120 characters.

    Nothing hostile is bounded by that clip: the only attacker-controlled part
    of a writer message is the path, and `quoted()` has already bounded it.
    What the clip removes is the fixed diagnostic tail -- the errno that says
    WHY the write failed -- and on the default path the prefix alone is close
    enough to 120 that the tail always went. The sibling converter in
    `registry` passes it through whole (LWSM-1237).
    """
    from lwsm.configfile import ConfigFileError

    message = "x" * 130 + ": could not be written (No space left on device)"

    def boom(*_args: object, **_kwargs: object) -> None:
        raise ConfigFileError(message)

    monkeypatch.setattr(settings, "write_atomically", boom)

    with pytest.raises(settings.SettingsError) as caught:
        settings.save(tmp_path / "settings.json", Settings())

    assert str(caught.value) == message, "the cause must survive the conversion"


# --- LWSM-1289: a key a newer build wrote survives an older build's save -------


def test_a_key_this_build_does_not_know_survives_a_load_and_save(
    tmp_path: Path,
) -> None:
    """`projects.json` got this in LWSM-1218; settings.json kept the old shape,
    reading named keys and writing a fixed set, so a preference added inside
    schema v1 was erased the first time an older build saved."""
    import json

    from lwsm import settings as settings_module

    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": settings_module.SCHEMA_VERSION,
                "theme": "midnight",
                "future_pref": {"nested": [1, 2]},
            }
        )
    )

    loaded = settings_module.load(path)
    settings_module.save(path, loaded.settings)

    written = json.loads(path.read_text())
    assert written["future_pref"] == {"nested": [1, 2]}
    assert written["theme"] == "midnight"


def test_an_unknown_key_never_overrides_a_known_one(tmp_path: Path) -> None:
    """Carried keys are written only where this build wrote nothing, so a
    stale copy of a known key cannot win over the value just chosen."""
    import json
    from dataclasses import replace

    from lwsm import settings as settings_module

    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"schema_version": 1, "theme": "midnight"}))
    loaded = settings_module.load(path).settings
    forged = replace(loaded, unknown=(("theme", '"ledger"'),))

    settings_module.save(path, forged)

    assert json.loads(path.read_text())["theme"] == "midnight"


def test_a_file_that_loads_can_still_be_saved_when_indenting_would_outgrow_it(
    tmp_path: Path,
) -> None:
    """Indenting can grow a valid file about threefold, past the size limit,
    and every later save was refused (review 2026-11-15 row 04.3). Too big
    indented, the file is written compact instead."""
    path = tmp_path / "settings.json"
    later = [0] * 200_000
    body = json.dumps({"schema_version": 1, "later_key": later}, separators=(",", ":"))
    assert len(body) < configfile.MAX_FILE_BYTES
    path.write_text(body)
    loaded = settings.load(path).settings

    settings.save(path, replace(loaded, theme="midnight"))

    written = json.loads(path.read_text())
    assert written["theme"] == "midnight"
    assert written["later_key"] == later


@pytest.mark.parametrize(
    ("body", "refused"),
    [
        ('{"schema_version": 1, "later_key": 1e999}', False),
        ('{"schema_version": 1, "later_key": "\\ud800"}', False),
        ('{"schema_version": 1, "later_key": NaN}', True),
    ],
)
def test_a_value_the_writer_cannot_emit_never_reaches_it(
    tmp_path: Path, body: str, refused: bool
) -> None:
    """review-code 2026-10-01 L5-M2: the registry's two guards were missing
    here. `1e999` and `NaN` were written back bare, which is not JSON, and a
    lone surrogate made every save raise. An unknown value that cannot be
    written now loses only itself; `NaN` is refused as the invalid JSON it is.
    """
    path = tmp_path / "settings.json"
    path.write_text(body, encoding="utf-8")

    result = settings.load(path)

    assert result.document_refused is refused
    assert result.reasons
    if not refused:
        assert result.settings.unknown == ()
        settings.save(path, result.settings)
        json.loads(path.read_text(encoding="utf-8"))


def test_a_written_but_not_durable_save_says_so_by_type(
    tmp_path: Path, monkeypatch
) -> None:
    """L5-L4, the settings half."""

    def not_durable(*_args, **_kwargs):
        raise configfile.ConfigFileNotDurable("written, but not durable")

    monkeypatch.setattr(settings, "write_atomically", not_durable)
    with pytest.raises(settings.SettingsNotDurable):
        settings.save(tmp_path / "settings.json", Settings())


def test_an_unkept_key_name_is_quoted_in_its_reason(tmp_path: Path) -> None:
    """L5-L3, the settings half: a newline in a key name stays escaped."""
    path = tmp_path / "settings.json"
    path.write_text('{"schema_version": 1, "bad\\nkey": 1e999}', encoding="utf-8")

    reasons = settings.load(path).reasons

    assert reasons
    assert all("\n" not in reason for reason in reasons)


def test_an_unknown_key_that_cannot_be_kept_loses_only_itself(tmp_path: Path) -> None:
    """LWSM-1467: the extras were encoded in one expression, so one value
    the writer refuses (`1e999` decodes to infinity) dropped every other
    unrecognised key with it, though the comment above said it lost only
    itself."""
    path = tmp_path / "settings.json"
    path.write_text(
        '{"schema_version": 1, "a_kept": [1, 2], "b_lost": 1e999, "c_kept": "x"}',
        encoding="utf-8",
    )

    result = settings.load(path)

    assert result.settings.unknown == (("a_kept", "[1,2]"), ("c_kept", '"x"'))
    assert any("b_lost" in reason for reason in result.reasons), result.reasons
    assert not any("a_kept" in reason for reason in result.reasons), result.reasons


# --- LWSM-1548 INV-17: the update check's switch and the skipped version ----


def test_the_update_settings_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"

    settings.save(path, replace(Settings(), update_check=False, update_skip="0.6.0"))
    result = settings.load(path)

    assert result.settings.update_check is False
    assert result.settings.update_skip == "0.6.0"
    assert result.reasons == []
    assert result.settings.unknown == ()


def test_default_update_settings_round_trip_with_no_reason(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"

    settings.save(path, Settings())
    result = settings.load(path)

    assert result.settings == Settings()
    assert result.reasons == []
    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["update_check"] is True
    assert document["update_skip"] is None


@pytest.mark.parametrize("stored", ["0.6", 7, "v0.6.0-rc.1"], ids=repr)
def test_a_malformed_skip_is_refused_and_read_as_none(
    tmp_path: Path, stored: object
) -> None:
    path = write(
        tmp_path / "settings.json",
        {"schema_version": settings.SCHEMA_VERSION, "update_skip": stored},
    )

    result = settings.load(path)

    assert result.settings.update_skip is None
    assert len([r for r in result.reasons if "update_skip" in r]) == 1


def test_a_skip_with_a_4301_digit_part_is_refused_with_a_reason(
    tmp_path: Path,
) -> None:
    """LWSM-1562 / 09.2: `int()` refuses more than 4300 digits with a
    `ValueError`; `update.parse_version` answers None for it, so `load` still
    refuses with a reason and never raises (spec INV-17). Written after the
    `parse_version` fix, so it passes at once."""
    path = write(
        tmp_path / "settings.json",
        {"schema_version": settings.SCHEMA_VERSION, "update_skip": "1" * 4301 + ".0.0"},
    )

    result = settings.load(path)

    assert result.settings.update_skip is None
    assert len([r for r in result.reasons if "update_skip" in r]) == 1


def test_an_older_file_gets_the_update_defaults(tmp_path: Path) -> None:
    """A file with neither key checks for updates and skips nothing; a missing
    key must never read as off."""
    path = write(
        tmp_path / "settings.json", {"schema_version": settings.SCHEMA_VERSION}
    )

    result = settings.load(path)

    assert result.settings.update_check is True
    assert result.settings.update_skip is None
    assert result.reasons == []


def test_an_update_switch_that_is_not_a_boolean_is_refused(tmp_path: Path) -> None:
    path = write(
        tmp_path / "settings.json",
        {"schema_version": settings.SCHEMA_VERSION, "update_check": 0},
    )

    result = settings.load(path)

    assert result.settings.update_check is True
    assert any("update_check" in reason for reason in result.reasons)


# --- LWSM-1582: the Update window's size --------------------------------------


def test_the_update_window_size_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"

    settings.save(
        path, replace(Settings(), update_window_width=1400, update_window_height=520)
    )
    result = settings.load(path)

    assert (
        result.settings.update_window_width,
        result.settings.update_window_height,
    ) == (
        1400,
        520,
    )
    assert result.reasons == []
    assert result.settings.unknown == ()


@pytest.mark.parametrize("stored", [0, -5, 40000, "900", 1.5, True], ids=repr)
def test_an_unusable_update_window_size_is_refused(
    tmp_path: Path, stored: object
) -> None:
    path = write(
        tmp_path / "settings.json",
        {
            "schema_version": settings.SCHEMA_VERSION,
            "update_window_width": stored,
            "update_window_height": 500,
        },
    )
    result = settings.load(path)

    assert result.settings.update_window_width is None
    assert result.settings.update_window_height == 500
    assert len([r for r in result.reasons if "update_window_width" in r]) == 1


# --- LWSM-1017: the tray notice is shown once ----------------------------------


def test_the_tray_notice_flag_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    settings.save(path, replace(Settings(), tray_notice_shown=True))
    assert settings.load(path).settings.tray_notice_shown is True


def test_a_tray_notice_flag_that_is_not_a_boolean_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps({"schema_version": settings.SCHEMA_VERSION, "tray_notice_shown": 1}),
        encoding="utf-8",
    )
    result = settings.load(path)
    assert result.settings.tray_notice_shown is False
    assert any("tray_notice_shown" in reason for reason in result.reasons)


# --- LWSM-1554: the language ---------------------------------------------------


def test_a_language_this_build_does_not_have_is_kept(tmp_path: Path) -> None:
    """A newer build may have written it, so it is neither refused nor dropped."""
    path = write(
        tmp_path / "settings.json",
        {"schema_version": settings.SCHEMA_VERSION, "language": "zh_Hant_TW"},
    )

    read = settings.load(path)
    settings.save(path, replace(read.settings, theme="graphite"))

    assert read.reasons == []
    assert json.loads(path.read_text(encoding="utf-8"))["language"] == "zh_Hant_TW"


@pytest.mark.parametrize("document", [{}, {"language": None}], ids=["absent", "null"])
def test_a_file_with_no_language_follows_the_system(tmp_path: Path, document) -> None:
    path = write(
        tmp_path / "settings.json",
        {"schema_version": settings.SCHEMA_VERSION, **document},
    )

    result = settings.load(path)

    assert result.settings.language is None
    assert result.reasons == []


# --- LWSM-1558: one validator for settings.json and a profile ----------------

# The refused values the `load` tests above use, one or more per portable key.
REFUSED_PORTABLE_VALUES = [
    ("theme", 7),
    ("theme", ""),
    ("theme", "x" * 65),
    ("text_scale", 99),
    ("text_scale", 137),
    ("text_scale", "150"),
    ("text_scale", 150.0),
    ("text_scale", True),
    ("poll_interval_ms", settings.MIN_POLL_INTERVAL_MS - 1),
    ("poll_interval_ms", 1.5),
    ("log_max_mib", settings.MAX_LOG_MAX_MIB + 1),
    ("log_max_mib", True),
    ("single_key_shortcuts", 0),
    ("single_key_shortcuts", "false"),
    ("error_markers", "ERROR"),
    ("error_markers", ["ERROR", ""]),
    ("error_markers", ["ERROR", "two\nlines"]),
    ("update_check", 1),
    ("update_check", "true"),
    ("language", 7),
    ("language", ""),
    ("language", "German"),
    ("language", "de-DE"),
    ("language", "de\n"),
    ("language", "../../de"),
]


def test_every_portable_key_has_a_refused_value_below() -> None:
    assert {key for key, _ in REFUSED_PORTABLE_VALUES} == set(settings.PORTABLE_KEYS)


@pytest.mark.parametrize(("key", "value"), REFUSED_PORTABLE_VALUES, ids=repr)
def test_a_profile_refuses_what_settings_json_refuses(
    tmp_path: Path, key: str, value: object
) -> None:
    """LWSM-1558 INV-6. Dies on `read_extras` validating with its own copy of
    the rules: the same value is refused by both, for the same reason."""
    from lwsm import profile

    path = write(
        tmp_path / "settings.json",
        {"schema_version": settings.SCHEMA_VERSION, key: value},
    )

    from_file = settings.load(path).reasons
    from_profile = profile.read_extras(
        (("preferences", json.dumps({key: value})),)
    ).reasons

    assert len(from_file) == 1
    assert len(from_profile) == 1
    # The same reason, less what `settings.json` falls back to: a profile
    # holding a refused value is not imported at all (review 2026-12-07 F3).
    reason = from_profile[0].removeprefix("preferences: ")
    assert from_file[0].startswith(reason + "; "), (from_file, from_profile)
    assert "using" not in from_profile[0]


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("theme", "graphite"),
        ("text_scale", 175),
        ("poll_interval_ms", 2500),
        ("log_max_mib", 64),
        ("single_key_shortcuts", False),
        ("error_markers", ["panic:"]),
        ("update_check", False),
        ("language", "pt_BR"),
    ],
    ids=repr,
)
def test_read_fields_reads_a_key_as_load_does_and_keeps_the_rest(
    key: str, value: object
) -> None:
    """A key absent from the document leaves `base`'s value (spec § 4.2)."""
    base = replace(Settings(), theme="emerald", text_scale=150, maximized=True)

    read, reasons = settings.read_fields({key: value}, settings.PORTABLE_KEYS, base)

    assert reasons == []
    expected = tuple(value) if isinstance(value, list) else value
    assert getattr(read, key) == expected
    assert read == replace(base, **{key: expected})


def test_read_fields_reads_only_the_keys_it_is_given() -> None:
    read, reasons = settings.read_fields(
        {"theme": "graphite", "maximized": True}, ("theme",), Settings()
    )

    assert reasons == []
    assert read == replace(Settings(), theme="graphite")


def test_portable_payload_is_the_written_payload_restricted() -> None:
    chosen = replace(Settings(), theme="graphite", maximized=True, language="de")

    assert settings.portable_payload(chosen) == {
        key: settings._payload(chosen)[key] for key in settings.PORTABLE_KEYS
    }


@pytest.mark.parametrize(("key", "value"), REFUSED_PORTABLE_VALUES, ids=repr)
def test_settings_json_reasons_still_say_what_they_fall_back_to(
    tmp_path: Path, key: str, value: object
) -> None:
    """`settings.json` keeps every value but the refused one, so its reason
    names the fallback; the profile's leaving it off must not reach here."""
    path = write(
        tmp_path / "settings.json",
        {"schema_version": settings.SCHEMA_VERSION, key: value},
    )

    (reason,) = settings.load(path).reasons

    assert reason.endswith(
        ("; using the default", f"; using {Settings().text_scale}")
    ), reason


# --- LWSM-1478: what the window shows is translated -------------------------


@pytest.mark.gui
def test_every_field_refusal_is_translated_whole(tmp_path: Path, qapp) -> None:
    """Two sentences to a reason: what is wrong, and what is used instead."""
    result = settings.load(
        write(
            tmp_path / "settings.json",
            {
                "schema_version": settings.SCHEMA_VERSION,
                "theme": 5,
                "text_scale": 101,
                "poll_interval_ms": "fast",
                "width": 1.5,
                "x": [],
                "log_max_mib": 0,
                "maximized": 1,
                "error_markers": [""],
                "update_skip": "new",
            },
        )
    )
    sizes = ", ".join(str(step) for step in settings.TEXT_SIZE_STEPS)

    assert "theme: 5 is not a string; using the default" in result.reasons
    assert "width: 1.5 is not a whole number of pixels; using the default" in (
        result.reasons
    )
    with in_capitals():
        assert [shown(reason) for reason in result.reasons] == [
            "THEME: 5 IS NOT A STRING; USING THE DEFAULT",
            "poll_interval_ms: 'fast' IS NOT A WHOLE NUMBER OF MILLISECONDS; "
            "USING THE DEFAULT",
            f"log_max_mib: 0 IS OUTSIDE {settings.MIN_LOG_MAX_MIB}-"
            f"{settings.MAX_LOG_MAX_MIB}; USING THE DEFAULT",
            "x: [] IS NOT A WHOLE COORDINATE; USING THE DEFAULT",
            "width: 1.5 IS NOT A WHOLE NUMBER OF PIXELS; USING THE DEFAULT",
            f"TEXT_SCALE 101 IS NOT ONE OF THE OFFERED SIZES {sizes}; "
            f"USING {Settings().text_scale}",
            "maximized: 1 IS NOT TRUE OR FALSE; USING THE DEFAULT",
            "ERROR_MARKERS HAS AN EMPTY ENTRY, WHICH WOULD MATCH EVERY LINE; "
            "USING THE DEFAULT",
            "UPDATE_SKIP: 'new' IS NOT A VERSION SUCH AS 0.6.0; SKIPPING NOTHING",
        ]


@pytest.mark.gui
@pytest.mark.parametrize(
    ("body", "said"),
    [
        ("[]", "IS list, NOT AN OBJECT"),
        ('{"a": NaN}', "IS NOT VALID JSON ('NaN IS NOT A JSON VALUE')"),
    ],
)
def test_a_refused_document_is_translated(
    tmp_path: Path, qapp, body: str, said: str
) -> None:
    path = tmp_path / "settings.json"
    path.write_text(body, encoding="utf-8")

    [reason] = settings.load(path).reasons

    assert reason.startswith(f"'{path}': is ")
    with in_capitals():
        assert shown(reason) == f"'{path}': {said}"


@pytest.mark.gui
@pytest.mark.parametrize(
    ("raised", "caught_as"),
    [
        (ConfigFileError, SettingsError),
        (ConfigFileNotDurable, SettingsNotDurable),
    ],
)
def test_a_failed_save_keeps_the_writers_reason_translatable(
    tmp_path: Path, qapp, monkeypatch, raised, caught_as
) -> None:
    def fail(*_args, **_kwargs):
        raise raised(Message("%1: could not be written (%2)", "f", "No space"))

    monkeypatch.setattr(settings, "write_atomically", fail)

    with pytest.raises(caught_as) as caught:
        settings.save(tmp_path / "settings.json", Settings())

    assert str(caught.value) == "f: could not be written (No space)"
    with in_capitals():
        assert shown(why(caught.value)) == "f: COULD NOT BE WRITTEN (No space)"
