"""LWSM-1005 INV-1, INV-2, INV-10 — the registry refuses what it cannot trust.

No test reads the real ~/.config/localwebservermanager/ (`testing-overrides.md § T1`):
every case writes its own file under tmp_path.
"""

from __future__ import annotations

import dataclasses
import errno
import json
import logging
import os
import signal
import stat
from pathlib import Path

import pytest

from core_translator import in_capitals
from lwsm import configfile, registry, scanner
from lwsm.message import Message, shown, why
from lwsm.profile import extras_payload
from lwsm.registry import (
    LauncherKind,
    LoadResult,
    PortFinding,
    PortRule,
    ProjectRecord,
    RegistryError,
    RegistryMissing,
    export_profile,
    load_projects,
    save_projects,
)
from lwsm.settings import Settings
from theme_samples import harbour, theme_of


def load(path: Path) -> tuple[list[ProjectRecord], list[str]]:
    """`load_projects`' records and reasons, for the tests written before it
    returned a `LoadResult`.

    LWSM-1007 widened the return; the third value, `rows_refused`, is what the
    write gate reads and it has its own tests below rather than being threaded
    through every existing one that does not care about it.
    """
    result = load_projects(path)
    return result.records, result.reasons


def write(tmp_path: Path, payload: object) -> Path:
    path = tmp_path / "projects.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def one_good(path: str = "/srv/project-a", name: str = "project-a") -> dict:
    return {"path": path, "name": name, "port": 5005}


# --- INV-1: the four unusable-file shapes ------------------------------------


def test_unusable_files_are_refused(tmp_path: Path) -> None:
    absent = tmp_path / "nothing" / "projects.json"
    # `RegistryMissing` since LWSM-1007, and matched by name here rather than
    # left to the base class: it is a subclass, so `pytest.raises(RegistryError)`
    # would keep passing if the distinction were lost — and that distinction is
    # what stops a clean machine being permanently read-only.
    with pytest.raises(RegistryMissing, match="does not exist yet"):
        load_projects(absent)

    a_directory = tmp_path / "dir.json"
    a_directory.mkdir()
    with pytest.raises(RegistryError, match="cannot be read"):
        load_projects(a_directory)

    unreadable = tmp_path / "locked.json"
    unreadable.write_text("{}", encoding="utf-8")
    unreadable.chmod(0o000)
    try:
        if os.geteuid() == 0:
            # root ignores the mode bits, so the open SUCCEEDS and this case
            # silently proves nothing. Stated rather than left to pass
            # vacuously (LWSM-1111).
            pytest.skip("mode bits do not deny root")
        with pytest.raises(RegistryError, match="cannot be read"):
            load_projects(unreadable)
    finally:
        unreadable.chmod(0o600)

    not_utf8 = tmp_path / "bytes.json"
    not_utf8.write_bytes(b"\xff\xfe{}")
    with pytest.raises(RegistryError, match="not valid UTF-8"):
        load_projects(not_utf8)

    not_json = tmp_path / "broken.json"
    not_json.write_text("{oh dear", encoding="utf-8")
    with pytest.raises(RegistryError, match="not valid JSON"):
        load_projects(not_json)

    # json.loads succeeds here; only an explicit isinstance check catches it.
    with pytest.raises(RegistryError, match="not an object"):
        load_projects(write(tmp_path, [1, 2, 3]))

    with pytest.raises(RegistryError, match="schema_version"):
        load_projects(write(tmp_path, {"projects": []}))
    with pytest.raises(RegistryError, match="schema_version"):
        load_projects(write(tmp_path, {"schema_version": 2, "projects": []}))
    # True == 1, so only `type(v) is int` rejects this.
    with pytest.raises(RegistryError, match="schema_version"):
        load_projects(write(tmp_path, {"schema_version": True, "projects": []}))

    with pytest.raises(RegistryError, match="'projects'"):
        load_projects(write(tmp_path, {"schema_version": 1}))
    with pytest.raises(RegistryError, match="'projects'"):
        load_projects(write(tmp_path, {"schema_version": 1, "projects": {}}))


@pytest.mark.parametrize(
    "payload",
    [
        None,  # absent
        "{oh dear",  # not JSON
        "[1, 2, 3]",  # top level not an object
        '{"schema_version": 2, "projects": []}',  # wrong version
        '{"schema_version": 1, "projects": {}}',  # projects not a list
    ],
)
def test_a_refusal_quotes_the_path_it_names(
    tmp_path: Path, payload: str | None
) -> None:
    """LWSM-1272: since LWSM-1148 the path is one the user chose in a file
    dialog, so a name carrying a newline must not reach the banner or the
    log raw. The writer half always quoted it; the loader did not.
    """
    folder = tmp_path / "evil\nname"
    folder.mkdir()
    path = folder / "projects.json"
    if payload is not None:
        path.write_text(payload, encoding="utf-8")
    with pytest.raises(RegistryError) as caught:
        load_projects(path)
    assert "\n" not in str(caught.value)
    assert "evil\\nname" in str(caught.value)


# --- INV-2: a bad record is skipped; the rest still load ----------------------


@pytest.mark.parametrize(
    ("bad", "reason"),
    [
        (1, "not an object"),
        ({"path": "/srv/x"}, "'name'"),
        ({"path": "/srv/x", "name": ""}, "'name'"),
        ({"path": "/srv/x", "name": 5}, "'name'"),
        ({"name": "x"}, "'path'"),
        ({"path": "", "name": "x"}, "'path'"),
        ({"path": 5, "name": "x"}, "'path'"),
        ({"path": "relative/x", "name": "x"}, "not absolute"),
    ],
)
def test_bad_record_skipped_others_load(
    tmp_path: Path, bad: object, reason: str
) -> None:
    path = write(tmp_path, {"schema_version": 1, "projects": [bad, one_good()]})
    records, reasons = load(path)

    assert [r.name for r in records] == ["project-a"], "the good record must survive"
    assert any(reason in r for r in reasons), reasons


def test_duplicate_path_is_skipped(tmp_path: Path) -> None:
    # ADR-0005 makes the absolute path the identity, so two records sharing one
    # is a malformed file — and silently collapsing them would drop a row.
    path = write(
        tmp_path,
        {
            "schema_version": 1,
            "projects": [one_good(name="first"), one_good(name="second")],
        },
    )
    records, reasons = load(path)

    assert [r.name for r in records] == ["first"]
    assert any("already registered" in r for r in reasons), reasons


# --- INV-10: the two port fields have different ranges ------------------------


def test_port_ranges_differ_by_field(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        {
            "schema_version": 1,
            "projects": [
                {"path": "/srv/declares-80", "name": "declares-80", "port": 80},
                {
                    "path": "/srv/overrides-80",
                    "name": "overrides-80",
                    "port": 5006,
                    "port_override": 80,
                },
                {"path": "/srv/bool-port", "name": "bool-port", "port": True},
            ],
        },
    )
    records, reasons = load(path)
    by_name = {r.name: r for r in records}

    # A project may legitimately declare 80; ADR-0005's 1024 floor is about the
    # override the user types, not the port the project already uses.
    assert by_name["declares-80"].port == 80
    assert by_name["declares-80"].effective_port == 80

    # An out-of-range override loses the field, not the row.
    assert by_name["overrides-80"].port_override is None
    assert by_name["overrides-80"].effective_port == 5006
    assert any("port_override" in r for r in reasons), reasons

    # isinstance(True, int) is True, so a naive check would make this port 1.
    assert by_name["bool-port"].port is None
    assert len(records) == 3, "a bad port must not delete the project"


def test_override_outranks_declared(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        {
            "schema_version": 1,
            "projects": [
                {
                    "path": "/srv/a",
                    "name": "a",
                    "port": 5005,
                    "port_override": 5106,
                }
            ],
        },
    )
    records, _ = load(path)
    assert records[0].effective_port == 5106


def test_a_file_with_no_projects_loads_empty(tmp_path: Path) -> None:
    records, reasons = load(write(tmp_path, {"schema_version": 1, "projects": []}))
    assert records == []
    assert reasons == []


# --- LWSM-1072: the read is bounded and type-checked --------------------------


def test_refuses_a_fifo_rather_than_blocking_on_it(tmp_path: Path) -> None:
    """`Path.read_bytes()` on a FIFO blocks until a writer appears: no window,
    no error, no log line — the least debuggable failure this app can have.

    Same shape `applog.py` already closed for `app.log`, and the same alarm
    safety net, so a regression fails this test instead of hanging the suite.
    `_Blocked` derives from `BaseException` deliberately: a `TimeoutError`
    subclasses `OSError`, and would be caught by code under test.
    """
    path = tmp_path / "projects.json"
    os.mkfifo(path)

    class _Blocked(BaseException):
        pass

    def _too_slow(_signum, _frame):
        raise _Blocked("load_projects blocked on the FIFO")

    previous = signal.signal(signal.SIGALRM, _too_slow)
    signal.alarm(5)
    try:
        with pytest.raises(RegistryError, match="regular file"):
            load_projects(path)
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def test_refuses_a_device_node(tmp_path: Path, monkeypatch) -> None:
    """A character device: reading it succeeds and returns nothing, so without
    the type check this fails later as 'not valid JSON' — a reason that sends
    the user looking at the wrong thing.

    The refusal reads only the descriptor's `st_mode`, so `fstat` is made to
    report a character device for a file under `tmp_path`. The previous
    version tried `mknod`, which needs `CAP_MKNOD`, and on every unprivileged
    run fell back to the real `/dev/null` — the `testing-overrides.md § T1` breach its
    docstring said it avoided (known-issue-004, LWSM-1324).
    """
    node = tmp_path / "projects.json"
    node.write_text("{}", encoding="utf-8")
    real_fstat = os.fstat

    def as_a_character_device(fd: int) -> os.stat_result:
        info = real_fstat(fd)
        fields = list(info)
        fields[0] = stat.S_IFCHR | 0o600
        return os.stat_result(fields)

    monkeypatch.setattr(configfile.os, "fstat", as_a_character_device)
    with pytest.raises(RegistryError, match="regular file"):
        load_projects(node)


def test_refuses_an_oversized_file(tmp_path: Path) -> None:
    """A 600 MB file peaked at 1214 MB RSS. The cap is on the file, not on
    hope."""
    path = tmp_path / "projects.json"
    with path.open("wb") as handle:
        handle.seek(configfile.MAX_FILE_BYTES + 1)
        handle.write(b"\0")

    with pytest.raises(RegistryError, match="too large"):
        load_projects(path)


def test_a_file_that_grows_after_the_size_check_is_refused(
    tmp_path: Path, monkeypatch
) -> None:
    """`_read_bounded` reads one byte past the cap and post-checks the length,
    so a file that grew between the `fstat` and the read is still refused
    rather than read whole.

    The mechanism § 4.1 names by name was unguarded: replacing the
    `MAX_FILE_BYTES + 1` read with a plain `read()` and deleting the post-check
    left the suite green, because only the `fstat` path was tested (LWSM-1109).

    The growth is simulated by an `fstat` that under-reports the size, which is
    what a real grow-between-check-and-read looks like from in here. Matched on
    "too large" and not merely `RegistryError`: without the post-check the
    oversized file is read whole and then fails as *invalid JSON*, which is a
    `RegistryError` too and would pass a looser assertion.
    """
    path = tmp_path / "projects.json"
    path.write_bytes(b"x" * (configfile.MAX_FILE_BYTES + 10))

    real_fstat = os.fstat

    def under_reporting_fstat(fd):
        values = list(tuple(real_fstat(fd)))
        values[6] = 10  # st_size
        return os.stat_result(values)

    monkeypatch.setattr(registry.os, "fstat", under_reporting_fstat)

    with pytest.raises(RegistryError, match="too large"):
        load_projects(path)


def test_a_file_at_the_size_limit_still_loads(tmp_path: Path) -> None:
    """Guards the cap from being off by one in the direction that refuses
    ordinary files."""
    payload = {"schema_version": 1, "projects": [one_good()]}
    body = json.dumps(payload)
    padding = configfile.MAX_FILE_BYTES - len(body) - len('"pad": "", ')
    payload = {"pad": "x" * padding, **payload}
    path = tmp_path / "projects.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert path.stat().st_size == configfile.MAX_FILE_BYTES

    records, _ = load(path)
    assert len(records) == 1


def test_an_enormous_integer_is_a_registry_error(tmp_path: Path) -> None:
    """CPython caps integer parsing at 4300 digits and raises ValueError — NOT
    a JSONDecodeError, so it escaped as itself and `__main__` died with a
    traceback and no window."""
    path = tmp_path / "projects.json"
    path.write_text(
        '{"schema_version": 1, "projects": [{"path": "/srv/a", "name": "a", '
        '"port": ' + "9" * 5000 + "}]}",
        encoding="utf-8",
    )

    with pytest.raises(RegistryError):
        load_projects(path)


def test_deeply_nested_json_is_a_registry_error(tmp_path: Path) -> None:
    """Nesting exhausts the stack and raises RecursionError, which is not a
    ValueError — `RecursionError -> RuntimeError -> Exception` — so it escapes
    the `except ValueError` that covers the rest of `json.loads`' failures and
    has to be named on its own (LWSM-1108)."""
    path = tmp_path / "projects.json"
    path.write_text("[" * 100_000 + "]" * 100_000, encoding="utf-8")

    with pytest.raises(RegistryError):
        load_projects(path)


# --- LWSM-1078: names are attacker-controlled text -----------------------------


def test_a_newline_in_a_name_cannot_forge_a_log_line(tmp_path: Path) -> None:
    """The reason reaches `log.warning` in `__main__`, so a raw newline lets a
    project name write what looks like a second log record."""
    forged = "evil\nWARNING  lwsm: everything is fine"
    path = write(
        tmp_path,
        {"schema_version": 1, "projects": [{"name": forged, "path": "relative"}]},
    )

    _, reasons = load(path)

    assert len(reasons) == 1
    assert "\n" not in reasons[0], reasons[0]
    assert "\\n" in reasons[0], "the newline must survive, escaped, not vanish"


def test_an_enormous_name_is_clipped(tmp_path: Path) -> None:
    """A 50 MB name produced a 50 MB status string."""
    path = write(
        tmp_path,
        {"schema_version": 1, "projects": [{"name": "A" * 100_000, "path": "nope"}]},
    )

    _, reasons = load(path)

    assert len(reasons) == 1
    # Against the constant, not a loose literal: `< 500` against a 100,000-char
    # input detected removal of the clip and nothing between — `MAX_REASON_CHARS`
    # could be set to 400 and this stayed green (LWSM-1109).
    assert len(reasons[0]) <= 2 * configfile.MAX_REASON_CHARS, (
        f"reason is {len(reasons[0])} characters against a "
        f"MAX_REASON_CHARS of {configfile.MAX_REASON_CHARS}"
    )


def test_the_clip_bounds_the_escaped_text_not_the_raw_text() -> None:
    """`_quoted` clipped BEFORE the `repr`, so the bound was ~10x the constant.

    Every character here is a non-printable astral code point, which `repr`
    escapes to a 10-character `\\U000e0001` sequence. Clipping first therefore
    bounded the *input* at `MAX_REASON_CHARS` and let the output reach ten
    times that: 400 such characters returned **1203** characters, and a
    rejection reason interpolates two of them (LWSM-1111). An `'A' * 100_000`
    input cannot see this — `repr` adds two quotes to it and nothing more.
    """
    hostile = "\U000e0001" * 400

    quoted = configfile.quoted(hostile)

    # +1 for the ellipsis the clip appends.
    assert len(quoted) <= configfile.MAX_REASON_CHARS + 1, (
        f"{len(quoted)} characters out of a MAX_REASON_CHARS of "
        f"{configfile.MAX_REASON_CHARS}"
    )


def test_a_hostile_port_field_cannot_flood_the_reason(tmp_path: Path) -> None:
    """`configfile.quoted` reached `name` and `path` and never the port fields.

    `_port_or_reason` interpolated `{value!r}`, which escapes but does not
    clip, so a 200 KB string in `port` produced a reason of **200,038**
    characters against a `MAX_REASON_CHARS` of 120 (LWSM-1102). The ceiling is
    the 1 MiB file cap, so a hand-edited file yielded a ~1 MiB banner
    string and a ~1 MiB log record into a handler that rotates at 1 MiB
    keeping 5 — scrubbing the very history the user is told to consult.

    LWSM-1078 fixed the name and the path and stopped there because INV-21's
    own *Breaks when* clause said `{value!r}` on the port fields "already did
    the right thing". Half true: escaping yes, bounding no.
    """
    path = write(
        tmp_path,
        {
            "schema_version": 1,
            "projects": [
                {"name": "a", "path": "/srv/a", "port": "X" * 200_000},
                {"name": "b", "path": "/srv/b", "port_override": "Y" * 200_000},
            ],
        },
    )

    records, reasons = load(path)

    # A bad port loses the field, not the row.
    assert len(records) == 2
    assert len(reasons) == 2, reasons
    for reason in reasons:
        # One quoted name plus one quoted value, each bounded by the constant,
        # plus the fixed template text.
        assert len(reason) <= 3 * configfile.MAX_REASON_CHARS, (
            f"reason is {len(reason)} characters against a MAX_REASON_CHARS "
            f"of {configfile.MAX_REASON_CHARS}"
        )


def test_a_hostile_schema_version_cannot_flood_the_error(tmp_path: Path) -> None:
    """The last field in the module still interpolated as `{version!r}`.

    Same defect as the port fields one call site over (LWSM-1102), and the
    third time this one mechanism has been fixed at a single call site:
    LWSM-1078 did `name` and `path`, LWSM-1102 did the port fields, and
    `schema_version` was left because nobody swept for the others (LWSM-1112).

    This one is worse than the port case in two ways. It raises rather than
    returning a reason, so the whole string reaches `log.warning` **and**
    `set_status_message` with no per-reason bound anywhere in its path; and a
    200 KB value measured **200,093** characters against a `MAX_REASON_CHARS`
    of 120, rising to 1,000,093 at the 1 MiB file cap — a single 1,093,449-byte
    log record into a handler that rotates at 1 MiB keeping 5, which scrubs the
    history the user is told to consult.
    """
    path = write(
        tmp_path,
        {"schema_version": "X" * 200_000, "projects": []},
    )

    with pytest.raises(RegistryError) as caught:
        load_projects(path)

    message = str(caught.value)
    # The path is interpolated too and tmp_path is not hostile input, so the
    # bound is the quoted value plus the fixed template, not the constant alone.
    assert len(message) <= len(str(path)) + 3 * configfile.MAX_REASON_CHARS, (
        f"error is {len(message)} characters against a MAX_REASON_CHARS of "
        f"{configfile.MAX_REASON_CHARS}"
    )


def test_no_file_sourced_value_is_interpolated_without_the_clip() -> None:
    """`grep '!r}'` over the module must find nothing.

    The acceptance criterion LWSM-1114 was written against, kept as a test so
    the next `{value!r}` is caught at the gate rather than by the next review.
    Three separate passes have now found one of these; a fourth should not have
    to read for it.

    Scoped to `!r}` — an f-string conversion — rather than to `repr(`, which
    `_quoted` itself legitimately calls.
    """
    source = Path(registry.__file__).read_text(encoding="utf-8")

    offenders = [
        f"{number}: {line.strip()}"
        for number, line in enumerate(source.splitlines(), start=1)
        # The comment in `_port_or_reason` cites the defect by name, so match
        # only lines that are not comments.
        if "!r}" in line and not line.strip().startswith("#")
    ]

    assert offenders == [], (
        "file-sourced values must go through _quoted, which escapes AND clips; "
        f"repr alone only escapes: {offenders}"
    )


def test_a_hostile_value_in_every_key_reaches_no_reason_raw(tmp_path: Path) -> None:
    """INV-21 at run time (LWSM-1398). The sweep above sees `{value!r}` and not a
    bare `{value}`, and a grep cannot tell a file-sourced value from a count.
    So every key the loader knows holds a hostile string, and every reason it
    returns is checked: whatever the interpolation, a raw value shows here."""
    hostile = "evil\n" + "z" * 500
    entry: dict[str, object] = {"path": "/srv/a", "name": "a"}
    for key in sorted(registry._known_keys() - {"path", "name"}):
        entry[key] = hostile

    result = load_projects(write(tmp_path, {"schema_version": 1, "projects": [entry]}))

    assert result.reasons, "no key refused a string, so nothing was checked"
    for reason in result.reasons:
        assert "\n" not in reason, reason
        assert "z" * 200 not in reason, reason


@pytest.mark.parametrize(
    "source",
    [".env", "django", "the unit", "the start.sh unit", "the a.service unit.py"],
)
def test_a_source_the_app_did_not_word_is_shown_as_it_is(source) -> None:
    with in_capitals():
        assert shown(registry.said_source(source)) == source


def test_a_hand_edited_source_is_cleaned_before_it_is_shown() -> None:
    with in_capitals():
        unit = shown(registry.said_source("the a\u202eb.service unit"))
        other = shown(registry.said_source("x\n" + "y" * 500))
    assert unit == "THE a\ufffdb.service UNIT"
    assert other.startswith("x\ufffdy")
    assert len(other) == configfile.MAX_DISPLAY_NAME_CHARS


def test_the_shipped_bounds_are_pinned() -> None:
    """Every clip assertion is relative to the constant, so none pins its value.

    After LWSM-1109 the assertions read `<= configfile.MAX_REASON_CHARS`, which
    detects *removal* of the clip and not *loosening* of it: 120 → 100000 left
    the suite green (known-issue-005). Spec § 4.1 states the number as part of
    the contract, so it gets an assertion of its own.

    `MAX_REASONS` is pinned here for the same reason and it is the more
    pointed one — it was added by LWSM-1115 with **exactly this defect**, in
    the same pass whose whole subject is fixes that miss their siblings
    (`coding-overrides.md § O9`). Its tests assert `<= MAX_REASONS + 1`, so 100 →
    100000 would have passed and restored the flood the cap exists to stop.
    """
    assert configfile.MAX_REASON_CHARS == 120
    assert registry.MAX_REASONS == 100
    # Not independent numbers: the pair is what bounds the total, and the
    # product is what a banner and a log line actually have to absorb.
    assert configfile.MAX_REASON_CHARS * registry.MAX_REASONS < 20_000, (
        "the worst-case reason volume is what LWSM-1115 bounded; raising "
        "either constant has to be justified against that product"
    )
    # LWSM-1007 INV-7 adds the scanner's two, and adds them **beside** the three
    # above rather than replacing them. Every scanner assertion about a clipped
    # string is expressed relative to its constant — `<= MAX_REASON_CHARS + 50`,
    # `== MAX_DISPLAY_NAME_CHARS` — so raising the bound raises the assertion
    # with it and the suite stays green: measured 2026-08-12, setting
    # `scanner.MAX_REASON_CHARS = 400` reddened nothing. Closes known-issue-034.
    assert scanner.MAX_REASON_CHARS == 120
    assert scanner.MAX_DISPLAY_NAME_CHARS == 120


def test_the_number_of_reasons_is_bounded(dense_malformed_file: Path) -> None:
    """`_quoted` bounds how LONG each reason is; nothing bounded how MANY.

    Measured on 2026-08-07 against the file this builds: **524,271** reasons
    totalling **20,859,730** characters, which `build_window` then wrote out as
    one `log.warning` each — 28.7 MB through a handler that rotates at 1 MiB
    keeping 5, so the whole history the user is told to consult is gone, and
    8.7 s of it happens *before* `window.show()`, with no window to interrupt.

    `docs/specs/LWSM-1005-vertical-slice.md § 6` identifies this exact
    amplification for the probe path and answers it with per-message
    suppression (LWSM-1079). The registry path has the same amplification, a
    worse constant, and had no suppression at all.
    """
    records, reasons = load(dense_malformed_file)

    assert records == []
    assert len(reasons) <= registry.MAX_REASONS + 1, (
        f"{len(reasons):,} reasons against a MAX_REASONS of "
        f"{registry.MAX_REASONS} (+1 for the suppressed-count tail)"
    )


def test_the_suppressed_reasons_are_counted_not_silently_dropped(
    dense_malformed_file: Path, monkeypatch
) -> None:
    """A cap with no tail reads as completeness.

    `controller._flush_repeated_error` already holds this rule — "silence and
    suppression are never indistinguishable in the log" — and a truncated
    reason list owes the same. Without the tail, a file with 524,271 problems
    and a file with exactly `MAX_REASONS` problems produce identical output.

    The record cap (LWSM-1322) is lifted here, so every one of the rows still
    reaches the reason list this test is about.
    """
    monkeypatch.setattr(registry, "MAX_RECORDS", 1_000_000)
    _, reasons = load(dense_malformed_file)

    assert "more" in reasons[-1], f"no suppressed-count tail: {reasons[-1]!r}"
    # The real number, not a vague "many": 524,271 minus what was kept.
    suppressed = 524_271 - registry.MAX_REASONS
    assert str(suppressed) in reasons[-1], (
        f"the tail must name how many were dropped: {reasons[-1]!r}"
    )


def test_a_doubled_leading_slash_is_not_a_second_identity(tmp_path: Path) -> None:
    """POSIX gives exactly two leading slashes an implementation-defined
    meaning, and `PurePosixPath` preserves them as a distinct root —
    `Path('//srv/a').parts == ('//', 'srv', 'a')` — while `realpath` resolves
    both to the same directory. Three or more collapse; exactly two do not.

    So `/srv/a` and `//srv/a` both loaded with no reason recorded: two records
    with one identity, which `§ 6` calls a malformed file. `mainwindow` keys
    rows on `Path`, so it drew two rows for one directory, and P03 would spawn
    twice with the same `cwd` (LWSM-1103). Same class as the `..` hole
    LWSM-1078 closed, and refused for the same reason.
    """
    path = write(
        tmp_path,
        {
            "schema_version": 1,
            "projects": [one_good(), one_good(path="//srv/project-a", name="b")],
        },
    )

    records, reasons = load(path)

    assert len(records) == 1, "both records loaded under one identity"
    assert any("//" in reason for reason in reasons), reasons


@pytest.mark.skipif(
    not Path("/proc/self/fd").exists(), reason="descriptor count needs /proc"
)
def test_a_directory_at_the_path_does_not_leak_a_descriptor(tmp_path: Path) -> None:
    """`os.open()` on a directory with `O_RDONLY` **succeeds** on Linux, and
    `os.fdopen()` then raised `IsADirectoryError` before the `with` block was
    entered — so nothing closed the descriptor. 50 calls leaked 50 (LWSM-1104).

    One descriptor today, because `load_projects` runs once from
    `build_window`. It matters because this helper exists *for* resource
    discipline, "a directory at that path" is an enumerated shape in `§ 4.1`
    and in `test_unusable_files_are_refused` — which therefore leaked on every
    test run — and LWSM-1008's rescan makes it unbounded.
    """
    a_directory = tmp_path / "dir.json"
    a_directory.mkdir()

    def open_descriptors() -> int:
        return len(os.listdir("/proc/self/fd"))

    with pytest.raises(RegistryError):
        load_projects(a_directory)
    before = open_descriptors()

    for _ in range(50):
        with pytest.raises(RegistryError):
            load_projects(a_directory)

    assert open_descriptors() <= before, (
        f"{open_descriptors() - before} descriptors leaked over 50 refusals"
    )


def test_a_path_with_a_parent_component_is_refused(tmp_path: Path) -> None:
    """`PurePath` keeps `..`, so `/srv/a` and `/srv/c/../a` are unequal and both
    load — two records with one identity, which `§ 6` calls a malformed file.

    Refused rather than normalised: collapsing `..` lexically is wrong when a
    component is a symlink, and P03 passes this path as a spawn `cwd`.
    """
    path = write(
        tmp_path,
        {
            "schema_version": 1,
            "projects": [one_good(), one_good(path="/srv/c/../project-a", name="b")],
        },
    )

    records, reasons = load(path)

    assert len(records) == 1, "both records loaded under one identity"
    assert any(".." in reason for reason in reasons), reasons


def test_a_path_containing_a_nul_byte_is_refused(tmp_path: Path) -> None:
    """It passes `is_absolute()` and loads, though every later `os` call on it
    raises `ValueError`."""
    path = write(
        tmp_path,
        {
            "schema_version": 1,
            "projects": [{"name": "a", "path": "/srv/a\x00b", "port": 5005}],
        },
    )

    records, reasons = load(path)

    assert records == []
    assert len(reasons) == 1


def test_a_byte_order_mark_does_not_refuse_the_file(tmp_path: Path) -> None:
    """An editor-added BOM is invisible in that editor, and decoding as plain
    utf-8 refused the whole file with a reason naming byte 0."""
    path = tmp_path / "projects.json"
    payload = {"schema_version": 1, "projects": [one_good()]}
    path.write_text(json.dumps(payload), encoding="utf-8-sig")

    records, reasons = load(path)

    assert len(records) == 1
    assert reasons == []


def test_a_missing_home_directory_is_a_registry_error(monkeypatch) -> None:
    """`Path.home()` raises when neither HOME nor a passwd entry resolves, and
    it did so before any window or log existed."""

    def no_home() -> Path:
        raise RuntimeError("Could not determine home directory")

    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(Path, "home", staticmethod(no_home))

    with pytest.raises(RegistryError, match="home directory"):
        registry.default_projects_path()


# --- LWSM-1007: the file format and the writer -------------------------------


def test_every_record_field_is_classified() -> None:
    """INV-1. Derived from the dataclass, never from a written list.

    A field belonging to neither set is one LWSM-1131's merge would neither
    refresh nor preserve — it would simply be forgotten on the first rescan,
    silently, with the record still looking complete.
    """
    declared = {field.name for field in dataclasses.fields(ProjectRecord)}
    classified = registry.DETECTED_FIELDS | registry.USER_FIELDS

    assert declared == classified, (
        "every ProjectRecord field belongs to exactly one half; "
        f"unclassified: {sorted(declared - classified)}, "
        f"classified but absent: {sorted(classified - declared)}"
    )
    assert not (registry.DETECTED_FIELDS & registry.USER_FIELDS)


def test_a_key_this_build_does_not_know_survives_a_round_trip(
    tmp_path: Path,
) -> None:
    """An older build must not delete what a newer one wrote.

    The writer emits a fixed key set and the loader drops what it does not
    recognise, so any field added INSIDE schema v1 is stripped by a build that
    predates it. `browser` was added that way by LWSM-1187, correctly and with
    no bump per INV-5 — so running the older build once, or round-tripping a
    profile through it, silently destroyed every per-project browser choice
    (LWSM-1218).

    A future key is stood in for by one this build genuinely does not know,
    which is the same situation from the other side of time.
    """
    path = tmp_path / "projects.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "projects": [
                    {
                        "name": "web",
                        "path": "/srv/web",
                        "from_a_newer_build": {"nested": [1, 2]},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    # Written back over the same file, as the older build would: a load
    # licenses a write to the file it read and no other (LWSM-1322).
    loaded = load_projects(path)
    registry.save_projects(path, loaded.records, load=loaded)

    rewritten = json.loads(path.read_text(encoding="utf-8"))
    (entry,) = rewritten["projects"]
    assert entry["from_a_newer_build"] == {"nested": [1, 2]}, (
        f"a key this build does not know was dropped on rewrite: {entry}"
    )


def test_importing_an_older_profile_does_not_delete_unknown_keys() -> None:
    """The same loss as LWSM-1218, reached from the import side.

    `unknown` is classified USER so a rescan PRESERVES it, and
    `user_half_applied` takes the user half whole — so a profile exported by a
    build that predates a key would carry none, and importing it would clear
    what this machine is holding. That is the very deletion the field exists
    to prevent.

    So `unknown` is the one user field an import does not restore. It is not
    the user's choice; it is data in transit, and the only safe direction is
    to keep what is here.
    """
    stored = dataclasses.replace(
        every_field_record(), unknown=(("from_a_newer_build", '{"a":1}'),)
    )
    older_profile = dataclasses.replace(stored, unknown=(), notes="from the profile")

    (restored,) = registry.merge_imported([stored], [older_profile]).records

    assert restored.notes == "from the profile", "the user half is still restored"
    assert restored.unknown == (("from_a_newer_build", '{"a":1}'),), (
        "an older profile erased a key this machine was keeping"
    )


def test_an_unknown_key_cannot_shadow_a_field_the_writer_owns(
    tmp_path: Path,
) -> None:
    """The carried keys are written LAST, and that ordering is load-bearing.

    The loader cannot produce a collision — it only collects keys the writer
    does not emit — so this pins a record built any other way: a merge, a
    future caller, a test. Without the ordering, a record carrying `name`
    among its unknown keys would rewrite the file with that value instead of
    its own, and the next load would read a different project.
    """
    hostile = dataclasses.replace(
        every_field_record(), unknown=(("name", '"shadowed"'),)
    )
    out = tmp_path / "projects.json"

    registry.save_projects(out, [hostile], load=registry.RegistryMissing("first run"))

    (entry,) = json.loads(out.read_text(encoding="utf-8"))["projects"]
    assert entry["name"] == hostile.name, (
        f"an unknown key overwrote the field the writer owns: {entry['name']!r}"
    )


@pytest.mark.parametrize(
    "field, value",
    [("actions", ("{not json",)), ("unknown", (("extra", "{not json"),))],
)
def test_stored_text_that_is_not_json_is_refused_as_a_registry_error(
    tmp_path: Path, field: str, value: tuple
) -> None:
    """LWSM-1272: `_serialised` decodes the stored JSON text of actions and
    carried keys, and it ran outside `_encoded`'s handler — so a record built
    any way but the loader escaped `save_projects` as a bare `ValueError`,
    which `except RegistryError` does not catch. Nothing is written either way.
    """
    record = dataclasses.replace(every_field_record(), **{field: value})
    out = tmp_path / "projects.json"

    with pytest.raises(RegistryError, match="cannot be serialised"):
        registry.save_projects(
            out, [record], load=registry.RegistryMissing("first run")
        )
    assert not out.exists()


def every_field_record() -> ProjectRecord:
    """One record with every field populated, including a name needing JSON
    escaping — a default-valued field round-trips through a writer that never
    emitted it at all."""
    return ProjectRecord(
        path=Path("/srv/project-a"),
        name='he said "hi"\n\ttab \\ back — ünïcode',
        port=3000,
        port_override=8080,
        kind=LauncherKind.NODE,
        argv=("npm", "run", "dev"),
        unit="project-a.service",
        hidden=True,
        launcher_override="./other.sh",
        notes="a note",
        start_at_login=True,
        actions=('{"kind":"open_url","label":"Docs"}',),
        added="2026-08-12T14:03:11Z",
        browser="firefox.desktop",
        health_check=True,
        health_path="/health?full=1",
        socket_path="/run/user/1000/a b.sock",
    )


def test_write_then_load_round_trips(tmp_path: Path) -> None:
    """INV-3. Equal records, in the same ORDER.

    A set-equality assertion would pass a writer that sorted by name, and file
    order is load-bearing twice over in LWSM-1131 — which of two duplicate
    identities owns it, and its tie-break between two records with no `added`.
    Each write becomes the next load's file order, so a sorting writer would
    flip both on every run.
    """
    path = tmp_path / "projects.json"
    # The second record sorts BEFORE the first by name and by path, so written
    # order and sorted order genuinely differ. Measured 2026-08-14: the first
    # version of this fixture named them "he said…" and "zzz-sorts-last", which
    # are already in sorted order — a writer mutated to `sorted(records, ...)`
    # passed it. A fixture that cannot express the hazard tests nothing.
    written = [
        # name starts "he said", path /srv/project-a. Provenance populated for
        # LWSM-1385 INV-1: a rule written by value and read by name, or a
        # conflicts list loaded back as a list, fails the equality below.
        # LWSM-1038 INV-2: a confirmed port the writer forgets loads as None.
        # LWSM-1403 INV-1: so does a usual start time.
        dataclasses.replace(
            every_field_record(),
            port_from=PortFinding(3000, PortRule.ENV_FILE, ".env"),
            port_conflicts=(PortFinding(4000, PortRule.README, "README.md"),),
            confirmed_port=5002,
            usual_start_seconds=41,
        ),
        ProjectRecord(path=Path("/srv/aaa-written-second"), name="aaa-written-second"),
    ]

    save_projects(path, written, load=RegistryMissing("first run"))
    result = load_projects(path)

    assert result.records == written
    assert [record.path for record in result.records] == [
        record.path for record in written
    ]
    assert result.reasons == []
    assert result.rows_refused == 0


def test_a_file_without_the_health_keys_loads_with_checking_off(
    tmp_path: Path,
) -> None:
    """LWSM-1034 INV-3: both keys are optional inside schema v1, and `null`
    for either is the default rather than a refusal, as `hidden` is."""
    path = write(
        tmp_path,
        {
            "schema_version": 1,
            "projects": [
                {"path": "/srv/a", "name": "a"},
                {
                    "path": "/srv/b",
                    "name": "b",
                    "health_check": None,
                    "health_path": None,
                },
            ],
        },
    )

    result = load_projects(path)

    assert [(r.health_check, r.health_path) for r in result.records] == [
        (False, None),
        (False, None),
    ]
    assert result.reasons == []


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("health_check", "yes"),
        ("health_check", 1),
        ("health_path", 7),
        ("health_path", "health"),
        ("health_path", "/a b"),
        ("health_path", "/a#b"),
        ("health_path", "/\u00e9"),
        ("health_path", "/a\n"),
        ("health_path", "/" + "a" * registry.MAX_HEALTH_PATH_CHARS),
    ],
)
def test_a_bad_health_field_loses_only_itself(tmp_path: Path, key, value) -> None:
    """LWSM-1034 INV-3. The page becomes a request line sent to someone else's
    server, so a type check alone would let `health` and a newline through.
    One reason, the field at its default, the row kept, and the field named as
    a USER refusal — which is what blocks an export (LWSM-1215)."""
    good = {"health_check": True, "health_path": "/ok"}
    path = write(
        tmp_path,
        {
            "schema_version": 1,
            "projects": [{"path": "/srv/a", "name": "a", **good, key: value}],
        },
    )

    result = load_projects(path)

    (record,) = result.records
    default = getattr(ProjectRecord(path=Path("/x"), name="x"), key)
    assert getattr(record, key) == default
    other = "health_path" if key == "health_check" else "health_check"
    assert getattr(record, other) == good[other], "the other field was lost too"
    assert len(result.reasons) == 1, result.reasons
    assert key in result.reasons[0]
    assert result.user_fields_refused == frozenset({key})
    assert result.rows_refused == 0


def test_argv_and_actions_load_back_as_tuples(tmp_path: Path) -> None:
    """The half of INV-3 a value-by-value comparison would miss.

    JSON has only arrays, so a loader returning a `list` produces a record that
    is unequal to the one written while every field *looks* right. `actions`
    additionally has to stay a tuple of strings or `ProjectRecord` becomes
    unhashable — the dataclass is frozen, so its generated `__hash__` raises
    `TypeError` the moment anything hashes a record carrying one.
    """
    path = tmp_path / "projects.json"
    save_projects(path, [every_field_record()], load=RegistryMissing("first run"))

    record = load_projects(path).records[0]

    assert isinstance(record.argv, tuple)
    assert isinstance(record.actions, tuple)
    assert all(isinstance(action, str) for action in record.actions)
    hash(record)


def test_the_written_file_is_private(tmp_path: Path) -> None:
    """INV-4. 0600, and created that way rather than chmodded afterwards.

    A permissive umask is deliberately NOT tested as a breaker, though it reads
    like the obvious one: umask can only clear permission bits, never add them,
    so a fixture varying it against an explicit-mode create can never fail.
    """
    path = tmp_path / "projects.json"
    save_projects(path, [every_field_record()], load=RegistryMissing("first run"))

    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_ISREG(path.lstat().st_mode)
    assert not list(tmp_path.glob(".projects-*.tmp")), "a temporary file was left"


def test_a_non_regular_target_is_refused(tmp_path: Path) -> None:
    """INV-4. A FIFO at the config path."""
    path = tmp_path / "projects.json"
    os.mkfifo(path)

    with pytest.raises(RegistryError, match="not a regular file"):
        save_projects(path, [], load=RegistryMissing("first run"))


def test_a_symlinked_target_is_refused_not_followed(tmp_path: Path) -> None:
    """INV-4, and the case the FIFO fixture cannot reach.

    A symlink pointing at a **regular** file passes `os.stat` and
    `Path.is_file()` — both follow the link — and `os.replace` then destroys the
    symlink rather than writing through it. The FIFO test stays green under that
    bug, which is why this one is named separately.
    """
    real = tmp_path / "real.json"
    real.write_text("keep me", encoding="utf-8")
    path = tmp_path / "projects.json"
    path.symlink_to(real)

    with pytest.raises(RegistryError, match="symlink"):
        save_projects(path, [every_field_record()], load=RegistryMissing("first run"))

    assert path.is_symlink(), "the deliberate indirection was destroyed"
    assert real.read_text(encoding="utf-8") == "keep me"


def test_a_failed_write_leaves_the_old_file_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """INV-2. The boundary is `os.replace`, injected just before it.

    "At any point" would be false: § 4.3 step 4's directory fsync runs *after*
    the replace, so a failure there leaves the new file correctly in place with
    nothing to roll back. That case is reported, not reversed.

    Only the list's OWN replace fails. Failing every replace stopped the save
    at its backup instead, and the match then rested on the backup's message,
    which `quoted()` clips under a long temporary path (LWSM-1479).
    """
    path = tmp_path / "projects.json"
    save_projects(path, [every_field_record()], load=RegistryMissing("first run"))
    before = path.read_bytes()
    real_replace = os.replace

    def explode(source: object, target: object) -> None:
        if Path(str(target)) != path:
            real_replace(source, target)
            return
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(registry.os, "replace", explode)
    with pytest.raises(RegistryError, match="could not be written"):
        save_projects(
            path,
            [ProjectRecord(path=Path("/srv/new"), name="new")],
            load=load_projects(path),
        )

    assert path.read_bytes() == before
    assert load_projects(path).records == [every_field_record()]
    assert not list(tmp_path.glob(".projects-*.tmp")), (
        "the temporary file survived a failure before os.replace"
    )


def test_a_pre_existing_file_still_loads(tmp_path: Path) -> None:
    """INV-5. The four fields the loader read before LWSM-1007, with defaults.

    `schema_version` deliberately does not move: the reader's check is exact, so
    bumping it would refuse every existing file to buy nothing.
    """
    path = write(tmp_path, {"schema_version": 1, "projects": [one_good()]})

    result = load_projects(path)

    assert registry.SCHEMA_VERSION == 1
    assert result.reasons == []
    assert result.records == [
        ProjectRecord(path=Path("/srv/project-a"), name="project-a", port=5005)
    ]
    only = result.records[0]
    assert (only.kind, only.argv, only.unit, only.actions) == (None, (), None, ())
    assert (only.hidden, only.start_at_login, only.notes, only.added) == (
        False,
        False,
        "",
        None,
    )


def test_a_file_with_a_rejected_row_is_never_written_back(tmp_path: Path) -> None:
    """INV-6. A refused row exists only as a reason STRING.

    Serialising `records` back would delete it permanently and silently, turning
    a recoverable hand-edit into data loss.
    """
    path = write(
        tmp_path,
        {"schema_version": 1, "projects": [one_good(), {"path": "/srv/b", "name": ""}]},
    )
    result = load_projects(path)
    assert result.rows_refused == 1
    before = path.read_bytes()

    with pytest.raises(RegistryError, match="refused at load"):
        save_projects(path, result.records, load=result)

    assert path.read_bytes() == before


def test_an_unparseable_file_is_never_written_over(tmp_path: Path) -> None:
    """INV-6, and the state a `reasons`-only gate misses entirely.

    A raised `RegistryError` produces no reasons at all, so such a gate would
    write a fresh file over a hand-edited registry that had only a JSON typo —
    destroying a fully recoverable file through the check written to prevent it.
    """
    path = tmp_path / "projects.json"
    path.write_text('{"schema_version": 1, "projects": [', encoding="utf-8")
    try:
        load_projects(path)
    except RegistryError as exc:
        failure: RegistryError = exc
    before = path.read_bytes()

    with pytest.raises(RegistryError, match="could not be loaded"):
        save_projects(path, [every_field_record()], load=failure)

    assert path.read_bytes() == before


def test_a_dropped_field_does_not_block_the_write(tmp_path: Path) -> None:
    """INV-6's first discriminating case, and the one that keeps the rule honest.

    Keyed on `reasons` being non-empty rather than on a row count, one hand-typed
    `"port": "3000"` would disable persistence for the whole session on a file
    with nothing at risk — and the two fixtures above pass either way.
    """
    path = write(
        tmp_path,
        {
            "schema_version": 1,
            "projects": [{"path": "/srv/project-a", "name": "a", "port": "3000"}],
        },
    )
    result = load_projects(path)

    assert result.reasons, "the bad port should have been reported"
    assert result.rows_refused == 0
    assert result.records[0].port is None

    save_projects(path, result.records, load=result)
    assert load_projects(path).records == result.records


def test_the_writer_does_not_resolve_a_stored_path(tmp_path: Path) -> None:
    """LWSM-1007 § 4.2: `path` is stored as the user's spelling. A writer that
    resolved it would turn a symlinked project into its target on disk, and
    the next load would no longer match the scan's spelling."""
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    path = tmp_path / "config" / "projects.json"
    with pytest.raises(RegistryMissing) as caught:
        load_projects(path)

    save_projects(
        path, [ProjectRecord(path=link / "web", name="web")], load=caught.value
    )

    written = json.loads(path.read_text(encoding="utf-8"))["projects"][0]["path"]
    assert written == str(link / "web")


def test_the_production_now_stamps_a_value_the_loader_accepts(tmp_path: Path) -> None:
    """LWSM-1131 § 4.3. Every rescan test injects a fake `now`, so the real
    callable is otherwise never round-tripped: a naive stamp would be dropped
    silently on the next start rather than failing here."""
    from lwsm.mergetask import utc_stamp

    stamped = utc_stamp()
    path = tmp_path / "config" / "projects.json"
    with pytest.raises(RegistryMissing) as caught:
        load_projects(path)
    record = ProjectRecord(path=tmp_path / "web", name="web", added=stamped)

    save_projects(path, [record], load=caught.value)

    loaded = load_projects(path)
    assert loaded.records[0].added == stamped
    assert loaded.reasons == []


def test_the_apps_own_stamp_is_utc_with_z_at_second_precision() -> None:
    """LWSM-1007 § 4.2 and LWSM-1131 § 4.3 pin the SPELLING of the stamp this app
    writes (LWSM-1398). The round-trip test above cannot see it: the loader keeps
    `+00:00` and fractional seconds verbatim, so either would pass there. Checked
    on `utc_stamp` and on the rescan's default `now`, which is what writes it."""
    import re
    from datetime import UTC, datetime

    from lwsm.mergetask import RescanContext, utc_stamp

    (now_field,) = [f for f in dataclasses.fields(RescanContext) if f.name == "now"]
    for stamp in (utc_stamp(), now_field.default()):
        assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", stamp), stamp
        written = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        assert abs((datetime.now(UTC) - written).total_seconds()) < 60, stamp


def test_a_missing_file_is_first_run_and_writes(tmp_path: Path) -> None:
    """INV-6's second discriminating case, plus § 4.3 step 0.

    The path is inside a subdirectory that does not exist either. `tmp_path` is
    always created by pytest, so a fixture placing the missing file directly in
    it would pass against a writer that never creates its parent — which is the
    whole of step 0.
    """
    directory = tmp_path / "config" / "localwebservermanager"
    path = directory / "projects.json"
    with pytest.raises(RegistryMissing) as caught:
        load_projects(path)

    save_projects(path, [every_field_record()], load=caught.value)

    assert path.is_file()
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert load_projects(path).records == [every_field_record()]


def test_a_writer_refusal_reason_is_clipped_and_escaped(tmp_path: Path) -> None:
    """INV-8. A runtime assertion, not a source grep.

    The bound is the quoted value plus the fixed template, not the constant
    alone: `_quoted` clips the *value* to `MAX_REASON_CHARS` and appends an
    ellipsis, so a single quoted value is already 121 characters before any
    template text. The no-newline half is the absolute clause and carries the
    actual security property.
    """
    # Long by nesting, not by one long component: NAME_MAX is 255 bytes, so a
    # 500-character directory name is ENAMETOOLONG and the fixture fails before
    # it can measure anything.
    hostile = tmp_path / "bad\nname"
    hostile.mkdir()
    for _ in range(4):
        hostile = hostile / ("x" * 200)
        hostile.mkdir()
    path = hostile / "projects.json"
    os.mkfifo(path)

    with pytest.raises(RegistryError) as caught:
        save_projects(path, [], load=RegistryMissing("first run"))

    message = str(caught.value)
    assert "\n" not in message
    # The path is nested 200-long names, so no whole one survives the clip.
    assert "x" * 200 not in message


@pytest.mark.parametrize(
    "refusal", ["rows refused", "another file's load", "unloadable", "symlink"]
)
def test_every_writer_refusal_reason_is_clipped_and_escaped(
    tmp_path: Path, refusal: str
) -> None:
    """INV-8 says EVERY refusal reason (LWSM-1398). The test above reaches only
    the non-regular-target one; these are the load gate's three and
    `configfile`'s symlink refusal, which the source sweep does not read."""
    hostile = tmp_path / "bad\nname"
    hostile.mkdir()
    for _ in range(4):
        hostile = hostile / ("x" * 200)
        hostile.mkdir()
    path = hostile / "projects.json"
    load: registry.LoadResult | RegistryError = RegistryMissing("first run")
    if refusal == "rows refused":
        load = registry.LoadResult(records=[], reasons=["x"], rows_refused=1, path=path)
    elif refusal == "another file's load":
        load = registry.LoadResult(records=[], reasons=[], rows_refused=0, path=hostile)
    elif refusal == "unloadable":
        load = RegistryError("bad\n" + "y" * 500)
    else:
        target = tmp_path / "real.json"
        target.write_text("{}", encoding="utf-8")
        path.symlink_to(target)

    with pytest.raises(RegistryError) as caught:
        save_projects(path, [], load=load)

    message = str(caught.value)
    assert "\n" not in message, message
    # Each value is clipped to MAX_REASON_CHARS, so no 200-long run survives.
    assert "x" * 200 not in message and "y" * 200 not in message


def test_a_registry_over_the_size_limit_is_refused_before_anything_is_written(
    tmp_path: Path,
) -> None:
    """§ 6. Refused with a reason rather than written and then found unreadable
    by the reader's own cap on the next start."""
    path = tmp_path / "projects.json"
    huge = [
        ProjectRecord(path=Path(f"/srv/{index}"), name="x" * 2000)
        for index in range(1000)
    ]

    with pytest.raises(RegistryError, match="over the"):
        save_projects(path, huge, load=RegistryMissing("first run"))

    assert not path.exists()
    assert not list(tmp_path.glob(".projects-*.tmp"))


# --- LWSM-1007 § 4.2: the blanket wrong-type rule, key by key ----------------


@pytest.mark.parametrize(
    ("key", "bad", "attribute", "default"),
    [
        ("kind", "rust", "kind", None),
        ("kind", 7, "kind", None),
        ("port", "3000", "port", None),
        ("port_override", "8080", "port_override", None),
        ("argv", "npm run dev", "argv", ()),
        ("argv", ["npm", 3], "argv", ()),
        ("unit", 7, "unit", None),
        ("launcher_override", [], "launcher_override", None),
        ("hidden", "yes", "hidden", False),
        ("hidden", 1, "hidden", False),
        ("start_at_login", "no", "start_at_login", False),
        ("notes", 7, "notes", ""),
        ("actions", {}, "actions", ()),
        ("added", "2026-08-12", "added", None),
        ("added", "2026-08-12T14:03:11", "added", None),
        ("added", "yesterday", "added", None),
        ("added", 17, "added", None),
        ("browser", 7, "browser", None),
        ("browser", [], "browser", None),
    ],
)
def test_a_wrong_typed_field_loses_the_field_and_keeps_the_row(
    tmp_path: Path, key: str, bad: object, attribute: str, default: object
) -> None:
    """§ 4.2's fourth column, which is one blanket rule for every key.

    The two `added` date-shaped cases are the pointed ones: both parse cleanly
    through `fromisoformat` and denote **no instant**, and "must carry a time"
    would not catch either, because a date-only value parses to midnight and
    has one. A value with no offset cannot be ordered against one that has an
    offset, and LWSM-1131's INV-7 tie-breaks on exactly that ordering.
    """
    entry = one_good() | {key: bad}
    path = write(tmp_path, {"schema_version": 1, "projects": [entry]})

    result = load_projects(path)

    assert len(result.records) == 1, "a field refusal must never drop the row"
    assert result.rows_refused == 0
    assert getattr(result.records[0], attribute) == default
    assert any(key in reason for reason in result.reasons)


@pytest.mark.parametrize(
    ("value", "expected"),
    [("2026-08-12T14:03:11Z", True), ("2026-08-12T15:03:11+01:00", True)],
)
def test_an_added_stamp_carrying_an_offset_is_kept_verbatim(
    tmp_path: Path, value: str, expected: bool
) -> None:
    """The value is not reformatted on the way in or out.

    This app stamps new values as `Z` with second precision, but a hand-edited
    `+01:00` already in the file is written back as it was: "never rewritten
    once set" and "written with a Z suffix" cannot both hold for a stamp the
    reader accepts in any RFC 3339 spelling.
    """
    path = write(
        tmp_path, {"schema_version": 1, "projects": [one_good() | {"added": value}]}
    )
    result = load_projects(path)

    assert result.records[0].added == value
    assert result.reasons == []

    save_projects(path, result.records, load=result)
    assert json.loads(path.read_text(encoding="utf-8"))["projects"][0]["added"] == value


def test_kind_is_serialised_as_its_value_never_its_name(tmp_path: Path) -> None:
    """`"node"`, not `"NODE"` — and the loader accepts only the value.

    A writer emitting the enum's name produces a file its own loader refuses,
    which INV-3's round-trip would catch as an unequal record but not explain.
    """
    path = tmp_path / "projects.json"
    save_projects(path, [every_field_record()], load=RegistryMissing("first run"))

    on_disk = json.loads(path.read_text(encoding="utf-8"))["projects"][0]
    assert on_disk["kind"] == "node"

    refused = write(
        tmp_path, {"schema_version": 1, "projects": [one_good() | {"kind": "NODE"}]}
    )
    assert load_projects(refused).records[0].kind is None


def test_an_action_is_persisted_opaquely_with_its_keys_normalised(
    tmp_path: Path,
) -> None:
    """§ 4.2: the per-action schema is NOT defined by this item.

    An unknown action shape round-trips rather than being refused, because the
    validation `design.md § Custom project actions` requires lands with the item
    that builds the action surface — the only place it has a failure surface to
    report to. The stated cost is that key order inside an action is normalised.
    """
    path = write(
        tmp_path,
        {
            "schema_version": 1,
            "projects": [
                one_good() | {"actions": [{"zzz": 1, "aaa": 2, "nested": {"b": 1}}]}
            ],
        },
    )

    result = load_projects(path)

    assert result.reasons == []
    assert result.records[0].actions == ('{"aaa":2,"nested":{"b":1},"zzz":1}',)
    save_projects(path, result.records, load=result)
    assert load_projects(path).records == result.records


# --- LWSM-1131: the rescan merge ---------------------------------------------


def stamp() -> str:
    """`now()` in the spelling § 4.3 pins.

    `datetime.now().isoformat()` — the obvious choice — produces a **naive**
    stamp, which the loader drops on the next load. Every record the app created
    would lose its timestamp, leaving the duplicate-port tie-break nothing to
    compare on exactly the records the app made itself.
    """
    return "2026-08-14T09:00:00Z"


@dataclasses.dataclass(frozen=True)
class FakeFinding:
    port: int
    # The merge stores all three since LWSM-1385; the defaults keep every
    # earlier test's one-argument form.
    rule: registry.PortRule = registry.PortRule.EXPLICIT
    source: str = "start.sh"


@dataclasses.dataclass(frozen=True)
class FakeProject:
    path: Path
    name: str
    kind: LauncherKind = LauncherKind.SHELL
    argv: tuple[str, ...] = ("./start.sh",)
    unit: str | None = None
    port: FakeFinding | None = None
    port_conflicts: tuple[FakeFinding, ...] = ()
    # False keeps `port=None` meaning "could not tell", which is what every
    # test written before LWSM-1309 means by it.
    read_cleanly: bool = False


@dataclasses.dataclass(frozen=True)
class FakeScan:
    projects: tuple[FakeProject, ...] = ()
    timed_out: bool = False
    unlistable_roots: tuple[Path, ...] = ()
    skipped: tuple[str, ...] = ()
    units_unavailable: bool = False


def a_root(tmp_path: Path, name: str = "projects") -> Path:
    root = tmp_path / name
    root.mkdir()
    return root


def test_a_rescan_never_writes_a_user_field(tmp_path: Path) -> None:
    """INV-1. `name` is the discriminating field precisely because BOTH sides
    carry it — a fixture using `notes`, which the scanner has no equivalent of,
    would pass against a merge that copied everything."""
    root = a_root(tmp_path)
    project = root / "web"
    project.mkdir()
    stored = ProjectRecord(
        path=project,
        name="My Renamed Project",
        port_override=8080,
        hidden=True,
        launcher_override="./mine.sh",
        notes="hand-written",
        start_at_login=True,
        actions=('{"kind":"open_url"}',),
        added="2026-08-01T00:00:00Z",
        # LWSM-1034 INV-4: a rescan that cleared these would turn checking off.
        health_check=True,
        health_path="/health",
        browser="firefox.desktop",
        socket_path="/run/user/1000/web.sock",
        unknown=(("later_key", "1"),),
    )
    # A field left at its default survives a merge that resets it.
    untouched = ProjectRecord(path=project, name="web")
    for field in registry.USER_FIELDS:
        assert getattr(stored, field) != getattr(untouched, field), field

    result = registry.merge(
        [stored], FakeScan((FakeProject(project, "web"),)), (root,), stamp
    )

    after = result.records[0]
    for field in registry.USER_FIELDS:
        assert getattr(after, field) == getattr(stored, field), field


# A directory name that is not UTF-8, as `os.scandir` returns it: a lone
# surrogate, which every writer's `encode("utf-8")` refuses (scanner.py says so).
UNSAVEABLE = "bad\udcff"


@pytest.mark.parametrize("where", ["path", "argv", "unit", "port source"])
def test_a_scanned_project_that_cannot_be_saved_is_not_added(
    tmp_path: Path, where: str
) -> None:
    """review-code 2026-10-08 L03-H1. The loader refuses a row whose text cannot
    be written back; the merge's new-project branch added one anyway, and then
    EVERY save of the merged list failed -- the rescan's, and every later hide,
    browser or port write -- on every run while that directory existed.

    Dies on adding the project, and on checking the path alone.
    """
    root = a_root(tmp_path)
    good = root / "web"
    good.mkdir()
    fields: dict[str, object] = {
        "path": root / UNSAVEABLE if where == "path" else root / "other",
        "name": "other",
    }
    if where == "argv":
        fields["argv"] = ("./" + UNSAVEABLE,)
    if where == "unit":
        fields["unit"] = UNSAVEABLE + ".service"
    if where == "port source":
        fields["port"] = FakeFinding(3000, source=UNSAVEABLE)
    scan = FakeScan((FakeProject(good, "web"), FakeProject(**fields)))  # type: ignore[arg-type]

    result = registry.merge([], scan, (root,), stamp)

    assert [record.name for record in result.records] == ["web"]
    assert any("cannot be saved" in reason for reason in result.reasons)
    registry.save_projects(
        tmp_path / "projects.json",
        result.records,
        load=registry.RegistryMissing("first run"),
    )


def test_a_rescan_that_cannot_be_saved_keeps_the_stored_details(
    tmp_path: Path,
) -> None:
    """L03-H1's other branch: an existing record's detected half is replaced
    from the scan, so an unsaveable launcher reached the file the same way.
    The stored details stay, and the merged list still saves.

    Dies on applying a detected half that cannot be written.
    """
    root = a_root(tmp_path)
    project = root / "web"
    project.mkdir()
    stored = ProjectRecord(path=project, name="web", argv=("./start.sh",))
    scan = FakeScan((FakeProject(project, "web", argv=("./" + UNSAVEABLE,)),))

    result = registry.merge([stored], scan, (root,), stamp)

    assert result.records[0].argv == ("./start.sh",)
    assert any("cannot be saved" in reason for reason in result.reasons)
    # The details were not applied, so the summary must not say "no changes".
    assert result.counts[registry.UNCHANGED] == 0
    registry.save_projects(
        tmp_path / "projects.json",
        result.records,
        load=registry.RegistryMissing("first run"),
    )


def test_a_scan_that_could_not_ask_systemd_keeps_a_units_launch(
    tmp_path: Path,
) -> None:
    """review-code 2026-10-08 L04-M5. One `systemctl` timeout turns rule 0 off
    for the rest of the scan, so a project systemd runs came back as a plain
    launcher with no unit -- and the merge took that as an observation and
    rewrote the record, after which Start spawned a second copy of a server
    systemd already runs (the hazard ADR-0003 exists for). A scan that could
    not ask has not seen the project leave systemd: its launch fields stay.

    Dies on applying `kind`, `argv` and `unit` from such a scan.
    """
    root = a_root(tmp_path)
    project = root / "site"
    project.mkdir()
    stored = ProjectRecord(
        path=project,
        name="site",
        kind=LauncherKind.SYSTEMD,
        argv=(),
        unit="site.service",
    )
    scan = FakeScan(
        (FakeProject(project, "site", kind=LauncherKind.SHELL, unit=None),),
        units_unavailable=True,
    )

    (after,) = registry.merge([stored], scan, (root,), stamp).records

    assert (after.kind, after.argv, after.unit) == (
        LauncherKind.SYSTEMD,
        (),
        "site.service",
    )


def test_a_scan_that_asked_systemd_still_clears_a_unit_that_left(
    tmp_path: Path,
) -> None:
    """The other side of L04-M5, and the rule `_detected_half_applied` states:
    `unit`'s None is a real value when systemd WAS asked, or a project that
    stopped being a service would keep a stale unit for ever."""
    root = a_root(tmp_path)
    project = root / "site"
    project.mkdir()
    stored = ProjectRecord(
        path=project, name="site", kind=LauncherKind.SYSTEMD, unit="site.service"
    )
    scan = FakeScan((FakeProject(project, "site", kind=LauncherKind.SHELL),))

    (after,) = registry.merge([stored], scan, (root,), stamp).records

    assert (after.kind, after.unit) == (LauncherKind.SHELL, None)


def test_unknown_does_not_erase_a_known_port(tmp_path: Path) -> None:
    """INV-2. The rule this spec exists to add.

    `port` is the only detected field with an unknown value at all. A stored
    3000 with the scan reporting `None` is the absence of an observation, not an
    observation of absence.
    """
    root = a_root(tmp_path)
    project = root / "web"
    project.mkdir()
    stored = ProjectRecord(path=project, name="web", port=3000)

    result = registry.merge(
        [stored],
        FakeScan((FakeProject(project, "web", port=None),)),
        (root,),
        stamp,
    )

    assert result.records[0].port == 3000
    assert result.counts[registry.NOT_REOBSERVED] == 1
    assert any("no longer detected" in reason for reason in result.reasons)


def test_a_clean_read_declaring_no_port_clears_a_stored_one(tmp_path: Path) -> None:
    """LWSM-1309, seen live: MAME_Curator kept "port 1024", read by an older
    scanner out of a validation message, after LWSM-1190 stopped reading it.
    `None` was "could not tell", so the wrong value outlived the fix.

    A scan that read every file cleanly and found no port is an observation of
    absence, and clears the stored port. Paired in one fixture with INV-2's
    case — same stored port, same `None`, differing only in `read_cleanly` —
    so a merge that clears on every `None` fails too.
    """
    root = a_root(tmp_path)
    clean, unread = root / "clean", root / "unread"
    clean.mkdir()
    unread.mkdir()
    # The launcher half matches `FakeProject`'s defaults, so the port is the
    # only thing a merge could change.
    launcher = {"kind": LauncherKind.SHELL, "argv": ("./start.sh",)}
    stored = [
        ProjectRecord(path=clean, name="clean", port=1024, **launcher),
        ProjectRecord(path=unread, name="unread", port=1024, **launcher),
    ]

    result = registry.merge(
        stored,
        FakeScan(
            (
                FakeProject(clean, "clean", port=None, read_cleanly=True),
                FakeProject(unread, "unread", port=None),
            )
        ),
        (root,),
        stamp,
    )

    ports = {record.name: record.port for record in result.records}
    assert ports == {"clean": None, "unread": 1024}
    assert result.counts[registry.NOT_REOBSERVED] == 1, "only the unread one"
    assert result.counts[registry.CHANGED] == 1, "the clear is reported"


def test_a_units_none_is_a_real_value_and_does_overwrite(tmp_path: Path) -> None:
    """The mirror image of INV-2, and the reason the rule names `port` alone.

    Treating `unit=None` as *unknown* would keep a stale unit name forever on a
    project that stopped being a systemd service — the same defect produced by
    applying the rule too widely rather than too narrowly.
    """
    root = a_root(tmp_path)
    project = root / "web"
    project.mkdir()
    stored = ProjectRecord(
        path=project, name="web", unit="web.service", kind=LauncherKind.SYSTEMD
    )

    result = registry.merge(
        [stored],
        FakeScan((FakeProject(project, "web", kind=LauncherKind.SHELL, unit=None),)),
        (root,),
        stamp,
    )

    assert result.records[0].unit is None
    assert result.records[0].kind is LauncherKind.SHELL
    assert result.counts[registry.CHANGED] == 1


def test_an_empty_argv_is_a_real_value_and_does_overwrite(tmp_path: Path) -> None:
    """LWSM-1131 § 4.1's `argv` row (LWSM-1398): `()` is what a systemd project
    has, not *unknown*, so it replaces a stored launcher argv. Read as unknown,
    a project that became a service would keep a launcher it no longer has."""
    root = a_root(tmp_path)
    project = root / "web"
    project.mkdir()
    stored = ProjectRecord(
        path=project, name="web", kind=LauncherKind.SHELL, argv=("./start.sh",)
    )
    became_a_service = FakeProject(
        project, "web", kind=LauncherKind.SYSTEMD, argv=(), unit="web.service"
    )

    result = registry.merge([stored], FakeScan((became_a_service,)), (root,), stamp)

    assert result.records[0].argv == ()
    assert result.counts[registry.CHANGED] == 1


def test_a_first_detection_is_changed_not_silent(tmp_path: Path) -> None:
    """ "the scan value is known", not "both known".

    Requiring both sides to be known would leave a stored `None` meeting a
    detected 3000 matching no row at all — the port would be updated and nothing
    reported.
    """
    root = a_root(tmp_path)
    project = root / "web"
    project.mkdir()
    # The launcher half matches `FakeProject`'s defaults, so the port is the
    # only thing a merge could change.
    stored = ProjectRecord(
        path=project,
        name="web",
        port=None,
        kind=LauncherKind.SHELL,
        argv=("./start.sh",),
    )

    result = registry.merge(
        [stored],
        FakeScan((FakeProject(project, "web", port=FakeFinding(3000)),)),
        (root,),
        stamp,
    )

    assert result.records[0].port == 3000
    assert result.counts[registry.CHANGED] == 1


def test_a_missing_project_is_kept_and_flagged(tmp_path: Path) -> None:
    """INV-4. Never deleted — ADR-0005 makes removal a user action, so an
    unmounted drive cannot destroy the list."""
    root = a_root(tmp_path)
    stored = ProjectRecord(path=root / "gone", name="gone", port=3000)

    result = registry.merge([stored], FakeScan(()), (root,), stamp)

    assert result.records == [stored]
    assert result.counts[registry.MISSING] == 1


def test_a_project_outside_every_scan_root_is_not_missing(tmp_path: Path) -> None:
    """ "In scope for this scan" is what makes *missing* mean anything.

    ADR-0005 says "absent from disk", which is not what a scan observes. A
    project added by hand outside every root is present on disk and absent from
    every scan, so the literal reading flags it on every rescan for ever.
    """
    root = a_root(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    stored = ProjectRecord(path=elsewhere, name="hand-added")

    result = registry.merge([stored], FakeScan(()), (root,), stamp)

    assert result.counts[registry.MISSING] == 0


def test_a_timed_out_scan_marks_nothing_missing(tmp_path: Path) -> None:
    """INV-3, first condition. `projects` is partial by definition, so absence
    carries no information."""
    root = a_root(tmp_path)
    stored = ProjectRecord(path=root / "web", name="web")

    result = registry.merge([stored], FakeScan((), timed_out=True), (root,), stamp)

    assert result.counts[registry.MISSING] == 0
    assert any("timed out" in reason for reason in result.reasons)


def test_an_unlistable_root_marks_nothing_missing_under_it(tmp_path: Path) -> None:
    """INV-3, second condition — separate from the first, and a fixture for one
    passes under a merge that implements only the other.

    Deliberately NOT named for `skipped`: an ordinary per-entry skip means the
    scanner looked at an entry and rejected it, which is evidence and must
    suppress nothing. `skipped` is non-empty on any populated machine, so a
    blanket reading would make *missing* unreachable in production.
    """
    root = a_root(tmp_path)
    other = a_root(tmp_path, "other")
    under_refused = ProjectRecord(path=root / "web", name="web")
    under_ok = ProjectRecord(path=other / "api", name="api")

    result = registry.merge(
        [under_refused, under_ok],
        FakeScan((), unlistable_roots=(root,)),
        (root, other),
        stamp,
    )

    assert result.counts[registry.MISSING] == 1, "only the readable root's record"
    assert any("could not be listed" in reason for reason in result.reasons)


def test_an_ordinary_skip_does_not_suppress_the_missing_check(tmp_path: Path) -> None:
    """The other half of the same distinction, asserted rather than assumed.

    The scan carries a per-entry skip naming the very project, which is the
    case a blanket reading of `skipped` would suppress (LWSM-1307: the fixture
    had no `skipped` at all, so this test could not tell the two apart).
    """
    root = a_root(tmp_path)
    stored = ProjectRecord(path=root / "web", name="web")
    scan = FakeScan((), skipped=(f"{root / 'web'}: no launcher found",))

    result = registry.merge([stored], scan, (root,), stamp)

    assert result.counts[registry.MISSING] == 1


def test_a_symlinked_scan_root_still_scopes_missing(tmp_path: Path) -> None:
    """LWSM-1131 § 4.3: containment resolves BOTH sides. A root given as a
    symlink to the directory the record lives in still covers that record, or
    *missing* is unreachable for anyone whose scan root is a link."""
    real = a_root(tmp_path, "real")
    link = tmp_path / "link"
    link.symlink_to(real)
    stored = ProjectRecord(path=real / "web", name="web")

    result = registry.merge([stored], FakeScan(()), (link,), stamp)

    assert result.counts[registry.MISSING] == 1


def test_two_paths_resolving_to_one_directory_are_one_project(
    tmp_path: Path,
) -> None:
    """INV-5, on known-issue-025's fixture: a symlinked root beside the real one.

    It constrains what MERGES, not what survives. Read as a rule about survival
    it would contradict INV-4, and an implementer would delete the loser along
    with the user-owned half no rescan can reconstruct.
    """
    real = a_root(tmp_path, "real")
    project = real / "web"
    project.mkdir()
    link = tmp_path / "linked"
    link.symlink_to(real)

    first = ProjectRecord(path=project, name="first", notes="keep me")
    second = ProjectRecord(path=link / "web", name="second", notes="keep me too")

    result = registry.merge(
        [first, second],
        FakeScan((FakeProject(project, "web", port=FakeFinding(3000)),)),
        (real,),
        stamp,
    )

    assert len(result.records) == 2, "neither record may be deleted (INV-4)"
    assert result.records[0].port == 3000, "the first in file order owns the identity"
    assert result.records[1] == second, "the loser is written back unchanged"
    assert result.counts[registry.DUPLICATE_IDENTITY] == 1


def test_a_merge_does_not_rewrite_the_stored_path(tmp_path: Path) -> None:
    """INV-8. The `- {"path"}` subtraction, made testable rather than decorative.

    The changed port is load-bearing: without a detected change the merge is
    all-*unchanged*, and an assertion about a written file would read one the
    merge was never permitted to create.
    """
    real = a_root(tmp_path, "real")
    project = real / "web"
    project.mkdir()
    link = tmp_path / "linked"
    link.symlink_to(real)
    stored = ProjectRecord(path=link / "web", name="web", port=None)

    result = registry.merge(
        [stored],
        FakeScan((FakeProject(project, "web", port=FakeFinding(3000)),)),
        (real,),
        stamp,
    )

    assert result.records[0].path == link / "web", "the user's spelling was rewritten"
    assert result.records[0].port == 3000


def test_duplicate_ports_are_flagged_with_the_first_registered_winning(
    tmp_path: Path,
) -> None:
    """INV-7. Earliest `added` wins and the later claimant names the winner."""
    root = a_root(tmp_path)
    older = ProjectRecord(
        path=root / "a", name="older", port=3000, added="2026-08-01T00:00:00Z"
    )
    newer = ProjectRecord(
        path=root / "b", name="newer", port=3000, added="2026-08-05T00:00:00Z"
    )

    result = registry.merge(
        [newer, older], FakeScan((), timed_out=True), (root,), stamp
    )

    assert result.counts[registry.DUPLICATE_PORT] == 1
    assert any("claimed by 'older'" in reason for reason in result.reasons)


def test_a_record_without_added_loses_the_port_tie_break(tmp_path: Path) -> None:
    """INV-7's absent-`added` half — which breaks on EVERY file that exists
    today, since none carries the key."""
    root = a_root(tmp_path)
    without = ProjectRecord(path=root / "a", name="without", port=3000)
    with_stamp = ProjectRecord(
        path=root / "b", name="with", port=3000, added="2026-08-05T00:00:00Z"
    )

    result = registry.merge(
        [without, with_stamp], FakeScan((), timed_out=True), (root,), stamp
    )

    assert any("claimed by 'with'" in reason for reason in result.reasons)


@pytest.mark.parametrize("first", ["one", "two"])
def test_two_records_without_added_are_ordered_by_file_position(
    tmp_path: Path, first: str
) -> None:
    """INV-7's last tie-break (LWSM-1398): neither record is stamped, so the one
    earlier in the file wins. Both orders, so a fixed winner by name or path
    cannot pass."""
    root = a_root(tmp_path)
    records = {
        name: ProjectRecord(path=root / name, name=name, port=3000)
        for name in ("one", "two")
    }
    second = "two" if first == "one" else "one"

    result = registry.merge(
        [records[first], records[second]],
        FakeScan((), timed_out=True),
        (root,),
        stamp,
    )

    assert any(
        f"'{second}': port 3000 is claimed by '{first}'" in reason
        for reason in result.reasons
    ), result.reasons


def test_a_port_override_claims_its_port_in_a_merge(tmp_path: Path) -> None:
    """INV-7's *Breaks when*: a user sets an override equal to another project's
    declared port (LWSM-1398). The claim is on the EFFECTIVE port; every other
    merge test claims through `port` alone."""
    root = a_root(tmp_path)
    declared = ProjectRecord(
        path=root / "a", name="declared", port=3000, added="2026-08-01T00:00:00Z"
    )
    overridden = ProjectRecord(
        path=root / "b",
        name="overridden",
        port=5000,
        port_override=3000,
        added="2026-08-05T00:00:00Z",
    )

    result = registry.merge(
        [overridden, declared], FakeScan((), timed_out=True), (root,), stamp
    )

    assert result.counts[registry.DUPLICATE_PORT] == 1
    assert any(
        "'overridden': port 3000 is claimed by 'declared'" in reason
        for reason in result.reasons
    ), result.reasons


def test_the_added_tie_break_compares_instants_not_text(tmp_path: Path) -> None:
    """INV-9, and the fixture only discriminates because of the ORDERING.

    The two values are an equal instant, so the winner comes from the tie-break.
    Putting the lexically-larger `+01:00` value FIRST is what makes a text
    comparison pick the other record and go red; placed the other way round, a
    text comparison and the correct rule agree and the test proves nothing.
    """
    root = a_root(tmp_path)
    offset = ProjectRecord(
        path=root / "a", name="offset", port=3000, added="2026-08-12T15:03:11+01:00"
    )
    zulu = ProjectRecord(
        path=root / "b", name="zulu", port=3000, added="2026-08-12T14:03:11Z"
    )

    result = registry.merge(
        [offset, zulu], FakeScan((), timed_out=True), (root,), stamp
    )

    assert any("claimed by 'offset'" in reason for reason in result.reasons), (
        "an equal instant must fall back to file order, not to string order"
    )


def test_a_new_project_is_seeded_with_a_name_and_a_stamp(tmp_path: Path) -> None:
    """The one place a merge writes a user-owned field.

    INV-1 is scoped to records already in the registry for exactly this reason:
    read as covering creation, it would forbid giving a new project a name, and
    an implementer obeying it literally would add unnamed rows with no `added` —
    leaving the tie-break nothing to compare on any record the app made itself.
    """
    root = a_root(tmp_path)
    project = root / "web"
    project.mkdir()

    result = registry.merge(
        [],
        FakeScan((FakeProject(project, "web", port=FakeFinding(3000)),)),
        (root,),
        stamp,
    )

    added = result.records[0]
    assert added.name == "web"
    assert added.added == stamp()
    assert added.port == 3000
    assert added.kind is LauncherKind.SHELL
    assert result.counts[registry.NEW] == 1
    # The stamp must survive a round trip, which a naive one would not.
    path = tmp_path / "projects.json"
    save_projects(path, result.records, load=RegistryMissing("first run"))
    assert load_projects(path).records[0].added == stamp()


def test_a_new_project_takes_every_other_user_field_at_its_default(
    tmp_path: Path,
) -> None:
    """LWSM-1131 § 4.3 (LWSM-1398): beyond `name` and `added`, a merge writes no
    user-owned field, so each takes LWSM-1007 § 4.2's default. Read from
    `USER_FIELDS` and the dataclass, so a user field added later is covered."""
    root = a_root(tmp_path)
    project = root / "web"
    project.mkdir()

    result = registry.merge(
        [],
        FakeScan((FakeProject(project, "web", port=FakeFinding(3000)),)),
        (root,),
        stamp,
    )

    (added,) = result.records
    defaults = {
        f.name: f.default_factory() if callable(f.default_factory) else f.default
        for f in dataclasses.fields(ProjectRecord)
    }
    others = sorted(registry.USER_FIELDS - {"name", "added"})
    assert others, "USER_FIELDS lost its other members"
    for name in others:
        assert getattr(added, name) == defaults[name], name


def test_the_merge_report_is_bounded(tmp_path: Path) -> None:
    """INV-6. LWSM-1115's shape, arriving on a second surface."""
    root = a_root(tmp_path)
    stored = [
        ProjectRecord(path=root / f"p{index}", name="x" * 500)
        for index in range(registry.MAX_REASONS + 50)
    ]

    result = registry.merge(stored, FakeScan(()), (root,), stamp)

    assert len(result.reasons) == registry.MAX_REASONS + 1
    assert "not shown" in result.reasons[-1]
    assert all(
        len(reason) <= 3 * configfile.MAX_REASON_CHARS for reason in result.reasons
    )


def test_no_merge_value_is_interpolated_without_the_clip(tmp_path: Path) -> None:
    """INV-10, as a runtime assertion rather than a second source grep.

    The existing grep already covers `registry.__file__`, so a mirrored one
    could never fail while the old one passed. This asserts the property the
    grep cannot: that a reason a caller actually receives is escaped.
    """
    root = a_root(tmp_path)
    hostile = "evil\nname " + "y" * 500
    stored = ProjectRecord(path=root / "gone", name=hostile)

    result = registry.merge([stored], FakeScan(()), (root,), stamp)

    assert result.reasons
    assert all("\n" not in reason for reason in result.reasons)
    assert all("y" * 200 not in reason for reason in result.reasons)


HOSTILE = "evil\nname " + "y" * 500


def _merge_outcome(root: Path, outcome: str) -> registry.MergeResult:
    web = root / "web"
    web.mkdir()
    if outcome == "new, named by the scan":
        return registry.merge(
            [], FakeScan((FakeProject(web, HOSTILE),)), (root,), stamp
        )
    if outcome == "changed":
        stored = ProjectRecord(path=web, name=HOSTILE, argv=("./old.sh",))
        return registry.merge(
            [stored], FakeScan((FakeProject(web, "web"),)), (root,), stamp
        )
    if outcome == "duplicate port":
        other = root / "other"
        other.mkdir()
        claims = [
            ProjectRecord(path=web, name=HOSTILE, port=3000),
            ProjectRecord(path=other, name=HOSTILE + "2", port=3000),
        ]
        return registry.merge(claims, FakeScan((), timed_out=True), (root,), stamp)
    if outcome == "override differs":
        stored = ProjectRecord(path=web, name=HOSTILE, port=3000, port_override=8080)
        found = FakeProject(web, "web", port=FakeFinding(4000))
        return registry.merge([stored], FakeScan((found,)), (root,), stamp)
    if outcome == "duplicate identity":
        twins = [
            ProjectRecord(path=web, name="web"),
            ProjectRecord(path=web, name=HOSTILE),
        ]
        return registry.merge(twins, FakeScan((), timed_out=True), (root,), stamp)
    assert outcome == "not re-observed"
    stored = ProjectRecord(path=web, name=HOSTILE, port=3000)
    return registry.merge(
        [stored], FakeScan((FakeProject(web, "web"),)), (root,), stamp
    )


@pytest.mark.parametrize(
    ("outcome", "counted_as"),
    [
        ("new, named by the scan", registry.NEW),
        ("changed", registry.CHANGED),
        ("duplicate port", registry.DUPLICATE_PORT),
        ("not re-observed", registry.NOT_REOBSERVED),
        ("override differs", registry.OVERRIDE_DIFFERS),
        ("duplicate identity", registry.DUPLICATE_IDENTITY),
    ],
)
def test_every_merge_outcome_clips_and_escapes_the_names_it_reports(
    tmp_path: Path, outcome: str, counted_as: str
) -> None:
    """INV-10 beyond *missing* (LWSM-1398): a name from the scan as well as the
    file, in each outcome that writes one into the report."""
    result = _merge_outcome(a_root(tmp_path), outcome)

    assert result.counts[counted_as], "the outcome was never reached"
    assert any("evil" in reason for reason in result.reasons), "no name reported"
    assert all("\n" not in reason for reason in result.reasons), result.reasons
    assert all("y" * 200 not in reason for reason in result.reasons)


def test_a_writer_that_cannot_create_its_temporary_raises_registry_error(
    tmp_path: Path,
) -> None:
    """`tempfile.mkstemp` was the only syscall in the writer outside a handler,
    so a full or read-only disk escaped as a raw `OSError` (LWSM-1135).

    Three contracts promise `RegistryError` here: this function's docstring,
    LWSM-1007 § 4.3 step 5, and § 6's *disk is full* row. The consequence was
    not the exception type — `mainwindow` catches only `RegistryError`, so the
    merge was silently discarded AND Rescan stayed disabled for the session.

    Mode `0500` is the reproducible stand-in the review used; ENOSPC, EDQUOT
    and EROFS reach the same line.
    """
    directory = tmp_path / "cfg"
    directory.mkdir(mode=0o700)
    path = directory / "projects.json"
    directory.chmod(0o500)
    try:
        if os.geteuid() == 0:
            pytest.skip("mode bits do not deny root")
        with pytest.raises(RegistryError, match="could not be written"):
            save_projects(
                path, [every_field_record()], load=RegistryMissing("first run")
            )
    finally:
        directory.chmod(0o700)


# --- LWSM-1148: exporting a profile, and merging one back in -----------------


def clean_load(records: list[ProjectRecord] | None = None) -> registry.LoadResult:
    """A `LoadResult` that permits a write: no reasons, no refused rows."""
    return registry.LoadResult(records=records or [], reasons=[], rows_refused=0)


def test_an_export_leaves_an_old_profile_temporary_in_the_chosen_folder(
    tmp_path: Path,
) -> None:
    """A folder the user picked may hold a `.profile-*.tmp` that is not ours;
    the export writes its own file and removes nothing else there.

    Dies on the export sweeping stale temporaries in the chosen folder.
    """
    import os
    import time

    foreign = tmp_path / ".profile-something.tmp"
    foreign.write_bytes(b"somebody else's")
    two_hours_ago = time.time() - 2 * 3600
    os.utime(foreign, (two_hours_ago, two_hours_ago))
    records = [ProjectRecord(path=Path("/srv/b"), name="b")]

    registry.export_profile(tmp_path / "saved.json", records, load=clean_load(records))

    assert foreign.read_bytes() == b"somebody else's"
    assert (tmp_path / "saved.json").exists()


def test_a_profile_round_trips_through_the_registry_loader(tmp_path: Path) -> None:
    """A profile IS a `projects.json`, and this is the whole claim.

    It is what let this item ship with no new on-disk format, no second parser
    and no migration. If it ever stops holding, the format question the build
    skipped comes back — so this asserts the equality directly rather than
    asserting that `export_profile` wrote *something*.
    """
    profile = tmp_path / "saved.json"
    records = [every_field_record(), ProjectRecord(path=Path("/srv/b"), name="b")]

    registry.export_profile(profile, records, load=clean_load(records))

    reloaded = load_projects(profile)
    assert reloaded.records == records
    assert reloaded.reasons == []
    assert reloaded.rows_refused == 0


def test_an_exported_profile_holds_only_kinds_0_7_reads(tmp_path: Path) -> None:
    """INV-12 of LWSM-1023: 0.7.0's import refuses a whole profile over one field
    it cannot read, and it knows four kinds."""
    known = {"systemd", "shell", "node", "python"}
    records = [
        ProjectRecord(path=Path(f"/srv/{kind.value}"), name=kind.value, kind=kind)
        for kind in LauncherKind
    ]
    profile = tmp_path / "saved.json"

    registry.export_profile(profile, records, load=clean_load(records))

    stored = json.loads(profile.read_text(encoding="utf-8"))["projects"]
    assert {entry["name"]: entry["kind"] for entry in stored} == {
        kind.value: kind.value if kind.value in known else None for kind in LauncherKind
    }
    assert load_projects(profile).reasons == []


def test_an_export_is_refused_when_a_row_was_refused_at_load(tmp_path: Path) -> None:
    """The gate, and it is NOT `save_projects`' gate.

    A profile exists to be a known-good configuration. Exporting the survivors
    of a load that dropped a row writes a file that looks complete and is not,
    and the user finds out when they restore it onto another machine.
    """
    profile = tmp_path / "saved.json"
    records = [every_field_record()]
    refused = registry.LoadResult(
        records=records, reasons=["'name' must be a non-empty string"], rows_refused=1
    )

    with pytest.raises(RegistryError) as caught:
        registry.export_profile(profile, records, load=refused)

    assert "1 row(s)" in str(caught.value)
    assert "incomplete" in str(caught.value)
    assert not profile.exists()


def test_a_dropped_field_does_not_block_an_export(tmp_path: Path) -> None:
    """The discriminating case, and the reason the gate reads `rows_refused`.

    A field refusal keeps the row, so nothing is missing from the profile — and
    keying the gate on `reasons` instead would make one hand-typed
    `"port": "3000"` refuse every export for the session.
    """
    profile = tmp_path / "saved.json"
    records = [every_field_record()]
    dropped_field = registry.LoadResult(
        records=records,
        reasons=["port 70000 is not an integer 1-65535"],
        rows_refused=0,
    )

    registry.export_profile(profile, records, load=dropped_field)

    assert load_projects(profile).records == records


@pytest.mark.parametrize("field", ["start_at_login", "unknown"])
def test_a_refused_field_an_import_never_takes_does_not_block_an_export(
    tmp_path: Path, field: str
) -> None:
    """review-code 2026-10-08 L03-M2. The gate exists because a nulled user
    field "would erase a good one when imported" (LWSM-1215). An import never
    applies `NEVER_IMPORTED_FIELDS` or `unknown`, on either branch, so for
    those the refusal's reason is false -- and one hand-typed
    `"start_at_login": 1` blocked every export while it stayed in the file.

    Dies on gating on every refused user field.
    """
    profile = tmp_path / "saved.json"
    records = [every_field_record()]
    refused = registry.LoadResult(
        records=records,
        reasons=[f"{field} was refused"],
        rows_refused=0,
        user_fields_refused=frozenset({field}),
    )

    registry.export_profile(profile, records, load=refused)

    assert profile.exists()


def test_the_loader_names_the_user_field_it_dropped(tmp_path: Path) -> None:
    """The wiring, not the gate — and they fail differently.

    The gate test beside this one builds a `LoadResult` by hand, so it passes
    whether or not `load_projects` ever populates the set. That is the shape
    LWSM-1136 recorded: a mechanism with a unit test and no caller looks
    exactly like a working one.

    `port_override` is a USER field, so it is named; `port` is DETECTED, so it
    is not — asserted together, because "names everything" and "names the
    right things" are different claims.
    """
    path = tmp_path / "projects.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "projects": [
                    {
                        "name": "web",
                        "path": "/srv/web",
                        "port": "3000",
                        "port_override": "8080",
                        "unit": 123,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    loaded = load_projects(path)

    assert loaded.rows_refused == 0, "both are field refusals, not row refusals"
    assert "port_override" in loaded.user_fields_refused
    # `unit`, not `port`: both are detected, but `unit` is one of the fields
    # routed through `note_field`, so it is what can actually distinguish
    # "records the right fields" from "records every field". Asserting `port`
    # here proved nothing — it reaches `note` by another path, and a mutant
    # deleting the USER_FIELDS filter survived because of it.
    assert "unit" not in loaded.user_fields_refused, (
        "`unit` is detected — a rescan re-derives it, so a profile missing it "
        "is not a profile that erases anything"
    )


def test_a_refused_user_field_blocks_an_export(tmp_path: Path) -> None:
    """The other half of the test above, and the difference is WHOSE field.

    A dropped DETECTED field is harmless in a profile: a rescan re-derives it.
    A dropped USER field is the opposite — the user half is the entire point
    of a profile, so a hand-typed `"port_override": "8080"` exports as null,
    re-loads cleanly, passes the window's refuse-any-refusal gate, and
    `user_half_applied` then writes that null over a good stored override on
    every machine the profile reaches (LWSM-1215).

    A dropped ROW is visibly absent. A nulled FIELD looks intentional, which
    is what makes this worth refusing rather than reporting.
    """
    profile = tmp_path / "saved.json"
    records = [every_field_record()]
    refused_override = registry.LoadResult(
        records=records,
        reasons=["port_override '8080' is not an integer"],
        rows_refused=0,
        user_fields_refused=frozenset({"port_override"}),
    )

    with pytest.raises(RegistryError) as caught:
        registry.export_profile(profile, records, load=refused_override)

    assert "port_override" in str(caught.value)
    assert not profile.exists(), "a refused export must leave no file behind"


def test_an_export_from_an_unloadable_registry_is_refused(tmp_path: Path) -> None:
    """The state a `reasons`-only gate misses entirely: a raised
    `RegistryError` produces no reasons at all, and the records in hand are
    then not the file's contents."""
    profile = tmp_path / "saved.json"
    with pytest.raises(RegistryError) as caught:
        registry.export_profile(
            profile,
            [every_field_record()],
            load=RegistryError("projects.json: invalid JSON at line 4"),
        )

    assert "could not be loaded" in str(caught.value)
    assert not profile.exists()


def test_an_export_of_nothing_is_refused(tmp_path: Path) -> None:
    """First run has nothing to save, and a zero-project profile is a file
    whose restore silently does nothing."""
    profile = tmp_path / "saved.json"
    with pytest.raises(RegistryError) as caught:
        registry.export_profile(profile, [], load=RegistryMissing("no file"))

    assert "no projects to export" in str(caught.value)
    assert not profile.exists()


def test_an_exported_profile_is_private(tmp_path: Path) -> None:
    """LWSM-1007 INV-4 reaches the second writer too — it records local paths
    and a start-at-login flag wherever it is written."""
    profile = tmp_path / "saved.json"
    records = [every_field_record()]
    registry.export_profile(profile, records, load=clean_load(records))

    assert stat.S_IMODE(profile.stat().st_mode) == 0o600


def test_a_symlinked_export_target_is_refused_not_followed(tmp_path: Path) -> None:
    """`write_atomically`'s refusal reaches the profile writer, so a
    deliberate indirection the user set up is not silently flattened."""
    real = tmp_path / "real.json"
    real.write_text("{}", encoding="utf-8")
    link = tmp_path / "link.json"
    link.symlink_to(real)
    records = [every_field_record()]

    with pytest.raises(RegistryError):
        registry.export_profile(link, records, load=clean_load(records))

    assert link.is_symlink()
    assert real.read_text(encoding="utf-8") == "{}"


@pytest.mark.parametrize("target", ["registry", "backup"])
def test_an_export_over_the_registry_or_its_backup_is_refused(
    tmp_path: Path, target: str
) -> None:
    """review-code 2026-11-04 L02-L2. A profile written over `projects.json`
    skipped `save_projects`' backup and gate and dropped its top-level
    `unknown` keys; written over the `.bak`, it replaced the one copy a
    damaged registry is restored from."""
    path = tmp_path / "projects.json"
    records = [every_field_record()]
    save_projects(path, records, load=RegistryMissing("first run"))
    loaded = load_projects(path)
    save_projects(path, loaded.records, load=loaded)
    chosen = path if target == "registry" else registry.backup_path(path)
    before = chosen.read_bytes()

    with pytest.raises(RegistryError, match="not exporting over"):
        registry.export_profile(chosen, loaded.records, load=loaded)

    assert chosen.read_bytes() == before


def test_an_export_refusal_reason_is_clipped_and_escaped(tmp_path: Path) -> None:
    """LWSM-1007 INV-8 on the second writer. The refusals interpolate a path
    and a loader message, both of which can carry a hand-edited newline."""
    hostile = RegistryError("x" * 5000 + "\nforged log line")
    with pytest.raises(RegistryError) as caught:
        registry.export_profile(
            tmp_path / "saved.json", [every_field_record()], load=hostile
        )

    text = str(caught.value)
    assert "\n" not in text
    assert len(text) < 5000


def test_an_import_restores_every_user_field_and_no_detected_one() -> None:
    """The central rule, derived from the two sets rather than from a list.

    LWSM-1007 INV-1 makes every `ProjectRecord` field a member of exactly one
    half, so a field added later is checked here without this test being
    touched — which is the whole reason the merge is written against the sets.

    A rescan refreshes the detected half and preserves the user half; an import
    does exactly the reverse.
    """
    stored = ProjectRecord(
        path=Path("/srv/project-a/"),
        name="renamed-locally",
        port=3000,
        port_override=None,
        kind=LauncherKind.PYTHON,
        argv=("python3", "serve.py"),
        unit=None,
        hidden=False,
        launcher_override=None,
        notes="",
        start_at_login=False,
        actions=(),
        added=None,
        unknown=(("mine", "1"),),
        port_from=registry.PortFinding(3001, registry.PortRule.EXPLICIT, "serve.py"),
        port_conflicts=(
            registry.PortFinding(5000, registry.PortRule.EXPLICIT, ".env"),
        ),
        usual_start_seconds=12,
    )
    profile = dataclasses.replace(
        every_field_record(), port=4000, unknown=(("theirs", "2"),)
    )
    # A field equal on both sides cannot show which side it came from.
    # `confirmed_port` follows `port_override` and has tests of its own, and
    # `path` is the identity.
    compared = registry.USER_FIELDS | registry.DETECTED_FIELDS
    for name in compared - {"confirmed_port", "path"}:
        assert getattr(stored, name) != getattr(profile, name), name

    merged = registry.merge_imported([stored], [profile])
    assert len(merged.records) == 1
    restored = merged.records[0]

    # `unknown` is never restored, and neither are the fields that run something
    # (LWSM-1344, LWSM-1369); their own tests are below.
    assert restored.unknown == stored.unknown
    for name in registry.USER_FIELDS - registry.NEVER_IMPORTED_FIELDS - {"unknown"}:
        assert getattr(restored, name) == getattr(profile, name), (
            f"user field {name!r} was not restored from the profile"
        )
    for name in registry.NEVER_IMPORTED_FIELDS:
        assert getattr(restored, name) == getattr(stored, name), name
    for name in registry.DETECTED_FIELDS:
        assert getattr(restored, name) == getattr(stored, name), (
            f"detected field {name!r} was taken from the profile and must not be"
        )
    assert merged.counts[registry.CHANGED] == 1


def test_an_imported_project_this_machine_has_never_seen_brings_no_launcher() -> None:
    """The rule `user_half_applied` states, applied to the OTHER branch.

    "Nothing here touches DETECTED_FIELDS, `path` included. Those describe the
    machine the profile was exported FROM; this machine's own scan owns them,
    and a rescan re-derives them for free." That holds where a counterpart
    exists — and the branch that APPENDS a project absent from this machine
    took the profile's record whole, `argv` and all (LWSM-1216).

    `argv` is the launch command. A profile is a configuration, not a
    delivery mechanism for something to run, and a path that was never
    scanned here has no launcher this machine has looked at.

    `path` and the user half survive: the path is the identity a merge may
    never rewrite, and the user half is what a profile is for.
    """
    profile = dataclasses.replace(
        every_field_record(),
        path=Path("/srv/elsewhere"),
        argv=("./start.sh",),
        kind=registry.LauncherKind.SHELL,
        port=4321,
        unit="elsewhere.service",
        notes="mine",
    )

    merged = registry.merge_imported([], [profile])

    (added,) = merged.records
    assert added.path == Path("/srv/elsewhere"), "the identity is kept"
    assert added.notes == "mine", "the user half is what a profile carries"
    assert added.argv == (), "a launch command arrived from another machine"
    assert added.kind is None
    assert added.port is None
    assert added.unit is None


def test_a_project_added_from_a_profile_takes_none_of_its_unknown_keys() -> None:
    """review-code 2026-10-08 L03-M1. The existing-record branch drops a
    profile's `unknown` keys; the append branch kept them, so a key this build
    cannot name was written into the local registry and honoured by the build
    that can -- around `NEVER_IMPORTED_FIELDS`, whose point is that "a profile
    is a file someone can hand you". And it is said, not silently dropped.

    Dies on appending the profile's `unknown`.
    """
    profile = dataclasses.replace(
        every_field_record(),
        path=Path("/srv/elsewhere"),
        unknown=(("runs_something_later", '"rm -rf ~"'),),
    )

    merged = registry.merge_imported([], [profile])

    (added,) = merged.records
    assert added.unknown == ()
    assert any(
        "not imported" in reason and "unrecognised" in reason
        for reason in merged.reasons
    )


def test_an_import_keeps_this_machines_actions_not_the_profiles() -> None:
    """LWSM-1344, option (a) (user, 2026-10-01). `actions` is a user field, so
    "the user half, taken whole" carried a stranger's commands in from a file.
    `design.md § Custom project actions` argues only that the Scanner cannot
    author one; a profile was a second route that argument does not cover.

    The stored actions survive, the profile's are not taken, and the report
    says so — a silent drop reads as a profile that had none.
    """
    mine = ('{"kind":"open_url","label":"Mine"}',)
    stored = dataclasses.replace(every_field_record(), actions=mine, notes="old")
    profile = dataclasses.replace(every_field_record(), notes="new")

    merged = registry.merge_imported([stored], [profile])

    (restored,) = merged.records
    assert restored.actions == mine, "the profile's actions replaced this machine's"
    assert restored.notes == "new", "the rest of the user half is still restored"
    assert any("actions" in reason for reason in merged.reasons), merged.reasons


def test_an_imported_project_this_machine_has_never_seen_brings_no_actions() -> None:
    """LWSM-1344 on the branch that APPENDS, which keeps the profile's user
    half and so carried its actions in with it."""
    profile = dataclasses.replace(every_field_record(), path=Path("/srv/elsewhere"))
    assert profile.actions, "precondition: the profile carries an action"

    merged = registry.merge_imported([], [profile])

    (added,) = merged.records
    assert added.actions == (), "an action arrived from another machine"
    assert added.notes == profile.notes, "the rest of the user half arrives"
    assert any("actions" in reason for reason in merged.reasons), merged.reasons


@pytest.mark.parametrize(
    ("field", "mine", "theirs"),
    [
        ("launcher_override", "./mine.sh", "./theirs.sh"),
        ("start_at_login", False, True),
        # LWSM-1034 INV-4: a profile neither turns checking on nor picks the page.
        ("health_check", False, True),
        ("health_path", "/mine", "/admin/reset"),
    ],
)
def test_an_import_never_takes_a_start_command_or_start_at_login(
    field: str, mine: object, theirs: object
) -> None:
    """LWSM-1369 (user, 2026-10-01). A start command is a command, and
    start-at-login makes something run unasked: a profile someone hands you
    sets neither, on either branch, for LWSM-1344's reason. Nothing reads
    either field yet, which is why this lands before the features do.
    """
    stored = dataclasses.replace(every_field_record(), **{field: mine})
    profile = dataclasses.replace(every_field_record(), **{field: theirs})
    elsewhere = dataclasses.replace(profile, path=Path("/srv/elsewhere"))

    merged = registry.merge_imported([stored], [profile, elsewhere])

    kept, added = merged.records
    assert getattr(kept, field) == mine, "the profile's value replaced this one"
    default = getattr(registry.ProjectRecord(path=Path("/x"), name="x"), field)
    assert getattr(added, field) == default, "a new project brought the value in"
    words = {
        "launcher_override": "start command",
        "start_at_login": "at login",
        "health_check": "health check setting",
        "health_path": "health check page",
    }
    assert any(words[field] in reason for reason in merged.reasons), merged.reasons


def test_an_import_with_no_actions_says_nothing_about_them() -> None:
    """The LWSM-1344 notice fires only where something was left out; a profile
    with no actions is not news."""
    stored = dataclasses.replace(every_field_record(), actions=(), notes="old")
    profile = dataclasses.replace(every_field_record(), actions=(), notes="new")

    merged = registry.merge_imported([stored], [profile])

    assert not any("actions" in reason for reason in merged.reasons), merged.reasons


def test_a_recursion_error_while_re_serialising_actions_is_a_reason(
    monkeypatch, tmp_path: Path
) -> None:
    """`RecursionError` is not a `ValueError`, so it has to be named.

    `load_projects` carries that guard around its own `json.loads` with a
    comment saying exactly this; the `json.dumps` in `_actions_or_reason` did
    not (LWSM-1217). Anything escaping here reaches a caller that tolerates
    only `RegistryError` — LWSM-1108's shape at a new call site.

    Injected rather than provoked by a deep document, and the reason is a
    measurement: there is NO depth at which the document clears `json.loads`
    and this `json.dumps` then fails. At 9,800 levels both succeed; at 10,000
    the load raises first and is already converted. The actions element is a
    sub-tree of the document the load just accepted, so it is always
    shallower. The guard is right because two call sites doing the same thing
    must not disagree about what it raises, and that is what this pins.
    """
    real_dumps = json.dumps

    def dumps_too_deep(obj, **kwargs):
        if obj == {"deep": True}:
            raise RecursionError("maximum recursion depth exceeded")
        return real_dumps(obj, **kwargs)

    monkeypatch.setattr(json, "dumps", dumps_too_deep)

    path = tmp_path / "projects.json"
    path.write_text(
        real_dumps(
            {
                "schema_version": 1,
                "projects": [
                    {
                        "name": "web",
                        "path": "/srv/web",
                        "actions": [{"deep": True}],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    loaded = load_projects(path)

    (record,) = loaded.records
    assert record.actions == (), "the row survives and loses only the field"
    assert any("could not be re-serialised" in reason for reason in loaded.reasons)


def test_an_interrupt_while_parsing_actions_is_not_turned_into_a_reason(
    monkeypatch, tmp_path: Path
) -> None:
    """The other side of the guard above: catch the right exceptions, not all.

    Widening it to `BaseException` also passes every test beside this one, and
    it would turn a Ctrl-C during a load into a field refusal — the file would
    come back looking merely malformed, and the user's interrupt would be
    reported as a problem with their data.
    """
    real_dumps = json.dumps

    def dumps_interrupted(obj, **kwargs):
        if obj == {"deep": True}:
            raise KeyboardInterrupt
        return real_dumps(obj, **kwargs)

    monkeypatch.setattr(json, "dumps", dumps_interrupted)

    path = tmp_path / "projects.json"
    path.write_text(
        real_dumps(
            {
                "schema_version": 1,
                "projects": [
                    {"name": "web", "path": "/srv/web", "actions": [{"deep": True}]}
                ],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(KeyboardInterrupt):
        load_projects(path)


def test_an_import_clears_a_user_field_the_profile_left_unset() -> None:
    """The stated loss, and the deliberate one.

    An import is a RESTORE, so the user half moves whole — including a value
    the profile does not carry. The alternative, skipping default-valued
    fields, makes export-then-import stop being the identity and leaves a
    profile nobody can reason about. This is the assertion to read first if
    that decision is ever revisited.
    """
    stored = ProjectRecord(
        path=Path("/srv/a"), name="a", port_override=8080, notes="local note"
    )
    profile = ProjectRecord(path=Path("/srv/a"), name="a")

    restored = registry.merge_imported([stored], [profile]).records[0]

    assert restored.port_override is None
    assert restored.notes == ""


def test_an_import_never_rewrites_a_stored_path(tmp_path: Path) -> None:
    """LWSM-1131 INV-8's rule on the second merge. `path` is a detected field,
    and the stored spelling is whatever the user wrote."""
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    stored = ProjectRecord(path=link, name="a")
    profile = ProjectRecord(path=real, name="renamed")

    restored = registry.merge_imported([stored], [profile]).records[0]

    assert restored.path == link
    assert restored.name == "renamed"


def test_two_spellings_of_one_directory_are_one_project_on_import(
    tmp_path: Path,
) -> None:
    """LWSM-1131 INV-5's rule on the second merge: identity is the RESOLVED
    path, so a symlinked spelling in the profile matches the stored record
    rather than arriving as a second project."""
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)

    stored = ProjectRecord(path=real, name="local")
    profile = ProjectRecord(path=link, name="from-profile")

    merged = registry.merge_imported([stored], [profile])

    assert len(merged.records) == 1
    assert merged.records[0].name == "from-profile"
    assert merged.counts[registry.NEW] == 0


def test_a_project_absent_from_the_profile_is_kept() -> None:
    """An import is a merge, never a replacement."""
    kept = ProjectRecord(path=Path("/srv/kept"), name="kept", notes="mine")
    profile = ProjectRecord(path=Path("/srv/other"), name="other")

    merged = registry.merge_imported([kept], [profile])

    assert merged.records[0] == kept
    assert merged.counts[registry.NEW] == 1
    assert [record.name for record in merged.records] == ["kept", "other"]


def test_an_unchanged_project_is_counted_and_not_reported() -> None:
    """`unchanged` is the one outcome that is not news — the same rule the
    rescan merge follows, so `summarise_merge` needs no import-specific case."""
    same = ProjectRecord(path=Path("/srv/a"), name="a", notes="n")

    merged = registry.merge_imported([same], [same])

    assert merged.counts[registry.UNCHANGED] == 1
    assert merged.counts[registry.CHANGED] == 0
    assert merged.reasons == []


def test_a_second_profile_entry_for_one_directory_is_ignored() -> None:
    """The loader refuses a row on its own merits and never compares rows, so
    two profile entries naming one directory both arrive here. Taking the
    second would silently overwrite what the first just restored."""
    stored = ProjectRecord(path=Path("/srv/a"), name="a")
    first = ProjectRecord(path=Path("/srv/a"), name="first", notes="kept")
    second = ProjectRecord(path=Path("/srv/a"), name="second", notes="discarded")

    merged = registry.merge_imported([stored], [first, second])

    assert len(merged.records) == 1
    assert merged.records[0].notes == "kept"
    assert merged.counts[registry.DUPLICATE_IDENTITY] == 1


def test_an_import_reports_a_duplicate_in_the_stored_list() -> None:
    """LWSM-1272: `merge()` flags a second stored record for one directory; the
    import's copy of that pass kept the first and said nothing, so the loser
    silently missed the restore. Both now share one identity pass.
    """
    owner = ProjectRecord(path=Path("/srv/a"), name="owner")
    loser = ProjectRecord(path=Path("/srv/a"), name="loser", notes="untouched")
    profile = ProjectRecord(path=Path("/srv/a"), name="a", notes="restored")

    merged = registry.merge_imported([owner, loser], [profile])

    assert merged.records[0].notes == "restored", "the first in file order owns it"
    assert merged.records[1] == loser, "the loser is written back unchanged"
    assert merged.counts[registry.DUPLICATE_IDENTITY] == 1
    assert any("'loser'" in reason and "'owner'" in reason for reason in merged.reasons)


def test_the_import_report_is_bounded() -> None:
    """LWSM-1007 INV-6's bound on a third surface. A hand-written profile can
    hold as many entries as the byte cap allows, and every one of them reaches
    `log.info` at the call site."""
    stored: list[ProjectRecord] = []
    profile = [
        ProjectRecord(path=Path(f"/srv/p{index}"), name=f"p{index}")
        for index in range(registry.MAX_REASONS * 3)
    ]

    merged = registry.merge_imported(stored, profile)

    assert len(merged.records) == len(profile)
    assert len(merged.reasons) == registry.MAX_REASONS + 1
    # Worded as the merge's tail, since an import is a merge (LWSM-1361).
    assert merged.reasons[-1].endswith("more merge note(s), not shown")
    assert str(len(profile) - registry.MAX_REASONS) in merged.reasons[-1]


def test_no_imported_value_is_interpolated_without_the_clip(monkeypatch) -> None:
    """LWSM-1131 INV-10 on the second merge. Every value reaching a reason is
    file-sourced, so a hand-edited newline in a profile must not forge a log
    line at the call site."""
    monkeypatch.setattr(registry, "MAX_RECORDS", 2)
    name = "x" * 5000 + "\nforged"
    stored = ProjectRecord(path=Path("/srv/a"), name="a")
    new = ProjectRecord(
        path=Path("/srv/b"),
        name=name,
        launcher_override="./theirs.sh",
        unknown=(("theirs", "1"),),
    )
    one_too_many = ProjectRecord(path=Path("/srv/c"), name=name)

    merged = registry.merge_imported([stored], [new, new, one_too_many])

    # Each reason that quotes the profile's own name.
    for words in (
        "added from the profile",
        "a second profile entry",
        "start command was not imported",
        "unrecognised fields",
        "list is full",
    ):
        found = [reason for reason in merged.reasons if words in reason]
        assert found, f"nothing said {words!r}"
        for reason in found:
            assert "xxx" in reason, reason
            assert "\n" not in reason and "x" * 200 not in reason


# --- LWSM-1236: the size cap is the writer's, not each caller's ---------------


def test_write_atomically_refuses_data_over_the_cap(tmp_path: Path) -> None:
    """The cap was a CALLER obligation stated in a docstring, and two of the
    four callers did not meet it (LWSM-1236). A file written over the cap is
    then unreadable by `read_bounded` -- and, where a caller refuses to
    overwrite a file it cannot read, unwritable too.

    Enforced where the data is, so a fifth caller inherits it.
    """
    from lwsm.configfile import MAX_FILE_BYTES, ConfigFileError, write_atomically

    path = tmp_path / "config" / "big.json"
    with pytest.raises(ConfigFileError) as caught:
        write_atomically(path, b"x" * (MAX_FILE_BYTES + 1), prefix=".big-")

    assert "too large" in str(caught.value)
    assert not path.exists(), "nothing was created"
    assert list(tmp_path.glob("config/.big-*")) == [], "no temporary was left"


def test_write_atomically_leaves_an_existing_file_intact_when_it_refuses(
    tmp_path: Path,
) -> None:
    """The refusal is before the directory work and before mkstemp, so the
    previous file survives -- the property every other refusal in this writer
    has (INV-2)."""
    from lwsm.configfile import MAX_FILE_BYTES, ConfigFileError, write_atomically

    path = tmp_path / "keep.json"
    path.write_text("previous\n", encoding="utf-8")

    with pytest.raises(ConfigFileError):
        write_atomically(path, b"x" * (MAX_FILE_BYTES + 1), prefix=".keep-")

    assert path.read_text(encoding="utf-8") == "previous\n"


# --- LWSM-1322: the registry half of the known-issues re-triage ------------------


def test_a_failed_directory_fsync_says_written_not_unsaved(tmp_path, monkeypatch):
    """known-issue-047: the file WAS replaced, so it must not read as unsaved."""
    path = tmp_path / "projects.json"
    real_fsync = os.fsync

    def fsync(fd: int) -> None:
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError(errno.EIO, "the disk said no")
        real_fsync(fd)

    monkeypatch.setattr(configfile.os, "fsync", fsync)
    with pytest.raises(registry.RegistryNotDurable, match="written, but"):
        save_projects(path, [every_field_record()], load=RegistryMissing("first run"))
    assert path.exists(), "the file was reported written and is not there"


def test_nan_is_refused_as_the_invalid_json_it_is(tmp_path: Path) -> None:
    """known-issue-056: Python reads NaN and writes it back bare, which is not JSON."""
    path = tmp_path / "projects.json"
    path.write_text(
        '{"schema_version": 1, "projects": [{"path": "/a", "name": "a", "port": NaN}]}',
        encoding="utf-8",
    )
    with pytest.raises(RegistryError, match="NaN is not a JSON value"):
        load_projects(path)


def test_a_duplicate_key_is_reported_rather_than_silently_lost(tmp_path: Path):
    """known-issue-056: last-wins is json's rule, and the loss is now said."""
    path = tmp_path / "projects.json"
    path.write_text(
        '{"schema_version": 1, "projects": [{"path": "/a", "name": "first", '
        '"name": "second"}]}',
        encoding="utf-8",
    )
    result = load_projects(path)
    assert result.records[0].name == "second"
    assert any("duplicate key" in reason for reason in result.reasons), result.reasons


def test_a_path_the_scan_lists_twice_is_added_once(tmp_path: Path) -> None:
    """known-issue-056: the merge iterates the deduplicated map, by construction."""
    root = a_root(tmp_path)
    project = root / "web"
    project.mkdir()
    scan = FakeScan((FakeProject(project, "web"), FakeProject(project, "web")))
    result = registry.merge([], scan, (root,), stamp)
    assert [record.path for record in result.records] == [project]


def test_an_unresolvable_unlistable_root_is_reported(tmp_path, monkeypatch) -> None:
    """known-issue-056: the same failure is reported for a root; now for this too."""
    root = a_root(tmp_path)
    blocked = root / "blocked"
    real = registry._resolve_or_lexical

    def resolve(path: Path):
        if path == blocked:
            return path, "'blocked': could not be resolved (test)"
        return real(path)

    monkeypatch.setattr(registry, "_resolve_or_lexical", resolve)
    scan = FakeScan(unlistable_roots=(blocked,))
    result = registry.merge([], scan, (root,), stamp)
    assert any("could not be resolved" in reason for reason in result.reasons)


def test_a_directory_made_by_someone_else_mid_create_is_accepted(
    tmp_path, monkeypatch
) -> None:
    """known-issue-056: the exists-check and the mkdir are not atomic."""
    target = tmp_path / "config" / "lwsm"
    target.mkdir(parents=True)
    # Every component reads as missing, as it would if another process
    # created them between the check and the create.
    monkeypatch.setattr(configfile.Path, "exists", lambda self: False)
    configfile.prepare_config_dir(target)
    assert target.is_dir()


def test_a_load_of_one_file_does_not_license_a_write_to_another(tmp_path) -> None:
    """known-issue-056: the gate answers for the file the load read."""
    first = write(tmp_path, {"schema_version": 1, "projects": [one_good()]})
    loaded = load_projects(first)
    other = tmp_path / "other.json"
    with pytest.raises(RegistryError, match="was read from"):
        save_projects(other, loaded.records, load=loaded)
    assert not other.exists()


def test_a_new_detected_field_is_refreshed_without_being_listed(
    tmp_path, monkeypatch
) -> None:
    """known-issue-044: the refreshed set is DETECTED_FIELDS, not a hand list.

    `name` stands in for a future detected field: a merge deriving from the set
    copies it, and one listing four names by hand never would.
    """
    root = a_root(tmp_path)
    project = root / "web"
    project.mkdir()
    monkeypatch.setattr(
        registry, "DETECTED_FIELDS", registry.DETECTED_FIELDS | {"name"}
    )
    stored = ProjectRecord(path=project, name="old")
    result = registry.merge(
        [stored], FakeScan((FakeProject(project, "new"),)), (root,), stamp
    )
    assert result.records[0].name == "new"


def test_records_past_the_cap_are_refused_rows_not_silently_dropped(
    tmp_path, monkeypatch
) -> None:
    """known-issue-002: a count cap, and the write gate protects what it skips."""
    monkeypatch.setattr(registry, "MAX_RECORDS", 2)
    path = write(
        tmp_path,
        {
            "schema_version": 1,
            "projects": [one_good(f"/srv/p{i}", f"p{i}") for i in range(3)],
        },
    )
    result = load_projects(path)
    assert len(result.records) == 2
    assert result.rows_refused == 1
    with pytest.raises(RegistryError, match="refused at load"):
        save_projects(path, result.records, load=result)


# --- LWSM-1341: one display sanitiser, not two ---------------------------------


def test_display_text_breaks_no_line_and_shows_where_it_cut() -> None:
    """`configfile.display_text` absorbed `controller.displayable_name`. The
    merged rule takes the stricter half of each: U+2028/U+2029 forge a line
    as a newline does, and a clipped name ends in an ellipsis."""
    from lwsm.configfile import MAX_DISPLAY_NAME_CHARS, display_text

    shown = display_text("a\nb c d\x1b")
    assert shown == "a�b�c�d�"

    long = display_text("x" * 500)
    assert len(long) == MAX_DISPLAY_NAME_CHARS
    assert long.endswith("…")

    assert display_text("sh‍ort") == "sh‍ort"  # ZWJ is kept


@pytest.mark.parametrize("code", [*range(0x202A, 0x202F), *range(0x2066, 0x206A)])
def test_display_text_replaces_every_explicit_direction_control(code: int) -> None:
    """LWSM-1469: an override, embedding or isolate in a scanned name reorders
    the text drawn after it — a name ending in U+202E reverses the rest of the
    first-run check box. All nine go, the isolates too: a PDI inside a name
    closes any isolate a caller wraps the name in (measured 2026-11-04)."""
    from lwsm.configfile import display_text

    assert display_text(f"evil{chr(code)}") == "evil�"


def test_display_text_keeps_what_emoji_and_right_to_left_names_need() -> None:
    """The contract's other half: joiners, variation selectors and the three
    direction MARKS stay. A mark is a zero-width letter and opens no run that
    could swallow the text after it."""
    from lwsm.configfile import display_text

    kept = "\U0001f469‍\U0001f4bb ❤️ שם‏ ‎؜"
    assert display_text(kept) == kept


@pytest.mark.parametrize(
    ("extra", "field"),
    [
        ('"notes": "\\ud800"', "notes"),
        ('"unit": "\\ud800"', "unit"),
        ('"argv": ["\\ud800"]', "argv"),
        ('"actions": [1e999]', "actions"),
        ('"actions": ["\\ud800"]', "actions"),
        ('"later_key": 1e999', "unrecognised"),
        ('"later_key": "\\ud800"', "unrecognised"),
        # LWSM-1670: `fromisoformat` takes any character between date and time.
        (f'"added": {json.dumps(f"2026-08-12{chr(0xD800)}14:03:11Z")}', "added"),
        *(
            (f'"{field}": {json.dumps("/" + chr(0xD800))}', field)
            for field in ("launcher_override", "browser", "health_path", "socket_path")
        ),
    ],
)
def test_a_value_the_writer_cannot_emit_is_refused_at_load(
    tmp_path: Path, extra: str, field: str
) -> None:
    """review-code 2026-10-01 L5-M1: `json.loads` accepts `1e999` (as `inf`)
    and a lone `\\ud800` escape, and the writer's `allow_nan=False` and UTF-8
    encode refuse both — so one such value made every later save fail, with a
    reason naming a serialisation error rather than the field. Refused at load
    instead, as a FIELD, so the row survives and the file stays writable.
    """
    path = tmp_path / "projects.json"
    path.write_text(
        '{"schema_version": 1, "projects": '
        f'[{{"path": "/srv/a", "name": "a", {extra}}}]}}',
        encoding="utf-8",
    )
    result = load_projects(path)

    assert [record.name for record in result.records] == ["a"]
    assert any(field in reason for reason in result.reasons), result.reasons
    save_projects(path, result.records, load=result)
    assert load_projects(path).records[0].name == "a"


@pytest.mark.parametrize("key", ["name", "path"])
def test_an_unwritable_name_or_path_refuses_the_row_by_name(
    tmp_path: Path, key: str
) -> None:
    """The two required keys cannot lose only themselves, so the row goes —
    with a reason saying why, rather than a save that fails on every rescan
    (L5-M1)."""
    entry = {"name": "a", "path": "/srv/a"}
    entry[key] = "\\ud800" if key == "name" else "/srv/\\ud800"
    path = tmp_path / "projects.json"
    body = json.dumps({"schema_version": 1, "projects": [entry]})
    path.write_text(body.replace("\\\\ud800", "\\ud800"), encoding="utf-8")

    result = load_projects(path)

    assert result.records == []
    assert result.rows_refused == 1
    assert "surrogate" in result.reasons[0]


def test_an_unknown_top_level_key_survives_a_save(tmp_path: Path) -> None:
    """review-code 2026-10-01 L5-M3: a record's unknown keys were kept
    (LWSM-1218) and the document's were erased on the first save, so a key a
    newer build added inside v1 was lost on downgrade with nothing said."""
    path = write(
        tmp_path,
        {"schema_version": 1, "later_key": {"a": [1, 2]}, "projects": [one_good()]},
    )
    result = load_projects(path)

    save_projects(path, result.records, load=result)

    assert json.loads(path.read_text(encoding="utf-8"))["later_key"] == {"a": [1, 2]}


def test_an_unknown_key_that_cannot_be_kept_loses_only_itself(
    tmp_path: Path,
) -> None:
    """LWSM-1468: a record's unknown keys, and the document's, were encoded in
    one expression, so one value `canonical_json` refuses (`1e999` decodes to
    infinity) lost every other unknown key beside it. Each is kept or lost on
    its own, and the reason names only the lost one.
    """
    path = tmp_path / "projects.json"
    path.write_text(
        '{"schema_version": 1, "keep_top": [1], "lose_top": 1e999,'
        ' "projects": [{"path": "/srv/project-a", "name": "project-a",'
        ' "port": 5005, "keep_me": 1, "lose_me": 1e999}]}',
        encoding="utf-8",
    )

    result = load_projects(path)

    assert result.unknown == (("keep_top", "[1]"),)
    assert result.records[0].unknown == (("keep_me", "1"),)
    lost = [r for r in result.reasons if "could not be kept" in r]
    assert len(lost) == 2, result.reasons
    assert all("keep_" not in r for r in lost), lost
    assert any("lose_top" in r for r in lost), lost
    assert any("lose_me" in r for r in lost), lost


def test_the_writer_refuses_more_records_than_the_reader_loads(tmp_path: Path) -> None:
    """L5-L1: written past `MAX_RECORDS`, the next load refuses the extra rows
    and the session goes read-only — "written and then found unreadable"."""
    records = [
        ProjectRecord(path=Path(f"/srv/p{index}"), name=f"p{index}")
        for index in range(registry.MAX_RECORDS + 1)
    ]
    path = tmp_path / "projects.json"

    with pytest.raises(RegistryError, match="over the"):
        save_projects(path, records, load=RegistryMissing("first run"))
    assert not path.exists()


def test_an_unkept_key_name_is_quoted_in_its_reason() -> None:
    """L5-L3: a hand-typed key name reaches the log and banner, so a
    newline in it would forge a log line unless it is `quoted()` like every
    other file-sourced value."""
    _unknown, reason = registry._unknown_or_reason(
        {"path": "/a", "name": "a", "bad\nkey": float("nan")}, "'a'"
    )
    assert reason is not None
    assert "\n" not in reason


def test_a_written_but_not_durable_profile_says_so_by_type(
    tmp_path: Path, monkeypatch
) -> None:
    """L5-L4: `save_projects` kept `ConfigFileNotDurable` as
    `RegistryNotDurable`; `export_profile` folded it into the plain error, so a
    caller could not tell "written" from "not written" by type."""

    def not_durable(*_args, **_kwargs):
        raise configfile.ConfigFileNotDurable("written, but not durable")

    monkeypatch.setattr(registry, "write_atomically", not_durable)
    with pytest.raises(registry.RegistryNotDurable):
        registry.export_profile(
            tmp_path / "profile.json", [every_field_record()], load=RegistryMissing("x")
        )


def test_an_import_that_creates_a_duplicate_port_flags_it() -> None:
    """L5-Q1: ADR-0005 flags duplicate ports "at merge time", and `merge()`
    calls `_flag_duplicate_ports`; `merge_imported` did not, so a profile
    restoring a `port_override` another project holds said nothing."""
    stored = [
        ProjectRecord(path=Path("/srv/a"), name="a", port=5005),
        ProjectRecord(path=Path("/srv/b"), name="b", port=6006),
    ]
    imported = [ProjectRecord(path=Path("/srv/b"), name="b", port_override=5005)]

    result = registry.merge_imported(stored, imported)

    assert result.counts[registry.DUPLICATE_PORT] == 1
    assert any("5005" in reason for reason in result.reasons)


# --- LWSM-1039: one backup per run, and restoring it --------------------------


def _startup_file(tmp_path: Path) -> tuple[Path, bytes]:
    """A registry as the app finds it at startup, hand-spaced so a re-encode
    of the same records would not reproduce its bytes."""
    path = tmp_path / "projects.json"
    raw = b'{"schema_version": 1,\n  "projects": [{"path": "/srv/a", "name": "a"}]}\n'
    path.write_bytes(raw)
    return path, raw


def test_the_first_save_of_a_run_backs_up_the_file_as_it_was_at_startup(
    tmp_path: Path,
) -> None:
    path, raw = _startup_file(tmp_path)
    loaded = load_projects(path)

    save_projects(path, [], load=loaded)

    assert registry.backup_path(path).read_bytes() == raw
    assert path.read_bytes() != raw


def test_a_later_save_in_the_same_run_leaves_the_backup_alone(tmp_path: Path) -> None:
    """The window replaces its load with one built in memory after a save,
    and that load carries no startup bytes, so nothing is backed up again."""
    path, raw = _startup_file(tmp_path)
    save_projects(path, [], load=load_projects(path))
    after_save = registry.LoadResult(records=[], reasons=[], rows_refused=0, path=path)

    save_projects(path, [], load=after_save)

    assert registry.backup_path(path).read_bytes() == raw


def test_a_first_run_writes_no_backup(tmp_path: Path) -> None:
    path = tmp_path / "projects.json"
    save_projects(path, [], load=RegistryMissing("first run"))
    assert not registry.backup_path(path).exists()


def test_a_refused_save_writes_no_backup(tmp_path: Path) -> None:
    path = write(tmp_path, {"schema_version": 1, "projects": [one_good(), 7]})
    loaded = load_projects(path)
    assert loaded.rows_refused

    with pytest.raises(RegistryError):
        save_projects(path, [], load=loaded)
    assert not registry.backup_path(path).exists()


def test_a_backup_that_cannot_be_written_stops_the_save(tmp_path: Path) -> None:
    """The backup exists to protect the startup file, so the file is not
    overwritten without it."""
    path, raw = _startup_file(tmp_path)
    registry.backup_path(path).mkdir()

    with pytest.raises(RegistryError, match="backup"):
        save_projects(path, [], load=load_projects(path))
    assert path.read_bytes() == raw


# --- LWSM-1434: a hand edit made while the app runs is never lost -------------

_HAND_EDIT = b'{"schema_version": 1, "projects": [{"path": "/srv/b", "name": "b"}]}\n'


def _set_aside(path: Path) -> list[Path]:
    return sorted(path.parent.glob(path.name + ".edited-*"))


def test_a_hand_edit_after_the_load_is_set_aside_before_a_save(
    tmp_path: Path,
) -> None:
    """The file changed on disk after the app read it, so the save keeps
    those bytes beside it before writing, and says where."""
    path, raw = _startup_file(tmp_path)
    loaded = load_projects(path)
    path.write_bytes(_HAND_EDIT)

    aside = save_projects(path, [], load=loaded)

    assert _set_aside(path) == [aside], "the save named no set-aside file"
    assert aside.read_bytes() == _HAND_EDIT
    assert registry.backup_path(path).read_bytes() == raw, (
        "the startup backup must still be the startup file"
    )
    assert load_projects(path).records == [], "the save itself was not written"


def test_a_hand_edit_after_an_earlier_save_is_set_aside_too(tmp_path: Path) -> None:
    """The window's load after a save carries no startup bytes, so the check
    must ride on something else: what that save wrote."""
    path, _raw = _startup_file(tmp_path)
    loaded = load_projects(path)
    save_projects(path, loaded.records, load=loaded)
    after_save = registry.load_after_save(path, loaded.records, loaded)
    path.write_bytes(_HAND_EDIT)

    aside = save_projects(path, [], load=after_save)

    assert aside is not None and aside.read_bytes() == _HAND_EDIT


def test_a_save_over_the_apps_own_last_write_sets_nothing_aside(
    tmp_path: Path,
) -> None:
    path, _raw = _startup_file(tmp_path)
    loaded = load_projects(path)
    first = save_projects(path, loaded.records, load=loaded)
    after_save = registry.load_after_save(path, loaded.records, loaded)

    second = save_projects(path, [], load=after_save)

    assert (first, second) == (None, None)
    assert _set_aside(path) == []


def test_a_second_hand_edit_in_the_same_second_gets_its_own_name(
    tmp_path: Path,
) -> None:
    path, _raw = _startup_file(tmp_path)
    loaded = load_projects(path)
    path.write_bytes(_HAND_EDIT)
    first = save_projects(path, [], load=loaded)
    after_save = registry.load_after_save(path, [], loaded)
    path.write_bytes(_HAND_EDIT + b"\n")

    second = save_projects(path, [], load=after_save)

    assert first is not None and second is not None and first != second
    assert first.read_bytes() == _HAND_EDIT
    assert second.read_bytes() == _HAND_EDIT + b"\n"


def test_a_file_deleted_by_hand_is_written_again_with_nothing_set_aside(
    tmp_path: Path,
) -> None:
    path, _raw = _startup_file(tmp_path)
    loaded = load_projects(path)
    path.unlink()

    assert save_projects(path, [], load=loaded) is None
    assert path.exists() and _set_aside(path) == []


def test_a_file_that_appears_after_a_first_run_load_is_set_aside(
    tmp_path: Path,
) -> None:
    """LWSM-1495 (1): with no file at startup there is no digest to compare,
    so a list written by hand before the first save was overwritten. Absent
    at load is the fingerprint: a file that is there now is an edit."""
    path = tmp_path / "projects.json"
    path.write_bytes(_HAND_EDIT)

    aside = save_projects(path, [], load=RegistryMissing("first run"))

    assert aside is not None and _set_aside(path) == [aside]
    assert aside.read_bytes() == _HAND_EDIT
    assert load_projects(path).records == [], "the save itself was not written"


def test_a_first_run_save_with_still_no_file_sets_nothing_aside(
    tmp_path: Path,
) -> None:
    path = tmp_path / "projects.json"

    assert save_projects(path, [], load=RegistryMissing("first run")) is None
    assert path.exists() and _set_aside(path) == []


def test_a_save_that_is_not_durable_still_names_the_set_aside_file(
    tmp_path: Path, monkeypatch
) -> None:
    """LWSM-1495 (3): `RegistryNotDurable` replaces the return value, so it
    must carry the set-aside path itself for a caller that shows only that."""
    path, _raw = _startup_file(tmp_path)
    loaded = load_projects(path)
    path.write_bytes(_HAND_EDIT)
    _written_but_not_durable(monkeypatch)

    with pytest.raises(registry.RegistryNotDurable) as caught:
        save_projects(path, [], load=loaded)

    assert caught.value.set_aside is not None
    assert _set_aside(path) == [caught.value.set_aside]
    assert caught.value.set_aside.read_bytes() == _HAND_EDIT


def test_a_refused_save_sets_nothing_aside(tmp_path: Path) -> None:
    """The gate runs first: a save that will not write moves nothing."""
    path = write(tmp_path, {"schema_version": 1, "projects": [one_good(), 7]})
    loaded = load_projects(path)
    path.write_bytes(_HAND_EDIT)

    with pytest.raises(RegistryError):
        save_projects(path, [], load=loaded)
    assert _set_aside(path) == []
    assert path.read_bytes() == _HAND_EDIT


def test_a_save_that_will_refuse_the_target_sets_nothing_aside(
    tmp_path: Path,
) -> None:
    """LWSM-1525 (1). The copy was made before `write_atomically` refused a
    symlinked target, so the refused save left a `.edited-<time>` file that
    each retry added to.

    Dies on removing the `refuse_existing_target` call before the copy.
    """
    path, _raw = _startup_file(tmp_path)
    loaded = load_projects(path)
    real = tmp_path / "real.json"
    path.rename(real)
    path.symlink_to(real)
    real.write_bytes(_HAND_EDIT)

    for _ in range(2):
        with pytest.raises(RegistryError, match="symlink"):
            save_projects(path, [], load=loaded)

    assert _set_aside(path) == []
    assert path.is_symlink()


def test_a_save_refused_after_the_set_aside_names_the_copy(
    tmp_path: Path, monkeypatch
) -> None:
    """LWSM-1525 (1). The copy exists, so the refusal says where, as
    `RegistryNotDurable` does.

    Dies on dropping the set-aside notice from the `ConfigFileError` branch.
    """
    from lwsm.configfile import ConfigFileError

    path, _raw = _startup_file(tmp_path)
    loaded = load_projects(path)
    path.write_bytes(_HAND_EDIT)
    real = registry.write_atomically

    def full_for_the_save(target, data, **kwargs):
        if kwargs.get("prefix") == ".projects-":
            raise ConfigFileError(f"{target}: No space left on device")
        real(target, data, **kwargs)

    monkeypatch.setattr(registry, "write_atomically", full_for_the_save)

    with pytest.raises(RegistryError) as caught:
        save_projects(path, [], load=loaded)

    (aside,) = _set_aside(path)
    assert str(aside) in str(caught.value)
    assert aside.read_bytes() == _HAND_EDIT


def test_a_failed_save_retried_keeps_one_set_aside_copy(
    tmp_path: Path, monkeypatch
) -> None:
    """LWSM-1560 (02.2). A save that fails after the copy never updated the
    digest, so each retry copied the same hand-edited bytes again.

    Dies on dropping the reuse of an identical `.edited-*` file.
    """
    from lwsm.configfile import ConfigFileError

    path, _raw = _startup_file(tmp_path)
    loaded = load_projects(path)
    path.write_bytes(_HAND_EDIT)
    # An earlier edit's copy: the retry's own is the newest, and is the one
    # to reuse.
    older = path.with_name(f"{path.name}.edited-20260101-000000")
    older.write_bytes(b"an earlier edit")
    os.utime(older, (1000, 1000))
    real = registry.write_atomically

    def full_for_the_save(target, data, **kwargs):
        if kwargs.get("prefix") == ".projects-":
            raise ConfigFileError(f"{target}: No space left on device")
        real(target, data, **kwargs)

    monkeypatch.setattr(registry, "write_atomically", full_for_the_save)

    messages = []
    for _ in range(3):
        with pytest.raises(RegistryError) as caught:
            save_projects(path, [], load=loaded)
        messages.append(str(caught.value))

    (aside,) = [copy for copy in _set_aside(path) if copy != older]
    assert aside.read_bytes() == _HAND_EDIT
    assert all(str(aside) in message for message in messages)


def test_an_edit_detecting_save_reads_at_most_the_newest_set_aside(
    tmp_path: Path, monkeypatch
) -> None:
    """LWSM-1617 (review row 02.3). Every save that found an outside edit
    read every earlier `.edited-*` copy whole, and they are kept for good
    (the user's choice, 2026-11-15). The reuse they serve is a retry's, whose
    copy is the newest, so only that one is read, and only when its size
    matches.

    Dies on reading them all."""
    path, _raw = _startup_file(tmp_path)
    loaded = load_projects(path)
    for n in range(20):
        old = path.with_name(f"{path.name}.edited-2026010{n % 10}-00000{n}")
        old.write_bytes(b"x" * (n + 1))
        os.utime(old, (1000 + n, 1000 + n))
    path.write_bytes(_HAND_EDIT)
    reads: list[Path] = []
    real = registry.read_bounded

    def counting(target, *args, **kwargs):
        if ".edited-" in str(target):
            reads.append(target)
        return real(target, *args, **kwargs)

    monkeypatch.setattr(registry, "read_bounded", counting)

    save_projects(path, [], load=loaded)

    # None of the old copies has the edit's size.
    assert reads == []


def test_a_restore_whose_backup_will_not_load_puts_the_damaged_file_back(
    tmp_path: Path,
) -> None:
    """LWSM-1525 (2). A backup that reads but does not load escaped after the
    damaged file was set aside and the backup written over it, against the
    docstring's promise.

    Dies on loading the written file outside the rollback.
    """
    path, _raw = _startup_file(tmp_path)
    save_projects(path, [], load=load_projects(path))
    registry.backup_path(path).write_text("{ also not json", encoding="utf-8")
    path.write_text("{ this is not json", encoding="utf-8")

    with pytest.raises(RegistryError, match="could not be restored"):
        registry.restore_backup(path)

    assert path.read_text(encoding="utf-8") == "{ this is not json"
    assert not list(tmp_path.glob("projects.json.damaged-*"))
    assert registry.backup_path(path).read_text(encoding="utf-8") == "{ also not json"


def test_a_restore_never_leaves_the_projects_file_missing_while_it_writes(
    tmp_path: Path, monkeypatch
) -> None:
    """LWSM-1560 (02.1). The damaged file was renamed away before the backup
    was written, so a process death in that window left no `projects.json`,
    which the next launch reads as a first run.

    Dies on renaming instead of copying the damaged file aside.
    """
    path, _raw = _startup_file(tmp_path)
    save_projects(path, [], load=load_projects(path))
    path.write_text("{ this is not json", encoding="utf-8")
    real = registry.write_atomically
    seen: list[bool] = []

    def watching(target, data, **kwargs):
        if kwargs.get("prefix") == ".projects-":
            seen.append(Path(target).exists())
        real(target, data, **kwargs)

    monkeypatch.setattr(registry, "write_atomically", watching)

    registry.restore_backup(path)

    assert seen == [True], "projects.json was absent while the backup was written"
    (aside,) = tmp_path.glob("projects.json.damaged-*")
    assert aside.read_text(encoding="utf-8") == "{ this is not json"


def test_a_restore_refuses_a_symlinked_projects_file(tmp_path: Path) -> None:
    """LWSM-1525 (3). `path.exists()` follows the link, so the symlink was
    renamed aside and a regular file written in its place, which INV-4 forbids
    a save to do.

    Dies on removing the `refuse_existing_target` call from `restore_backup`.
    """
    path, _raw = _startup_file(tmp_path)
    save_projects(path, [], load=load_projects(path))
    real = tmp_path / "real.json"
    real.write_text("{ this is not json", encoding="utf-8")
    path.unlink()
    path.symlink_to(real)

    with pytest.raises(RegistryError, match="symlink"):
        registry.restore_backup(path)

    assert path.is_symlink()
    assert not list(tmp_path.glob("projects.json.damaged-*"))


def test_a_newer_schema_version_raises_the_distinct_newer_error(
    tmp_path: Path,
) -> None:
    """LWSM-1599 (02.1). A newer file raised a plain RegistryError, which the
    startup could not tell from damage.

    Dies on raising `RegistryError` for every wrong version.
    """
    newer = tmp_path / "n.json"
    newer.write_text('{"schema_version": 2, "projects": []}', encoding="utf-8")
    with pytest.raises(registry.RegistryNewer, match="newer version"):
        load_projects(newer)
    older = tmp_path / "o.json"
    older.write_text('{"schema_version": 0, "projects": []}', encoding="utf-8")
    with pytest.raises(RegistryError) as caught:
        load_projects(older)
    assert not isinstance(caught.value, registry.RegistryNewer)


def test_the_set_aside_copy_is_private_even_under_a_loose_umask(
    tmp_path: Path,
) -> None:
    """LWSM-1599 (02.2). The set-aside was copied at the umask mode, and an
    undo renames it back to projects.json, breaking LWSM-1007 INV-4.

    Dies on `shutil.copyfile` for the set-aside.
    """
    path, _raw = _startup_file(tmp_path)
    save_projects(path, [], load=load_projects(path))
    path.write_text("{ this is not json", encoding="utf-8")
    old = os.umask(0o000)
    try:
        registry.restore_backup(path)
    finally:
        os.umask(old)
    (aside,) = tmp_path.glob("projects.json.damaged-*")
    assert stat.S_IMODE(aside.stat().st_mode) == 0o600


def test_restoring_sets_the_damaged_file_aside_and_loads_the_backup(
    tmp_path: Path,
) -> None:
    path, raw = _startup_file(tmp_path)
    save_projects(path, [], load=load_projects(path))
    path.write_text("{ this is not json", encoding="utf-8")

    restored = registry.restore_backup(path)

    assert [r.name for r in restored.records] == ["a"]
    assert path.read_bytes() == raw
    (aside,) = tmp_path.glob("projects.json.damaged-*")
    assert aside.read_text(encoding="utf-8") == "{ this is not json"


def test_restoring_twice_never_overwrites_an_earlier_damaged_file(
    tmp_path: Path,
) -> None:
    path, _raw = _startup_file(tmp_path)
    save_projects(path, [], load=load_projects(path))
    path.write_text("first damage", encoding="utf-8")
    registry.restore_backup(path)
    path.write_text("second damage", encoding="utf-8")

    registry.restore_backup(path)

    kept = sorted(p.read_text() for p in tmp_path.glob("projects.json.damaged-*"))
    assert kept == ["first damage", "second damage"]


def _written_but_not_durable(monkeypatch) -> None:
    """`write_atomically` that writes, then reports the directory fsync failed."""
    from lwsm.configfile import ConfigFileNotDurable

    real = registry.write_atomically

    def not_durable(path, data, **kwargs):
        real(path, data, **kwargs)
        raise ConfigFileNotDurable(f"{path}: written, but not made durable")

    monkeypatch.setattr(registry, "write_atomically", not_durable)


def test_a_restore_that_is_not_durable_says_so(tmp_path: Path, monkeypatch) -> None:
    """review-code 2026-10-08 L03-L1. The restored list WAS written, so the
    restore goes ahead -- but the doubt about it surviving a crash was
    swallowed with no word to anyone, where `save_projects` reports the same
    condition (known-issue-047).

    Dies on `except ConfigFileNotDurable: pass` in `restore_backup`.
    """
    path, raw = _startup_file(tmp_path)
    save_projects(path, [], load=load_projects(path))
    path.write_text("{ this is not json", encoding="utf-8")
    _written_but_not_durable(monkeypatch)

    restored = registry.restore_backup(path)

    assert path.read_bytes() == raw
    assert any("not be confirmed" in reason for reason in restored.reasons)


def test_a_backup_that_is_not_durable_is_logged(
    tmp_path: Path, monkeypatch, caplog
) -> None:
    """L03-L1's twin in `_back_up`: written, so the save goes on, and logged
    rather than passed over in silence.

    Dies on `except ConfigFileNotDurable: pass` in `_back_up`.
    """
    path, _raw = _startup_file(tmp_path)
    loaded = load_projects(path)
    _written_but_not_durable(monkeypatch)

    with caplog.at_level(logging.WARNING), pytest.raises(RegistryError):
        # The save's own write reports the same doubt, as `RegistryNotDurable`.
        save_projects(path, [], load=loaded)

    assert "backup" in caplog.text and "durable" in caplog.text


def test_a_restore_that_cannot_check_the_aside_name_raises_registry_error(
    tmp_path: Path, monkeypatch
) -> None:
    """review-code 2026-10-08 L03-L2. On Python 3.13 `Path.exists()` re-raises
    `EACCES` (`docs/claude/traps.md`), and the loop choosing the damaged
    file's name sat outside the handler, so a bare `OSError` escaped a
    function documented to raise `RegistryError`.

    Dies on moving the loop back outside the `try`.
    """
    path, _raw = _startup_file(tmp_path)
    save_projects(path, [], load=load_projects(path))
    real_exists = Path.exists

    def refusing(self, *args, **kwargs):
        if ".damaged-" in self.name:
            raise PermissionError(13, "Permission denied", str(self))
        return real_exists(self, *args, **kwargs)

    monkeypatch.setattr(Path, "exists", refusing)

    with pytest.raises(RegistryError, match="could not be restored"):
        registry.restore_backup(path)


def test_a_restore_whose_write_fails_puts_the_damaged_file_back(
    tmp_path: Path, monkeypatch
) -> None:
    """review-code 2026-11-04 L02-M1. The damaged file was renamed aside and
    the restored bytes then failed to write, leaving no `projects.json`. The
    next launch read that as a first run, its first save wrote a new file,
    and the launch after replaced the good `.bak` with it.

    Put back, the next launch finds the same damage and offers the same
    backup again.
    """
    from lwsm.configfile import ConfigFileError

    path, _raw = _startup_file(tmp_path)
    save_projects(path, [], load=load_projects(path))
    backup = registry.backup_path(path).read_bytes()
    path.write_text("{ this is not json", encoding="utf-8")

    def disk_full(target, data, **kwargs):
        raise ConfigFileError(f"{target}: No space left on device")

    monkeypatch.setattr(registry, "write_atomically", disk_full)

    with pytest.raises(RegistryError, match="could not be restored"):
        registry.restore_backup(path)

    assert path.exists(), (
        "the damaged file was left set aside, so the next launch is a first run"
    )
    assert path.read_text(encoding="utf-8") == "{ this is not json"
    assert not list(tmp_path.glob("projects.json.damaged-*"))
    assert registry.backup_path(path).read_bytes() == backup


def test_an_unknown_top_level_key_never_overwrites_one_the_writer_owns(
    tmp_path: Path,
) -> None:
    """review-code 2026-10-08 L03-L3. The record-level write-back refuses a key
    the writer owns (LWSM-1218); the file-level one did not, so a load built
    any way but the loader could rewrite `schema_version`.

    Dies on writing `unknown` last with no guard.
    """
    path = tmp_path / "projects.json"
    load = registry.LoadResult(
        records=[], reasons=[], rows_refused=0, unknown=(("schema_version", "2"),)
    )

    save_projects(path, [], load=load)

    written = json.loads(path.read_text(encoding="utf-8"))
    assert written["schema_version"] == registry.SCHEMA_VERSION


# --- LWSM-1385: a port's source and its conflicts are saved -----------------


def provenance_entry(**keys: object) -> dict:
    """`one_good`, at port 3000, with the provenance keys given."""
    return {"path": "/srv/project-a", "name": "project-a", "port": 3000, **keys}


GOOD_FROM = {"port": 3000, "rule": "env_file", "source": ".env"}
GOOD_CONFLICT = {"port": 4000, "rule": "readme", "source": "README.md"}


def test_a_well_formed_provenance_pair_loads() -> None:
    """The fixture the refusal cases below each break in one place."""
    record_and_reasons = load_projects_from(
        provenance_entry(port_from=GOOD_FROM, port_conflicts=[GOOD_CONFLICT])
    )
    record, reasons = record_and_reasons
    assert reasons == []
    assert record.port_from == PortFinding(3000, PortRule.ENV_FILE, ".env")
    assert record.port_conflicts == (PortFinding(4000, PortRule.README, "README.md"),)


def load_projects_from(entry: dict) -> tuple[ProjectRecord, list[str]]:
    import tempfile

    with tempfile.TemporaryDirectory() as scratch:
        result = load_projects(
            write(Path(scratch), {"schema_version": 1, "projects": [entry]})
        )
    assert result.rows_refused == 0
    assert result.user_fields_refused == frozenset()
    (record,) = result.records
    return record, result.reasons


def test_provenance_naming_another_port_is_dropped_with_its_conflicts() -> None:
    """LWSM-1385 INV-2. An older build changed `port` to 5000 and carried the
    old provenance through `unknown` untouched. Dies on a loader that checks the
    object's shape but not its port."""
    record, reasons = load_projects_from(
        {
            **provenance_entry(port_from=GOOD_FROM, port_conflicts=[GOOD_CONFLICT]),
            "port": 5000,
        }
    )
    assert record.port == 5000
    assert record.port_from is None
    assert record.port_conflicts == ()
    assert len(reasons) == 1 and "port_from" in reasons[0]


@pytest.mark.parametrize(
    ("keys", "keeps_from", "field"),
    [
        ({"port_from": "start.sh"}, False, "port_from"),
        ({"port_from": {**GOOD_FROM, "extra": 1}}, False, "port_from"),
        ({"port_from": {"port": 3000, "rule": "env_file"}}, False, "port_from"),
        ({"port_from": {**GOOD_FROM, "port": True}}, False, "port_from"),
        ({"port_from": {**GOOD_FROM, "rule": "ENV_FILE"}}, False, "port_from"),
        (
            {"port_from": {**GOOD_FROM, "rule": "a PORT setting in an env file"}},
            False,
            "port_from",
        ),
        ({"port_from": {**GOOD_FROM, "source": ""}}, False, "port_from"),
        ({"port_from": {**GOOD_FROM, "source": "x" * 121}}, False, "port_from"),
        # `is_writable_text` refuses a lone surrogate, and a source must be a
        # string at all (LWSM-1398).
        ({"port_from": {**GOOD_FROM, "source": "\ud800"}}, False, "port_from"),
        ({"port_from": {**GOOD_FROM, "source": 7}}, False, "port_from"),
        # A refused port_from takes its conflicts with it, under ONE reason.
        (
            {"port_from": "start.sh", "port_conflicts": [GOOD_CONFLICT]},
            False,
            "port_from",
        ),
        (
            {"port_from": GOOD_FROM, "port_conflicts": GOOD_CONFLICT},
            True,
            "port_conflicts",
        ),
        (
            {"port_from": GOOD_FROM, "port_conflicts": [GOOD_CONFLICT] * 9},
            True,
            "port_conflicts",
        ),
        (
            {
                "port_from": GOOD_FROM,
                "port_conflicts": [{**GOOD_CONFLICT, "rule": "x"}],
            },
            True,
            "port_conflicts",
        ),
        (
            {
                "port_from": GOOD_FROM,
                "port_conflicts": [{**GOOD_CONFLICT, "port": 3000}],
            },
            True,
            "port_conflicts",
        ),
        ({"port_conflicts": [GOOD_CONFLICT]}, False, "port_conflicts"),
    ],
)
def test_each_provenance_refusal_drops_only_its_field(
    keys: dict, keeps_from: bool, field: str
) -> None:
    """LWSM-1385 INV-3 — one case per refusal in § 4.3's table. Each drops its
    field (a refused `port_from` also `port_conflicts`), adds exactly one
    reason, and never counts as a user-field refusal, which would block a
    profile export (asserted in `load_projects_from`)."""
    record, reasons = load_projects_from(provenance_entry(**keys))
    assert record.port == 3000, "the row and its port survive"
    assert record.port_conflicts == ()
    expected_from = PortFinding(3000, PortRule.ENV_FILE, ".env") if keeps_from else None
    assert record.port_from == expected_from
    assert len(reasons) == 1, reasons
    assert field in reasons[0]


def test_nine_conflicts_is_over_the_cap_and_eight_is_not() -> None:
    """`MAX_PORT_CONFLICTS`' boundary, from below — the case above is from
    above. Distinct ports, since a conflict repeating the stored one is its own
    refusal."""
    assert registry.MAX_PORT_CONFLICTS == 8
    conflicts = [{**GOOD_CONFLICT, "port": 4000 + i} for i in range(8)]
    record, reasons = load_projects_from(
        provenance_entry(port_from=GOOD_FROM, port_conflicts=conflicts)
    )
    assert reasons == []
    assert len(record.port_conflicts) == 8


def provenance_scan(project: Path, **found: object) -> FakeScan:
    return FakeScan((FakeProject(project, "web", **found),))


def test_a_long_unit_name_keeps_its_port_s_source(tmp_path: Path) -> None:
    """LWSM-1672. A unit's name may pass the length the loader takes, so the source
    was written, then refused at the next start and by an import."""
    project = a_root(tmp_path) / "web"
    project.mkdir()
    source = str(registry.unit_source("w" * 200 + ".service"))
    found = FakeFinding(3000, PortRule.EXPLICIT, source)
    other = FakeFinding(4000, PortRule.EXPLICIT, source)
    scan = provenance_scan(project, port=found, port_conflicts=(other,))

    result = registry.merge(
        [ProjectRecord(path=project, name="web")], scan, (project.parent,), stamp
    )
    path = tmp_path / "projects.json"
    save_projects(path, result.records, load=RegistryMissing("first run"))
    loaded = registry.load_projects(path)

    assert loaded.reasons == []
    assert loaded.records[0].port_from == result.records[0].port_from
    assert loaded.records[0].port_from.source.startswith("the wwww")


def test_a_kept_damaged_file_is_on_the_disk_before_the_original_goes(
    tmp_path: Path, monkeypatch
) -> None:
    """LWSM-1672. A power cut could leave the only copy of it empty."""
    source, target = tmp_path / "projects.json", tmp_path / "aside"
    source.write_text("damaged")
    synced: list[bytes] = []
    monkeypatch.setattr(
        registry.os, "fsync", lambda _fd: synced.append(target.read_bytes())
    )

    registry._copy_private(source, target)

    assert synced == [b"damaged"]


def test_a_detected_port_stores_its_provenance(tmp_path: Path) -> None:
    """LWSM-1385 INV-4, § 4.4's first row — and the stored values are registry
    `PortFinding`s, not the scan's own type."""
    root = a_root(tmp_path)
    project = root / "web"
    project.mkdir()
    stored = ProjectRecord(path=project, name="web", port=3000)
    scan = provenance_scan(
        project,
        port=FakeFinding(3000, PortRule.ENV_FILE, ".env"),
        port_conflicts=(FakeFinding(4000, PortRule.README, "README.md"),),
    )

    (merged,) = registry.merge([stored], scan, (root,), stamp).records

    assert merged.port_from == PortFinding(3000, PortRule.ENV_FILE, ".env")
    assert type(merged.port_from) is PortFinding
    assert merged.port_conflicts == (PortFinding(4000, PortRule.README, "README.md"),)


def test_a_project_that_declares_no_port_loses_its_provenance(tmp_path: Path) -> None:
    """LWSM-1385 INV-4, § 4.4's second row: a clean read with no port."""
    root = a_root(tmp_path)
    project = root / "web"
    project.mkdir()
    stored = ProjectRecord(
        path=project,
        name="web",
        port=3000,
        port_from=PortFinding(3000, PortRule.ENV_FILE, ".env"),
        port_conflicts=(PortFinding(4000, PortRule.README, "README.md"),),
    )

    (merged,) = registry.merge(
        [stored], provenance_scan(project, read_cleanly=True), (root,), stamp
    ).records

    assert (merged.port, merged.port_from, merged.port_conflicts) == (None, None, ())


def test_a_port_kept_through_an_unreadable_scan_keeps_its_provenance(
    tmp_path: Path,
) -> None:
    """LWSM-1385 INV-4, § 4.4's third row. Dies on copying the scan's
    provenance without the qualifier, which writes `None` beside a kept port."""
    root = a_root(tmp_path)
    project = root / "web"
    project.mkdir()
    provenance = (
        PortFinding(3000, PortRule.ENV_FILE, ".env"),
        (PortFinding(4000, PortRule.README, "README.md"),),
    )
    stored = ProjectRecord(
        path=project,
        name="web",
        port=3000,
        port_from=provenance[0],
        port_conflicts=provenance[1],
    )

    (merged,) = registry.merge(
        [stored], provenance_scan(project, read_cleanly=False), (root,), stamp
    ).records

    assert (merged.port, merged.port_from, merged.port_conflicts) == (3000, *provenance)


def test_a_new_project_carries_its_provenance(tmp_path: Path) -> None:
    """§ 4.4: the new-project branch takes the first row's values."""
    root = a_root(tmp_path)
    project = root / "web"
    project.mkdir()
    scan = provenance_scan(
        project,
        port=FakeFinding(3000, PortRule.COMPOSE, "compose.yaml"),
        port_conflicts=(FakeFinding(4000, PortRule.README, "README.md"),),
    )

    (merged,) = registry.merge([], scan, (root,), stamp).records

    assert merged.port_from == PortFinding(3000, PortRule.COMPOSE, "compose.yaml")
    assert merged.port_conflicts == (PortFinding(4000, PortRule.README, "README.md"),)


def test_a_provenance_only_change_is_stored_but_counted_unchanged(
    tmp_path: Path,
) -> None:
    """LWSM-1385 INV-5. The first rescan after upgrading must not report every
    project as changed — but must still store what it found."""
    root = a_root(tmp_path)
    project = root / "web"
    project.mkdir()
    # Every other detected field equal to the fake's, so provenance is the
    # only difference.
    stored = ProjectRecord(
        path=project,
        name="web",
        port=3000,
        kind=LauncherKind.SHELL,
        argv=("./start.sh",),
    )
    scan = provenance_scan(project, port=FakeFinding(3000, PortRule.ENV_FILE, ".env"))

    result = registry.merge([stored], scan, (root,), stamp)

    assert result.records[0].port_from == PortFinding(3000, PortRule.ENV_FILE, ".env")
    assert result.counts[registry.CHANGED] == 0
    assert result.counts[registry.UNCHANGED] == 1


def test_a_conflicts_only_change_is_stored_but_counted_unchanged(
    tmp_path: Path,
) -> None:
    """LWSM-1385 INV-5's other field (LWSM-1398). The test above changes only
    `port_from`, so a merge that set aside `port_from` and still counted a
    `port_conflicts` difference as *changed* would pass it."""
    root = a_root(tmp_path)
    project = root / "web"
    project.mkdir()
    env = PortFinding(3000, PortRule.ENV_FILE, ".env")
    stored = ProjectRecord(
        path=project,
        name="web",
        port=3000,
        kind=LauncherKind.SHELL,
        argv=("./start.sh",),
        port_from=env,
    )
    scan = provenance_scan(
        project,
        port=FakeFinding(3000, PortRule.ENV_FILE, ".env"),
        port_conflicts=(FakeFinding(4000, PortRule.README, "README.md"),),
    )

    result = registry.merge([stored], scan, (root,), stamp)

    assert result.records[0].port_conflicts == (
        PortFinding(4000, PortRule.README, "README.md"),
    )
    assert result.counts[registry.CHANGED] == 0
    assert result.counts[registry.UNCHANGED] == 1


def test_a_port_change_is_still_counted_changed(tmp_path: Path) -> None:
    """INV-5's other half: setting provenance aside must not hide a real change."""
    root = a_root(tmp_path)
    project = root / "web"
    project.mkdir()
    stored = ProjectRecord(
        path=project,
        name="web",
        port=3000,
        kind=LauncherKind.SHELL,
        argv=("./start.sh",),
        port_from=PortFinding(3000, PortRule.ENV_FILE, ".env"),
    )
    scan = provenance_scan(project, port=FakeFinding(5000, PortRule.ENV_FILE, ".env"))

    result = registry.merge([stored], scan, (root,), stamp)

    assert result.counts[registry.CHANGED] == 1
    assert result.counts[registry.UNCHANGED] == 0


# --- LWSM-1038: the port a project was seen running on ------------------------


@pytest.mark.parametrize(
    ("override", "confirmed", "declared", "expected"),
    [(8080, 5002, 3000, 8080), (None, 5002, 3000, 5002), (None, None, 3000, 3000)],
    ids=["override", "confirmed", "declared"],
)
def test_the_effective_port_is_override_then_confirmed_then_declared(
    override, confirmed, declared, expected
) -> None:
    """INV-1. Every lower rung holds a different port, so a rung read in the
    wrong order shows. Dies on `confirmed_port` placed above the override,
    which makes a typed port do nothing on a project seen once."""
    record = ProjectRecord(
        path=Path("/srv/a"),
        name="a",
        port=declared,
        port_override=override,
        confirmed_port=confirmed,
    )

    assert record.effective_port == expected


@pytest.mark.parametrize("value", ["5002", True, 0, 70000])
def test_a_bad_confirmed_port_loads_as_none_and_never_locks_the_session(
    tmp_path: Path, value
) -> None:
    """INV-2. One reason, the field dropped, and the session still writable:
    the field is detected, so the next run measures it again. `True` is the
    case `_is_int` exists for."""
    path = write(
        tmp_path,
        {"schema_version": 1, "projects": [{**one_good(), "confirmed_port": value}]},
    )

    loaded = load_projects(path)

    assert loaded.records[0].confirmed_port is None
    assert len(loaded.reasons) == 1 and "confirmed_port" in loaded.reasons[0]
    assert loaded.user_fields_refused == frozenset()
    assert loaded.rows_refused == 0


@pytest.mark.parametrize(
    ("found", "read_cleanly", "expected"),
    [
        (FakeFinding(3000), False, 5002),
        (None, False, 5002),
        (FakeFinding(4000), False, None),
        (None, True, None),
    ],
    ids=["same port", "port not re-read", "a new port", "a clean read with no port"],
)
def test_a_rescan_keeps_a_confirmed_port_until_the_declared_port_changes(
    tmp_path: Path, found, read_cleanly, expected
) -> None:
    """INV-3. A changed `port` means the project's files now say something
    else, and the old observation may be why the app still passes the old
    value as `PORT`. A port the scan could not read changes nothing."""
    root = a_root(tmp_path)
    project = root / "web"
    project.mkdir()
    stored = ProjectRecord(path=project, name="web", port=3000, confirmed_port=5002)
    scan = FakeScan(
        (FakeProject(project, "web", port=found, read_cleanly=read_cleanly),)
    )

    (merged,) = registry.merge([stored], scan, (root,), stamp).records

    assert merged.confirmed_port == expected


@pytest.mark.parametrize(
    ("profile_override", "expected"), [(8080, 5002), (9090, None), (None, None)]
)
def test_an_import_clears_a_confirmed_port_when_it_changes_the_override(
    profile_override, expected
) -> None:
    """INV-4. A project that honours `PORT` and was launched on an override
    binds the override, so its confirmed port is the override's and must go
    with it. `user_half_applied` alone never touches a detected field."""
    stored = ProjectRecord(
        path=Path("/srv/a"),
        name="a",
        port=3000,
        port_override=8080,
        confirmed_port=5002,
    )
    profile = ProjectRecord(
        path=Path("/srv/a"), name="a", port_override=profile_override
    )

    (merged,) = registry.merge_imported([stored], [profile]).records

    assert merged.confirmed_port == expected


def test_an_imported_project_arrives_with_no_confirmed_port() -> None:
    """§ 4.1: a profile never carries one machine's observations to another as
    fact. Dies on `confirmed_port` classified USER, which `INV-1`'s
    classification test alone cannot tell from DETECTED."""
    profile = ProjectRecord(path=Path("/srv/new"), name="new", confirmed_port=5002)

    (added,) = registry.merge_imported([], [profile]).records

    assert added.confirmed_port is None


# --- LWSM-1403: the usual start time -----------------------------------------


@pytest.mark.parametrize("value", ["40", True, 0, 3601])
def test_a_bad_usual_start_time_loads_as_none(tmp_path: Path, value) -> None:
    """INV-1. One reason, the field dropped, and the session still writable:
    the field is detected, so the next start measures it again. `True` is the
    case `_is_int` exists for; 0 and 3601 sit just outside the range."""
    path = write(
        tmp_path,
        {
            "schema_version": 1,
            "projects": [{**one_good(), "usual_start_seconds": value}],
        },
    )

    loaded = load_projects(path)

    assert loaded.records[0].usual_start_seconds is None
    assert len(loaded.reasons) == 1 and "usual_start_seconds" in loaded.reasons[0]
    assert loaded.user_fields_refused == frozenset()
    assert loaded.rows_refused == 0


@pytest.mark.parametrize(
    ("found", "units_unavailable", "expected"),
    [
        (
            {"kind": LauncherKind.SYSTEMD, "argv": (), "unit": "web.service"},
            False,
            40,
        ),
        (
            {"kind": LauncherKind.SYSTEMD, "argv": ("./serve",), "unit": "web.service"},
            False,
            None,
        ),
        (
            {"kind": LauncherKind.SYSTEMD, "argv": (), "unit": "site.service"},
            False,
            None,
        ),
        ({"kind": LauncherKind.SHELL, "argv": ("./start.sh",), "unit": None}, True, 40),
    ],
    ids=["same launcher", "a new argv", "a new unit", "systemd not asked"],
)
def test_a_rescan_keeps_the_usual_start_time_until_the_launcher_changes(
    tmp_path: Path, found, units_unavailable, expected
) -> None:
    """INV-2. A changed launcher is a different start, so the old time no
    longer describes it. A scan that could not ask systemd keeps a unit
    project's launch fields, and so keeps its time. Dies on leaving the field
    to the generic copy, which raises, and on keeping it unconditionally."""
    root = a_root(tmp_path)
    project = root / "web"
    project.mkdir()
    stored = ProjectRecord(
        path=project,
        name="web",
        kind=LauncherKind.SYSTEMD,
        unit="web.service",
        usual_start_seconds=40,
    )
    scan = FakeScan(
        (FakeProject(project, "web", **found),), units_unavailable=units_unavailable
    )

    (merged,) = registry.merge([stored], scan, (root,), stamp).records

    assert merged.usual_start_seconds == expected


def test_an_imported_project_arrives_with_no_usual_start_time() -> None:
    """INV-3. A profile never carries one machine's timing to another. Dies on
    the field classified USER, or left out of `DETECTED_FIELDS`."""
    profile = ProjectRecord(path=Path("/srv/new"), name="new", usual_start_seconds=40)

    (added,) = registry.merge_imported([], [profile]).records

    assert added.usual_start_seconds is None


# --- LWSM-1014: the port override the window sets ---------------------------


@pytest.mark.parametrize(
    ("typed", "port"),
    [("1024", 1024), (" 65535 ", 65535), ("", None), ("   ", None)],
    ids=["floor", "ceiling, padded", "empty", "blank"],
)
def test_a_typed_override_is_read_as_a_port_or_none(typed, port) -> None:
    """Empty means "use the detected port again"; the range is the loader's,
    so a port saved from the window is never dropped on the next start."""
    assert registry.override_from_text(typed) == port


@pytest.mark.parametrize(
    "typed", ["1023", "65536", "80", "0", "-1", "5000x", "50 00", "²", "٥٠٠٠", "5e3"]
)
def test_a_typed_override_outside_the_range_or_not_a_number_is_refused(typed) -> None:
    """ADR-0005's 1024 floor, and ASCII digits only — `isdigit` alone takes
    `²`, which `int()` then refuses with an error nobody catches."""
    with pytest.raises(ValueError):
        registry.override_from_text(typed)


@pytest.mark.parametrize(
    ("override", "confirmed"),
    [(8080, 5002), (9090, None), (None, None)],
    ids=["unchanged", "changed", "removed"],
)
def test_changing_the_override_forgets_the_confirmed_port(override, confirmed) -> None:
    """LWSM-1038 § 4.4, the import rule applied to the window's writer: a
    project seen on the old override keeps nothing of it once it changes."""
    stored = ProjectRecord(
        path=Path("/srv/a"),
        name="a",
        port=3000,
        port_override=8080,
        confirmed_port=5002,
    )

    changed = registry.with_port_override(stored, override)

    assert changed.port_override == override
    assert changed.confirmed_port == confirmed
    assert changed == dataclasses.replace(
        stored, port_override=override, confirmed_port=confirmed
    ), "nothing but the two port fields"


# --- LWSM-1525 (4): a merge never produces more than the writer will write ----


def _crowd(root: Path, count: int) -> tuple[FakeProject, ...]:
    return tuple(FakeProject(root / f"p{i}", f"p{i}") for i in range(count))


def test_a_rescan_never_grows_the_list_past_the_record_cap(tmp_path: Path) -> None:
    """`_encoded` refuses past `MAX_RECORDS`, and the window keeps the merged
    list in memory even when its save fails, so every later save failed.

    Dies on removing the cap check from the new-project loop in `merge`.
    """
    root = a_root(tmp_path)
    # Found again and unchanged, so the report has room for the cap's note.
    seen = tuple(
        FakeProject(root / f"s{i}", f"s{i}") for i in range(registry.MAX_RECORDS - 1)
    )
    stored = [
        ProjectRecord(path=p.path, name=p.name, kind=p.kind, argv=p.argv, added=stamp())
        for p in seen
    ]

    result = registry.merge(stored, FakeScan(seen + _crowd(root, 3)), (root,), stamp)

    assert len(result.records) == registry.MAX_RECORDS
    assert any("not added" in reason and "full" in reason for reason in result.reasons)
    assert not any(r.name == "p2" for r in result.records)


def test_an_import_never_grows_the_list_past_the_record_cap(tmp_path: Path) -> None:
    """Dies on removing the cap check from the appending branch of
    `merge_imported`."""
    stored = [
        ProjectRecord(path=tmp_path / f"s{i}", name=f"s{i}")
        for i in range(registry.MAX_RECORDS - 1)
    ]
    imported = [ProjectRecord(path=tmp_path / f"p{i}", name=f"p{i}") for i in range(3)]

    result = registry.merge_imported(stored, imported)

    assert len(result.records) == registry.MAX_RECORDS
    assert any("not added" in reason and "full" in reason for reason in result.reasons)
    assert result.counts[registry.NEW] == 1


# --- LWSM-1314: the start command the user chose ------------------------------


@pytest.mark.parametrize(
    ("text", "argv"),
    [
        ("python3 -m http.server", ("python3", "-m", "http.server")),
        ('./serve.sh "my site" --fast', ("./serve.sh", "my site", "--fast")),
        ("  npm run dev  ", ("npm", "run", "dev")),
        ("a | b && $HOME", ("a", "|", "b", "&&", "$HOME")),
    ],
    ids=["words", "quoted", "trimmed", "no-shell"],
)
def test_a_start_command_splits_as_a_shell_would_and_runs_none(
    text: str, argv: tuple[str, ...]
) -> None:
    """Split as a POSIX shell splits a line, then run as an argv: shell syntax
    is passed through as plain arguments, never interpreted."""
    assert registry.parse_start_command(text) == argv


@pytest.mark.parametrize("script", ["start", "stop", "restart", "test"])
def test_npm_s_own_short_form_is_the_run_of_that_script(script: str) -> None:
    """LWSM-1641: `npm start` is what most guides say to type. As `npm run start`
    the trust gate reads its script, shows it, and binds the yes to it."""
    chosen = ProjectRecord(
        path=Path("/srv/a"), name="a", launcher_override=f"npm {script}"
    )

    assert chosen.effective_argv == ("npm", "run", script)
    assert chosen.launcher_override == f"npm {script}", "kept as the user typed it"


@pytest.mark.parametrize(
    "text",
    ["npm install", "npm dev", "npm start -- --port 1", "yarn start", "./npm start"],
)
def test_no_other_command_is_taken_for_an_npm_script(text: str) -> None:
    assert registry.parse_start_command(text) == tuple(text.split())


@pytest.mark.parametrize(
    ("text", "reason"),
    [('run "oops', "cannot be read"), ("   ", "empty"), ("", "empty")],
    ids=["unclosed-quote", "blank", "empty"],
)
def test_a_start_command_that_cannot_run_is_refused_with_why(
    text: str, reason: str
) -> None:
    with pytest.raises(ValueError, match=reason):
        registry.parse_start_command(text)


def test_the_effective_argv_is_the_users_command_else_the_detected_one() -> None:
    detected = ProjectRecord(path=Path("/srv/a"), name="a", argv=("./start.sh",))

    assert detected.effective_argv == ("./start.sh",)
    chosen = dataclasses.replace(detected, launcher_override="python3 app.py")
    assert chosen.effective_argv == ("python3", "app.py")
    broken = dataclasses.replace(detected, launcher_override='run "oops')
    with pytest.raises(ValueError, match="cannot be read"):
        _ = broken.effective_argv


def test_changing_the_start_command_forgets_the_usual_start_time() -> None:
    """The time was learned from the old command; an unchanged one keeps it."""
    before = ProjectRecord(
        path=Path("/srv/a"),
        name="a",
        argv=("./start.sh",),
        launcher_override="python3 app.py",
        usual_start_seconds=7,
    )

    assert registry.with_launcher_override(before, "python3 app.py") is before
    reset = registry.with_launcher_override(before, None)
    assert reset.launcher_override is None
    assert reset.usual_start_seconds is None
    assert registry.with_launcher_override(before, "node app.js") == (
        dataclasses.replace(
            before, launcher_override="node app.js", usual_start_seconds=None
        )
    )


def test_the_0_7_0_loader_reads_a_0_8_0_profile_as_projects_only(
    tmp_path: Path,
) -> None:
    """LWSM-1558 INV-3, a conformance test: the loader already passes it, and it
    is here so a `schema_version` bump, or a key written in a shape
    `encode_each` cannot keep, fails it. The fixture is a 0.8.0 profile."""
    profile = tmp_path / "profile.json"
    profile.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "projects": [{"path": "/srv/a", "name": "a"}],
                "preferences": {
                    "theme": "midnight",
                    "text_scale": 125,
                    "poll_interval_ms": 1000,
                    "log_max_mib": 5,
                    "single_key_shortcuts": True,
                    "error_markers": ["Traceback", "ERROR"],
                    "update_check": True,
                },
                "scan_roots": ["/home/user/Projects", "/srv/sites"],
            }
        ),
        encoding="utf-8",
    )

    loaded = load_projects(profile)

    assert loaded.reasons == []
    assert [record.name for record in loaded.records] == ["a"]
    assert [key for key, _ in loaded.unknown] == ["preferences", "scan_roots"]


def test_a_profiles_theme_is_an_unknown_key_to_the_project_loader(
    tmp_path: Path,
) -> None:
    """LWSM-1630 INV-14, a conformance test: the loader already passes it, as
    0.7.0's does. It fails if the key moves inside `projects` or raises
    `schema_version`."""
    theme = theme_of(harbour())
    profile = tmp_path / "profile.json"
    export_profile(
        profile,
        [ProjectRecord(path=Path("/srv/a"), name="a")],
        load=LoadResult([], [], 0),
        extras=extras_payload(
            dataclasses.replace(Settings(), theme=theme.theme_id), (), theme
        ),
    )

    loaded = load_projects(profile)

    assert json.loads(profile.read_text(encoding="utf-8"))["schema_version"] == 1
    assert loaded.reasons == []
    assert [record.name for record in loaded.records] == ["a"]
    kept = dict(loaded.unknown)
    assert json.loads(kept["imported_theme"]) == harbour()


# --- LWSM-1020: a project on a unix socket ------------------------------------

SOCKET = "/run/user/1000/site.sock"


@pytest.mark.parametrize(
    "value",
    [
        7,
        "",
        "site.sock",
        "/run/a\nb.sock",
        "/" + "a" * registry.MAX_SOCKET_PATH_BYTES,
        # Counted in bytes, as the kernel does: 55 characters, 108 bytes.
        "/" + "é" * 53 + "a",
    ],
    ids=["number", "empty", "relative", "newline", "too long", "too many bytes"],
)
def test_a_bad_socket_path_loses_only_itself(tmp_path: Path, value) -> None:
    """INV-11 of LWSM-1020. One reason, the row kept with its port, and the
    field named as a user refusal, which blocks an export (LWSM-1215)."""
    entry = {"path": "/srv/a", "name": "a", "port": 3000}
    path = write(
        tmp_path,
        {"schema_version": 1, "projects": [{**entry, "socket_path": value}]},
    )

    result = load_projects(path)

    (record,) = result.records
    assert (record.port, record.socket_path) == (3000, None)
    assert len(result.reasons) == 1, result.reasons
    assert "socket_path" in result.reasons[0]
    assert result.user_fields_refused == frozenset({"socket_path"})
    assert result.rows_refused == 0


def test_the_longest_socket_path_the_kernel_takes_is_kept(tmp_path: Path) -> None:
    """The other side of the test above, with a file written before the key."""
    longest = "/" + "a" * (registry.MAX_SOCKET_PATH_BYTES - 1)
    assert len(longest.encode()) == 107
    path = write(
        tmp_path,
        {
            "schema_version": 1,
            "projects": [
                {"path": "/srv/a", "name": "a", "socket_path": longest},
                {"path": "/srv/b", "name": "b"},
            ],
        },
    )

    result = load_projects(path)

    assert [record.socket_path for record in result.records] == [longest, None]
    assert result.reasons == []


def test_an_import_never_takes_a_socket_path() -> None:
    """INV-12 of LWSM-1020: a profile someone hands you must not aim the health
    check at a socket on this machine."""
    stored = dataclasses.replace(every_field_record(), socket_path=SOCKET)
    profile = dataclasses.replace(every_field_record(), socket_path="/run/theirs.sock")
    elsewhere = dataclasses.replace(profile, path=Path("/srv/elsewhere"))

    merged = registry.merge_imported([stored], [profile, elsewhere])

    kept, added = merged.records
    assert kept.socket_path == SOCKET
    assert added.socket_path is None
    assert any("socket path was" in reason for reason in merged.reasons), merged.reasons


def test_a_socket_path_is_claimed_like_a_port(tmp_path: Path) -> None:
    """INV-14 of LWSM-1020. Three spellings of one path are one claim, two
    leading slashes included, which `normpath` keeps. The
    port a socket project keeps but does not use claims nothing."""
    root = a_root(tmp_path)

    def project(name: str, day: int, **fields: object) -> ProjectRecord:
        return ProjectRecord(
            path=root / name, name=name, added=f"2026-08-0{day}T00:00:00Z", **fields
        )

    older = project("older", 1, port=3000, socket_path=SOCKET)
    newer = project("newer", 2, port=4000, socket_path="/run/user/1000/./site.sock")
    on_the_port = project("on-the-port", 3, port=3000)
    newest = project("newest", 4, socket_path="//run/user/1000/site.sock")
    records = [newer, on_the_port, older, newest]

    claims = registry.port_claims(records)
    result = registry.merge(records, FakeScan((), timed_out=True), (root,), stamp)

    assert claims == [(newer, older, SOCKET), (newest, older, SOCKET)]
    assert older.effective_port is None
    assert result.counts[registry.DUPLICATE_PORT] == 2
    assert any(
        f"socket '{SOCKET}' is claimed by 'older'" in reason
        for reason in result.reasons
    ), result.reasons


@pytest.mark.parametrize("socket_path", [None, SOCKET], ids=["port", "socket"])
def test_a_rescan_mentions_an_override_only_where_it_is_in_force(
    tmp_path: Path, socket_path
) -> None:
    """LWSM-1020: a project tracked by its socket keeps its override unused, so
    "override 5005 stays in force" was false of it."""
    root = a_root(tmp_path)
    project = root / "web"
    project.mkdir()
    stored = ProjectRecord(
        path=project, name="web", port=3000, port_override=5005, socket_path=socket_path
    )
    scan = FakeScan((FakeProject(project, "web", port=FakeFinding(4000)),))

    result = registry.merge([stored], scan, (root,), stamp)

    assert result.records[0].port == 4000
    said = any("stays in force" in reason for reason in result.reasons)
    assert said is (socket_path is None), result.reasons


# --- LWSM-1638: damaged records and what a rescan could not ask -------------


def _saved_after_load(path: Path, records: list[ProjectRecord]) -> registry.LoadResult:
    """The load the window holds once `records` are saved over `path`."""
    loaded = load_projects(path)
    save_projects(path, records, load=loaded)
    return registry.load_after_save(path, records, loaded)


def _file_with(path: Path, **fields: object) -> list[ProjectRecord]:
    """Two projects, the first with `fields` as typed by hand; their records."""
    rows = [{"name": "web", "path": "/srv/web", **fields}]
    rows.append({"name": "api", "path": "/srv/api"})
    path.write_text(
        json.dumps({"schema_version": 1, "projects": rows}), encoding="utf-8"
    )
    return load_projects(path).records


def test_a_refused_user_field_still_blocks_an_export_after_a_save(
    tmp_path: Path,
) -> None:
    """The gate of LWSM-1215 ended at the first save, and a poll that confirms a
    port saves with nobody asking. The null then left in a profile."""
    path = tmp_path / "projects.json"
    records = _file_with(path, port_override="8080")
    # Another project given one is no answer for this one.
    records[1] = dataclasses.replace(records[1], port_override=9000)

    after = _saved_after_load(path, records)

    with pytest.raises(RegistryError, match="port_override"):
        registry.export_profile(tmp_path / "saved.json", records, load=after)


def test_a_refused_user_field_set_again_no_longer_blocks_an_export(
    tmp_path: Path,
) -> None:
    path = tmp_path / "projects.json"
    records = _file_with(path, port_override="8080")
    records[0] = dataclasses.replace(records[0], port_override=8080)

    after = _saved_after_load(path, records)
    registry.export_profile(tmp_path / "saved.json", records, load=after)

    assert after.user_fields_refused == frozenset()


def test_a_second_projects_list_makes_the_file_read_only(tmp_path: Path) -> None:
    """Every row of the first list is dropped, so it is a row refusal: the next
    save, which can come from a poll, would have deleted them."""
    path = tmp_path / "projects.json"
    text = (
        '{"schema_version": 1, "projects": [{"path": "/a", "name": "a"}], '
        '"projects": [{"path": "/b", "name": "b"}]}'
    )
    path.write_text(text, encoding="utf-8")

    loaded = load_projects(path)

    assert [record.name for record in loaded.records] == ["b"]
    assert any("twice" in reason for reason in loaded.reasons), loaded.reasons
    with pytest.raises(RegistryError):
        save_projects(path, loaded.records, load=loaded)
    assert path.read_text(encoding="utf-8") == text


@pytest.mark.parametrize("where", ["project", "top level"])
def test_an_unknown_key_that_is_not_text_loses_only_itself(
    tmp_path: Path, where: str
) -> None:
    """Half a character pair loads and cannot be written, so one such key failed
    every save. It is reported and lost, as a value like it is."""
    path = tmp_path / "projects.json"
    odd, row = {"\ud800": 1, "kept": 2}, {"name": "web", "path": "/srv/web"}
    document = (
        {"projects": [row | odd]} if where == "project" else {"projects": [row]} | odd
    )
    path.write_text(json.dumps({"schema_version": 1} | document), encoding="utf-8")

    loaded = load_projects(path)
    save_projects(path, loaded.records, load=loaded)

    assert any("could not be kept" in reason for reason in loaded.reasons)
    assert '"kept": 2' in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("found_port", [None, 5000])
def test_a_scan_that_could_not_ask_systemd_keeps_a_unit_project_s_port(
    tmp_path: Path, found_port: int | None
) -> None:
    """One `systemctl` timeout cleared the unit's port, or put a project file's
    in its place, and took the confirmed port with it. A unit project's port is
    the unit's or none (INV-17 of LWSM-1006), so the scan saw neither."""
    root = a_root(tmp_path)
    project = root / "site"
    project.mkdir()
    port_from = registry.PortFinding(4321, registry.PortRule.EXPLICIT, "the unit")
    stored = ProjectRecord(
        path=project,
        name="site",
        kind=LauncherKind.SYSTEMD,
        unit="site.service",
        port=4321,
        port_from=port_from,
        confirmed_port=4322,
    )
    scanned = FakeProject(
        project,
        "site",
        LauncherKind.SHELL,
        port=None if found_port is None else FakeFinding(found_port),
        read_cleanly=True,
    )

    result = registry.merge(
        [stored], FakeScan((scanned,), units_unavailable=True), (root,), stamp
    )

    assert result.records == [stored]
    assert result.counts[registry.UNCHANGED] == 1


def test_a_project_without_a_unit_takes_what_such_a_scan_found(tmp_path: Path) -> None:
    root = a_root(tmp_path)
    project = root / "site"
    project.mkdir()
    stored = ProjectRecord(path=project, name="site", argv=("old",), port=3000)
    scanned = FakeProject(project, "site", LauncherKind.SHELL, port=FakeFinding(5000))

    (after,) = registry.merge(
        [stored], FakeScan((scanned,), units_unavailable=True), (root,), stamp
    ).records

    assert (after.port, after.argv) == (5000, tuple(scanned.argv))


def test_a_unit_read_before_systemd_stopped_answering_is_applied(
    tmp_path: Path,
) -> None:
    """The scan is one, and systemd may fail part way through it."""
    root = a_root(tmp_path)
    project = root / "site"
    project.mkdir()
    stored = ProjectRecord(
        path=project, name="site", kind=LauncherKind.SYSTEMD, unit="old.service"
    )
    scanned = FakeProject(
        project, "site", LauncherKind.SYSTEMD, (), "new.service", FakeFinding(4321)
    )

    (after,) = registry.merge(
        [stored], FakeScan((scanned,), units_unavailable=True), (root,), stamp
    ).records

    assert (after.unit, after.port) == ("new.service", 4321)


@pytest.mark.parametrize(("unit", "missing"), [("site.service", 0), (None, 1)])
def test_a_unit_project_is_not_missing_from_a_scan_that_could_not_ask_systemd(
    tmp_path: Path, unit: str | None, missing: int
) -> None:
    """ADR-0005: missing means absent from a scan that could have seen it. A
    project whose only launcher is its unit could not be seen."""
    root = a_root(tmp_path)
    (root / "site").mkdir()
    stored = ProjectRecord(path=root / "site", name="site", unit=unit)

    result = registry.merge([stored], FakeScan(units_unavailable=True), (root,), stamp)

    assert result.counts[registry.MISSING] == missing
    assert any("systemd could not be asked" in r for r in result.reasons) is bool(unit)


def test_a_repeated_projects_key_deeper_in_the_file_costs_no_save(
    tmp_path: Path,
) -> None:
    """Only the document's own `projects` holds the list. One in a value this app
    does not know is an ordinary repeat, and made every save refuse."""
    path = tmp_path / "projects.json"
    path.write_text(
        '{"schema_version": 1, "projects": [{"path": "/a", "name": "a"}], '
        '"later": {"projects": 1, "projects": 2}}',
        encoding="utf-8",
    )

    loaded = load_projects(path)
    save_projects(path, loaded.records, load=loaded)

    assert loaded.rows_refused == 0
    assert any("duplicate key 'projects'" in reason for reason in loaded.reasons)


def test_a_refused_added_stamp_does_not_block_an_export_after_a_save(
    tmp_path: Path,
) -> None:
    """The app stamps it, so the user could never set it again and never export."""
    path = tmp_path / "projects.json"
    records = _file_with(path, added="last Tuesday")
    assert load_projects(path).user_fields_refused == {"added"}

    after = _saved_after_load(path, records)

    registry.export_profile(tmp_path / "saved.json", records, load=after)
    assert after.user_fields_refused == frozenset()


def test_a_refused_field_says_how_to_leave_it_empty(tmp_path: Path) -> None:
    """Setting it again is the way out, also for a user who wants the default."""
    path = tmp_path / "projects.json"
    records = _file_with(path, port_override="8080")

    with pytest.raises(RegistryError, match="set it to anything and then clear it"):
        registry.export_profile(
            tmp_path / "saved.json", records, load=load_projects(path)
        )


# --- LWSM-1478: what the window shows is translated -------------------------


@pytest.mark.gui
def test_every_refused_row_is_translated(tmp_path: Path, qapp) -> None:
    origin = {"port": 1, "rule": "env_file", "source": ".env"}
    path = write(
        tmp_path,
        {
            "schema_version": 1,
            "projects": [
                7,
                {"path": "x", "name": "b"},
                {**one_good("/srv/c", "c"), "port_from": origin},
                {**one_good("/srv/d", "d"), "port_from": 5},
            ],
        },
    )

    _records, reasons = load(path)

    assert reasons[1] == "'b': path 'x' is not absolute"
    with in_capitals():
        assert [shown(reason) for reason in reasons] == [
            "PROJECTS[0]: NOT AN OBJECT, SKIPPED",
            "'b': PATH 'x' IS NOT ABSOLUTE",
            "'c': PORT_FROM NAMES PORT 1, NOT THE STORED PORT",
            "'d': PORT_FROM IS NOT AN OBJECT HOLDING EXACTLY PORT, RULE AND SOURCE",
        ]


@pytest.mark.gui
@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("[]", "TOP LEVEL IS list, NOT AN OBJECT"),
        (
            '{"schema_version": 1, "projects": [NaN]}',
            "CANNOT BE PARSED (ValueError: NaN IS NOT A JSON VALUE)",
        ),
        (
            '{"schema_version": 2}',
            "SCHEMA_VERSION 2 IS NOT 1; IT WAS WRITTEN BY A NEWER VERSION OF THIS "
            "APP, SO IT IS LEFT ALONE",
        ),
        (
            '{"schema_version": 0}',
            "SCHEMA_VERSION 0 IS NOT 1; REFUSING TO GUESS AT ITS CONTENTS",
        ),
    ],
)
def test_a_refused_file_is_translated(
    tmp_path: Path, qapp, text: str, said: str
) -> None:
    path = tmp_path / "projects.json"
    path.write_text(text, encoding="utf-8")

    with pytest.raises(RegistryError) as caught:
        load_projects(path)

    with in_capitals():
        assert shown(why(caught.value)) == f"'{path}': {said}"


@pytest.mark.gui
def test_a_refused_save_translates_the_load_that_failed(tmp_path: Path, qapp) -> None:
    """A reason inside a reason: the save quotes why the load was refused."""
    path = tmp_path / "projects.json"
    path.write_text("[]", encoding="utf-8")
    with pytest.raises(RegistryError) as loading:
        load_projects(path)

    with pytest.raises(RegistryError) as caught:
        save_projects(path, [], load=loading.value)

    said = configfile.quoted(str(loading.value))
    assert str(caught.value) == (
        f"'{path}': not writing over a registry that could not be loaded ({said})"
    )
    with in_capitals():
        inner = configfile.quoted(shown(why(loading.value)))
        assert "TOP LEVEL IS" in inner
        assert shown(why(caught.value)) == (
            f"'{path}': NOT WRITING OVER A REGISTRY THAT COULD NOT BE LOADED ({inner})"
        )


@pytest.mark.gui
def test_a_save_that_failed_after_setting_an_edit_aside_translates_both(
    tmp_path: Path, qapp, monkeypatch
) -> None:
    path, _raw = _startup_file(tmp_path)
    loaded = load_projects(path)
    path.write_bytes(_HAND_EDIT)
    _written_but_not_durable(monkeypatch)

    with pytest.raises(registry.RegistryNotDurable) as caught:
        save_projects(path, [], load=loaded)

    [aside] = _set_aside(path)
    first = f"{path}: written, but not made durable"
    assert str(caught.value) == (
        f"{first}; the list was changed outside the app since it was read; "
        f"that version is kept as {configfile.quoted(str(aside))}"
    )
    with in_capitals():
        assert shown(why(caught.value)) == (
            f"{first}; THE LIST WAS CHANGED OUTSIDE THE APP SINCE IT WAS READ; "
            f"THAT VERSION IS KEPT AS {configfile.quoted(str(aside))}"
        )


@pytest.mark.gui
def test_a_restore_that_failed_twice_translates_both_halves(
    tmp_path: Path, qapp, monkeypatch
) -> None:
    """The backup will not load, and the damaged file cannot be put back."""
    path, _raw = _startup_file(tmp_path)
    save_projects(path, [], load=load_projects(path))
    registry.backup_path(path).write_text("[]", encoding="utf-8")
    path.write_text("{ this is not json", encoding="utf-8")

    real = os.replace

    def stuck(source, target, **kwargs):
        if ".damaged-" in str(source):
            raise OSError(errno.EACCES, "Permission denied")
        real(source, target, **kwargs)

    monkeypatch.setattr(os, "replace", stuck)

    with pytest.raises(RegistryError) as caught:
        registry.restore_backup(path)

    (aside,) = tmp_path.glob("projects.json.damaged-*")
    kept = f"{configfile.quoted(str(aside))} ('[Errno 13] Permission denied')"
    assert str(caught.value).endswith(f"; the damaged file is kept as {kept}")
    with in_capitals():
        said = shown(why(caught.value))
    assert said.startswith(f"'{path}': THE BACKUP COULD NOT BE RESTORED (")
    assert "TOP LEVEL IS" in said
    assert said.endswith(f"; THE DAMAGED FILE IS KEPT AS {kept}")


@pytest.mark.gui
@pytest.mark.parametrize("writer", [save_projects, export_profile])
@pytest.mark.parametrize(
    ("raised", "caught_as"),
    [
        (configfile.ConfigFileError, RegistryError),
        (configfile.ConfigFileNotDurable, registry.RegistryNotDurable),
    ],
)
def test_a_failed_write_keeps_the_writers_reason_translatable(
    tmp_path: Path, qapp, monkeypatch, writer, raised, caught_as
) -> None:
    def fail(*_args, **_kwargs):
        raise raised(Message("%1: could not be written (%2)", "f", "No space"))

    monkeypatch.setattr(registry, "write_atomically", fail)

    with pytest.raises(caught_as) as caught:
        writer(tmp_path / "f.json", [every_field_record()], load=RegistryMissing("x"))

    assert str(caught.value) == "f: could not be written (No space)"
    with in_capitals():
        assert shown(why(caught.value)) == "f: COULD NOT BE WRITTEN (No space)"


@pytest.mark.gui
def test_a_save_refused_for_a_symlink_is_translated(tmp_path: Path, qapp) -> None:
    path = tmp_path / "projects.json"
    path.symlink_to(tmp_path / "elsewhere.json")

    with pytest.raises(RegistryError) as caught:
        save_projects(path, [], load=RegistryMissing("x"))

    with in_capitals():
        assert shown(why(caught.value)) == (
            f"'{path}': IS A SYMLINK; REFUSING TO REPLACE IT"
        )


def test_a_file_that_only_indenting_makes_too_large_is_still_saved(
    tmp_path: Path,
) -> None:
    """LWSM-1640 (review 02.5). One unknown key nested deep, in a file of a few KB,
    grew past the size limit when indented, and every later save was refused."""
    path = tmp_path / "projects.json"
    nested = "[" * 900 + "]" * 900
    path.write_text(
        '{"schema_version": 1, "projects": [], "theirs": ' + nested + "}",
        encoding="utf-8",
    )
    loaded = load_projects(path)

    save_projects(path, loaded.records, load=loaded)

    assert path.stat().st_size < 10_000
    assert load_projects(path).unknown == loaded.unknown


def test_a_copy_whose_source_cannot_be_opened_leaves_no_descriptor(
    tmp_path: Path,
) -> None:
    """LWSM-1640 (review 02.6)."""
    from lwsm.registry import _copy_private

    before = set(os.listdir("/proc/self/fd"))
    with pytest.raises(FileNotFoundError):
        _copy_private(tmp_path / "gone", tmp_path / "copy")

    assert set(os.listdir("/proc/self/fd")) == before
    assert not (tmp_path / "copy").exists()


def test_the_project_list_and_its_backup_are_known_by_their_path(tmp_path) -> None:
    """LWSM-1696. The path alone says it, so a list that never loaded counts."""
    listed = tmp_path / "projects.json"

    assert registry.is_the_project_list(listed, listed)
    assert registry.is_the_project_list(registry.backup_path(listed), listed)
    assert not registry.is_the_project_list(tmp_path / "theme.json", listed)
    assert not registry.is_the_project_list(listed, None)


@pytest.mark.parametrize(
    "fields", [{"notes"}, {"added", "notes"}], ids=["notes", "both"]
)
def test_a_refused_field_with_no_editor_is_not_to_be_set_again(
    tmp_path: Path, fields: set[str]
) -> None:
    """LWSM-1696. Nothing in the app sets `notes`, so the advice could not be
    followed. It still blocks: an import would write the empty value over a good
    one (LWSM-1215)."""
    records = [every_field_record()]
    refused = registry.LoadResult(
        records=records,
        reasons=["refused"],
        rows_refused=0,
        user_fields_refused=frozenset(fields),
    )

    with pytest.raises(RegistryError) as caught:
        registry.export_profile(tmp_path / "saved.json", records, load=refused)

    assert "would erase a good one" in str(caught.value)
    assert "Set it again" not in str(caught.value)
    assert not (tmp_path / "saved.json").exists()
