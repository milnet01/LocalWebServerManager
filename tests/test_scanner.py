"""LWSM-1006 — the Scanner's twenty invariants, and the conformance corpus.

Contract: `docs/specs/LWSM-1006-scanner-detection.md`. Every test here is named
in that spec's § 5 bullet or its § 11 table, except the cases moved in from
`docs/specs/LWSM-1006-conformance.py` — which the spec's Definition of done
requires, since two copies of the patterns would be two sources of truth.

Every test is headless (`testing-overrides.md § T6`) and none of them touches a real
service manager, a real project directory or a real port (`testing-overrides.md § T1`,
`§ T3`): the ports here are strings inside generated files, never bound.
"""

from __future__ import annotations

import dataclasses
import errno
import hashlib
import io
import json
import os
import re
import signal
import stat
import time
import warnings
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

import lwsm
from core_translator import in_capitals
from lwsm import boundedpath, registry, scanner, trust
from lwsm.configfile import quoted
from lwsm.message import shown
from lwsm.scanner import (
    Confidence,
    DetectedProject,
    LauncherKind,
    PortFinding,
    PortRule,
    ScanResult,
    rule_1,
    rule_2,
    strip_comment,
)
from scanner_fixtures import CORPUS, FakeUnits, build_tree, corpus_units

# --------------------------------------------------------------------------
# Shared helpers
# --------------------------------------------------------------------------


def line_port(line: str) -> int | None:
    """One line of a *file*, through the rules in their real order.

    The comment stripper lives here rather than inside the rules because
    `systemctl` property values are exempt from it (§ 4.6), so a rule that
    stripped its own input could not serve both callers.
    """
    text = strip_comment(line)
    found = rule_1(text)
    return found if found is not None else rule_2(text)


def scan_root(root: Path, units: object | None = None, **kwargs: object) -> ScanResult:
    """`scan()` over one root, with a unit lookup that reaches no systemd.

    Never `units=None`: that builds the real adapter, and a test that forgot to
    inject would shell out to the machine's own service manager (`testing-overrides.md
    § T1`).
    """
    return scanner.scan(
        [root], units=units if units is not None else FakeUnits(), **kwargs
    )


def by_name(result: ScanResult) -> dict[str, DetectedProject]:
    return {project.name: project for project in result.projects}


def make_project(
    root: Path, name: str, files: dict[str, str], *executable: str
) -> Path:
    base = root / name
    base.mkdir(parents=True)
    for relative, content in files.items():
        target = base / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    for relative in executable:
        (base / relative).chmod(0o755)
    return base


class Clock:
    """A monotonic clock that advances by a fixed step on every reading.

    Injected so INV-5 is deterministic rather than slow: nothing sleeps, and
    the budget expires after a known number of deadline checks.
    """

    def __init__(self, step: float) -> None:
        self.now = 0.0
        self.step = step

    def __call__(self) -> float:
        value = self.now
        self.now += self.step
        return value


@pytest.fixture(scope="session")
def corpus_tree(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The regression corpus, built once.

    `tmp_path_factory` and not `tmp_path`: the latter is function-scoped, so a
    session-scoped fixture requesting it raises `ScopeMismatch` at *collection*,
    which reads as a collection error rather than as a test failure.
    """
    return build_tree(tmp_path_factory.mktemp("scan_root"))


@pytest.fixture
def opened_paths(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Every path the scanner opens, recorded at its single opener."""
    seen: list[Path] = []
    real = scanner._open_source

    def spy(path: Path) -> int:
        seen.append(Path(path))
        return real(path)

    monkeypatch.setattr(scanner, "_open_source", spy)
    return seen


# --------------------------------------------------------------------------
# INV-9, INV-19 — the port rules, as pure functions
# --------------------------------------------------------------------------

RULE_1_FORMS: tuple[tuple[str, int | None], ...] = (
    ("PORT=8080", 8080),
    ("PORT=${PORT:-8080}", 8080),
    ("--port 5000", 5000),
    ("--port=5000", 5000),
    ("http://localhost:3000/", 3000),
    ("127.0.0.1:9999", 9999),
    ("export PORT=8080", 8080),
    ("TRANSPORT=99", None),
    ("EXPORT=5", None),
    ("APP_PORT=4321", None),
    ("SERVER_PORT = 3000", None),
    ("const viewport = 1280", None),
)

RULE_2_LINES: tuple[tuple[str, int | None], ...] = (
    ("PORT = 8765", 8765),
    ("DEFAULT_PORT = 4322", 4322),
    ("  'server_port': 5000", 5000),
    ('  "port": 5173', 5173),
    ("const PORT = Number(process.env.PROJECT_A_PORT) || 4321", 4321),
    ("export PORT=8080", 8080),
    ("const viewport = 1280", None),
    ("transport = 4", None),
    ("report: 7", None),
    ("export = 5", None),
)


@pytest.mark.parametrize(("line", "expected"), RULE_1_FORMS)
def test_port_rule_1_forms(line: str, expected: int | None) -> None:
    """§ 4.6's twelve lines. Rule 1 runs first, so its looseness costs more:
    an unanchored `PORT=` returns 99 for `TRANSPORT=99` and 4321 for
    `APP_PORT=4321`, which is INV-17's own fixture."""
    assert rule_1(line) == expected


@pytest.mark.parametrize(("line", "expected"), RULE_2_LINES)
def test_port_rule_2_keys(line: str, expected: int | None) -> None:
    """§ 4.6's ten-line table: a key must not merely *end in* `port`."""
    assert rule_2(line) == expected


def _literal_rule_2(line: str) -> int | None:
    """`design.md`'s wording — a key that merely **ends in** `port`.

    Kept as a second implementation on purpose (§ 4.6): the argument for the
    boundary rule stays an *output* of this suite rather than a transcription
    of a table someone may later edit.
    """
    for separator in ("=", ":"):
        left, found, right = line.partition(separator)
        if not found:
            continue
        key = left.strip().strip("'\"").rstrip("'\" \t")
        if not key.lower().endswith("port"):
            continue
        for digits in re.finditer(r"(?<![0-9-])\d{1,5}(?![0-9])", right):
            if scanner.PORT_RANGE[0] <= int(digits.group()) <= scanner.PORT_RANGE[1]:
                return int(digits.group())
    return None


@pytest.mark.parametrize(
    ("line", "literal"),
    [
        ("const viewport = 1280", 1280),
        ("transport = 4", 4),
        ("report: 7", 7),
        ("export = 5", 5),
    ],
)
def test_the_literal_ends_in_port_rule_would_accept_four_more(
    line: str, literal: int
) -> None:
    assert _literal_rule_2(line) == literal
    assert rule_2(line) is None


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("PORT=1", 1),
        ("PORT=65535", 65535),
        # 1-65535, not ADR-0005's 1024 floor: a project may declare 80.
        ("PORT=80", 80),
        ("port=8080", 8080),
        ("Port=8080", 8080),
        ("localhost:3000/health", 3000),
        ("port=${PORT:-8080}", 8080),
        ("--port ", None),
        ("PORT =8080", None),
        ("PORT=${APP_PORT:-8080}", None),
        ("PORT=8080 and --port 9090", 8080),
    ],
)
def test_port_rule_1_shapes_outside_the_table(line: str, expected: int | None) -> None:
    assert rule_1(line) == expected


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("PORT = auto", None),
        ("PORT8080 = x", None),
        ('opts = {"port": 5173}', 5173),
        # The `=` branch wins: `right` is the whole URL, whose first digits are
        # 8080. Partitioning `:` out of `=`'s left side would answer differently.
        ("PORT=http://localhost:8080", 8080),
        ("port=1234", 1234),
        ("PORT\t= 8080", 8080),
        ("server-port: 5000", 5000),
        ("APP_PORT=4321", 4321),
        ("server_port: 5000", 5000),
    ],
)
def test_port_rule_2_shapes_outside_the_table(line: str, expected: int | None) -> None:
    assert rule_2(line) == expected


@pytest.mark.parametrize(
    "line",
    [
        "elif port == 8000:",
        "(port == 8080)",
        "port == 8080",
        "port === 8080",
        "export port == 8080",
    ],
)
def test_rule_2_does_not_read_a_comparison_as_an_assignment(line: str) -> None:
    """LWSM-1561 (03.1): `==` is a test, and the number is not the port."""
    assert rule_2(line) is None


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("port = 8000", 8000),
        ("PORT=3000", 3000),
        ("'server_port': 5000", 5000),
        ("'port' => 8080", 8080),
    ],
)
def test_rule_2_still_reads_a_plain_assignment(line: str, expected: int) -> None:
    assert rule_2(line) == expected


@pytest.mark.parametrize(
    "line",
    [
        "PORT=123456",
        "--port 999999999",
        "localhost:1234567",
        "PORT=0",
        "PORT=65536",
        "--port 70000",
    ],
)
def test_rule_1_never_fabricates_a_port_from_a_longer_number(line: str) -> None:
    """`\\d{1,5}` alone does not *reject* a longer number, it takes the first
    five digits of one — `PORT=123456` returned 12345, which then passed the
    range check. The lookahead is the load-bearing half."""
    assert rule_1(line) is None


@pytest.mark.parametrize(
    "line", ["PORT = 123456", "port: 999999", "MY_PORT=70000", "PORT = 0"]
)
def test_rule_2_never_fabricates_a_port_from_a_longer_number(line: str) -> None:
    """Rule 2 needs the mirror-image guard for a reason rule 1 does not have:
    it *searches*, so an engine that cannot match at the first digit advances
    and matches the tail — ` 123456` returned 23456."""
    assert rule_2(line) is None


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("# PORT=9999 (old)", None),
        ("#  PORT=9999", None),
        ("// PORT = 9999", None),
        ("   # PORT=8080", None),
        ("PORT=8080  # was 9090", 8080),
        # `//` inside a URL is not a comment marker: a marker counts only at
        # line start or after whitespace, and without that single condition the
        # stripper eats `http://localhost:3000` and kills a rule-1 form.
        ("http://localhost:3000/", 3000),
        # `;` is a statement separator in every language this module reads, so
        # it is deliberately NOT a marker — all three of these keep their port.
        ("cd /app ; exec node serve.mjs --port 8080", 8080),
        ('"dev": "cd app ; vite --port 5173"', 5173),
        ("export FOO=1 ; PORT=9000", 9000),
        # Truncated at the quoted `#`, and harmlessly: the key left of the
        # separator is `NAME` either way. Asserting the line survives intact
        # would demand the quote-aware loop § 4.6 rejected.
        ('NAME = "a # b"', None),
        ('opts = {"port": 5173}  # dev', 5173),
    ],
)
def test_a_commented_out_port_is_not_detected(line: str, expected: int | None) -> None:
    assert line_port(line) == expected


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        # LWSM-1190 — the two lines measured in the live population. Both are
        # help text telling the user how to move off a busy port, and both were
        # read as declarations: RetroDB's by rule 1, MAME_Curator's by rule 2.
        ("    'Settings -> System -> Server Port, or PORT=5001 in the',", None),
        (
            """echo "error: PORT='${PORT}' is not valid — expected 1024-65535." >&2""",
            None,
        ),
        # Rule 1's `PORT=N` assigns in command position, and these are the
        # positions. Losing any one of them loses a real launcher.
        ("PORT=8080", 8080),
        ("    PORT=8080", 8080),
        ("export PORT=8080", 8080),
        ("env PORT=8080 node serve.mjs", 8080),
        ("cd /app && PORT=8080 npm start", 8080),
        ("FOO=1 PORT=8080 ./start.sh", 8080),
        ("docker run -e PORT=8080 image", 8080),
        # Rule 2's key is an identifier, alone or behind declarators.
        ("export const DEFAULT_PORT = 4321;", 4321),
        ("'server_port': 5000", 5000),
        ("self.port = 5000", 5000),
        # Untouched: neither guard fires on `--port` or on `localhost:N`, which
        # are not assignments and are ordinary inside a quoted command.
        ('"dev": "vite --port 3000"', 3000),
        ("PORT=http://localhost:8080", 8080),
    ],
)
def test_a_port_inside_prose_is_not_a_declaration(
    line: str, expected: int | None
) -> None:
    """A number in a sentence is advice, not a setting.

    Worse than an unknown port: the app matches status against whoever holds
    the port, so a wrong one reports a running project stopped.
    """
    assert line_port(line) == expected


@pytest.mark.parametrize(
    "line",
    [
        "SERVER_PORT=${SERVER_PORT:-8080}",
        'export PORT="${PORT:-8080}"',
        "export APP_PORT=${APP_PORT:-8080}",
    ],
)
def test_the_shell_default_after_colon_dash_is_the_port(line: str) -> None:
    """review-code 2026-10-08 L04-M4. Rule 1's `${PORT:-N}` form needs a bare,
    unquoted `PORT=`, and rule 2's negative-number guard rejected the `8080`
    after `:-` -- so the quoted form shellcheck recommends, and any other name,
    came back unknown. `:-` is a fallback operator like `||`: the default
    after it is what the program falls back to.

    Dies on `_FALLBACK` without `:-`.
    """
    assert scanner.rule_2(line) == 8080


@pytest.mark.parametrize(
    ("line", "expected"),
    [("PORT = -1", None), ("PORT = 80.80", 80)],
)
def test_a_negative_number_is_not_a_port(line: str, expected: int | None) -> None:
    """`PORT = -1` returned 1, inventing a plausible port from a line that
    declares an impossible one. `PORT = 80.80` still yields 80, which is
    correct — the first whole number on the right is the declaration."""
    assert rule_2(line) == expected


@pytest.mark.parametrize(
    ("rule", "line", "expected"),
    [
        (rule_1, "localhost:99999 ; PORT=8080", 8080),
        (rule_1, "localhost:99999", None),
        (rule_2, "'server_port': 70000, 'port': 5000", 5000),
        (rule_2, "PORT = 70000 5000", 5000),
        (rule_2, "PORT = 70000", None),
    ],
)
def test_an_out_of_range_match_does_not_end_the_scan(
    rule: Callable[[str], int | None], line: str, expected: int | None
) -> None:
    """`finditer`, not `search`: an out-of-range value is not a match and
    scanning resumes after it."""
    assert rule(line) == expected


def test_a_dependency_pair_is_kept_away_from_the_rules_by_scope_not_by_them() -> None:
    """`"get-port": "^7.0.0"` is a real npm package, and rule 2 reads port 7
    out of it. Nothing in the *rules* stops that — § 4.4 is what keeps the
    dependency block from ever being offered to them."""
    assert rule_2('"get-port": "^7.0.0"') == 7
    assert rule_2('"detect-port": "^1.5.1"') == 1


# --------------------------------------------------------------------------
# INV-15 — the matcher's cost at its own bound
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("label", "line"),
    [
        (
            "key at the line cap",
            ("a" * 4088 + "port = 1")[: scanner.MAX_SOURCE_LINE_CHARS],
        ),
        (
            "102 colon fields",
            ":".join(["x" * 40] * 102)[: scanner.MAX_SOURCE_LINE_CHARS],
        ),
    ],
)
def test_the_port_matcher_does_not_backtrack(label: str, line: str) -> None:
    """A 1-second ceiling against measurements of 153 µs and 70 µs — a margin
    of thousands, so a machine slow enough to fail it honestly has a problem
    and a backtracking replacement fails by orders of magnitude.

    **The fixture must contain a separator.** An earlier one was
    `"a" * 4092 + "port"`, which has no `=` and no `:`, so `rule_2` returned
    after two `partition` calls and the regex never ran at all.
    """
    assert "=" in line or ":" in line, "without a separator the regex never runs"
    started = time.perf_counter()
    rule_2(line)
    assert time.perf_counter() - started < 1.0


_TEN_LINES = 10 * scanner.MAX_SOURCE_LINE_CHARS


@pytest.mark.parametrize(
    ("rule", "line"),
    [
        # Every digit sits in a subscript, so every one was checked against
        # every subscript span (LWSM-1463).
        (rule_2, ("PORT = " + "[1]" * 20000)[:_TEN_LINES]),
        # One token holding every `PORT=`, each rejected, so each walked back
        # to the token's start. `a b` keeps rule 2 from accepting the line.
        (rule_1, ("a b.PORT=1." + "PORT=1." * 10000)[:_TEN_LINES]),
    ],
    ids=["subscripts", "one long token"],
)
def test_a_crafted_line_costs_the_rules_linear_time(
    rule: Callable[[str], int | None], line: str
) -> None:
    """LWSM-1463: two shapes whose cost grew with the square of the line.

    Measured 2026-11-04 at the 4096-character cap: 70 ms and 120 ms a line
    before the fix, so a 256 KB file of them took 4.4 s and 7.7 s of the 20 s
    scan budget; about 2 ms after. The fixture is ten times the cap so the two
    differ by orders of magnitude rather than by a hair: a quadratic matcher
    takes about a hundred times as long here, and a linear one about ten.
    INV-15's one-second ceiling then holds with room either side.
    """
    assert rule(line) is None, "the line must be rejected, or the rules stop early"
    started = time.perf_counter()
    rule(line)
    assert time.perf_counter() - started < 1.0


@pytest.mark.parametrize(
    ("pattern", "line"),
    [
        # `;` then spaces and no `$`: the `\s*` either side of `!?` split the
        # run every possible way before giving up.
        (scanner._HOP_KEYWORD.search, (";" + " " * _TEN_LINES)[:_TEN_LINES]),
        # `from` then dots and no `import`: `\.*` and `[\w.]*` both take dots.
        (scanner._PY_IMPORT_LINE.match, ("from " + "." * _TEN_LINES)[:_TEN_LINES]),
    ],
    ids=["hop keyword", "python import"],
)
def test_a_crafted_line_costs_the_hop_patterns_linear_time(
    pattern: Callable[[str], re.Match[str] | None], line: str
) -> None:
    """LWSM-1509: INV-15's bound, for the two patterns the hop walks run on
    every line. Measured at the 4096-character cap before the fix: 74 ms and
    99 ms a line, so 64 such lines took 4.7 s and 6.4 s of the 20 s scan
    budget. Ten times the cap, as above, so quadratic and linear differ by
    orders of magnitude.
    """
    assert pattern(line) is None, "the line must not match, or the search stops early"
    started = time.perf_counter()
    pattern(line)
    assert time.perf_counter() - started < 1.0


# --------------------------------------------------------------------------
# § 4.4 step 3 — reading a port out of a unit's properties
# --------------------------------------------------------------------------


def test_the_environment_prefix_must_be_removed_before_the_rules_see_it() -> None:
    """Split with the prefix left on, the first token is
    `Environment=STATS_PORT=4321`: rule 2 partitions at the first `=` and gets
    the key `Environment`, while rule 1's `PORT=` is preceded by `_`. Neither
    matches, and `project-a` comes back *unknown*."""
    raw = "Environment=STATS_PORT=4321 STATS_REFRESH_HOURS=24"
    assert not any(line_port(token) for token in raw.split())
    value = raw.split("=", 1)[1]
    assert next(p for p in (line_port(t) for t in value.split()) if p) == 4321


def test_an_unsplit_environment_value_hides_a_port_that_is_not_first() -> None:
    """`partition` examines only the FIRST `KEY=` on a line, so a port is
    invisible whenever another variable precedes it — which is ordinary."""
    assert rule_2("STATS_PORT=4321 REFRESH=24") == 4321
    assert rule_2("REFRESH=24 STATS_PORT=4321") is None


def test_exec_start_is_a_record_and_only_its_argv_field_is_scanned() -> None:
    record = (
        "{ path=/usr/bin/node ; argv[]=/usr/bin/node serve.mjs --port 8080 ; pid=0 }"
    )
    argv = scanner._exec_start_argv(record)
    assert argv is not None
    assert rule_1(argv) == 8080
    # The argv FIELD alone: `path=` and `pid=` are systemctl's own keys, not the
    # project's. Asserted on the return value, which is what is scanned; the
    # assertion used to be on `record`, so returning the whole record passed
    # (known-issue-033, LWSM-1324).
    assert argv.strip() == "/usr/bin/node serve.mjs --port 8080"


def test_a_property_value_is_exempt_from_the_comment_stripper() -> None:
    """The stripper is defined over the *lines of a file*; a `#` inside a
    command a property quotes is part of that command."""
    quoted = "argv[]=/bin/sh -c 'x --port 8080 # prod'"
    assert strip_comment(quoted) == "argv[]=/bin/sh -c 'x --port 8080"
    assert rule_1(quoted) == 8080


# --------------------------------------------------------------------------
# INV-8 — a unit name is untrusted input
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "valid"),
    [
        ("project-a.service", True),
        ("app@autostart.service", True),
        ("x.socket", True),
        ("app-ai\\x2dprompts\\x2dtray@autostart.service", True),
        ("--host=evil.example.service", False),
        ("-M.service", False),
        ("has space.service", False),
        ("x.mount", False),
        ("x.service\nevil.service", False),
        # `$` also matches before a trailing newline; only `\Z` refuses this
        # (LWSM-1273). A unit name is the one field `_display` never cleans.
        ("x.service\n", False),
    ],
)
def test_the_unit_name_validator_accepts_only_adr_0003_names(
    name: str, valid: bool
) -> None:
    """The escaped form is the only one `systemctl` accepts, and ADR-0003's
    class as written has no backslash — so a real escaped unit could never
    reach an argv and the unescaping step was dead code."""
    assert scanner.valid_unit_name(name) is valid


def test_the_unit_name_validator_bounds_length() -> None:
    """Asserted against the validator directly: `NAME_MAX` is 255, so no
    candidate directory can carry a 292-character stem and a `scan()`-level
    case would stay green with the `{1,255}` bound deleted."""
    assert scanner.valid_unit_name("a" * 250 + ".service") is True
    assert scanner.valid_unit_name("a" * 300 + ".service") is False


def test_the_show_argv_separates_options_from_the_name() -> None:
    """The argv is built inside the real adapter, which every other test
    replaces with a fake — so without calling the builder directly, an adapter
    shipping no separator at all would keep every parametrisation green."""
    argv = scanner._show_argv("x.service")
    assert argv[-2] == "--"
    assert argv[-1] == "x.service"
    assert all(index < len(argv) - 2 for index, arg in enumerate(argv) if arg == "-p")


@pytest.mark.parametrize(
    ("directory", "unit"),
    [
        ("-M", "-M.service"),
        ("has space", "has space.service"),
        ("mounty", "mounty.mount"),
    ],
    ids=["leading-dash", "embedded-space", "wrong-suffix"],
)
def test_a_hostile_unit_name_is_rejected(
    tmp_path: Path, directory: str, unit: str
) -> None:
    make_project(
        tmp_path, directory, {"start.sh": "#!/bin/sh\nexec true\n"}, "start.sh"
    )
    units = FakeUnits(
        units={
            unit: {
                "LoadState": "loaded",
                "FragmentPath": str(tmp_path / directory / unit),
            }
        }
    )

    result = scan_root(tmp_path, units)

    assert units.property_calls == [], "a rejected name reached an argv"
    assert by_name(result)[directory].kind is LauncherKind.SHELL


@pytest.mark.parametrize(
    ("escaped", "plain"),
    [
        (
            "app-ai\\x2dprompts\\x2dtray@autostart.service",
            "app-ai-prompts-tray@autostart.service",
        ),
        ("project-a.service", "project-a.service"),
    ],
)
def test_a_systemd_escaped_unit_name_is_unescaped_for_the_name_comparison(
    escaped: str, plain: str
) -> None:
    """Two different strings, and the spec has to say which is which:
    `systemctl` accepts only the escaped form, while step 1's comparison needs
    the unescaped one."""
    assert scanner._unescape_unit_name(escaped) == plain


# --------------------------------------------------------------------------
# INV-7 — a unit binds by location, never by name
# --------------------------------------------------------------------------


def test_a_name_match_alone_does_not_bind_a_unit(tmp_path: Path) -> None:
    """`mkdir <scan root>/project-a` — an empty directory with no code in it —
    must not put a row on screen whose Start and Stop drive somebody else's
    service."""
    make_project(
        tmp_path, "project-a", {"start.sh": "#!/bin/sh\nexec true\n"}, "start.sh"
    )
    units = FakeUnits(
        units={
            "project-a.service": {
                "LoadState": "loaded",
                "FragmentPath": "/etc/systemd/user/project-a.service",
                "WorkingDirectory": "",
            }
        }
    )

    result = scan_root(tmp_path, units)

    assert by_name(result)["project-a"].kind is LauncherKind.SHELL
    assert any("not bound to this directory" in reason for reason in result.skipped)


def test_an_absent_working_directory_is_never_resolved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`Path("").resolve()` **is** the current working directory, so resolving
    an absent `WorkingDirectory` makes any name-matched unit bind whenever the
    manager was launched from inside a scan-root project — the attack the check
    exists to stop, arriving through the check itself."""
    candidate = make_project(
        tmp_path, "project-a", {"start.sh": "#!/bin/sh\nexec true\n"}, "start.sh"
    )
    monkeypatch.chdir(candidate)
    units = FakeUnits(
        units={
            "project-a.service": {
                "LoadState": "loaded",
                "FragmentPath": "",
                "WorkingDirectory": "",
            }
        }
    )

    result = scan_root(tmp_path, units)

    assert by_name(result)["project-a"].kind is LauncherKind.SHELL


@pytest.mark.parametrize(
    "prefix", ["", "-", "!"], ids=["bare", "ignore-if-missing", "privileged"]
)
def test_a_systemd_prefixed_working_directory_still_binds(
    tmp_path: Path, prefix: str
) -> None:
    """13 of the 14 real user units on this machine print a `!`-prefixed path.
    Unstripped, the containment check compares a path that cannot exist and
    nothing ever binds."""
    candidate = make_project(
        tmp_path, "project-a", {"serve.mjs": "const PORT = 9999\n"}
    )
    units = FakeUnits(
        units={
            "project-a.service": {
                "LoadState": "loaded",
                "FragmentPath": "",
                "WorkingDirectory": f"{prefix}{candidate}",
            }
        }
    )

    result = scan_root(tmp_path, units)

    assert by_name(result)["project-a"].kind is LauncherKind.SYSTEMD


def test_a_not_found_unit_is_not_confused_with_a_masked_one(tmp_path: Path) -> None:
    """Both exit 0, both print an empty `FragmentPath`, and both fall through to
    launcher rule 1 — so the **reason** is the single observable that separates
    them. Without the asymmetry this test passes against exactly the
    implementation it exists to reject."""
    make_project(tmp_path, "proj", {"start.sh": "#!/bin/sh\nexec true\n"}, "start.sh")

    def scan_with(load_state: str) -> ScanResult:
        units = FakeUnits(
            units={"proj.service": {"LoadState": load_state, "FragmentPath": ""}}
        )
        return scan_root(tmp_path, units)

    masked = scan_with("masked")
    not_found = scan_with("not-found")

    assert any("is masked" in reason for reason in masked.skipped)
    assert not any("proj.service" in reason for reason in not_found.skipped)
    for result in (masked, not_found):
        assert by_name(result)["proj"].kind is LauncherKind.SHELL


def test_a_systemd_project_takes_its_port_from_the_unit(corpus_tree: Path) -> None:
    """`project-a` holds a `serve.mjs` declaring 9999. Without that decoy this
    test passes against an implementation that ignores the unit entirely."""
    result = scan_root(corpus_tree, corpus_units(corpus_tree))

    project = by_name(result)["project-a"]
    assert project.kind is LauncherKind.SYSTEMD
    assert project.unit == "project-a.service"
    assert project.argv == ()
    assert project.port is not None
    assert project.port.port == 4321
    assert project.port.source == "the project-a.service unit"
    # LWSM-1650: what is stored is enough to say it in another language.
    with in_capitals():
        said = shown(registry.said_source(project.port.source))
    assert said == "THE project-a.service UNIT"


@pytest.mark.parametrize(
    ("environment", "expected"),
    [("APP_PORT=4321", 4321), ("", None)],
    ids=["unit-has-a-port", "unit-has-none"],
)
def test_a_systemd_project_reads_no_port_from_its_directory(
    tmp_path: Path, environment: str, expected: int | None
) -> None:
    """INV-17 of LWSM-1006: "not from any file in the project directory"
    (LWSM-1512). The corpus decoy is a `serve.mjs`, which the port-settling
    step never reads; a `.env` and a README it does read. With the unit
    silent the port is unknown, never the file's, and with the unit speaking
    neither file is reported as a conflict."""
    root = build_tree(tmp_path)
    (root / "project-a" / ".env").write_text("PORT=5555\n")
    (root / "project-a" / "README.md").write_text("Open http://localhost:6666\n")
    units = corpus_units(root)
    units.units["project-a.service"]["Environment"] = environment

    project = by_name(scan_root(root, units))["project-a"]

    assert (project.port and project.port.port) == expected
    assert project.port_conflicts == ()


EXEC_START_8080 = (
    "{ path=/usr/bin/node ; argv[]=/usr/bin/node serve.mjs --port 8080 ; pid=0 }"
)


@pytest.mark.parametrize(
    ("environment", "expected"),
    [("", 8080), ("APP_PORT=4321", 4321)],
    ids=["exec-start-alone", "environment-first"],
)
def test_a_systemd_project_reads_exec_start_after_environment(
    corpus_tree: Path, environment: str, expected: int
) -> None:
    """INV-17's second source and its order (LWSM-1398): with no port in
    `Environment=` the unit's `ExecStart=` argv supplies it, and where both
    carry one `Environment=` wins. The other test's unit has no `ExecStart`."""
    units = corpus_units(corpus_tree)
    unit = units.units["project-a.service"]
    unit["Environment"] = environment
    unit["ExecStart"] = EXEC_START_8080

    project = by_name(scan_root(corpus_tree, units))["project-a"]

    assert project.port is not None
    assert project.port.port == expected
    assert project.port.source == "the project-a.service unit"


def test_a_machine_with_no_systemd_scans_normally(tmp_path: Path) -> None:
    """§ 6: `OSError` from either call disables rule 0 for the whole scan and is
    recorded **once**, not once per candidate."""

    class Absent:
        def unit_names(self, timeout: float) -> list[str]:
            raise FileNotFoundError("systemctl")

        def properties(self, unit: str, names, timeout: float) -> dict[str, str]:
            raise AssertionError("rule 0 should be disabled")

    for name in ("one", "two"):
        make_project(tmp_path, name, {"serve.py": "PORT = 8000\n"})

    result = scan_root(tmp_path, Absent())

    assert len(by_name(result)) == 2
    assert sum("systemctl" in reason for reason in result.skipped) == 1
    # The once-recorded reason belongs to the scan (`units_unavailable`), not to
    # whichever candidate happened to be first: counted, it marked "one" alone
    # as not read cleanly, so only that project kept a stale stored port.
    assert [p.read_cleanly for p in result.projects] == [True, True]


# --------------------------------------------------------------------------
# INV-3, INV-4 — reading somebody else's file
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "reader", ["_read_bytes", "_read_lines"], ids=["bytes", "lines"]
)
def test_an_oversized_file_is_refused(tmp_path: Path, reader: str) -> None:
    fat = tmp_path / "start.sh"
    fat.write_bytes(b"x" * (scanner.MAX_SOURCE_FILE_BYTES + 1))
    deadline = scanner.Deadline(expires_at=time.monotonic() + 60, now=time.monotonic)

    with pytest.raises(OSError, match="too large"):
        if reader == "_read_bytes":
            scanner._read_bytes(fat)
        else:
            scanner._read_lines(fat, deadline, lambda _reason: None)


def test_a_file_that_grows_past_the_byte_cap_after_the_check_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LWSM-1273: `_read_lines`' running total counted decoded CHARACTERS
    against a cap stated in BYTES, so multibyte text passed at up to four times
    the cap. The fstat at open is the first bound; this is the one that holds
    when the file grows after it, so the growth happens between the two.
    """
    grows = tmp_path / "start.sh"
    grows.write_text("PORT=1\n", encoding="utf-8")
    real = scanner._checked_descriptor

    def check_then_grow(path: Path) -> int:
        fd = real(path)
        # Two bytes per character: under the cap in characters, over it in bytes.
        chars = scanner.MAX_SOURCE_FILE_BYTES * 3 // 4
        with grows.open("a", encoding="utf-8") as tail:
            tail.write("é" * chars)
        return fd

    monkeypatch.setattr(scanner, "_checked_descriptor", check_then_grow)
    deadline = scanner.Deadline(expires_at=time.monotonic() + 60, now=time.monotonic)

    with pytest.raises(OSError, match="too large"):
        scanner._read_lines(grows, deadline, lambda _reason: None)


def test_an_over_long_line_is_clipped_and_its_tail_not_scanned(tmp_path: Path) -> None:
    """A port declaration past character 4096 of one line is not a declaration
    anyone wrote on purpose — and the discarded remainder is what stops a
    pattern matching half of itself across a chunk boundary."""
    # A form the port rules read anywhere in a line. `PORT=9999` is read only
    # where a command starts, so a scanned tail holding it declared nothing.
    over = "x" * (scanner.MAX_SOURCE_LINE_CHARS + 100) + " --port 9999"
    make_project(
        tmp_path, "proj", {"start.sh": f"#!/bin/sh\n{over}\nexec true\n"}, "start.sh"
    )

    result = scan_root(tmp_path)

    project = by_name(result)["proj"]
    assert project.port is None
    assert project.confidence is Confidence.UNKNOWN


_OVER = "x" * (scanner.MAX_SOURCE_LINE_CHARS + 100) + " --port 9999\n"


@pytest.mark.parametrize(
    ("files", "launcher"),
    [
        ({"start.sh": f"#!/bin/sh\n{_OVER}"}, "start.sh"),
        ({"start.sh": "#!/bin/sh\nexec python3 app.py\n", "app.py": _OVER}, "start.sh"),
        ({"serve.py": "import cfg\n", "cfg.py": _OVER}, "serve.py"),
        (
            {
                "package.json": json.dumps(
                    {
                        "scripts": {
                            "dev": "x" * scanner.MAX_SOURCE_LINE_CHARS + " --port 9999"
                        }
                    }
                )
            },
            "",
        ),
    ],
    ids=["launcher", "exec-hop", "import-hop", "package-script"],
)
def test_a_discarded_line_tail_is_not_a_clean_read(
    tmp_path: Path, files: dict[str, str], launcher: str
) -> None:
    """review-code 2026-11-05 lane-03. The tail of an over-long line is dropped
    by design, but dropping it in silence left `read_cleanly` True, and the
    merge reads a clean `None` as "declares no port". A cut-short read says so.

    Dies on dropping the tail (or clipping the script) without a note.
    """
    make_project(tmp_path, "proj", files, *([launcher] if launcher else []))

    result = scan_root(tmp_path)
    project = by_name(result)["proj"]

    assert project.port is None
    assert project.read_cleanly is False
    assert any("cut short" in reason for reason in result.skipped)


@pytest.mark.parametrize("where", ["launcher", "package-script"])
def test_a_port_number_the_cap_splits_is_not_read(tmp_path: Path, where: str) -> None:
    """LWSM-1672. `--port 8080` with the cap inside the number read as port 80."""
    start = "x" * (scanner.MAX_SOURCE_LINE_CHARS - len(" --port 80")) + " --port 80"
    if where == "launcher":
        make_project(
            tmp_path, "proj", {"start.sh": f"#!/bin/sh\n{start}80\n"}, "start.sh"
        )
    else:
        scripts = json.dumps({"scripts": {"dev": start + "80"}})
        make_project(tmp_path, "proj", {"package.json": scripts})

    assert by_name(scan_root(tmp_path))["proj"].port is None


def test_a_line_exactly_at_the_cap_loses_nothing_and_stays_clean(
    tmp_path: Path,
) -> None:
    """The cap splits a line of exactly `MAX_SOURCE_LINE_CHARS` characters from
    its newline, and that newline is all the discarded part holds. Nothing was
    lost, so nothing is reported."""
    line = "x" * scanner.MAX_SOURCE_LINE_CHARS + "\n"
    make_project(tmp_path, "proj", {"start.sh": f"#!/bin/sh\n{line}"}, "start.sh")

    result = scan_root(tmp_path)

    assert by_name(result)["proj"].read_cleanly is True
    assert not any("cut short" in reason for reason in result.skipped)


def test_a_minified_package_json_is_still_parsed(tmp_path: Path) -> None:
    """A minified `package.json` with 300 devDependencies is 6,252 characters
    on one line. Under a single line-capped reader every one of them would be
    reported as malformed and its project silently dropped."""
    document = json.dumps(
        {
            "scripts": {"dev": "vite --port 5173"},
            "devDependencies": {f"p{index}": "^1.0.0" for index in range(300)},
        }
    )
    assert len(document) > scanner.MAX_SOURCE_LINE_CHARS
    assert "\n" not in document
    make_project(tmp_path, "proj", {"package.json": document})

    project = by_name(scan_root(tmp_path))["proj"]

    assert project.kind is LauncherKind.NODE
    assert project.port is not None
    assert project.port.port == 5173


class _Alarm(BaseException):
    """A `BaseException` so a bare `except Exception` in the code under test
    cannot swallow the guard protecting the assertion."""


def test_a_fifo_launcher_does_not_block(tmp_path: Path) -> None:
    """**The reason is the only observable that separates the two guards.**
    Opened `O_NONBLOCK`, a writer-less FIFO's `readline` returns `''` — EOF,
    not a block — so `O_NONBLOCK` alone satisfies "did not block" while the
    FIFO reads as an *empty file*, and the project is listed with no port
    instead of refused."""
    base = tmp_path / "proj"
    base.mkdir()
    os.mkfifo(base / "start.sh")
    (base / "start.sh").chmod(0o755)

    def fire(signum: int, frame: object) -> None:
        raise _Alarm("the FIFO blocked")

    previous = signal.signal(signal.SIGALRM, fire)
    signal.alarm(10)
    try:
        result = scan_root(tmp_path)
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)

    assert "proj" not in by_name(result)
    assert any("not a regular file" in reason for reason in result.skipped)


def test_a_writer_less_fifo_reads_as_eof_not_as_a_block(tmp_path: Path) -> None:
    """The measurement the test above rests on, kept executable: this is why
    "did not block" is not evidence that the `S_ISREG` check exists."""
    fifo = tmp_path / "start.sh"
    os.mkfifo(fifo)
    descriptor = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
    try:
        assert stat.S_ISREG(os.fstat(descriptor).st_mode) is False
        with os.fdopen(descriptor, "r") as handle:
            assert handle.readline(scanner.MAX_SOURCE_LINE_CHARS) == ""
    except BaseException:
        os.close(descriptor)
        raise


@pytest.mark.parametrize(
    ("document", "raised"),
    [
        ("[" * 20000 + "]" * 20000, RecursionError),
        ("[1,2]", AttributeError),
    ],
    ids=["nested-arrays", "non-object-root"],
)
def test_the_package_json_failure_shapes_are_not_all_value_errors(
    document: str, raised: type[BaseException]
) -> None:
    """Three of `package.json`'s malformed shapes are not `JSONDecodeError`,
    and each would otherwise escape `scan()` as an unhandled exception. This
    pins *why* the parse names `RecursionError` separately."""
    with pytest.raises(raised):
        json.loads(document).get("scripts")
    assert not issubclass(RecursionError, ValueError)


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("nested arrays", "[" * 20000 + "]" * 20000),
        ("non-object root", "[1, 2]"),
        ("scripts is not an object", '{"scripts": 5}'),
        # Reached by rule 3's evidence scan, and the arm an earlier draft
        # missed: `"vite" in 5` raises TypeError, which is neither a
        # ValueError nor a RecursionError, so one hostile package.json took
        # every other project's row with it.
        (
            "dependencies is not an object",
            '{"scripts": {"dev": "vite"}, "dependencies": 5}',
        ),
        (
            "dev is present but invalid",
            '{"scripts": {"dev": "", "start": "node x.js"}}',
        ),
    ],
)
def test_a_hostile_package_json_never_escapes_the_scan(
    tmp_path: Path, name: str, content: str
) -> None:
    make_project(tmp_path, "hostile", {"package.json": content})
    make_project(tmp_path, "innocent", {"serve.py": "PORT = 8000\n"})

    result = scan_root(tmp_path)

    assert "innocent" in by_name(result), f"{name} deleted every other row"


def test_scripts_dev_present_but_invalid_falls_through_to_start(tmp_path: Path) -> None:
    """`dev` can be present and invalid — `""`, `null`, `{}` are all trivially
    plantable — and "dev, else start" alone admits two readings that produce
    two different launchers for the same file."""
    make_project(
        tmp_path,
        "proj",
        {"package.json": '{"scripts": {"dev": "", "start": "node x.js --port 4000"}}'},
    )

    project = by_name(scan_root(tmp_path))["proj"]

    assert project.argv == ("npm", "run", "start")
    assert project.port is not None
    assert project.port.port == 4000


def test_a_mojibake_file_is_a_non_match_not_an_error(tmp_path: Path) -> None:
    """§ 6: a binary `app.py` is not an error, it is a non-match."""
    base = tmp_path / "proj"
    base.mkdir()
    (base / "app.py").write_bytes(bytes(range(256)) * 10)

    project = by_name(scan_root(tmp_path))["proj"]

    assert project.kind is LauncherKind.PYTHON
    assert project.port is None


# --------------------------------------------------------------------------
# INV-1, INV-2, INV-20 — nothing outside the candidate is opened
# --------------------------------------------------------------------------


def test_a_hop_out_of_the_project_is_refused(
    tmp_path: Path, opened_paths: list[Path]
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    secret = tmp_path / "secret.py"
    secret.write_text("PORT = 1234\n", encoding="utf-8")
    make_project(
        root,
        "proj",
        {"start.sh": "#!/bin/sh\nexec python3 ../../secret.py\n"},
        "start.sh",
    )

    project = by_name(scan_root(root))["proj"]

    assert project.port is None
    assert secret.resolve() not in [path.resolve() for path in opened_paths]


def test_a_directory_swapped_for_a_symlink_after_the_hop_check_is_not_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The check and the open must see the same path (LWSM-1332).

    `_accept_hop` resolves the target and checks it is contained; the open
    then re-walks it by name. `O_NOFOLLOW` guards only the last component, so
    an intermediate directory replaced by a symlink between the two was
    followed out of the project. The swap is made through the `_accept_hop`
    seam, so the window is entered rather than raced for.
    """
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "app.py").write_text("PORT = 9999\n", encoding="utf-8")
    make_project(
        root,
        "proj",
        {
            "start.sh": "#!/bin/sh\nexec python3 sub/app.py\n",
            "sub/app.py": "PORT = 1111\n",
        },
        "start.sh",
    )
    sub = root / "proj" / "sub"
    real = scanner._accept_hop
    swapped: list[bool] = []

    def swap_after_check(token, candidate, launcher, base=None):
        result = real(token, candidate, launcher, base)
        if result[0] is not None and not swapped:
            (sub / "app.py").unlink()
            sub.rmdir()
            sub.symlink_to(outside, target_is_directory=True)
            swapped.append(True)
        return result

    monkeypatch.setattr(scanner, "_accept_hop", swap_after_check)

    project = by_name(scan_root(root))["proj"]

    assert swapped, "the hop was never accepted, so the window was never entered"
    assert project.port is None or project.port.port != 9999


def test_a_hop_token_holding_a_nul_byte_does_not_raise(tmp_path: Path) -> None:
    """`os.path.commonpath` accepts a NUL happily, and then `Path.resolve()` and
    `os.open()` both raise **`ValueError`** — not an `OSError`, so § 4.3's
    "any OSError rejects that file and continues" does not catch it."""
    make_project(
        tmp_path,
        "proj",
        {"start.sh": "#!/bin/sh\nexec python3 laun\x00cher.py\n"},
        "start.sh",
    )

    project = by_name(scan_root(tmp_path))["proj"]

    assert project.kind is LauncherKind.SHELL
    assert project.port is None


def test_a_symlinked_launcher_is_refused(tmp_path: Path) -> None:
    """A symlinked `start.sh` opens cleanly, `S_ISREG` returns `True` — it
    describes the *target* — and `os.access(X_OK)` does too. `O_NOFOLLOW` is
    the only guard that refuses it.

    The assertion is on the outside file's **port**, not on the opener: the
    recorded path would be `<project>/start.sh`, which resolves to the outside
    file whether or not it was ever read, so a path comparison there proves
    nothing either way.
    """
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside.sh"
    outside.write_text("PORT=1234\n", encoding="utf-8")
    outside.chmod(0o755)
    base = root / "proj"
    base.mkdir()
    os.symlink(outside, base / "start.sh")

    result = scan_root(root)

    assert "proj" not in by_name(result)
    assert any("start.sh" in reason for reason in result.skipped)
    assert all(project.port is None for project in result.projects)


def test_a_refused_launcher_lets_the_remaining_rules_continue(tmp_path: Path) -> None:
    """Stopping at the first refused file would let anyone able to drop a
    symlink named `start.sh` into a project directory delete that project from
    the manager — a denial of service bought with one file."""
    outside = tmp_path / "outside.sh"
    outside.write_text("PORT=1234\n", encoding="utf-8")
    root = tmp_path / "root"
    root.mkdir()
    base = make_project(
        root, "proj", {"run.sh": "#!/bin/sh\nPORT=8080\nexec true\n"}, "run.sh"
    )
    os.symlink(outside, base / "start.sh")

    project = by_name(scan_root(root))["proj"]

    assert project.argv == ("./run.sh",)
    assert project.port is not None
    assert project.port.port == 8080


def test_a_symlinked_candidate_is_not_scanned(
    tmp_path: Path, opened_paths: list[Path]
) -> None:
    """`os.walk(followlinks=False)` declines to *descend* into a symlinked
    subdirectory but still lists it, and walking one as the top follows it — so
    `followlinks=False` is not the guard at candidate level."""
    root = tmp_path / "root"
    root.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "start.sh").write_text("PORT=1234\n", encoding="utf-8")
    (elsewhere / "start.sh").chmod(0o755)
    os.symlink(elsewhere, root / "proj")

    result = scan_root(root)

    assert result.projects == ()
    assert any("symlink" in reason for reason in result.skipped)
    assert not [path for path in opened_paths if "start.sh" in str(path)]


def test_a_directory_swapped_for_a_symlink_after_the_listing_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`is_symlink` answers from the listing; `resolve` walks the name afresh
    (LWSM-1561, 03.4). The listing here says "plain directory" about what is
    now a symlink, which is the state the swap leaves."""
    root = tmp_path / "root"
    root.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "start.sh").write_text("PORT=1234\n", encoding="utf-8")
    (elsewhere / "start.sh").chmod(0o755)
    os.symlink(elsewhere, root / "proj")
    real_scandir = os.scandir

    class Stale:
        def __init__(self, entry: os.DirEntry[str]) -> None:
            self.name = entry.name
            self.path = entry.path

        def is_symlink(self) -> bool:
            return False

        def is_dir(self, *, follow_symlinks: bool = True) -> bool:
            return True

    class Listing:
        def __init__(self, path: object) -> None:
            self._inner = real_scandir(path)  # type: ignore[call-overload]

        def __enter__(self) -> list[Stale]:
            return [Stale(entry) for entry in self._inner.__enter__()]

        def __exit__(self, *exc: object) -> None:
            self._inner.__exit__(*exc)

    monkeypatch.setattr(scanner.os, "scandir", Listing)

    result = scan_root(root)

    assert result.projects == ()
    assert any("symlink" in reason for reason in result.skipped)


def test_a_utf8_escaped_unit_name_is_unescaped_as_utf8() -> None:
    """`\\xc3\\xa9` is one `\u00e9`, not two Latin-1 characters (03.2)."""
    assert scanner._unescape_unit_name("caf\\xc3\\xa9.service") == "caf\u00e9.service"
    assert scanner._unescape_unit_name("a\\x2db") == "a-b"


def test_nothing_inside_node_modules_is_read(
    tmp_path: Path, opened_paths: list[Path]
) -> None:
    """**The obvious fixture cannot see either constraint.** A `start.sh` that
    declares its own port ends the search file-major before the hop is ever
    resolved, so deleting constraints 3 and 4 leaves such a test green. Both
    fixtures here force the hop."""
    make_project(
        tmp_path,
        "excluded",
        {
            "start.sh": "#!/bin/sh\nexec python3 node_modules/pkg/serve.py\n",
            "node_modules/pkg/serve.py": "PORT = 7777\n",
        },
        "start.sh",
    )
    make_project(
        tmp_path,
        "deep",
        {
            "start.sh": "#!/bin/sh\nexec python3 a/b/c/d.py\n",
            "a/b/c/d.py": "PORT = 7778\n",
        },
        "start.sh",
    )

    found = by_name(scan_root(tmp_path))

    assert found["excluded"].port is None
    assert found["deep"].port is None
    assert not [path for path in opened_paths if "node_modules" in path.parts]


def test_a_hop_target_that_is_itself_a_symlink_is_refused_with_a_reason(
    tmp_path: Path,
) -> None:
    """Constraints 1-5 all pass for an in-project symlink whose target is also
    in-project, and `O_NOFOLLOW` would then refuse it unread — a rejection with
    no reason attached to the thing that caused it."""
    base = make_project(
        tmp_path,
        "proj",
        {
            "start.sh": "#!/bin/sh\nexec python3 launcher.py\n",
            "real.py": "PORT = 6060\n",
        },
        "start.sh",
    )
    os.symlink(base / "real.py", base / "launcher.py")

    result = scan_root(tmp_path)

    assert by_name(result)["proj"].port is None
    assert any("symlink" in reason for reason in result.skipped)


def test_an_unreadable_hop_target_is_escaped_and_clipped_like_its_neighbours(
    tmp_path: Path,
) -> None:
    """INV-18: *"Every reason and every `PortFinding.source` is escaped before it
    is clipped."* This reason was the last one interpolating a raw token, so a
    200-character name carrying `\\x1b` reached the app log and the banner
    intact.

    A **directory** is the trigger: it passes all six of § 4.5's constraints and
    then fails § 4.3's `fstat`, which is the arm that reaches this line.

    The name is 200 characters, so the assertion reddens for `_quoted` being
    removed — watched failing that way. It does **not** redden for
    `MAX_REASON_CHARS` being raised (measured: 400 stays green), because it is
    expressed relative to that constant, which is known-issue-005's shape.
    `scanner`'s copy of the bound is pinned by nothing, unlike `registry`'s.
    """
    name = "\x1b" + "a" * 198 + "\x7f"
    base = make_project(
        tmp_path, "proj", {"start.sh": f"#!/bin/sh\nexec python3 {name}\n"}, "start.sh"
    )
    (base / name).mkdir()

    result = scan_root(tmp_path)

    assert by_name(result)["proj"].port is None
    reasons = [reason for reason in result.skipped if "cannot be read" in reason]
    assert len(reasons) == 1
    assert "\x1b" not in reasons[0]
    assert "\x7f" not in reasons[0]
    # 50 bounds the fixed text around the token — "cannot be read (…)" — which
    # no input can grow.
    assert len(reasons[0]) <= scanner.MAX_REASON_CHARS + 50


def test_a_script_that_execs_its_own_name_cannot_loop(
    tmp_path: Path, opened_paths: list[Path]
) -> None:
    """The hop never re-reads the launcher it came from.

    Counted by opens, because the port alone cannot fail: this launcher
    declares none, so re-reading it returns `None` either way and the guard
    could be deleted with the test green (known-issue-033, LWSM-1324).
    """
    project_dir = make_project(
        tmp_path, "proj", {"start.sh": "#!/bin/sh\nexec python3 start.sh\n"}, "start.sh"
    )

    assert by_name(scan_root(tmp_path))["proj"].port is None
    launcher = (project_dir / "start.sh").resolve()
    opens = [path for path in opened_paths if path.resolve() == launcher]
    assert len(opens) == 1, f"the launcher was opened {len(opens)} times"


@pytest.mark.parametrize(
    ("invocation", "expected"),
    [
        ("exec python3 -u launcher.py", "launcher.py"),
        # FOO, not PORT: `exec env PORT=1 …` is § 4.5's own example, but rule 1
        # would read a port off the launcher's own line and the hop would never
        # be reached — the test would pass without resolving anything.
        ("exec env FOO=1 python3 launcher.py", "launcher.py"),
        ("python3 -m http.server 8080", None),
        ('exec "$DIR/launcher.py"', None),
    ],
)
def test_the_hop_target_is_chosen_by_tokenise_and_select(
    tmp_path: Path, invocation: str, expected: str | None
) -> None:
    """Each of these resolves differently under "the token after the keyword":
    `python3`, `env` and `-m` respectively. This module does not expand shell
    variables and must not start."""
    make_project(
        tmp_path,
        "proj",
        {"start.sh": f"#!/bin/sh\n{invocation}\n", "launcher.py": "PORT = 6161\n"},
        "start.sh",
    )

    project = by_name(scan_root(tmp_path))["proj"]

    assert project.port is None if expected is None else project.port.port == 6161


def test_the_last_invocation_wins_and_a_commented_one_is_not_it(tmp_path: Path) -> None:
    """A script ending `exec python3 new.py` / `# exec python3 old.py (kept for
    reference)` resolves to `old.py` unstripped and `new.py` stripped."""
    make_project(
        tmp_path,
        "proj",
        {
            "start.sh": "#!/bin/sh\nexec python3 new.py\n"
            "# exec python3 old.py (kept)\n",
            "new.py": "PORT = 3131\n",
            "old.py": "PORT = 9191\n",
        },
        "start.sh",
    )

    project = by_name(scan_root(tmp_path))["proj"]

    assert project.port is not None
    assert project.port.port == 3131


def test_the_last_acceptable_token_on_the_line_is_the_hop(tmp_path: Path) -> None:
    """known-issue-027 (LWSM-1324): step 4 takes the LAST token, not the first.

    Both files exist and declare different ports, so the order of the token
    scan is the only thing that decides. The earlier fixtures leaned on
    non-path tokens not existing on disk, where forward and reverse agree.
    """
    make_project(
        tmp_path,
        "proj",
        {
            "start.sh": "#!/bin/sh\nexec node config.js server.js\n",
            "config.js": "const PORT = 4141;\n",
            "server.js": "const PORT = 5252;\n",
        },
        "start.sh",
    )

    project = by_name(scan_root(tmp_path))["proj"]

    assert project.port is not None
    assert project.port.port == 5252


def test_an_option_is_never_the_hop_even_when_a_file_has_its_name(
    tmp_path: Path,
) -> None:
    """known-issue-027 (LWSM-1324): step 3 drops option-shaped tokens.

    A file actually named like the option exists here, so a scan that stopped
    filtering options would read it and report its port.
    """
    make_project(
        tmp_path,
        "proj",
        {
            "start.sh": "#!/bin/sh\nexec node server.js --inspect.js\n",
            "server.js": "const PORT = 5252;\n",
            "--inspect.js": "const PORT = 6363;\n",
        },
        "start.sh",
    )

    project = by_name(scan_root(tmp_path))["proj"]

    assert project.port is not None
    assert project.port.port == 5252


def test_an_interpreter_behind_a_shell_variable_is_still_an_invocation(
    tmp_path: Path,
) -> None:
    """LWSM-1183 — a launcher that resolves its interpreter into a variable and
    then runs `$PYTHON app.py`.

    `\\bpython\\b` does not match `$PYTHON`, so the last line the keyword DID
    match was the assignment `PYTHON=python3`, and the walk tried to open a file
    of that name. Measured live against the author's own tree on 2026-08-24; no
    fixture had this shape, because every one of them spells the interpreter
    out.
    """
    make_project(
        tmp_path,
        "proj",
        {
            "start.sh": "#!/bin/sh\nPYTHON=python3\n$PYTHON app.py\n",
            "app.py": "PORT = 8123\n",
        },
        "start.sh",
    )

    project = by_name(scan_root(tmp_path))["proj"]

    assert project.port is not None
    assert (project.port.port, project.port.source) == (8123, "app.py")


def test_a_shell_assignment_is_never_a_hop_target(
    tmp_path: Path, opened_paths: list[Path]
) -> None:
    """The seam, not the verdict: `NAME=value` is an assignment and cannot name
    a file to run.

    Asserted on the paths opened, because *port unknown* is what the defect
    produced too — from the outside the two are indistinguishable.
    """
    make_project(
        tmp_path,
        "proj",
        {"start.sh": "#!/bin/sh\nPYTHON=python3\n", "app.py": "PORT = 8123\n"},
        "start.sh",
    )

    scan_root(tmp_path)

    assert [path.name for path in opened_paths] == ["start.sh"]


def test_an_invocation_line_yielding_no_hop_falls_back_to_an_earlier_one(
    tmp_path: Path,
) -> None:
    """The "last invocation" is the last one that RESOLVES, not the last line
    carrying the keyword.

    Widening the keyword to reach `$PYTHON` widens what can land last, so a
    trailing line naming no runnable file must not consume the walk. Here that
    line names the launcher itself, which § 4.5 constraint 6 refuses — so the
    fallback is exercised through a refusal rather than a missing file, which is
    the harder of the two paths.
    """
    make_project(
        tmp_path,
        "proj",
        {
            "start.sh": "#!/bin/sh\nexec python3 app.py\n"
            'echo "re-run with python3 start.sh"\n',
            "app.py": "PORT = 7373\n",
        },
        "start.sh",
    )

    project = by_name(scan_root(tmp_path))["proj"]

    assert project.port is not None
    assert project.port.port == 7373


@pytest.mark.parametrize(
    ("last_line", "clean"),
    [
        ("exec python3 main.py", False),
        # A folder is no program, so it hides nothing.
        ("node public", True),
        # A redirect out of the project is an ordinary line, not a failed read.
        ("python3 missing.py >> /var/log/app.log", True),
    ],
    ids=["unreadable file", "folder", "redirect"],
)
def test_a_later_line_whose_file_cannot_be_read_is_told_though_an_earlier_resolves(
    tmp_path: Path, last_line: str, clean: bool
) -> None:
    """LWSM-1640 (review 03.3). The last line is what runs, and its file could not be
    read: the port found on the line above was reported as a clean read."""
    if os.geteuid() == 0:
        pytest.skip("root reads the file whatever its mode")
    base = make_project(
        tmp_path,
        "proj",
        {
            "start.sh": f"#!/bin/sh\npython3 check.py\n{last_line}\n",
            "check.py": "PORT = 7373\n",
            "main.py": "PORT = 8080\n",
        },
        "start.sh",
    )
    (base / "public").mkdir()
    (base / "main.py").chmod(0o000)

    result = scan_root(tmp_path)

    project = by_name(result)["proj"]
    assert project.port is not None and project.port.port == 7373
    assert project.read_cleanly is clean
    told = [reason for reason in result.skipped if "cannot be read" in reason]
    assert len(told) == (0 if clean else 1)
    assert clean or "main.py" in told[0]


def test_a_variable_mentioned_outside_command_position_is_not_an_invocation(
    tmp_path: Path,
) -> None:
    """`$VAR` is a keyword only where a command would start. A line that merely
    MENTIONS a variable — an echo, a usage banner — is not a launch, and reading
    it as one hops to whatever file happens to be named beside it.

    This launcher carries no other invocation, so the wrong reading has nothing
    to fall back to and surfaces as a port that was never declared.
    """
    make_project(
        tmp_path,
        "proj",
        {
            "start.sh": '#!/bin/sh\necho "logs in ${LOG_DIR}, config in settings.py"\n',
            "settings.py": "PORT = 4242\n",
        },
        "start.sh",
    )

    assert by_name(scan_root(tmp_path))["proj"].port is None


def test_a_hop_target_whose_name_holds_an_equals_sign_is_still_followed(
    tmp_path: Path,
) -> None:
    """The assignment guard is anchored on purpose: a shell assignment is
    `NAME=value` from the START of the token. An `=` merely present inside a
    path is an ordinary character, and refusing it would drop a real launcher
    for a reason the user could never guess.
    """
    make_project(
        tmp_path,
        "proj",
        {
            "start.sh": "#!/bin/sh\nexec python3 ./app=1.py\n",
            "app=1.py": "PORT = 5252\n",
        },
        "start.sh",
    )

    project = by_name(scan_root(tmp_path))["proj"]

    assert project.port is not None
    assert project.port.port == 5252


def test_the_refusal_reported_is_the_one_from_the_last_invocation_line(
    tmp_path: Path,
) -> None:
    """Both lines refuse. The walk examines the last one first, and that is the
    launch the user is asking about — reporting the earlier line's reason names
    an invocation that does not run.
    """
    make_project(
        tmp_path,
        "proj",
        {
            "start.sh": "#!/bin/sh\nexec python3 ../outside-first.py\n"
            "exec python3 ../outside-last.py\n"
        },
        "start.sh",
    )

    skipped = scan_root(tmp_path).skipped

    assert any("outside-last.py" in reason for reason in skipped)
    assert not any("outside-first.py" in reason for reason in skipped)


@pytest.mark.parametrize(
    "invocation",
    [
        "exec python3 app.py",
        "exec python3 app.py >> /var/log/app.log",
        "exec python3 app.py --cfg ../shared/conf.ini",
        "exec python3 app.py --cfg node_modules/x/c.json",
    ],
    ids=["control", "log redirect", "outside the project", "excluded directory"],
)
def test_a_refused_token_falls_back_to_the_one_before_it(
    tmp_path: Path, invocation: str
) -> None:
    """§ 4.5 step 4 takes the **last** token that satisfies the six constraints,
    which is not the same as *the last token* — a refused one is one token that
    failed, not the end of the search.

    **The control is what isolates the abort as the only difference**: all four
    lines name `app.py`, and three of them ended in silent under-detection
    because the trailing token was refused. A redirect on the `exec` line is
    ordinary in real launchers.

    INV-20's depth fixture (`exec python3 a/b/c/d.py`) is a single token and
    cannot see this, which is how it survived seven review loops.
    """
    make_project(
        tmp_path,
        "proj",
        {"start.sh": f"#!/bin/sh\n{invocation}\n", "app.py": "PORT = 8123\n"},
        "start.sh",
    )

    project = by_name(scan_root(tmp_path))["proj"]

    assert project.port is not None, invocation
    assert project.port.port == 8123


def test_a_line_whose_every_token_is_refused_still_records_a_reason(
    tmp_path: Path,
) -> None:
    """Falling back must not turn a refusal into silence: with no acceptable
    token anywhere on the line the port is unknown **and** the reason names the
    token that was refused."""
    root = tmp_path / "root"
    root.mkdir()
    (tmp_path / "secret.py").write_text("PORT = 1234\n", encoding="utf-8")
    make_project(
        root,
        "proj",
        {"start.sh": "#!/bin/sh\nexec python3 ../../secret.py\n"},
        "start.sh",
    )

    result = scan_root(root)

    assert by_name(result)["proj"].port is None
    assert any("secret.py" in reason for reason in result.skipped)


# --------------------------------------------------------------------------
# INV-6, INV-10, INV-11, INV-12 — what the Scanner returns
# --------------------------------------------------------------------------

EVERY_MARKER: dict[str, str] = {
    "start.sh": "#!/bin/sh\nexec true\n",
    "package.json": '{"scripts": {"dev": "vite"}}',
    "artisan": "#!/usr/bin/env php\n",
    "bin/rails": "#!/usr/bin/env ruby\n",
    "config/application.rb": "require 'rails/all'\n",
    "manage.py": "#!/usr/bin/env python\n",
    "hugo.toml": "title = 'site'\n",
    "_config.yml": "title: site\n",
    "Gemfile": "gem 'jekyll'\n",
    "site.csproj": '<Project Sdk="Microsoft.NET.Sdk.Web">\n',
    "go.mod": "module example.com/site\n",
    "main.go": "package main\n",
    "composer.json": '{"scripts": {"start": "php -S localhost:8080"}}\n',
    "index.php": "<?php\n",
    "serve.py": "print('hi')\n",
    "serve.mjs": "console.log('hi')\n",
    "compose.yaml": "services:\n  web:\n    ports:\n      - 8080:80\n",
}

# (rule id, its own markers, kind, argv), in the order the rules are tried
# (LWSM-1023 § 4.2). Rule 0's marker is a unit, which the test binds.
MATCH_ORDER: tuple[tuple[str, tuple[str, ...], LauncherKind, tuple[str, ...]], ...] = (
    ("rule-0", (), LauncherKind.SYSTEMD, ()),
    ("rule-1", ("start.sh",), LauncherKind.SHELL, ("./start.sh",)),
    ("rule-5", ("artisan",), LauncherKind.PHP, ("php", "artisan", "serve")),
    (
        "rule-6",
        ("bin/rails", "config/application.rb"),
        LauncherKind.RUBY,
        ("./bin/rails", "server"),
    ),
    (
        "rule-7",
        ("manage.py",),
        LauncherKind.PYTHON,
        ("python3", "manage.py", "runserver"),
    ),
    ("rule-8", ("hugo.toml",), LauncherKind.HUGO, ("hugo", "server")),
    (
        "rule-9",
        ("_config.yml", "Gemfile"),
        LauncherKind.RUBY,
        ("bundle", "exec", "jekyll", "serve"),
    ),
    (
        "rule-10",
        ("site.csproj",),
        LauncherKind.DOTNET,
        ("dotnet", "run", "--project", "site.csproj"),
    ),
    ("rule-11", ("go.mod", "main.go"), LauncherKind.GO, ("go", "run", ".")),
    (
        "rule-12",
        ("composer.json", "index.php"),
        LauncherKind.PHP,
        ("php", "-S", "localhost:8080"),
    ),
    ("rule-2", ("package.json",), LauncherKind.NODE, ("npm", "run", "dev")),
    ("rule-3", ("serve.py",), LauncherKind.PYTHON, ("python3", "serve.py")),
    ("rule-4", ("serve.mjs",), LauncherKind.NODE, ("node", "serve.mjs")),
    (
        "rule-13",
        ("compose.yaml",),
        LauncherKind.COMPOSE,
        ("docker", "compose", "up", "--detach"),
    ),
)


@pytest.mark.parametrize(
    "position", range(len(MATCH_ORDER)), ids=[entry[0] for entry in MATCH_ORDER]
)
def test_launcher_precedence(tmp_path: Path, position: int) -> None:
    """INV-6 of LWSM-1006 and INV-1 of LWSM-1023. Each project carries every
    lower-precedence marker as well, so a rule that fired out of order is
    visible rather than merely possible."""
    _, _, kind, argv = MATCH_ORDER[position]
    drop = {name for _, markers, _, _ in MATCH_ORDER[:position] for name in markers}
    files = {name: body for name, body in EVERY_MARKER.items() if name not in drop}
    candidate = make_project(
        tmp_path,
        "proj",
        files,
        *(name for name in ("start.sh", "bin/rails") if name in files),
    )
    units = FakeUnits()
    if kind is LauncherKind.SYSTEMD:
        units = FakeUnits(
            units={
                "proj.service": {
                    "LoadState": "loaded",
                    "FragmentPath": str(candidate / "proj.service"),
                }
            }
        )

    project = by_name(scan_root(tmp_path, units))["proj"]

    assert project.kind is kind
    assert project.argv == argv


def test_a_candidate_with_no_launcher_is_not_listed(tmp_path: Path) -> None:
    make_project(tmp_path, "notes", {"README.md": "PORT=8080\n"})

    result = scan_root(tmp_path)

    assert result.projects == ()
    assert any("no launcher" in reason for reason in result.skipped)


def test_argv_names_the_alternate_that_actually_matched(tmp_path: Path) -> None:
    """`argv` names whichever alternate matched, not the preferred one — the
    § 4.4 table's column shows the preferred alternate as an example."""
    make_project(tmp_path, "shell", {"run.sh": "#!/bin/sh\nexec true\n"}, "run.sh")
    make_project(tmp_path, "node", {"package.json": '{"scripts": {"start": "node x"}}'})
    make_project(tmp_path, "python", {"app.py": "print('hi')\n"})
    make_project(tmp_path, "mjs", {"serve.js": "console.log(1)\n"})

    found = by_name(scan_root(tmp_path))

    assert found["shell"].argv == ("./run.sh",)
    assert found["node"].argv == ("npm", "run", "start")
    assert found["python"].argv == ("python3", "app.py")
    assert found["mjs"].argv == ("node", "serve.js")


def test_the_launcher_outranks_the_hop_file(tmp_path: Path) -> None:
    """**The fixture line is load-bearing.** `PORT_BASE = 3000` was tried first
    and could not discriminate: rule 1 and rule 2 both return `None` for it, so
    both orderings returned 8080. `SERVER_PORT = 3000` returns 3000 under rule
    2 and `None` under rule 1, which is exactly the shape that separates
    file-major from rule-major."""
    make_project(
        tmp_path,
        "proj",
        {
            "start.sh": "#!/bin/sh\nSERVER_PORT = 3000\nexec python3 launcher.py\n",
            "launcher.py": "--port 8080\n",
        },
        "start.sh",
    )

    project = by_name(scan_root(tmp_path))["proj"]

    assert project.port is not None
    assert project.port.port == 3000, "rule-major would return 8080"


def test_within_one_source_the_scan_is_line_major(tmp_path: Path) -> None:
    """Proximity to the top of the file beats rule precedence, because a
    declaration near the top is the one a human reads as authoritative."""
    make_project(
        tmp_path,
        "proj",
        {"start.sh": "#!/bin/sh\nSERVER_PORT = 3000\nexec node serve.js --port 8080\n"},
        "start.sh",
    )

    project = by_name(scan_root(tmp_path))["proj"]

    assert project.port is not None
    assert project.port.port == 3000


@pytest.mark.parametrize(
    ("files", "executable", "rule", "source", "port"),
    [
        (
            {"start.sh": "#!/bin/sh\nPORT=8080\nexec true\n"},
            ("start.sh",),
            PortRule.EXPLICIT,
            "start.sh",
            8080,
        ),
        ({"serve.py": "PORT = 8765\n"}, (), PortRule.ASSIGNMENT, "serve.py", 8765),
        (
            {"serve.py": "import flask\n"},
            (),
            PortRule.FRAMEWORK_DEFAULT,
            "Flask",
            5000,
        ),
        (
            {
                "start.sh": "#!/bin/sh\nexec python3 lib/launcher.py\n",
                "lib/launcher.py": "PORT = 5055\n",
            },
            ("start.sh",),
            PortRule.ASSIGNMENT,
            "lib/launcher.py",
            5055,
        ),
    ],
    ids=["explicit", "assignment", "framework", "one-hop"],
)
def test_a_finding_reports_the_rule_that_matched(
    tmp_path: Path,
    files: dict[str, str],
    executable: tuple[str, ...],
    rule: PortRule,
    source: str,
    port: int,
) -> None:
    """**Asserting mere presence would be a tautology** — `PortFinding` is a
    frozen dataclass whose `rule` and `source` are required. The one-hop case
    is the only one that proves `source` names the file actually read."""
    make_project(tmp_path, "proj", files, *executable)

    found = by_name(scan_root(tmp_path))["proj"].port

    assert found is not None
    assert (found.port, found.rule, found.source) == (port, rule, source)


# LWSM-1308 — LottoTracker's real `serve.py`, reduced: a usage example in the
# module docstring sits above the real default, and line-major scanning let the
# example win. Measured live 2026-09-25, where it invented a port conflict that
# refused RetroDB's Start.
_USAGE_DOCSTRING = '''"""Serve the app.

    python3 serve.py            # http://127.0.0.1:4322
    PORT=5000 python3 serve.py  # $PORT wins
"""
import os

DEFAULT_PORT = 4322
'''


@pytest.mark.parametrize(
    ("files", "executable", "source"),
    [
        ({"serve.py": _USAGE_DOCSTRING}, (), "serve.py"),
        (
            {
                "start.sh": "#!/bin/sh\nexec python3 lib/app.py\n",
                "lib/app.py": _USAGE_DOCSTRING,
            },
            ("start.sh",),
            "lib/app.py",
        ),
        (
            {
                "serve.py": (
                    "def main():\n"
                    '    """Run it: `localhost:5000` by default."""\n'
                    "    return 1\n"
                    "\n"
                    "PORT = 4322\n"
                )
            },
            (),
            "serve.py",
        ),
    ],
    ids=["module-docstring", "one-hop", "function-docstring"],
)
def test_a_python_docstring_is_prose_and_names_no_port(
    tmp_path: Path, files: dict[str, str], executable: tuple[str, ...], source: str
) -> None:
    """A docstring documents how to override a port; it does not set one."""
    make_project(tmp_path, "proj", files, *executable)

    found = by_name(scan_root(tmp_path))["proj"].port

    assert found is not None
    assert (found.port, found.source) == (4322, source)


def test_a_warning_from_parsing_a_sibling_neither_escapes_nor_changes_the_port(
    tmp_path: Path,
) -> None:
    """LWSM-1466: `ast.parse` on someone else's source warns about `"\\d"`.
    The warning reached stderr once per file read, and under an `error`
    filter, which this suite runs with, it became a `SyntaxError`: the
    docstrings stayed in and the usage example's 5000 won.
    """
    make_project(
        tmp_path, "proj", {"serve.py": _USAGE_DOCSTRING + 'PATTERN = "\\d+"\n'}
    )

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        found = by_name(scan_root(tmp_path))["proj"].port

    assert [str(w.message) for w in caught] == []
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        found_strict = by_name(scan_root(tmp_path))["proj"].port
    assert found is not None and found.port == 4322
    assert found_strict is not None and found_strict.port == 4322


def test_a_string_that_is_not_a_docstring_is_still_read(tmp_path: Path) -> None:
    """Only a bare string STATEMENT is prose. A string bound to a name is data
    a program can use, so the filter must not widen to every string literal."""
    make_project(tmp_path, "proj", {"serve.py": 'x = 1\nURL = """localhost:6001"""\n'})

    found = by_name(scan_root(tmp_path))["proj"].port

    assert found is not None
    assert found.port == 6001


@pytest.mark.parametrize(
    "tail",
    ["def broken(:\n", "x = (1\n" + "+1\n" * 60000 + ")\n"],
    ids=["syntax-error", "too-deep"],
)
def test_a_python_file_that_does_not_parse_is_still_scanned(
    tmp_path: Path, tail: str
) -> None:
    """The docstring filter needs a parse; a file it cannot parse keeps the
    old line scan rather than losing its port, and must not end the batch.
    A long enough expression raises `RecursionError`, not `SyntaxError`, and
    is the case a narrower catch would let escape. (A NUL byte is NOT that
    case on 3.13, where `ast.parse` reports it as a `SyntaxError`.)"""
    make_project(tmp_path, "proj", {"serve.py": "PORT = 8123\n" + tail})

    found = by_name(scan_root(tmp_path))["proj"].port

    assert found is not None
    assert found.port == 8123


def test_the_wrapped_walk_is_bounded_at_one_invocation_and_one_import(
    corpus_tree: Path,
) -> None:
    """The bound moved once, on purpose, and this is where it stopped.

    `project-e` held this assertion until LWSM-1184: its port sits behind a
    wrapper that runs the program and a program that imports its port, and the
    user filed that shape — Contact_List's — as a defect rather than a limit.
    So the corpus now expects `project-e` DETECTED, and `project-e-deep` adds
    one more import to hold the line that is left. An honest limit is still an
    honest limit; a rule that quietly starts guessing past this one is the
    regression this corpus exists to catch.
    """
    project = by_name(scan_root(corpus_tree, corpus_units(corpus_tree)))[
        "project-e-deep"
    ]

    assert project.port is None
    assert project.confidence is Confidence.UNKNOWN


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ({"package.json": '{"scripts": {"dev": "vite"}}'}, 5173),
        (
            {
                "package.json": '{"scripts": {"dev": "x"},'
                ' "devDependencies": {"vite": "^5"}}'
            },
            5173,
        ),
        (
            {
                "package.json": '{"scripts": {"dev": "x"},'
                ' "devDependencies": {"vitest": "^2"}}'
            },
            None,
        ),
        # The script-value half is whole-word too, and this is the case that
        # settled it: a bare substring reports a test runner as a Vite server.
        ({"package.json": '{"scripts": {"dev": "vitest"}}'}, None),
        (
            {"package.json": '{"scripts": {"dev": "./node_modules/.bin/vite --host"}}'},
            5173,
        ),
        ({"serve.py": "import django\n"}, 8000),
        ({"serve.py": "print(1)\n", "manage.py": "print(1)\n"}, 8000),
        ({"serve.py": "import flask\n"}, 5000),
        ({"serve.py": "import flask_login\n"}, None),
        # Launcher rule 7 matches the `manage.py` before rule 4 reaches the
        # `serve.mjs`, so the port is Django's own (LWSM-1023 § 4.2).
        ({"serve.mjs": "console.log(1)\n", "manage.py": "print(1)\n"}, 8000),
    ],
    ids=[
        "vite-script",
        "vite-key",
        "vitest-key",
        "vitest-script",
        "vite-binary-path",
        "django-import",
        "django-manage",
        "flask",
        "flask-login",
        "node-with-manage",
    ],
)
def test_a_framework_default_needs_evidence_the_launcher_can_reach(
    tmp_path: Path, files: dict[str, str], expected: int | None
) -> None:
    """Every evidence test is exact or whole-word, never a substring: `vitest`
    and `@vitejs/plugin-react` both contain `vite`, and `import flask_login`
    contains `import flask`."""
    make_project(tmp_path, "proj", files)

    found = by_name(scan_root(tmp_path))["proj"].port

    assert (found.port if found else None) == expected


def test_a_shell_project_reaches_framework_evidence_only_through_a_py_hop(
    tmp_path: Path,
) -> None:
    """A `start.sh` reading `exec node serve.mjs`, with a stray `manage.py`
    beside it, reached Django's 8000: a Python default fabricated for a project
    that runs no Python."""
    make_project(
        tmp_path,
        "node-wrapper",
        {
            "start.sh": "#!/bin/sh\nexec node serve.mjs\n",
            "serve.mjs": "console.log(1)\n",
            "manage.py": "print(1)\n",
        },
        "start.sh",
    )
    make_project(
        tmp_path,
        "python-wrapper",
        {
            "start.sh": "#!/bin/sh\nexec python3 launcher.py\n",
            "launcher.py": "import django\n",
        },
        "start.sh",
    )

    found = by_name(scan_root(tmp_path))

    assert found["node-wrapper"].port is None
    assert found["python-wrapper"].port is not None
    assert found["python-wrapper"].port.port == 8000


def test_a_detected_project_has_no_user_owned_field() -> None:
    """A merge that wanted to promote scanned content into an executable action
    would have to add the field first, which is a visible change rather than a
    forgotten one.

    `read_cleanly` (LWSM-1309) and `port_conflicts` (LWSM-1121) are facts about
    the scan, not user-owned fields.
    """
    allowed = {
        "path",
        "name",
        "kind",
        "argv",
        "unit",
        "port",
        "port_conflicts",
        "read_cleanly",
    }

    assert {field.name for field in dataclasses.fields(DetectedProject)} == allowed


# --------------------------------------------------------------------------
# INV-2, INV-5, INV-13, INV-16, INV-18 — candidates, budget, and the tree
# --------------------------------------------------------------------------


def test_the_app_does_not_detect_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """**The launcher in the fixture is what makes this falsifiable.** Without
    it the candidate matches no launcher rule, so rejection 5 already keeps it
    out and the test stays green with the self-exclusion guard deleted."""
    base = make_project(
        tmp_path,
        "checkout",
        {"start.sh": "#!/bin/sh\nPORT=8080\nexec true\n", "src/lwsm/__init__.py": ""},
        "start.sh",
    )
    monkeypatch.setattr(lwsm, "__file__", str(base / "src" / "lwsm" / "__init__.py"))

    result = scan_root(tmp_path)

    assert result.projects == ()
    assert any("own directory" in reason for reason in result.skipped)


def test_the_same_directory_reached_twice_is_listed_once(tmp_path: Path) -> None:
    """Two scan roots may overlap, or one may sit inside another. ADR-0005
    makes the absolute path the identity, so two records sharing one is a
    malformed result rather than a merge question."""
    root = tmp_path / "root"
    root.mkdir()
    make_project(root, "proj", {"serve.py": "PORT = 8000\n"})

    result = scanner.scan([root, root], units=FakeUnits())

    assert len(result.projects) == 1
    assert any("already" in reason for reason in result.skipped)


def test_a_missing_scan_root_does_not_blank_the_result(tmp_path: Path) -> None:
    """A missing root is ordinary — an unmounted drive — and must not blank the
    result."""
    good = tmp_path / "good"
    good.mkdir()
    make_project(good, "proj", {"serve.py": "PORT = 8000\n"})

    gone = tmp_path / "gone"
    result = scanner.scan([gone, good], units=FakeUnits())

    assert len(result.projects) == 1
    # As the reason shows it: a long path is clipped.
    assert any(quoted(str(gone)) in reason for reason in result.skipped)


def test_an_unreadable_hop_target_costs_the_port_not_the_project(
    tmp_path: Path,
) -> None:
    """The launcher is readable; only a file it imports is not.

    `_accept_hop` calls `is_symlink()` on the hop target, which re-raises
    EACCES on 3.13, and nothing contained it below `scan()`'s per-candidate
    handler — so the whole project was dropped with "cannot be examined"
    (LWSM-1221). Measured: readable, the project is found with port 8080 from
    `sub/config.py`; with `sub/` at 0o000 it disappears from the list.

    Losing the project is disproportionate to what failed. The project
    directory and its launcher are both perfectly readable — the only thing
    that is not is one file the port might have been in — so the honest result
    is the project listed with its port unknown.

    That is the containment boundary the class needs, and it is why this is
    not a fifth guard on a fifth metadata call: the unit being contained is
    the HOP, not the `is_symlink` inside it.
    """
    if os.geteuid() == 0:
        pytest.skip("root ignores directory permissions, so 0o000 plants nothing")

    make_project(
        tmp_path,
        "proj",
        {"serve.py": "import sub.config\n", "sub/config.py": "PORT = 8080\n"},
        "serve.py",
    )
    locked = tmp_path / "proj" / "sub"
    locked.chmod(0o000)
    try:
        result = scanner.scan([tmp_path], units=FakeUnits())
    finally:
        locked.chmod(0o755)

    assert [project.name for project in result.projects] == ["proj"], (
        "a readable project vanished because one file it imports is not"
    )
    (project,) = result.projects
    assert project.port is None, "the port could not be read, so it is unknown"
    # And it says so. `design.md`: every failure has a visible home — a hop
    # skipped silently is a port reported unknown for no stated reason, which
    # is indistinguishable from a project that simply declares none.
    assert any("cannot be examined" in reason for reason in result.skipped), (
        f"the unreadable hop was skipped without a word: {result.skipped}"
    )


def test_a_project_says_whether_every_file_was_read_cleanly(tmp_path: Path) -> None:
    """LWSM-1309. `port is None` meant only "could not tell", so a rescan could
    never clear a port an older scanner had read wrongly. A project whose
    detection raised no problem now says so, and the merge may read its `None`
    as "declares no port". Any problem keeps the old meaning.

    Two projects, both port-less, differing only in whether one file could be
    read — one alone could not tell "set when clean" from "always set".
    """
    if os.geteuid() == 0:
        pytest.skip("root ignores directory permissions, so 0o000 plants nothing")

    make_project(tmp_path, "plain", {"serve.py": "print('hello')\n"}, "serve.py")
    make_project(
        tmp_path,
        "locked",
        {"serve.py": "import sub.config\n", "sub/config.py": "x = 1\n"},
        "serve.py",
    )
    locked = tmp_path / "locked" / "sub"
    locked.chmod(0o000)
    try:
        found = by_name(scan_root(tmp_path))
    finally:
        locked.chmod(0o755)

    assert found["plain"].port is None and found["locked"].port is None, (
        "precondition: neither project declares a port"
    )
    assert found["plain"].read_cleanly, "a project with nothing unreadable"
    assert not found["locked"].read_cleanly, (
        "a file that could not be read was reported as a clean read"
    )


@pytest.mark.parametrize(
    ("prefix", "accepted"),
    [
        ("", True),
        ("export ", True),
        ("env ", True),
        ("const ", True),
        ("docker run -e ", True),
        ("FOO=1 ", True),
        ("cmd; ", True),
        ("echo ", False),
        ("some.word ", False),
        ("x ", False),
        # TWO spaces, and they are the only shape that can see the whitespace
        # skip at all: the regex consumes the separator, so `match.start()`
        # points AT the single space and the prefix has no trailing
        # whitespace. With two, the prefix keeps one — which is where
        # "skip it" and "take the token with it attached" diverge, and both
        # mutants survived a single-space fixture.
        ("export  ", True),
        ("echo  ", False),
    ],
    ids=lambda value: repr(value) if isinstance(value, str) else str(value),
)
def test_rule_1_reads_the_word_before_the_assignment(prefix: str, accepted) -> None:
    """LWSM-1190's position rule, from both sides.

    `PORT=` assigns only in command position, so what precedes it decides
    whether the number is a declaration or a mention. Only the ACCEPTING half
    was covered: rewriting `_declaration_position` to read backwards
    (LWSM-1222) survived two mutations — dropping the whitespace skip, and
    taking the token with its trailing space attached — because both change
    only which prefixes are REJECTED, and nothing asserted a rejection.

    The trailing space in every prefix is deliberate: it is what those two
    mutants got wrong, and a fixture without it cannot see either.
    """
    found = scanner.rule_1(prefix + "PORT=8080")

    assert (found == 8080) is accepted, f"{prefix!r} before PORT=8080 gave {found!r}"


def _plant_unreadable_directory(root: Path) -> str:
    """A candidate the scanner may list but may not enter.

    Needs no attacker: a root-owned or another user's directory under a scan
    root has this shape. Reaches `Path.exists` / `is_file`, which re-raise
    `EACCES` on 3.13 — `pathlib` swallows only `ENOENT/ENOTDIR/EBADF/ELOOP`.
    """
    if os.geteuid() == 0:
        pytest.skip("root ignores directory permissions, so 0o000 plants nothing")
    base = make_project(root, "aaa-hostile", {"serve.py": "PORT = 8000\n"})
    base.chmod(0o000)
    return "aaa-hostile"


def _plant_long_hop_token(root: Path) -> str:
    """An attacker-authored launcher whose hop token exceeds `NAME_MAX`.

    One line in one file under a scan root: `MAX_SOURCE_LINE_CHARS` is 4096 and
    `NAME_MAX` is 255. Reaches `Path.is_symlink` in `_accept_hop`, a different
    line from the one above, which is why both triggers are carried here.
    """
    make_project(
        root,
        "aaa-hostile",
        {"start.sh": "#!/bin/sh\nexec python3 " + "a" * 3000 + "\n"},
        "start.sh",
    )
    return "aaa-hostile"


@pytest.mark.parametrize(
    ("plant", "listed"),
    [(_plant_unreadable_directory, False), (_plant_long_hop_token, True)],
    ids=["unreadable directory", "hop token longer than NAME_MAX"],
)
def test_one_hostile_candidate_does_not_destroy_the_whole_scan(
    tmp_path: Path, plant: Callable[[Path], str], listed: bool
) -> None:
    """§ 4.3: *"Any `OSError` rejects that file with a reason and continues. A
    permission denial on one project is not a failure of the scan."*

    The hostile candidate sorts **first**, so a scan that gives up on it loses
    every project behind it — which is what shipped: `scan()` caught only
    `_BudgetExpired`, so the caller got no `ScanResult` at all.

    The long hop token costs only the port since review-code 2026-10-01
    (L4-M1): its launcher is readable, so the project is listed with the port
    unknown, as § 4.3 says of a refused hop target.
    """
    hostile = plant(tmp_path)
    for index in range(3):
        make_project(tmp_path, f"good-{index}", {"serve.py": "PORT = 8000\n"})

    try:
        result = scan_root(tmp_path)
    finally:
        (tmp_path / hostile).chmod(0o700)

    good = ["good-0", "good-1", "good-2"]
    assert sorted(by_name(result)) == ([hostile] if listed else []) + good
    if listed:
        assert by_name(result)[hostile].port is None
        assert any("cannot be examined" in reason for reason in result.skipped)
    else:
        assert any(hostile in reason for reason in result.skipped)


def test_the_budget_stops_a_scan_mid_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The deadline is checked inside a file read, before each line — a
    wall-clock check between files cannot interrupt work already under way."""
    make_project(
        tmp_path, "proj", {"start.sh": "#!/bin/sh\n" + "# filler\n" * 300}, "start.sh"
    )
    read: list[str] = []

    class Counting(io.TextIOWrapper):
        def readline(self, size: int = -1) -> str:
            read.append(super().readline(size))
            return read[-1]

    monkeypatch.setattr(io, "TextIOWrapper", Counting)

    # The time runs out once five lines have been read.
    result = scanner.scan(
        [tmp_path],
        units=FakeUnits(),
        now=lambda: 100.0 if len(read) >= 5 else 0.0,
        budget_seconds=1.0,
    )

    assert result.timed_out is True
    assert result.projects == ()
    assert len(read) == 5, "the file was read on past the deadline"


def test_the_budget_stops_a_scan_between_candidates(tmp_path: Path) -> None:
    """The deadline is checked before each candidate. A plain file in a scan
    root is refused without another check, so only that one can stop here."""
    for index in range(10):
        (tmp_path / f"file{index}").write_text("", encoding="utf-8")

    # One reading sets the deadline and one is taken per listed entry, so the
    # time runs out at the first check after the listing.
    result = scanner.scan(
        [tmp_path], units=FakeUnits(), now=Clock(step=1.0), budget_seconds=10.5
    )

    assert result.timed_out is True


def test_listing_a_scan_root_is_inside_the_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LWSM-1273: the whole root was listed and sorted before the first
    deadline check, so a root holding a huge number of entries overran the
    budget by however long listing it took. The check now runs per entry.
    """
    root = tmp_path / "root"
    root.mkdir()
    for index in range(50):
        (root / f"d{index:02}").mkdir()
    listed: list[str] = []
    real = os.scandir

    class CountingScandir:
        def __init__(self, path: object) -> None:
            self._inner = real(path)

        def __enter__(self) -> CountingScandir:
            self._inner.__enter__()
            return self

        def __exit__(self, *exc: object) -> None:
            self._inner.__exit__(*exc)

        def __iter__(self):
            for entry in self._inner:
                listed.append(entry.name)
                yield entry

    monkeypatch.setattr(scanner.os, "scandir", CountingScandir)

    # The clock runs out the moment the first entry has been listed.
    result = scan_root(root, now=lambda: 100.0 if listed else 0.0, budget_seconds=1)

    assert result.timed_out is True
    assert len(listed) < 50, "the listing ran to the end before the budget was read"


def test_a_directory_name_that_is_not_valid_utf8_produces_an_encodable_name(
    tmp_path: Path,
) -> None:
    """`os.scandir` returns undecodable bytes as lone surrogates through
    `surrogateescape`, and `_display`'s character class covered C0 and C1 but
    not `\\ud800-\\udfff`.

    **The observable is worse than a crash**: `logging` catches its own encode
    failure, so the record is dropped with a traceback on stderr and the app
    keeps running. `json.dumps(...).encode()` — which LWSM-1007 is about to do
    to persist this list — raises instead.
    """
    raw = os.fsencode(tmp_path) + b"/bad\xff\xfename"
    os.mkdir(raw)
    with open(raw + b"/serve.py", "wb") as handle:
        handle.write(b"PORT = 8000\n")

    result = scan_root(tmp_path)

    assert len(result.projects) == 1
    name = result.projects[0].name
    assert name.encode("utf-8")
    assert json.dumps(name).encode("utf-8")


def test_the_source_of_a_port_finding_is_sanitised_like_a_reason(
    tmp_path: Path,
) -> None:
    """INV-18's second clause. `PortFinding.source` reaches the app log and the
    banner exactly as a reason does, and it is a filename out of somebody
    else's tree.

    Asserted separately from the reason clause on purpose: one test covering
    both goes green again the moment one regresses and the other does not.
    """
    name = "ev\x7fil\x1b[31m.py"
    make_project(
        tmp_path,
        "proj",
        {"start.sh": f"#!/bin/sh\nexec python3 {name}\n", name: "PORT = 5151\n"},
        "start.sh",
    )

    project = by_name(scan_root(tmp_path))["proj"]

    assert project.port is not None
    assert project.port.port == 5151
    assert "\x1b" not in project.port.source
    assert "\x7f" not in project.port.source


def test_the_budget_signal_is_not_an_oserror() -> None:
    """The structural half of the guarantee its docstring claims.

    `_read_project_file`, `_match_node_package` and `scan()` itself all carry
    `except OSError` blocks that exist to keep one bad file from ending a scan.
    An `OSError`-derived budget signal is swallowed by every one of them, so the
    project's own named trap applies here too: `TimeoutError` subclasses
    `OSError`, which is how a `SIGALRM` guard once satisfied the
    `pytest.raises(OSError)` it existed to protect.
    """
    assert not issubclass(scanner._BudgetExpired, OSError)


def test_the_invocation_walk_checks_the_budget_in_its_own_loop(
    tmp_path: Path,
) -> None:
    """The walk over a launcher's tokens was free, and the budget only
    reappeared at the NEXT candidate.

    The only deadline check on this path lives inside `_read_lines`, which a
    token naming nothing never reaches — so every `_accept_hop` (a `resolve`
    plus an `open` attempt) ran unbudgeted. Measured with a real clock: a
    20,000-line launcher of `node a` took 2,326 ms against a 10 ms budget,
    238x over, and reported `timed_out=False`. After: 38.9 ms (LWSM-1223).

    ONE line with many tokens, deliberately. The launcher's own read is
    checked per line already, so a many-LINE fixture expires in the read and
    proves nothing about the walk; a single 4,096-character line is read in
    one step and then walked 2,000 times. It is also why the check is per
    token rather than per line — a per-line check still left this shape
    running 107 ms against the same 10 ms budget.
    """
    make_project(
        tmp_path,
        "proj",
        {"start.sh": "#!/bin/sh\nnode " + "a " * 2000 + "\n"},
        "start.sh",
    )

    result = scanner.scan(
        [tmp_path], units=FakeUnits(), now=Clock(step=0.001), budget_seconds=0.5
    )

    assert result.timed_out is True, (
        "the walk ran to completion without ever asking the budget"
    )
    assert result.projects == ()


def test_a_budget_expiring_inside_the_import_walk_abandons_the_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`_BudgetExpired` states the rule this call site broke.

    "The candidate in progress is abandoned rather than rejected, because
    reporting what was read so far would hand the caller an honest-looking
    *unknown* the project never earned — and LWSM-1007 is about to persist
    that list." The import walk instead `return None`d on expiry (LWSM-1220).

    Measured, and WORSE than filed: the project was listed with `port=None`
    **and `timed_out` came back False**, so the caller was also told the list
    was the whole truth. Only the walk's own guard produces that pair — an
    expiry noticed two lines later inside `_read_lines` raises and is handled
    correctly. One budget, two answers, by which line of the same function
    noticed first.

    The clock runs out as the walk begins: with time left this fixture finds
    8080 in `config.py`, so the expiry is all that can stop it.
    """
    make_project(
        tmp_path,
        "proj",
        {"serve.py": "import config\n", "config.py": "PORT = 8080\n"},
        "serve.py",
    )
    walked: list[Path] = []
    walk = scanner._walk_imports

    def spy(candidate: Path, *args: Any) -> object:
        walked.append(candidate)
        return walk(candidate, *args)

    monkeypatch.setattr(scanner, "_walk_imports", spy)

    result = scanner.scan(
        [tmp_path],
        units=FakeUnits(),
        now=lambda: 100.0 if walked else 0.0,
        budget_seconds=1.0,
    )

    assert walked, "the import walk was never reached"
    assert result.timed_out is True, (
        "the scan reported itself complete after abandoning a port lookup"
    )
    assert result.projects == (), (
        "a project was listed with an unknown port it never earned"
    )


def test_a_budget_expiring_inside_a_read_still_reports_a_timeout(
    tmp_path: Path,
) -> None:
    """The observable half, and the one that fails first: with a single
    candidate the per-candidate check has already passed, so expiry can only
    happen **inside** `_read_lines` — where a swallowed signal makes a truncated
    scan report itself complete.

    A caller told `timed_out=False` is told the project list is the whole truth
    when it is partial, and LWSM-1007 is about to persist that list.
    """
    make_project(
        tmp_path,
        "proj",
        {"start.sh": "#!/bin/sh\n" + "# filler\n" * 200 + "PORT=8080\n"},
        "start.sh",
    )

    result = scanner.scan(
        [tmp_path], units=FakeUnits(), now=Clock(step=0.1), budget_seconds=1.0
    )

    assert result.timed_out is True
    assert result.projects == ()


def test_matching_the_lines_read_is_inside_the_budget(tmp_path: Path) -> None:
    """LWSM-1463: the budget was checked while a file was READ, and not
    while the port rules ran over what was read, so a file that read quickly
    and matched slowly ran unbudgeted.

    The clock moves once per check. Reading 300 lines takes about 300 of the
    500 checks the budget allows, so the scan times out only if the rules ask
    the budget per line too.
    """
    make_project(
        tmp_path,
        "proj",
        {"start.sh": "#!/bin/sh\n" + "# filler\n" * 300},
        "start.sh",
    )

    result = scanner.scan(
        [tmp_path], units=FakeUnits(), now=Clock(step=0.001), budget_seconds=0.5
    )

    assert result.timed_out is True, "the rules ran without asking the budget"
    assert result.projects == ()


def test_a_scan_within_its_budget_does_not_claim_a_timeout(corpus_tree: Path) -> None:
    """`timed_out` means *the scan deadline expired*, never *a subprocess was
    slow* — so a clean run must not set it."""
    assert scan_root(corpus_tree, corpus_units(corpus_tree)).timed_out is False


def _snapshot(root: Path) -> dict[str, tuple[str, int, int]]:
    """`(sha256, mtime_ns, mode)` per path — the hash and not just the size,
    because a same-length overwrite is exactly the mutation a size comparison
    cannot see."""
    found: dict[str, tuple[str, int, int]] = {}
    for directory, _dirnames, filenames in os.walk(root):
        for name in filenames:
            path = Path(directory) / name
            info = path.lstat()
            digest = (
                hashlib.sha256(path.read_bytes()).hexdigest()
                if stat.S_ISREG(info.st_mode)
                else ""
            )
            found[str(path.relative_to(root))] = (
                digest,
                info.st_mtime_ns,
                info.st_mode,
            )
    return found


def test_a_scan_leaves_the_tree_untouched(corpus_tree: Path) -> None:
    before = _snapshot(corpus_tree)

    scan_root(corpus_tree, corpus_units(corpus_tree))

    assert _snapshot(corpus_tree) == before


def test_the_reason_list_is_capped_and_says_so(tmp_path: Path) -> None:
    """**The suppressed-count entry is asserted separately from the cap**,
    because a cap with no tail reads exactly like completeness."""
    unusable = scanner.MAX_SKIP_REASONS * 3
    for index in range(unusable):
        (tmp_path / f"empty-{index:04d}").mkdir()

    result = scan_root(tmp_path)

    assert len(result.skipped) == scanner.MAX_SKIP_REASONS + 1
    assert result.skipped[-1] == (
        f"and {unusable - scanner.MAX_SKIP_REASONS} more problem(s), not shown"
    )


def test_files_and_hidden_entries_do_not_spend_the_folders_budget(
    tmp_path: Path,
) -> None:
    """LWSM-1384. Plain files sort before the folder here, so under one shared
    budget they fill it and the folder's reason falls into the uncounted tail
    — the shape measured on a real root, 40 of 100 lines hidden by the
    first-run dialog. Each kind now has its own budget and its own tail."""
    files = scanner.MAX_SKIP_REASONS + 50
    for index in range(files):
        (tmp_path / f"a-{index:04d}.txt").write_text("")
    (tmp_path / "zzz-real-folder").mkdir()

    result = scan_root(tmp_path)

    assert "'zzz-real-folder': no launcher matched" in result.skipped
    assert "and 50 more file(s) and hidden folder(s), not shown" in result.skipped
    assert not any(r.endswith("more problem(s), not shown") for r in result.skipped)


def test_a_dot_folder_spends_the_minor_budget_too(tmp_path: Path) -> None:
    """Every reason about a dot-named entry, not only "is not a directory",
    is one the dialog hides — so it is counted against that budget."""
    for index in range(scanner.MAX_SKIP_REASONS + 1):
        (tmp_path / f".hidden-{index:04d}").mkdir()
    (tmp_path / "zzz-real-folder").mkdir()

    result = scan_root(tmp_path)

    assert "'zzz-real-folder': no launcher matched" in result.skipped
    assert "and 1 more file(s) and hidden folder(s), not shown" in result.skipped


def test_the_suppressed_count_is_absent_when_nothing_was_suppressed(
    tmp_path: Path,
) -> None:
    (tmp_path / "empty").mkdir()

    result = scan_root(tmp_path)

    assert len(result.skipped) == 1
    assert "not shown" not in result.skipped[0]


def test_a_newline_in_a_directory_name_cannot_forge_a_log_record(
    tmp_path: Path,
) -> None:
    """A Linux filename may contain a newline, which is the forged-log-record
    defect LWSM-1078 closed — and it arrives by **two** paths: the reason for a
    rejected candidate, and `DetectedProject.name` for one that survives
    detection."""
    forged = "evil\nPORT=1 detected"
    (tmp_path / forged).mkdir()
    make_project(tmp_path, f"{forged}-live", {"serve.py": "PORT = 8000\n"})

    result = scan_root(tmp_path)

    assert result.skipped
    assert not any("\n" in reason for reason in result.skipped)
    assert not any("\n" in project.name for project in result.projects)


def test_a_reason_is_clipped_as_well_as_escaped(tmp_path: Path) -> None:
    """Clipping bounds how *long* each reason is; `MAX_SKIP_REASONS` bounds how
    many. `registry.py` shipped the first and needed LWSM-1115 for the second."""
    (tmp_path / ("n" * 200)).mkdir()

    result = scan_root(tmp_path)

    assert all(len(reason) < scanner.MAX_REASON_CHARS + 60 for reason in result.skipped)


def test_a_display_name_is_clipped(tmp_path: Path) -> None:
    # 200 and not more: `NAME_MAX` is 255 on this filesystem, so a longer
    # directory name cannot be created at all and the test would measure
    # `mkdir` rather than the clip.
    make_project(tmp_path, "n" * 200, {"serve.py": "PORT = 8000\n"})

    result = scan_root(tmp_path)

    assert len(result.projects[0].name) == scanner.MAX_DISPLAY_NAME_CHARS


def test_a_launcher_without_the_execute_bit_records_why_it_was_skipped(
    corpus_tree: Path,
) -> None:
    """The corpus fixture asserts the *fall-through* (rule 2 wins); this asserts
    the reason, so a `start.sh` the user can see is not silently ignored.

    Running it would otherwise fail at spawn time with a message about a file
    the user never chose.
    """
    result = scan_root(corpus_tree, corpus_units(corpus_tree))

    assert any("start.sh is not executable" in reason for reason in result.skipped)


# --------------------------------------------------------------------------
# The acceptance test the roadmap names
# --------------------------------------------------------------------------


@pytest.mark.parametrize("fixture", CORPUS, ids=[project.name for project in CORPUS])
def test_every_fixture_project_is_detected_as_expected(
    corpus_tree: Path, fixture: object
) -> None:
    """Named for the corpus rather than for seven, since the tree already holds
    more and grows with every mis-detection. Asserts launcher **and** port,
    including the *unknown* cases."""
    result = scan_root(corpus_tree, corpus_units(corpus_tree))

    project = by_name(result).get(fixture.name)
    if fixture.kind is None:
        assert project is None, fixture.why
        return
    assert project is not None, f"{fixture.name} was not detected ({fixture.why})"
    assert project.path == (corpus_tree / fixture.name).resolve()
    assert project.kind is fixture.kind
    assert project.argv == fixture.argv
    assert project.unit == fixture.unit
    if fixture.port is None:
        assert project.port is None, fixture.why
        assert project.confidence is Confidence.UNKNOWN
    else:
        assert project.port is not None, fixture.why
        assert (project.port.port, project.port.rule, project.port.source) == (
            fixture.port,
            fixture.rule,
            fixture.source,
        )
        assert project.confidence is Confidence.DETECTED


# --------------------------------------------------------------------------
# LWSM-1155 — § 4.5's one hop, taken along an import
# --------------------------------------------------------------------------


def test_a_node_launcher_reaches_a_port_one_import_away(
    tmp_path: Path, opened_paths: list[Path]
) -> None:
    """The shape of the project that motivated the item, measured 2026-08-20.

    Its `serve.mjs` carries eight imports — five bare (`node:http`, ...) and
    three relative — and the port is in the third relative one. Two things that
    fixture pins which a one-import fixture cannot. The bare specifiers must
    never be hopped to at all, proven on the seam rather than on the verdict:
    a `node:fs/promises` that resolves to nothing still returns `port=None`,
    so the verdict alone cannot tell "refused" from "read and found nothing".
    And the winner is the first import that **yields a port**, not the first
    that can be read — `./stats.mjs` is readable and declares nothing.
    """
    root = tmp_path / "root"
    root.mkdir()
    make_project(
        root,
        "hub",
        {
            "serve.mjs": (
                'import { createServer } from "node:http";\n'
                'import { readFile } from "node:fs/promises";\n'
                'import { generate } from "./stats.mjs";\n'
                'import { resolveAuth } from "./lib/github.mjs";\n'
                'import { resolvePort } from "./lib/port.mjs";\n'
            ),
            "stats.mjs": "export function generate() { return 1; }\n",
            "lib/github.mjs": "export function resolveAuth() { return null; }\n",
            "lib/port.mjs": "export const DEFAULT_PORT = 4321;\n",
        },
    )

    project = by_name(scan_root(root))["hub"]

    assert project.port is not None
    assert project.port.port == 4321
    assert project.port.rule is PortRule.ASSIGNMENT
    # INV-11: `source` names the file actually read, never the launcher that
    # pointed at it.
    assert project.port.source == "lib/port.mjs"
    opened = {path.name for path in opened_paths}
    assert "port.mjs" in opened
    assert not {name for name in opened if name.startswith("node:")}
    assert "http" not in opened
    assert "promises" not in opened


def test_a_bare_specifier_is_never_resolved_to_a_path(
    tmp_path: Path, opened_paths: list[Path]
) -> None:
    """Relative specifiers only — the rule that keeps the hop out of
    `node_modules` on every Node project.

    Asserted on the seam, because `express` names no file in the fixture either
    way: a verdict of `port=None` is what a *refused* specifier and a *missing*
    one both produce, so only the opener separates them. The decoy carries a
    port so that resolving it would be visible.
    """
    root = tmp_path / "root"
    root.mkdir()
    make_project(
        root,
        "bare",
        {
            "serve.mjs": (
                'import express from "express";\n'
                'import { readFile } from "node:fs/promises";\n'
            ),
            "express.mjs": "const PORT = 7777\n",
            "express": "const PORT = 7777\n",
        },
    )

    project = by_name(scan_root(root))["bare"]

    assert project.port is None
    assert "express" not in {path.name for path in opened_paths}
    assert "express.mjs" not in {path.name for path in opened_paths}


def test_the_word_import_inside_a_string_is_not_an_import(
    tmp_path: Path, opened_paths: list[Path]
) -> None:
    """`\\bimport\\b` matches inside `not-an-import`, because `-` is a word
    boundary — so a keyword test that only asks whether the word is *present*
    hops on any line carrying it beside a relative-looking path.

    Found 2026-08-20 by reading every hit the new matcher produced over the
    author's real projects, not by a fixture: the first draft returned
    `./not-an-import` here. The keyword has to be in statement position.
    """
    root = tmp_path / "root"
    root.mkdir()
    make_project(
        root,
        "decoy",
        {
            "serve.mjs": (
                'console.log("./not-an-import.mjs");\n'
                'throw new Error("failed to require ./nope.mjs");\n'
            ),
            "not-an-import.mjs": "const PORT = 7777\n",
            "nope.mjs": "const PORT = 7778\n",
        },
    )

    project = by_name(scan_root(root))["decoy"]

    assert project.port is None
    assert not {path.name for path in opened_paths} & {
        "not-an-import.mjs",
        "nope.mjs",
    }


def test_an_import_wrapped_over_lines_is_followed_like_a_one_line_one(
    tmp_path: Path,
) -> None:
    """LWSM-1694. A formatter wraps a long import, so the relative path sits on
    the line that closes the braces and names no keyword: the next Rescan lost
    the project's port.
    """
    root = tmp_path / "root"
    root.mkdir()
    spellings = {
        "one-line": 'import { host, port } from "./lib/port.mjs";\n',
        "wrapped": 'import {\n  host,\n  port,\n} from "./lib/port.mjs";\n',
        "last-name": "import {\n  host,\n  port as p } from './lib/port.mjs';\n",
        "exported": 'export {\n  port,\n} from "./lib/port.mjs"; // kept\n',
    }
    for name, text in spellings.items():
        make_project(
            root,
            name,
            {"serve.mjs": text, "lib/port.mjs": "export const DEFAULT_PORT = 4321;\n"},
        )

    found = by_name(scan_root(root))

    assert {
        name: found[name].port and found[name].port.port for name in spellings
    } == dict.fromkeys(spellings, 4321)


@pytest.mark.parametrize(
    "line",
    [
        "console.log(\"wrap it: } from './decoy.mjs'\");",
        '// } from "./decoy.mjs"',
        '/* import {a\n * } from "./decoy.mjs"\n */',
        'const range = {} + from + "./decoy.mjs";',
    ],
    ids=["string", "line comment", "block comment", "a name called from"],
)
def test_the_end_of_a_wrapped_import_in_a_string_or_comment_is_not_one(
    tmp_path: Path, opened_paths: list[Path], line: str
) -> None:
    """LWSM-1694. The closing line counts only where nothing but imported names
    stands before its brace. Dies on dropping that anchor."""
    root = tmp_path / "root"
    root.mkdir()
    make_project(
        root,
        "decoy",
        {"serve.mjs": line + "\n", "decoy.mjs": "const PORT = 7777\n"},
    )

    assert by_name(scan_root(root))["decoy"].port is None
    assert "decoy.mjs" not in {path.name for path in opened_paths}


def test_a_parent_relative_python_import_is_not_rewritten_to_the_root(
    tmp_path: Path, opened_paths: list[Path]
) -> None:
    """`from ..up import x` names a PARENT package, which is outside the project
    by construction — constraint 1's case.

    The draft stripped the leading dots to build the path, which turned it into
    a root-level `up.py`: not a refusal but a **different file**, read and
    believed. That is worse than missing the port, and no fixture asked for it —
    reading every hit is what showed it.
    """
    root = tmp_path / "root"
    root.mkdir()
    make_project(
        root,
        "parent",
        {
            "serve.py": "from ..up import thing\n",
            "up.py": "PORT = 7777\n",
        },
    )

    project = by_name(scan_root(root))["parent"]

    assert project.port is None
    assert "up.py" not in {path.name for path in opened_paths}


def test_stdlib_imports_do_not_spend_the_hop_budget(
    tmp_path: Path, opened_paths: list[Path]
) -> None:
    """A miss must not count against `MAX_IMPORT_HOPS`.

    Measured 2026-08-20 against a real Flask launcher: it yields 95 specifiers
    whose first eight are all stdlib, and a launcher puts its stdlib imports
    above its local ones. So counting the misses spends the entire budget
    before the first in-project module is reached — the cap would have made the
    Python half detect nothing at all, on every realistic file.

    `MAX_IMPORT_HOPS` is not restated here: the fixture derives its own padding
    from the constant, so a bump cannot leave this test asserting a stale bound.
    """
    padding = "".join(
        f"import nonexistent_stdlib_{i}\n" for i in range(scanner.MAX_IMPORT_HOPS + 4)
    )
    root = tmp_path / "root"
    root.mkdir()
    make_project(
        root,
        "flasky",
        {
            "serve.py": padding + "from settings import PORT\n",
            "settings.py": "PORT = 4321\n",
        },
    )

    project = by_name(scan_root(root))["flasky"]

    assert project.port is not None
    assert project.port.port == 4321
    assert project.port.source == "settings.py"
    assert "settings.py" in {path.name for path in opened_paths}


def test_the_import_hop_reads_at_most_MAX_IMPORT_HOPS_files(
    tmp_path: Path, opened_paths: list[Path]
) -> None:
    """The other half of the budget: a launcher importing many *readable*
    in-project modules stops.

    Every module here exists and declares nothing, so nothing short-circuits the
    walk — which is what makes the count the assertion. Without the bound a
    hostile launcher decides how many of its files this scan reads.
    """
    modules = {f"m{i}.py": "VALUE = 1\n" for i in range(scanner.MAX_IMPORT_HOPS + 5)}
    imports = "".join(f"import m{i}\n" for i in range(scanner.MAX_IMPORT_HOPS + 5))
    root = tmp_path / "root"
    root.mkdir()
    make_project(root, "many", {"serve.py": imports, **modules})

    project = by_name(scan_root(root))["many"]

    assert project.port is None
    hopped = [path.name for path in opened_paths if path.name.startswith("m")]
    assert len(hopped) == scanner.MAX_IMPORT_HOPS


def test_a_walk_stopped_at_the_hop_cap_is_not_a_clean_read(tmp_path: Path) -> None:
    """review-code 2026-10-08 L04-M3. The walk stopped at `MAX_IMPORT_HOPS`
    without a word, so a port in the ninth module came back `None` with
    `read_cleanly` True -- and the merge reads a clean `None` as "declares no
    port" and may drop a stored one. A capped walk is cut short.

    Dies on returning at the cap without noting it.
    """
    modules = {f"m{i}.py": "VALUE = 1\n" for i in range(scanner.MAX_IMPORT_HOPS)}
    modules["late.py"] = "PORT = 4321\n"
    imports = "".join(f"import m{i}\n" for i in range(scanner.MAX_IMPORT_HOPS))
    root = tmp_path / "root"
    root.mkdir()
    make_project(root, "many", {"serve.py": imports + "import late\n", **modules})

    result = scan_root(root)
    project = by_name(result)["many"]

    assert project.port is None
    assert project.read_cleanly is False
    assert any("import" in reason and "many" in reason for reason in result.skipped)


def test_a_framework_import_inside_a_docstring_invents_no_default(
    tmp_path: Path,
) -> None:
    """review-code 2026-10-08 L04-L1. The framework check read the lines with
    docstrings left in, so a module docstring showing `from flask import
    Flask` as an example gave a project with no Flask app Flask's 5000. An
    import inside a docstring does not run.

    Dies on passing the unblanked lines to `_python_framework`.
    """
    root = tmp_path / "root"
    root.mkdir()
    make_project(
        root,
        "plain",
        {
            "serve.py": (
                '"""A tiny server.\n'
                "\n"
                "To use it from an app:\n"
                "\n"
                "    from flask import Flask\n"
                '"""\n'
                "import http.server\n"
            )
        },
    )

    assert by_name(scan_root(root))["plain"].port is None


def test_a_root_holding_a_nul_is_skipped_and_the_others_scanned(
    tmp_path: Path,
) -> None:
    """review-code 2026-10-08 L04-L2. `os.scandir` raises `ValueError` on a
    NUL, and only `OSError` was caught, so one bad root failed the whole scan
    against § 6's "one reason in skipped, and the other roots are scanned".

    Dies on catching `OSError` alone.
    """
    good = tmp_path / "good"
    good.mkdir()
    make_project(good, "web", {"serve.py": "PORT = 4321\n"})

    result = scanner.scan([Path("/srv/nul\x00root"), good], units=FakeUnits())

    assert "web" in by_name(result)
    assert any("nul" in reason.lower() for reason in result.skipped)


def test_a_scan_says_when_it_could_not_ask_systemd(tmp_path: Path) -> None:
    """review-code 2026-10-08 L04-M5, the scanner's half. A timeout turns rule
    0 off for the rest of the scan, and the only trace was a reason string,
    which LWSM-1131 forbids the merge to parse. `units_unavailable` is the
    value the merge reads instead.

    Dies on a `ScanResult` that does not carry the lookup's state.
    """

    class TimingOut(FakeUnits):
        def unit_names(self, timeout: float) -> list[str]:
            raise TimeoutError("systemctl did not answer")

    root = tmp_path / "root"
    root.mkdir()
    make_project(root, "web", {"serve.py": "PORT = 4321\n"})

    assert scan_root(root).units_unavailable is False
    assert scan_root(root, units=TimingOut()).units_unavailable is True


def test_a_shell_launcher_hands_its_program_to_the_import_walk(
    tmp_path: Path, opened_paths: list[Path]
) -> None:
    """LWSM-1184 — a wrapper that runs the program is not itself the program.

    Measured live 2026-08-24: Contact_List's `run.sh` builds a venv and runs
    `launcher.py`, which declares no port and imports one from `config.py`.
    The scan opened exactly two files and stopped.

    The invocation hop already grants its target program status for rule 3 —
    `_python_framework` runs on it. This is the same grant for the port rules,
    and the budget stays one invocation plus one import either way.
    """
    root = tmp_path / "root"
    root.mkdir()
    make_project(
        root,
        "wrapped",
        {
            "run.sh": "#!/bin/sh\nexec python3 launcher.py\n",
            "launcher.py": "from config import PORT\n\nserve(PORT)\n",
            "config.py": "PORT = 5002\n",
        },
        "run.sh",
    )

    project = by_name(scan_root(root))["wrapped"]

    assert project.port is not None
    assert project.port.port == 5002
    assert project.port.source == "config.py"
    assert "config.py" in {path.name for path in opened_paths}


def test_a_shell_hop_target_is_not_read_as_javascript(
    tmp_path: Path, opened_paths: list[Path]
) -> None:
    """LWSM-1273: every suffix but `.py` took the JavaScript import branch, so a
    shell script's `export FOO="./bin"` read as an import of `./bin` and a port
    in that file was reported. A shell file has no imports to walk.
    """
    root = tmp_path / "root"
    root.mkdir()
    make_project(
        root,
        "shelled",
        {
            "run.sh": "#!/bin/sh\nexec ./serve.sh\n",
            "serve.sh": '#!/bin/sh\nexport FOO="./settings"\nexec busybox httpd\n',
            "settings": "PORT=7777\n",
        },
        "run.sh",
    )

    project = by_name(scan_root(root))["shelled"]

    assert "settings" not in {path.name for path in opened_paths}
    assert project.port is None


def test_a_wrapped_program_reaches_the_import_walk_before_a_framework_default(
    tmp_path: Path,
) -> None:
    """A port another file DECLARES outranks one a framework merely defaults
    to, which is § 4.6's own ordering — rule 3 runs "only when neither port
    rule found anything", and the import walk is those rules in another file.

    Without the ordering this project reports Flask's 5000 and is wrong by
    two, which is exactly the confidently-wrong failure LWSM-1190 closed.
    """
    root = tmp_path / "root"
    root.mkdir()
    make_project(
        root,
        "flasky",
        {
            "run.sh": "#!/bin/sh\nexec python3 launcher.py\n",
            "launcher.py": "import flask\nfrom config import PORT\n",
            "config.py": "PORT = 5002\n",
        },
        "run.sh",
    )

    project = by_name(scan_root(root))["flasky"]

    assert project.port is not None
    assert project.port.port == 5002


def test_an_import_inside_a_python_docstring_is_not_a_hop(
    tmp_path: Path, opened_paths: list[Path]
) -> None:
    """LWSM-1609 (review row 03.2). The walk read raw lines, so an import shown
    as an example inside a docstring was followed: the module it named, which
    the program never imports, gave the project its port. `_scan_source` and
    `_python_framework` already blank docstrings first.

    Dies on walking the raw lines."""
    root = tmp_path / "root"
    root.mkdir()
    make_project(
        root,
        "documented",
        {
            "serve.py": '"""Usage:\n\n    from example import PORT\n"""\n',
            "example.py": "PORT = 4321\n",
        },
    )

    project = by_name(scan_root(root))["documented"]

    assert project.port is None
    assert "example.py" not in {path.name for path in opened_paths}


def test_an_import_hop_is_still_exactly_one_hop(
    tmp_path: Path, opened_paths: list[Path]
) -> None:
    """§ 4.5's existing limit, unchanged: a launcher importing a module that
    imports another comes back *unknown*.

    The `project-e` shape stated for the `exec` form, restated for this one —
    it is an honest limit rather than a bug, and it is what bounds the walk to
    the project's own first layer.

    **This one is not mutation-proven, and says so rather than being counted.**
    Every other test in this block dies on a mutant that deletes a mechanism;
    one-hop-ness is the *absence* of recursion, so the mutation that breaks it
    is code being ADDED. It guards a future change rather than a present
    mechanism, which is a weaker thing and should not be read as the same.
    """
    root = tmp_path / "root"
    root.mkdir()
    make_project(
        root,
        "twohop",
        {
            "serve.mjs": 'import { p } from "./mid.mjs";\n',
            "mid.mjs": 'export { p } from "./deep.mjs";\n',
            "deep.mjs": "export const PORT = 4321;\n",
        },
    )

    project = by_name(scan_root(root))["twohop"]

    assert project.port is None
    assert "deep.mjs" not in {path.name for path in opened_paths}


def test_one_launcher_cannot_fill_the_skip_list(tmp_path: Path) -> None:
    """LWSM-1273: the import walk noted every refused specifier, so one launcher
    importing enough parent-directory paths filled all `MAX_SKIP_REASONS` and
    every other project's reason was counted instead of shown. It now keeps
    the first refusal, as the shell hop does, and counts the rest.
    """
    root = tmp_path / "root"
    root.mkdir()
    imports = "".join(
        f'import x{index} from "../x{index}.mjs";\n'
        for index in range(scanner.MAX_SKIP_REASONS + 20)
    )
    make_project(root, "noisy", {"serve.mjs": imports})
    (root / "zz-a-plain-file").write_text("", encoding="utf-8")

    result = scan_root(root)

    refusals = [reason for reason in result.skipped if "outside the project" in reason]
    assert len(refusals) == 1
    assert any("more import hop(s) refused" in reason for reason in result.skipped)
    assert any("zz-a-plain-file" in reason for reason in result.skipped), (
        "another entry's reason was crowded out"
    )


def test_the_launcher_outranks_its_own_imports(tmp_path: Path) -> None:
    """INV-10 extended to rules 3 and 4, and the same fixture line that made it
    discriminate for the shell form.

    Rule-major would return the imported 8080; file-major returns the
    launcher's own 3000. The launcher is the file that actually runs.
    """
    root = tmp_path / "root"
    root.mkdir()
    make_project(
        root,
        "both",
        {
            "serve.mjs": (
                'import { p } from "./lib/port.mjs";\nconst SERVER_PORT = 3000\n'
            ),
            "lib/port.mjs": "export const DEFAULT_PORT = 8080;\n",
        },
    )

    project = by_name(scan_root(root))["both"]

    assert project.port is not None
    assert project.port.port == 3000
    assert project.port.source == "serve.mjs"


@pytest.mark.parametrize(
    ("files", "fragment"),
    (
        ({"serve.mjs": 'import { p } from "../../secret.mjs";\n'}, "outside"),
        (
            {
                "serve.mjs": 'import { p } from "./node_modules/pkg/p.mjs";\n',
                "node_modules/pkg/p.mjs": "export const PORT = 4321;\n",
            },
            "excluded directory",
        ),
        (
            {
                "serve.mjs": 'import { p } from "./a/b/c/d.mjs";\n',
                "a/b/c/d.mjs": "export const PORT = 4321;\n",
            },
            "deep",
        ),
        ({"serve.mjs": 'import { p } from "./serve.mjs";\n'}, "launcher itself"),
    ),
)
def test_the_six_constraints_still_refuse_an_import_hop(
    tmp_path: Path, opened_paths: list[Path], files: dict[str, str], fragment: str
) -> None:
    """The import form goes through `_accept_hop`, so every constraint § 4.5
    already states applies to it unchanged — **and still says why**.

    Asserting the reason rather than only `port is None` is INV-4's lesson in
    the same shape: a refusal and a file that simply declares nothing produce
    the same verdict, so the verdict cannot tell them apart. The NUL and
    symlink constraints have their own fixtures below and above.
    """
    root = tmp_path / "root"
    root.mkdir()
    (tmp_path / "secret.mjs").write_text("export const PORT = 9999;\n", "utf-8")
    make_project(root, "refused", files)

    result = scan_root(root)

    assert by_name(result)["refused"].port is None
    assert any(fragment in reason for reason in result.skipped), result.skipped
    assert "secret.mjs" not in {path.name for path in opened_paths}


def test_a_symlinked_import_target_is_refused_with_a_reason(
    tmp_path: Path, opened_paths: list[Path]
) -> None:
    """Constraint 6, on the import form. Constraints 1-5 all pass for an
    in-project symlink whose target is also in-project, and § 4.3's
    `O_NOFOLLOW` would then refuse it unread — a rejection with no reason
    attached to the thing that caused it.
    """
    root = tmp_path / "root"
    root.mkdir()
    base = make_project(
        root,
        "linked",
        {"serve.mjs": 'import { p } from "./link.mjs";\n', "real.mjs": "PORT = 4321\n"},
    )
    (base / "link.mjs").symlink_to(base / "real.mjs")

    result = scan_root(root)

    assert by_name(result)["linked"].port is None
    assert any("symlink" in reason for reason in result.skipped), result.skipped


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        # The radix ESLint's `radix` rule requires, then the real default.
        ("const port = parseInt(process.env.PORT, 10) || 3000", 3000),
        ("const port = parseInt(process.env.PORT, 10)", None),
        ("PORT = int(os.environ['PORT'], 16)", None),
        ("PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8000", 8000),
        ("PORT = int(sys.argv[1])", None),
        ("const port = process.env.PORT ?? 4000", 4000),
        ("port = os.environ.get('PORT') or 5000", 5000),
        # A default passed INTO a call is still the declaration.
        ('PORT = int(os.environ.get("PORT", 8080))', 8080),
    ],
)
def test_rule_2_does_not_take_a_radix_index_or_condition_for_the_port(
    line: str, expected: int | None
) -> None:
    """review-code 2026-10-01 L4-H2: rule 2 took the FIRST integer on the
    right, so `parseInt(process.env.PORT, 10) || 3000` gave 10 and
    `int(sys.argv[1]) if ... else 8000` gave 1 — confidently wrong, which
    LWSM-1190 calls worse than blank. After a fallback operator the default is
    what follows the last one; a subscript and a radix are never the port."""
    assert rule_2(line) == expected


def test_an_unreadable_shell_hop_costs_the_port_not_the_project(
    tmp_path: Path,
) -> None:
    """review-code 2026-10-01 L4-M1: LWSM-1221 contained `_accept_hop`'s OSError
    on the IMPORT walk only. On the shell walk the same EACCES reached `scan()`'s
    per-candidate handler and dropped the whole project."""
    if os.geteuid() == 0:
        pytest.skip("root ignores directory permissions, so 0o000 plants nothing")
    make_project(
        tmp_path,
        "proj",
        {"start.sh": "#!/bin/sh\nexec python3 sub/app.py\n", "sub/app.py": ""},
        "start.sh",
    )
    locked = tmp_path / "proj" / "sub"
    locked.chmod(0o000)
    try:
        result = scanner.scan([tmp_path], units=FakeUnits())
    finally:
        locked.chmod(0o755)

    assert [project.name for project in result.projects] == ["proj"]
    assert result.projects[0].port is None


@pytest.mark.parametrize(
    ("refused", "launcher", "body"),
    [
        # Checked before the named-file rule that matches this project.
        ("package.json", "serve.py", "PORT = 8080\n"),
        # Port sources, read after the launcher matched.
        (".env.local", "start.sh", "#!/bin/sh\nPORT=8080\n"),
        ("README.md", "start.sh", "#!/bin/sh\nPORT=8080\n"),
    ],
)
def test_a_side_file_whose_check_raises_costs_that_file_not_the_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    refused: str,
    launcher: str,
    body: str,
) -> None:
    """LWSM-1464: the "is it there?" check before a launcher or port-source
    read sat outside the `try` that turns an `OSError` into a reason, and
    `is_symlink` re-raises EACCES and ENAMETOOLONG on 3.13. The error reached
    `scan()`'s per-candidate handler, which dropped the whole project, where
    § 4.3 says an `OSError` rejects that file and the scan continues.

    Simulated, because a real trigger is a race or a path near PATH_MAX: the
    check raises EACCES for one file name only.
    """
    make_project(tmp_path, "proj", {launcher: body}, launcher)
    original = Path.is_symlink

    def is_symlink(path: Path) -> bool:
        if path.name == refused:
            raise PermissionError(errno.EACCES, "Permission denied", str(path))
        return original(path)

    monkeypatch.setattr(Path, "is_symlink", is_symlink)

    result = scanner.scan([tmp_path], units=FakeUnits())

    assert [project.name for project in result.projects] == ["proj"]
    assert result.projects[0].port is not None
    assert result.projects[0].port.port == 8080
    assert any(refused in reason for reason in result.skipped), result.skipped


def test_a_directory_argument_does_not_hide_the_script_before_it(
    tmp_path: Path,
) -> None:
    """L4-M2: § 4.5 step 4 takes the last token satisfying the constraints, and
    "a regular file" is one of them. `exec node server.js public` — `public`
    failed the read and the walk returned there, so `server.js` was never
    tried and its port was lost."""
    make_project(
        tmp_path,
        "proj",
        {
            "start.sh": "#!/bin/sh\nexec node server.js public\n",
            "server.js": "const PORT = 4321;\n",
            "public/index.html": "",
        },
        "start.sh",
    )

    result = scanner.scan([tmp_path], units=FakeUnits())

    (project,) = result.projects
    assert project.port is not None and project.port.port == 4321


def test_an_import_resolves_from_the_importing_file(tmp_path: Path) -> None:
    """L4-M3: a script's own directory is on `sys.path`, and a JS relative
    specifier is relative to its file. Imports were resolved against the
    project root, so `src/launcher.py`'s `from config import PORT` read
    `<root>/config.py` — a different file, believed."""
    make_project(
        tmp_path,
        "proj",
        {
            "start.sh": "#!/bin/sh\nexec python3 src/launcher.py\n",
            "src/launcher.py": "from config import PORT\n",
            "src/config.py": "PORT = 5555\n",
            "config.py": "PORT = 1111\n",
        },
        "start.sh",
    )

    result = scanner.scan([tmp_path], units=FakeUnits())

    (project,) = result.projects
    assert project.port is not None and project.port.port == 5555


@pytest.mark.parametrize("into", ["unreadable", "regular"])
def test_a_manage_py_symlink_is_no_django_evidence_and_cannot_drop_the_project(
    tmp_path: Path, into: str
) -> None:
    """review-code 2026-10-01 L4-M4: `(root / "manage.py").is_file()` follows a
    symlink and re-raises EACCES on 3.13, so a link into an unreadable
    directory dropped a project with a valid launcher — the denial of service
    § 4.3 says it closes. And a link to any regular file counted as Django."""
    if into == "unreadable" and os.geteuid() == 0:
        pytest.skip("root ignores directory permissions, so 0o000 plants nothing")
    base = make_project(tmp_path / "roots", "proj", {"serve.py": "print(1)\n"})
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "manage.py").write_text("", encoding="utf-8")
    (base / "manage.py").symlink_to(outside / "manage.py")
    if into == "unreadable":
        outside.chmod(0o000)
    try:
        result = scanner.scan([tmp_path / "roots"], units=FakeUnits())
    finally:
        outside.chmod(0o755)

    (project,) = result.projects
    assert project.port is None, "a symlinked manage.py is not Django evidence"


@pytest.mark.parametrize(
    "line", ["cd app;PORT=8080 node x", "(PORT=8080 node x)", "true&&PORT=8080 node x"]
)
def test_a_port_assignment_right_after_a_separator_is_read(line: str) -> None:
    """review-code 2026-10-01 L4-L1: `match.start()` pointed at the boundary
    character the regex consumed, so with no space after a separator the token
    BEFORE it was judged and the declaration refused. § 4.6 allows one "after a
    separator (`;&|({[,`)"."""
    assert scanner.rule_1(line) == 8080


def test_systemctl_output_that_is_not_utf8_does_not_escape_as_valueerror() -> None:
    """review-code 2026-10-01 L4-L3: `text=True` decodes strictly, and a
    `UnicodeDecodeError` is a `ValueError` — not the `OSError` the Protocol
    says is the only exception, so it escaped `scan()` whole."""
    out = scanner.SystemctlUnits._run(["printf", "\\377ok"], 5.0)
    assert out.endswith("ok")


@pytest.mark.parametrize("value", ["~", "relative/dir", "."])
def test_a_relative_working_directory_binds_nothing(
    tmp_path: Path, monkeypatch, value: str
) -> None:
    """L4-L2: only the empty value was refused. Any relative one resolves
    against the manager's own cwd, so launching from inside a candidate bound
    a foreign unit to it — the outcome the empty-value rule exists to stop."""
    candidate = tmp_path / "proj"
    (candidate / "relative" / "dir").mkdir(parents=True)
    (candidate / "~").mkdir()
    monkeypatch.chdir(candidate)
    assert scanner.bound_inside(value, candidate) is False


def test_a_root_past_the_entry_cap_is_cut_short_and_reported_unlistable(
    tmp_path: Path, monkeypatch
) -> None:
    """review-code 2026-10-01 L4-L4: a root's entries were all collected before
    sorting, bounded only by the time budget, so a huge root used memory in
    proportion to its size and could spend the whole budget listing. Past the
    cap the root counts as unlistable, so the merge does not mark the
    projects it never saw as missing."""
    monkeypatch.setattr(scanner, "MAX_ROOT_ENTRIES", 3)
    for index in range(5):
        make_project(tmp_path, f"p{index}", {"serve.py": "PORT = 8000\n"})

    result = scan_root(tmp_path)

    assert len(result.projects) <= 3
    assert tmp_path in result.unlistable_roots
    assert any("more than 3" in reason for reason in result.skipped)


def test_every_skip_reason_names_the_folder_it_is_about(tmp_path: Path) -> None:
    """known-issue-017, settled by LWSM-1008: the first-run screen shows these
    reasons to the user, so a hop refusal must say which project it came from.
    It was `hop target '../outside.py' is outside the project`, naming none."""
    root = tmp_path / "root"
    root.mkdir()
    make_project(
        root, "web", {"start.sh": "#!/bin/sh\nexec python3 ../outside.py\n"}, "start.sh"
    )

    result = scan_root(root)

    hop = [reason for reason in result.skipped if "hop target" in reason]
    assert hop, f"the fixture raised no hop refusal: {result.skipped}"
    assert all(reason.startswith(f"{scanner._quoted('web')}: ") for reason in hop), hop


# --------------------------------------------------------------------------
# LWSM-1121 — the port sources beyond the launcher, and their conflicts
# --------------------------------------------------------------------------

PORTLESS = {"start.sh": "#!/bin/sh\necho starting\n"}


@pytest.mark.parametrize(
    ("files", "port", "rule", "source"),
    [
        ({".env": "PORT=3001\n"}, 3001, PortRule.ENV_FILE, ".env"),
        (
            {".env.local": "export PORT='3002' # dev\n"},
            3002,
            PortRule.ENV_FILE,
            ".env.local",
        ),
        (
            {
                "docker-compose.yml": (
                    'services:\n  web:\n    ports:\n      - "127.0.0.1:3003:80"\n'
                )
            },
            3003,
            PortRule.COMPOSE,
            "docker-compose.yml",
        ),
        (
            {
                "compose.yaml": (
                    "services:\n  web:\n    ports:\n"
                    "      - target: 80\n        published: 3004\n"
                )
            },
            3004,
            PortRule.COMPOSE,
            "compose.yaml",
        ),
        (
            {"README.md": "Open http://localhost:3005/ to see it.\n"},
            3005,
            PortRule.README,
            "README.md",
        ),
    ],
)
def test_each_extra_source_gives_its_port_and_says_where(
    tmp_path: Path, files: dict[str, str], port: int, rule: PortRule, source: str
) -> None:
    make_project(tmp_path, "web", {**PORTLESS, **files}, "start.sh")

    found = by_name(scan_root(tmp_path))["web"]

    assert found.port == PortFinding(port=port, rule=rule, source=source)
    assert found.port_conflicts == ()


def test_a_disagreeing_env_is_reported_and_the_launcher_wins(tmp_path: Path) -> None:
    """`design.md § Robustness` measure 3: the higher-confidence source wins and
    the other is kept, never silently dropped."""
    make_project(
        tmp_path,
        "web",
        {
            "start.sh": "#!/bin/sh\nexec python3 -m http.server --port 4321\n",
            ".env": "PORT=3000\n",
        },
        "start.sh",
    )

    result = scan_root(tmp_path)
    found = by_name(result)["web"]

    assert found.port is not None
    assert (found.port.port, found.port.source) == (4321, "start.sh")
    assert found.port_conflicts == (
        PortFinding(port=3000, rule=PortRule.ENV_FILE, source=".env"),
    )
    assert any("port sources disagree" in reason for reason in result.skipped)


def test_env_local_outranks_env(tmp_path: Path) -> None:
    make_project(
        tmp_path,
        "web",
        {**PORTLESS, ".env.local": "PORT=3001\n", ".env": "PORT=3000\n"},
        "start.sh",
    )

    found = by_name(scan_root(tmp_path))["web"]

    assert found.port is not None
    assert found.port.source == ".env.local"
    assert [c.source for c in found.port_conflicts] == [".env"]


def test_an_agreeing_source_is_not_a_conflict(tmp_path: Path) -> None:
    make_project(
        tmp_path,
        "web",
        {**PORTLESS, ".env": "PORT=3000\n", "README.md": "http://127.0.0.1:3000\n"},
        "start.sh",
    )

    result = scan_root(tmp_path)

    assert by_name(result)["web"].port_conflicts == ()
    assert not any("disagree" in reason for reason in result.skipped)


@pytest.mark.parametrize(
    "files",
    [
        # LWSM-1121's evidence: a preview server's port above the real one.
        {"README.md": "Preview: http://localhost:3000\nStats: http://127.0.0.1:4321\n"},
        {".env": "PORT=3000\nPORT=3001\n"},
        {
            "compose.yml": (
                "services:\n  a:\n    ports:\n      - 8080:80\n"
                "  b:\n    ports:\n      - 8081:80\n"
            )
        },
        # A bare container port publishes to a random host port.
        {"compose.yml": 'services:\n  a:\n    ports:\n      - "80"\n'},
        # Out of the declared range.
        {".env": "PORT=0\n"},
    ],
)
def test_a_file_naming_no_single_port_gives_no_answer(
    tmp_path: Path, files: dict[str, str]
) -> None:
    make_project(tmp_path, "web", {**PORTLESS, **files}, "start.sh")

    assert by_name(scan_root(tmp_path))["web"].port is None


def test_a_port_key_outside_a_ports_block_is_not_read(tmp_path: Path) -> None:
    compose = (
        "services:\n  web:\n    ports:\n      - 8080:80\n"
        "    environment:\n      - 9999:1\n"
    )
    make_project(tmp_path, "web", {**PORTLESS, "compose.yml": compose}, "start.sh")

    found = by_name(scan_root(tmp_path))["web"]

    assert found.port is not None
    assert found.port.port == 8080


def test_a_ports_list_at_the_keys_own_indent_is_read(tmp_path: Path) -> None:
    """review-code 2026-10-08 L04-L6. YAML lets a sequence sit at its key's
    own indent (`ports:` then `- 8080:80` beneath it, not indented), and the
    block ended at the first line no deeper than the key, so those ports were
    missed. A same-indent item stays in the block; the next key still ends it.

    Dies on ending the block at any line no deeper than the key.
    """
    compose = (
        "services:\n  web:\n    ports:\n    - 8080:80\n    environment:\n    - 9999:1\n"
    )
    make_project(tmp_path, "web", {**PORTLESS, "compose.yml": compose}, "start.sh")

    found = by_name(scan_root(tmp_path))["web"]

    assert found.port is not None
    assert found.port.port == 8080


def test_an_outranked_framework_default_is_not_a_conflict(tmp_path: Path) -> None:
    """Nobody wrote Flask's 5000; a declared PORT overriding it is ordinary."""
    make_project(
        tmp_path,
        "api",
        {
            "app.py": "from flask import Flask\napp = Flask(__name__)\n",
            ".env": "PORT=8000\n",
        },
    )

    found = by_name(scan_root(tmp_path))["api"]

    assert found.port is not None
    assert (found.port.port, found.port.rule) == (8000, PortRule.ENV_FILE)
    assert found.port_conflicts == ()


def test_a_symlinked_env_file_is_refused(tmp_path: Path) -> None:
    """INV-1 for the new sources: `.env` linked to a file outside the project
    is not read, and the refusal is said."""
    outside = tmp_path / "elsewhere.env"
    outside.write_text("PORT=6000\n", encoding="utf-8")
    root = tmp_path / "root"
    base = make_project(root, "web", PORTLESS, "start.sh")
    (base / ".env").symlink_to(outside)

    result = scan_root(root)

    assert by_name(result)["web"].port is None
    assert any(".env cannot be read" in reason for reason in result.skipped)


def test_a_scan_never_brings_actions() -> None:
    """INV-11 of LWSM-1029: custom actions are the user's, never a scan's.

    `registry.NEVER_IMPORTED_FIELDS` holds the import half; this holds the
    scan half, which nothing tested."""
    assert "actions" not in {
        field.name for field in dataclasses.fields(DetectedProject)
    }


# --------------------------------------------------------------------------
# LWSM-1023 — the launcher rules beyond the first five
# --------------------------------------------------------------------------


def test_every_detected_launcher_is_a_shape_the_trust_gate_checks(
    corpus_tree: Path,
) -> None:
    """INV-2 of LWSM-1023. A rule whose argv the gate cannot check lists a
    project whose every Start is refused."""
    found = scan_root(corpus_tree, corpus_units(corpus_tree)).projects
    launched = [p for p in found if p.kind is not LauncherKind.SYSTEMD]
    assert {p.kind for p in launched} == set(LauncherKind) - {LauncherKind.SYSTEMD}

    unchecked = [
        (project.name, project.argv)
        for project in launched
        if not trust.is_npm_run(project.argv)
        and (
            (named := trust.launcher_path(project.path, project.argv)) is None
            or not named.is_file()
        )
    ]

    assert unchecked == []


def test_a_new_rule_follows_no_symlink(tmp_path: Path) -> None:
    """INV-11 of LWSM-1023. A linked `bin` would put a file outside the project
    behind Start, and a linked `.csproj` would hide the real one."""
    root = tmp_path / "roots"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "rails").write_text("#!/usr/bin/env ruby\n", encoding="utf-8")
    (outside / "rails").chmod(0o755)
    web = '<Project Sdk="Microsoft.NET.Sdk.Web">\n'
    (outside / "other.csproj").write_text(web, encoding="utf-8")
    linked = make_project(root, "linked", {"config/application.rb": "", "app.py": ""})
    (linked / "bin").symlink_to(outside, target_is_directory=True)
    dotnet = make_project(root, "dotnet", {"site.csproj": web})
    (dotnet / "other.csproj").symlink_to(outside / "other.csproj")

    result = scan_root(root)

    found = by_name(result)
    assert found["linked"].kind is LauncherKind.PYTHON
    assert any("'linked': bin/rails cannot be read" in r for r in result.skipped)
    assert found["dotnet"].argv == ("dotnet", "run", "--project", "site.csproj")


@pytest.mark.parametrize(
    "marker", ["artisan", "manage.py", "hugo.toml", "go.mod"], ids=str
)
def test_a_marker_that_is_a_symlink_is_no_match_and_says_so(
    tmp_path: Path, marker: str
) -> None:
    """INV-11 of LWSM-1023, for the markers whose text is never read."""
    (tmp_path / "outside").write_text("", encoding="utf-8")
    project = make_project(tmp_path / "roots", "proj", {"main.go": "package main\n"})
    (project / marker).symlink_to(tmp_path / "outside")

    result = scan_root(tmp_path / "roots")

    assert result.projects == ()
    assert any(f"{marker} is not a regular file" in r for r in result.skipped)


WEB_CSPROJ = '<Project Sdk="Microsoft.NET.Sdk.Web">\n'


@pytest.mark.parametrize(
    ("files", "reason"),
    [
        ({"bin/rails": "", "config/application.rb": ""}, "bin/rails is not executable"),
        ({"config.toml": "title = 'x'\n"}, None),
        ({"_config.yml": "", "Gemfile": 'gem "jekyll-feed"\n'}, None),
        ({"_config.yml": "", "Gemfile": '# gem "jekyll"\n'}, None),
        ({"_config.yml": ""}, None),
        ({"a.csproj": '<Project Sdk="Microsoft.NET.Sdk">\n'}, None),
        ({"a.csproj": '<Project Sdk="Microsoft.NET.Sdk.WebAssembly">\n'}, None),
        (
            {"a.csproj": WEB_CSPROJ, "b.csproj": WEB_CSPROJ},
            "holds 2 project files; set a Start command",
        ),
        ({"a\nb.csproj": WEB_CSPROJ}, "name cannot be used"),
        ({"go.mod": "", "lib.go": "package lib\n"}, None),
        ({"go.mod": "", "lib.go": "/*\npackage main\n*/\npackage lib\n"}, None),
        # LWSM-1672: `/*/` opens a comment and does not close it.
        ({"go.mod": "", "lib.go": "/*////\npackage main\n*/\npackage lib\n"}, None),
        ({"go.mod": "", "main_test.go": "package main\n"}, None),
        ({"main.go": "package main\n"}, None),
    ],
    ids=[
        "rails-not-executable",
        "bare-config-toml",
        "jekyll-plugin-only",
        "jekyll-commented-out",
        "no-gemfile",
        "dotnet-console",
        "dotnet-longer-sdk-name",
        "two-csproj",
        "unprintable-csproj-name",
        "go-library",
        "go-clause-in-a-comment",
        "go-clause-in-a-banner-comment",
        "go-test-only",
        "no-go-mod",
    ],
)
def test_a_near_marker_matches_no_rule(
    tmp_path: Path, files: dict[str, str], reason: str | None
) -> None:
    """LWSM-1023 § 4.1: what sits just outside each rule."""
    make_project(tmp_path, "proj", files)

    result = scan_root(tmp_path)

    assert result.projects == ()
    if reason is not None:
        assert any(reason in skipped for skipped in result.skipped), result.skipped


SETTINGS_5001 = (
    '{"profiles": {"a": {"commandName": "Project",'
    ' "applicationUrl": "http://localhost:5001"}}}'
)


@pytest.mark.parametrize(
    "settings",
    [
        "[1, 2]",
        "{not json",
        "[" * 20_000,
        '{"profiles": 5}',
        '{"profiles": {"a": 5, "b": {"commandName": "Project"}}}',
        '{"profiles": {"a": {"commandName": "Project", "applicationUrl": 5}}}',
        '{"profiles": {"a": {"commandName": "Project",'
        ' "applicationUrl": "http://localhost:99999"}}}',
        '{"profiles": {"a": {"commandName": "Project",'
        ' "applicationUrl": "http://[http://localhost:5999"}}}',
        '{"profiles": {"a": {"commandName": "Project",'
        f' "applicationUrl": "http://{"a" * 240_000}:5999"}}}}}}',
        '{"profiles": {"a": {"commandName": "Project",'
        ' "applicationUrl": "http://localhost;https://localhost:7001"}}}',
        SETTINGS_5001 + "/* never closed",
        SETTINGS_5001 + ",",
        SETTINGS_5001.replace("}}}", ",,}}}"),
        SETTINGS_5001.replace("}}}", '}}, "x": [,]}'),
        "/* " * 80_000,
        '"' + '\\"' * 120_000,
        '{"a": 1' + " " * 240_000,
    ],
    ids=[
        "list",
        "malformed",
        "nested",
        "number",
        "no-url",
        "url-type",
        "range",
        "second-address-in-one",
        "long",
        "http-first-without-a-port",
        "open-comment",
        "comma-after-the-end",
        "two-commas",
        "comma-alone",
        "many-open-comments",
        "many-escaped-quotes",
        "long-space",
    ],
)
def test_launch_settings_that_name_no_port_leave_the_default(
    tmp_path: Path, settings: str
) -> None:
    """LWSM-1023 § 4.3: the file is somebody else's, so each container is
    type-checked and no shape of it raises out of the scan. Two hold its cost: an
    address is matched once, at its start, and one over the line cap not at all,
    because a search over one long value took quadratic time and no deadline check
    could interrupt it. The last three hold the same of the comment and comma
    patterns. JSON that `dotnet run` refuses is refused here too."""
    make_project(
        tmp_path,
        "proj",
        {"site.csproj": WEB_CSPROJ, "Properties/launchSettings.json": settings},
    )

    port = by_name(scan_root(tmp_path))["proj"].port

    assert port is not None
    assert (port.port, port.source) == (5000, "ASP.NET Core")


@pytest.mark.parametrize(
    ("settings", "port"),
    [
        ("// ours\n" + SETTINGS_5001 + "\n// the end", 5001),
        (SETTINGS_5001.replace("}}}", " /* , */ , } , }\r\n,}"), 5001),
        # A comment that names a port, and comment marks inside strings.
        (
            '{"x": "/*", /* http://localhost:5999 */ "y": "a\\"//", "profiles": {"a":'
            ' {"commandName": "Project", // ",\n'
            ' "applicationUrl": "http://localhost:5001/,}"}}, "z": "*/"}',
            5001,
        ),
        (SETTINGS_5001.replace("http:", "HTTPS:"), 5001),
        (
            SETTINGS_5001.replace("http:", "https://localhost:7001;http:"),
            5001,
        ),
    ],
    ids=["line-comments", "commas", "inside-strings", "https-only", "https-first"],
)
def test_launch_settings_are_read_as_dotnet_run_reads_them(
    tmp_path: Path, settings: str, port: int
) -> None:
    """LWSM-1023 § 4.3: comments and a trailing comma are allowed, and an https
    address counts where the profile has no http one."""
    make_project(
        tmp_path,
        "proj",
        {"site.csproj": WEB_CSPROJ, "Properties/launchSettings.json": settings},
    )

    result = scan_root(tmp_path)

    assert by_name(result)["proj"].port == PortFinding(
        port=port, rule=PortRule.EXPLICIT, source="Properties/launchSettings.json"
    )
    assert not any("launchSettings" in reason for reason in result.skipped)


def test_dropping_json_comments_and_commas_changes_no_string() -> None:
    text = '{"a": "x,} // y", "b": ["/*", 1, /* z */ ],}'

    assert json.loads(scanner._plain_json(text)) == {"a": "x,} // y", "b": ["/*", 1]}


def test_comments_are_read_in_launch_settings_only(tmp_path: Path) -> None:
    """npm refuses a `package.json` with a comment, so a scan does too."""
    make_project(
        tmp_path, "proj", {"package.json": '{"scripts": {"dev": "vite"}} // x\n'}
    )

    result = scan_root(tmp_path)

    assert result.projects == ()
    assert any("package.json cannot be parsed" in r for r in result.skipped)


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        (
            {"a.go": "package main\nvar a = `:7001`\n", "main.go": "package main\n"},
            (7001, PortRule.EXPLICIT, "a.go"),
        ),
        (
            {
                "a.go": "package main\nconst port = 7001\n",
                "main.go": 'package main\nport := "7002"\n',
            },
            (7002, PortRule.ASSIGNMENT, "main.go"),
        ),
        (
            {
                "main.go": "/* A server.\npackage lib\n*/ package main\n",
                "other.go": "package other\nconst port = 7003\n",
            },
            None,
        ),
        ({"main.go": 'package main\nvar a = "db.example:5432"\n'}, None),
    ],
    ids=["second-file", "main-go-first", "other-package", "not-this-host"],
)
def test_a_go_port_comes_from_the_main_package(
    tmp_path: Path,
    files: dict[str, str],
    expected: tuple[int, PortRule, str] | None,
) -> None:
    """LWSM-1023 § 4.3: file-major, `main.go` first, main-package files only."""
    make_project(tmp_path, "proj", {"go.mod": "module x\n", **files})

    project = by_name(scan_root(tmp_path))["proj"]

    assert project.kind is LauncherKind.GO
    found = project.port
    assert (found and (found.port, found.rule, found.source)) == expected


GO_DB = 'package main\nvar db = "localhost:5432"\n'
GO_REDIS = 'c := redis.NewClient(&redis.Options{\n\tAddr: "localhost:6379",\n})\n'


@pytest.mark.parametrize(
    "server",
    [
        'log.Fatal(http.ListenAndServe(":7001", nil))\n',
        'http.ListenAndServeTLS("0.0.0.0:7001", "c.pem", "k.pem", nil)\n',
        'l, err := net.Listen("tcp", "127.0.0.1:7001")\n',
        'srv := &http.Server{Addr: ":7001", Handler: mux}\n',
        "srv := &http.Server{\n\tTLSConfig: &tls.Config{\n\t\tMinVersion: v,\n\t},\n"
        '\n\tAddr:    ":7001",\n}\n',
        'r.Run(":7001") // not cfg.Addr: ":7002"\n',
        'e.Logger.Fatal(e.Start(":7001"))\n',
        "app.Listen(`:7001`)\n",
    ],
    ids=["http", "tls", "net", "server", "server-lines", "gin", "echo", "fiber"],
)
@pytest.mark.parametrize("where", ["same-file", "later-file"])
def test_a_go_line_that_listens_outranks_every_other_address(
    tmp_path: Path, server: str, where: str
) -> None:
    """LWSM-1023 § 4.3: the first `localhost:N` of a Go file is often its
    database or its cache, and go-redis names its own address `Addr` too."""
    above = GO_DB + GO_REDIS
    files = (
        {"main.go": above + server}
        if where == "same-file"
        else {"main.go": above, "server.go": "package main\n" + server}
    )
    make_project(tmp_path, "proj", {"go.mod": "", **files})

    found = by_name(scan_root(tmp_path))["proj"].port

    source = "main.go" if where == "same-file" else "server.go"
    assert found == PortFinding(port=7001, rule=PortRule.EXPLICIT, source=source)


@pytest.mark.parametrize(
    "line",
    [
        'http.ListenAndServe(":"+port, nil)\n',
        '// http.ListenAndServe(":7001", nil)\n',
        "srv := &http.Server{\n\tHandler: mux,\n}\n"
        'x := Options{\n\tAddr: ":7001",\n}\n',
    ],
    ids=["no-number", "commented-out", "after-the-server"],
)
def test_a_go_project_whose_listening_line_names_no_port_is_read_as_before(
    tmp_path: Path, line: str
) -> None:
    make_project(tmp_path, "proj", {"go.mod": "", "main.go": GO_DB + line})

    found = by_name(scan_root(tmp_path))["proj"].port

    assert found == PortFinding(port=5432, rule=PortRule.EXPLICIT, source="main.go")


def test_a_go_project_past_the_file_cap_is_said(tmp_path: Path, monkeypatch) -> None:
    """LWSM-1023 § 4.1: a read cut short is a reason, never a clean "no port"."""
    monkeypatch.setattr(scanner, "MAX_GO_FILES", 2)
    files = {f"f{n}.go": "package main\n" for n in range(3)}
    files["f2.go"] += "const port = 7001\n"
    make_project(tmp_path, "proj", {"go.mod": "module x\n", **files})

    result = scan_root(tmp_path)

    # The only port is in the file past the cap, so none was read.
    assert by_name(result)["proj"].port is None
    assert by_name(result)["proj"].read_cleanly is False
    assert any("only 2 of its 3 Go files" in reason for reason in result.skipped)


def test_a_go_project_past_the_total_cap_is_said(tmp_path: Path, monkeypatch) -> None:
    """LWSM-1023 § 4.1: 32 files at the per-file cap took 13 s of the 20 s scan
    budget (measured 2026-12-22), so later projects lost their rows."""
    monkeypatch.setattr(scanner, "MAX_GO_CHARS", 40)
    files = {f"f{n}.go": "package main\n" + "\n" * 10 for n in range(3)}
    files["f2.go"] += "const port = 7001\n"
    make_project(tmp_path, "proj", {"go.mod": "module x\n", **files})

    result = scan_root(tmp_path)

    assert by_name(result)["proj"].port is None
    assert by_name(result)["proj"].read_cleanly is False
    assert any("too long to read in full" in reason for reason in result.skipped)


def test_a_go_file_the_go_tool_ignores_is_not_read(tmp_path: Path) -> None:
    """`go help packages`: a file whose name begins with `_` or `.` is ignored."""
    ignored = {
        "_old.go": "package main\nconst port = 7001\n",
        ".x.go": "package main\nconst port = 7002\n",
    }
    make_project(tmp_path, "used", {"go.mod": "", **ignored, "a.go": "package main\n"})
    make_project(tmp_path, "unused", {"go.mod": "", **ignored})

    found = by_name(scan_root(tmp_path))

    assert found["used"].port is None
    assert "unused" not in found


@pytest.mark.parametrize(
    "name",
    [b"a\nb.go", "a\N{RIGHT-TO-LEFT OVERRIDE}b.go".encode(), b"a\xffb.go"],
    ids=["newline", "bidi", "not-utf-8"],
)
def test_a_listed_file_name_reaches_a_reason_escaped(
    tmp_path: Path, name: bytes
) -> None:
    """A listed name is the project's own, and the first-run screen joins the
    reasons into one label, where a newline would forge a line."""
    project = make_project(
        tmp_path, "proj", {"go.mod": "module x\n", "main.go": "package main\n"}
    )
    too_large = b"\n" * (scanner.MAX_SOURCE_FILE_BYTES + 1)
    (project / os.fsdecode(name)).write_bytes(too_large)

    result = scan_root(tmp_path)

    refused = [reason for reason in result.skipped if "cannot be read" in reason]
    assert len(refused) == 1
    assert refused[0].isprintable(), ascii(refused[0])


BOM = "\N{ZERO WIDTH NO-BREAK SPACE}"


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ({"artisan": "", ".env": "export SERVER_PORT=8010\n"}, 8010),
        ({"artisan": "", ".env": f"{BOM}SERVER_PORT=8010\n"}, 8010),
        ({"_config.yml": f"{BOM}port: 4100\n", "Gemfile": "gem 'jekyll'\n"}, 4100),
        ({"_config.yml": "port: 4100\n", "Gemfile": f"{BOM}gem 'jekyll'\n"}, 4100),
        ({"go.mod": "", "main.go": f"{BOM}package main\nconst port = 7001\n"}, 7001),
        ({**PORTLESS, ".env": f"{BOM}PORT=3001\n"}, 3001),
        ({**PORTLESS, ".env.local": f"{BOM}PORT=3001\n"}, 3001),
        (
            {"bin/rails": "", "config/application.rb": "", ".env": f"{BOM}PORT=3001\n"},
            3001,
        ),
        ({"start.sh": f"{BOM}export PORT=3001\n"}, 3001),
        ({"serve.mjs": f"{BOM}const PORT = 3001\n"}, 3001),
        ({"app.py": f"{BOM}from flask import Flask\n"}, 5000),
        # With the mark kept, the file does not parse and its docstring is read.
        (
            {"serve.py": f'{BOM}"""\nPORT=5000 python3 serve.py\n"""\nPORT = 3001\n'},
            3001,
        ),
    ],
    ids=[
        "export",
        "bom-laravel",
        "bom-config",
        "bom-gemfile",
        "bom-go",
        "bom-env",
        "bom-env-local",
        "bom-rails",
        "bom-shell",
        "bom-node",
        "bom-flask",
        "bom-docstring",
    ],
)
def test_an_export_or_a_byte_order_mark_hides_no_setting(
    tmp_path: Path, files: dict[str, str], expected: int
) -> None:
    make_project(tmp_path, "proj", files, *({"start.sh", "bin/rails"} & files.keys()))

    project = by_name(scan_root(tmp_path)).get("proj")

    assert project is not None
    assert project.port is not None
    assert project.port.port == expected


def test_an_unreadable_laravel_env_is_said_once(tmp_path: Path) -> None:
    """Its own port rule and the general `PORT` rule both read `.env`."""
    root = tmp_path / "root"
    project = make_project(root, "proj", {"artisan": ""})
    (project / ".env").symlink_to(tmp_path / "elsewhere")

    result = scan_root(root)

    assert by_name(result)["proj"].read_cleanly is False
    assert len([r for r in result.skipped if ".env cannot be read" in r]) == 1


COMPOSE_WEB = {
    "compose.yml": (
        "services:\n  web:\n    ports:\n      - 8080:80\n"
        "  db:\n    ports:\n      - 5432:5432\n"
    )
}
RAILS = {"bin/rails": "", "config/application.rb": ""}


@pytest.mark.parametrize(
    ("files", "port", "conflicts"),
    [
        ({"artisan": ""}, 8000, []),
        (RAILS, 3001, []),
        ({"manage.py": ""}, 8000, []),
        ({"hugo.toml": ""}, 1313, []),
        ({"_config.yml": "", "Gemfile": "gem 'jekyll'\n"}, 4000, []),
        ({"_config.yml": "port: 4100\n", "Gemfile": "gem 'jekyll'\n"}, 4100, []),
        ({"site.csproj": WEB_CSPROJ}, 5000, []),
        ({"go.mod": "", "main.go": "package main\n"}, 3001, [8080]),
        ({"serve.py": "import django\n"}, 3001, [8080]),
    ],
    ids=[
        "laravel",
        "rails",
        "django",
        "hugo",
        "jekyll",
        "jekyll-declared",
        "dotnet",
        "go",
        "rule-3",
    ],
)
def test_a_source_the_command_ignores_never_outranks_its_default(
    tmp_path: Path, files: dict[str, str], port: int, conflicts: list[int]
) -> None:
    """LWSM-1023 § 4.3. Nor is it a conflict: a compose file does not disagree
    about where `manage.py runserver` listens (LWSM-1631). Rules 3 and 11 keep
    the older ranking, and their conflicts, a web service's port alone."""
    make_project(
        tmp_path,
        "proj",
        {**files, **COMPOSE_WEB, ".env": "PORT=3001\n"},
        *(["bin/rails"] if files is RAILS else []),
    )

    result = scan_root(tmp_path)
    project = by_name(result)["proj"]

    assert project.port is not None
    assert project.port.port == port
    assert [conflict.port for conflict in project.port_conflicts] == conflicts
    assert any("disagree" in reason for reason in result.skipped) is bool(conflicts)


@pytest.mark.parametrize(
    ("files", "port", "conflict"),
    [
        ({"manage.py": "", "README.md": "http://localhost:9000\n"}, 8000, 9000),
        ({**RAILS, ".env.local": "PORT=3001\n", ".env": "PORT=3002\n"}, 3001, 3002),
    ],
    ids=["readme", "two-the-command-reads"],
)
def test_a_framework_command_keeps_the_conflicts_that_are_about_it(
    tmp_path: Path, files: dict[str, str], port: int, conflict: int
) -> None:
    """LWSM-1023 § 4.3: the README, and a source the command does read, still
    disagree with the port in use."""
    make_project(
        tmp_path, "proj", {**files, **COMPOSE_WEB}, *({"bin/rails"} & {*files})
    )

    project = by_name(scan_root(tmp_path))["proj"]

    assert project.port is not None
    assert project.port.port == port
    assert [found.port for found in project.port_conflicts] == [conflict]


def test_a_compose_file_never_outranks_the_rails_default(tmp_path: Path) -> None:
    make_project(tmp_path, "proj", {**RAILS, **COMPOSE_WEB}, "bin/rails")

    port = by_name(scan_root(tmp_path))["proj"].port

    assert port is not None
    assert (port.port, port.source) == (3000, "Rails")


def test_listing_a_project_is_bounded_and_flat(tmp_path: Path, monkeypatch) -> None:
    """LWSM-1023 § 4.5: one directory, no recursion, capped by count and time."""
    make_project(
        tmp_path, "proj", {"b.go": "", "a.go": "", "c.txt": "", "sub/d.go": ""}
    )
    project = tmp_path / "proj"
    reasons: list[str] = []
    ample = scanner.Deadline(expires_at=1.0, now=lambda: 0.0)
    assert scanner._root_files(project, ".go", ample, reasons.append) == [
        "a.go",
        "b.go",
    ]
    assert reasons == []

    # Every entry matches, so a listing that goes on returns more than the cap.
    many = make_project(tmp_path, "many", {f"f{n}.go": "" for n in range(5)})
    monkeypatch.setattr(scanner, "MAX_ROOT_ENTRIES", 2)
    assert len(scanner._root_files(many, ".go", ample, reasons.append)) == 2
    assert any("more than 2 entries" in reason for reason in reasons)

    spent = scanner.Deadline(expires_at=0.0, now=lambda: 0.0)
    with pytest.raises(scanner._BudgetExpired):
        scanner._root_files(project, ".go", spent, reasons.append)


# --- LWSM-1628: a `php -S` server named by composer.json ----------------------


def composer(**scripts: object) -> dict[str, str]:
    return {"composer.json": json.dumps({"scripts": scripts}), "index.php": "<?php\n"}


PHP_SERVE = "php -S localhost:8080"
NO_TIMEOUT = "Composer\\Config::disableProcessTimeout"


@pytest.mark.parametrize(
    ("scripts", "port"),
    [
        ({"dev": PHP_SERVE}, 8080),
        ({"start": "vite", "serve": PHP_SERVE}, 8080),
        ({"dev": "php -S localhost:8082", "start": "php -S localhost:8081"}, 8081),
        ({"start": [NO_TIMEOUT, PHP_SERVE]}, 8080),
        ({"start": [PHP_SERVE]}, 8080),
        ({"start": "php -S 127.0.0.1:80 index.php"}, 80),
    ],
    ids=["dev", "a later script", "start first", "list", "list of one", "router"],
)
def test_a_composer_script_naming_a_php_server_is_found(
    tmp_path: Path, scripts: dict[str, object], port: int
) -> None:
    """INV-15 of LWSM-1628, and § 4.1's order of the scripts."""
    make_project(tmp_path, "proj", composer(**scripts))

    project = by_name(scan_root(tmp_path))["proj"]

    assert project.kind is LauncherKind.PHP
    assert project.port == PortFinding(port, PortRule.EXPLICIT, "composer.json")


@pytest.mark.parametrize(
    "body",
    [
        "[]",
        "5",
        "not json",
        '{"scripts": 5}',
        '{"scripts": [["php -S localhost:8080"]]}',
        *(
            json.dumps({"scripts": {"start": value}})
            for value in (
                None,
                5,
                {"a": PHP_SERVE},
                [],
                [5],
                [[PHP_SERVE]],
                [NO_TIMEOUT],
                [PHP_SERVE, "@build"],
                [PHP_SERVE, PHP_SERVE],
                f"{PHP_SERVE} && rm -rf x",
                f"{PHP_SERVE}\n",
                f"{PHP_SERVE}\x00",
                "php -S localhost:$PORT",
                "php -d auto_prepend_file=x -S localhost:8080",
                "@build",
                "vendor/bin/php -S localhost:8080",
                "php -S localhost:8080 " + "a " * 200_000,
            )
        ),
        "[" * 20_000,
    ],
    ids=lambda body: body[:40],
)
def test_any_other_composer_json_is_no_match_and_harms_nothing(
    tmp_path: Path, body: str
) -> None:
    """LWSM-1628 § 4.1: one command of one form, from a file nobody vouches for."""
    make_project(tmp_path, "proj", {"composer.json": body, "index.php": ""})
    make_project(tmp_path, "other", {"serve.py": "PORT = 8765\n"})

    assert set(by_name(scan_root(tmp_path))) == {"other"}


@pytest.mark.parametrize(
    "words",
    [
        "-t missing",
        "missing.php",
        ".",
        "public",
        "-t ..",
        "-t .. index.php",
        "../outside/index.php",
        "-t linked",
        "-t linked index.php",
        "linked.php",
        "linked/index.php",
        "-t inside",
        # Longer than a file name may be, which `lstat` refuses with an error.
        "-t " + "a" * 300,
    ],
    ids=lambda words: words[:20],
)
def test_a_php_server_whose_file_is_not_the_projects_own_says_so(
    tmp_path: Path, words: str
) -> None:
    """LWSM-1628 § 4.1: the gate's file must exist. A link is refused too, as
    every file a scan reads is."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "index.php").write_text("", encoding="utf-8")
    project = make_project(
        tmp_path / "roots",
        "proj",
        {
            **composer(start=f"{PHP_SERVE} {words}"),
            "public/a.php": "",
            "web/index.php": "",
        },
    )
    (project / "inside").symlink_to(project / "web", target_is_directory=True)
    (tmp_path / "roots" / "index.php").write_text("", encoding="utf-8")
    (project / "linked").symlink_to(outside, target_is_directory=True)
    (project / "linked.php").symlink_to(outside / "index.php")

    result = scan_root(tmp_path / "roots")

    assert result.projects == ()
    assert any("composer.json's start script" in r for r in result.skipped)


@pytest.mark.parametrize("option", ["-t ", ""], ids=["DIR", "ROUTER"])
@pytest.mark.parametrize("listed", [False, True], ids=["string", "list"])
def test_an_over_long_composer_script_is_refused_before_its_path_is_resolved(
    tmp_path: Path, monkeypatch, option: str, listed: bool
) -> None:
    """LWSM-1628 § 4.1. Resolving a path costs the square of its length, so a
    script that fills a file under the byte cap held the scan for minutes, with
    no deadline check inside. A script at the line cap is still read: the time of
    one is what the second half bounds."""
    fill = f"{PHP_SERVE} {option}"
    over = fill + "a/" * scanner.MAX_SOURCE_LINE_CHARS
    make_project(tmp_path, "over", composer(start=[over] if listed else over))
    at_cap = (fill + "a/" * scanner.MAX_SOURCE_LINE_CHARS)[
        : scanner.MAX_SOURCE_LINE_CHARS
    ]
    make_project(tmp_path, "at-cap", composer(start=[at_cap] if listed else at_cap))
    asked: list[int] = []
    real = scanner.launcher_path

    def counted(project: Path, argv: tuple[str, ...]) -> Path | None:
        asked.append(max(map(len, argv)))
        return real(project, argv)

    monkeypatch.setattr(scanner, "launcher_path", counted)

    started = time.perf_counter()
    assert scan_root(tmp_path).projects == ()
    assert time.perf_counter() - started < 1.0

    assert asked == [len(at_cap) - len(fill)]


def test_a_linked_composer_json_is_not_read(tmp_path: Path) -> None:
    (tmp_path / "composer.json").write_text(
        composer(start=PHP_SERVE)["composer.json"], encoding="utf-8"
    )
    project = make_project(tmp_path / "roots", "proj", {"index.php": ""})
    (project / "composer.json").symlink_to(tmp_path / "composer.json")

    result = scan_root(tmp_path / "roots")

    assert result.projects == ()
    assert any("composer.json cannot be read" in reason for reason in result.skipped)


def test_no_other_source_moves_or_disputes_a_php_port(tmp_path: Path) -> None:
    """LWSM-1628 § 4.1: `php -S` ignores `PORT`, and a compose file's port is
    its database's."""
    make_project(
        tmp_path,
        "proj",
        {**composer(start=PHP_SERVE), **COMPOSE_WEB, ".env": "PORT=3000\n"},
    )

    project = by_name(scan_root(tmp_path))["proj"]

    assert project.port is not None
    assert (project.port.port, project.port_conflicts) == (8080, ())


# --- LWSM-1628: a Docker Compose project ---------------------------------------

WEB_COMPOSE = 'services:\n  web:\n    ports:\n      - "8080:80"\n'


def test_a_scan_never_runs_docker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """INV-4 of LWSM-1628. Any `docker` a scan ran would be this one, which
    leaves a file behind."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    ran = tmp_path / "docker-ran"
    docker = bin_dir / "docker"
    docker.write_text(f"#!/bin/sh\n: > '{ran}'\n", encoding="utf-8")
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    make_project(tmp_path / "roots", "proj", {"compose.yaml": WEB_COMPOSE})

    found = by_name(scan_root(tmp_path / "roots"))["proj"]

    assert found.kind is LauncherKind.COMPOSE
    assert not ran.exists()


def test_a_compose_port_says_which_file_it_came_from(tmp_path: Path) -> None:
    """LWSM-1628 § 4.3: both files are read, and no other source of a port."""
    make_project(
        tmp_path,
        "proj",
        {
            "compose.yaml": "services:\n  web:\n    build: .\n",
            "compose.override.yaml": WEB_COMPOSE,
            ".env": "PORT=3000\n",
            "README.md": "Open http://localhost:3005/\n",
        },
    )

    found = by_name(scan_root(tmp_path))["proj"]

    assert found.port == PortFinding(8080, PortRule.COMPOSE, "compose.override.yaml")
    assert found.port_conflicts == ()


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ("include:\n  - other.yaml\n", "compose.yaml uses extends, include"),
        (
            "services:\n  web:\n    profiles: [dev]\n    ports:\n      - 8080:80\n",
            "compose.yaml has a profiles key",
        ),
        ("services:\n  web:\n    network_mode: host\n", "(network_mode: host)"),
        ("services:\n  db:\n    image: postgres\n", "no launcher matched"),
    ],
)
def test_a_compose_file_with_no_web_server_is_not_listed(
    tmp_path: Path, body: str, reason: str
) -> None:
    """LWSM-1628 § 4.3: where the file holds text the reader cannot follow, the
    reason says so."""
    make_project(tmp_path, "proj", {"compose.yaml": body})

    result = scan_root(tmp_path)

    assert result.projects == ()
    assert any(reason in skipped for skipped in result.skipped)


def test_a_linked_compose_file_is_not_read(tmp_path: Path) -> None:
    (tmp_path / "compose.yaml").write_text(WEB_COMPOSE, encoding="utf-8")
    project = make_project(tmp_path / "roots", "proj", {})
    (project / "compose.yaml").symlink_to(tmp_path / "compose.yaml")

    result = scan_root(tmp_path / "roots")

    assert result.projects == ()
    assert any("compose.yaml cannot be read" in reason for reason in result.skipped)


# --- LWSM-1638: a project's files naming a folder on a dead mount ------------


def test_a_launcher_naming_a_dead_mount_does_not_hold_the_scan(
    dead_mount, tmp_path: Path
) -> None:
    """A crafted `start.sh` could hold the scan until its server came back, and
    every project's result with it. The word before the dead one is still tried,
    so an ordinary log redirect costs nothing."""
    make_project(
        tmp_path,
        "logs-there",
        {
            "start.sh": f"exec python3 app.py >> {dead_mount.path}/app.log\n",
            "app.py": "PORT = 8123\n",
        },
        "start.sh",
    )
    make_project(
        tmp_path,
        "runs-there",
        {"start.sh": f"exec python3 {dead_mount.path}/app.py\n"},
        "start.sh",
    )

    result = scan_root(tmp_path)

    assert dead_mount.held == [], "the scan's thread asked the dead mount"
    found = by_name(result)
    assert found["logs-there"].port is not None
    assert found["logs-there"].port.port == 8123
    assert found["runs-there"].port is None
    assert not found["runs-there"].read_cleanly, "an unread file is not a clean one"
    assert result.timed_out is False


@pytest.mark.parametrize("how", ["words", "imports"])
def test_one_project_s_dead_paths_do_not_use_up_the_scan(
    dead_mount, tmp_path: Path, how: str
) -> None:
    """Each path waited its whole limit, so a dozen of them in one project took the
    time of the scan, and that project and every later one were left out.

    Dies on asking about them all, and on counting for the scan and not the project."""
    paths = [f"{dead_mount.path}/{n}/app.js" for n in range(12)]
    files = (
        {"start.sh": f"exec node {' '.join(paths)}\n"}
        if how == "words"
        else {
            "start.sh": "exec node server.js\n",
            "server.js": "".join(f'import "./far/{n}.js"\n' for n in range(12)),
        }
    )
    (make_project(tmp_path, "aaa", files, "start.sh") / "far").symlink_to(
        dead_mount.path
    )
    make_project(
        tmp_path,
        "logs-there",
        {
            "start.sh": f"exec python3 app.py >> {dead_mount.path}/app.log\n",
            "app.py": "PORT = 8123\n",
        },
        "start.sh",
    )
    began = time.monotonic()

    result = scan_root(tmp_path)

    assert time.monotonic() - began < 8 * boundedpath.RESOLVE_SECONDS
    found = by_name(result)
    assert found["aaa"].port is None and not found["aaa"].read_cleanly
    assert found["logs-there"].port.port == 8123
    assert any("cannot be resolved" in reason for reason in result.skipped)
    assert dead_mount.held == []


PHP_THROUGH_WEB = '{"scripts": {"start": "php -S localhost:8090 web/r.php"}}'


@pytest.mark.parametrize(
    ("link", "files"),
    [
        ("bin", {}),
        ("Properties", {"site.csproj": WEB_CSPROJ}),
        ("archetypes", {"config.toml": ""}),
    ],
)
def test_a_folder_linked_to_a_dead_mount_does_not_hold_the_scan(
    dead_mount, tmp_path: Path, link: str, files: dict[str, str]
) -> None:
    """Every rule that looks inside a folder of the project. The other rules
    still have their turn."""
    files |= {"serve.py": "PORT = 8123\n"}
    project = make_project(tmp_path, "shop", files)
    (project / link).symlink_to(dead_mount.path)

    result = scan_root(tmp_path)

    assert dead_mount.held == [], "the scan's thread asked the dead mount"
    assert "shop" in by_name(result)


def test_a_composer_script_that_cannot_be_judged_is_not_a_plain_folder(
    dead_mount, tmp_path: Path
) -> None:
    """Rule 11 asks whether the script serves the app's own code. No answer is
    not "no": the project was dropped to a lower rule, and the merge replaced
    its stored launcher. Its folder is named as one nobody could look at."""
    project = make_project(
        tmp_path,
        "shop",
        {"composer.json": PHP_THROUGH_WEB, "serve.py": "PORT = 8123\n"},
    )
    (project / "web").symlink_to(dead_mount.path)
    make_project(tmp_path, "other", {"serve.py": "PORT = 8124\n"})

    result = scan_root(tmp_path)

    assert dead_mount.held == [], "the scan's thread asked the dead mount"
    assert set(by_name(result)) == {"other"}
    assert result.unlistable_roots == (project,)
    assert any("shop" in r and "no answer" in r for r in result.skipped)


def test_a_rescan_keeps_the_launcher_of_a_script_it_could_not_judge(
    dead_mount, tmp_path: Path
) -> None:
    """Nor does it call the project missing."""
    files = {"composer.json": PHP_THROUGH_WEB, "serve.py": "PORT = 8123\n"}
    project = make_project(tmp_path, "shop", files)
    stored = registry.ProjectRecord(
        path=project,
        name="shop",
        kind=LauncherKind.PHP,
        argv=("composer", "run", "start"),
        port=8090,
    )
    (project / "web").symlink_to(dead_mount.path)

    merged = registry.merge([stored], scan_root(tmp_path), (tmp_path,), lambda: "now")

    assert merged.records == [stored]
    assert merged.counts[registry.MISSING] == 0


def test_a_unit_that_works_on_a_dead_mount_does_not_hold_the_scan(
    dead_mount, tmp_path: Path
) -> None:
    """LWSM-1695. No answer is not "somebody else's unit": the merge would replace
    the stored launcher. The other projects still come back.

    Dies on a look at the unit's folder with no limit, and on taking no answer
    for no."""
    project = make_project(tmp_path, "shop", {"serve.py": "PORT = 8123\n"})
    make_project(tmp_path, "other", {"serve.py": "PORT = 8124\n"})
    units = FakeUnits(
        units={
            "shop.service": {
                "LoadState": "loaded",
                "FragmentPath": "/etc/systemd/user/shop.service",
                "WorkingDirectory": f"{dead_mount.path}/shop",
            }
        }
    )
    stored = registry.ProjectRecord(
        path=project, name="shop", kind=LauncherKind.SYSTEMD, unit="shop.service"
    )

    result = scan_root(tmp_path, units)

    assert dead_mount.held == [], "the scan's thread asked the dead mount"
    assert set(by_name(result)) == {"other"}
    assert result.unlistable_roots == (project,)
    merged = registry.merge([stored], result, (tmp_path,), lambda: "now")
    assert stored in merged.records
    assert merged.counts[registry.MISSING] == 0


def test_a_linked_folder_without_the_file_is_not_reported(tmp_path: Path) -> None:
    project = make_project(tmp_path / "root", "tool", {"serve.py": "PORT = 8123\n"})
    (tmp_path / "bin").mkdir()
    (project / "bin").symlink_to(tmp_path / "bin")

    assert list(scan_root(tmp_path / "root").skipped) == []


# --- LWSM-1638: which Compose port may be a script project's -----------------


@pytest.mark.parametrize(
    ("services", "port"),
    [
        ('  db:\n    image: postgres:16\n    ports: ["5432:5432"]\n', None),
        ("  db:\n    image: postgres:16\n    ports:\n      - 5432:5432\n", None),
        ("  dns:\n    image: acme/dns\n    ports:\n      - 5353:53/udp\n", None),
        (
            "  docs:\n    image: acme/docs\n    profiles: [docs]\n"
            "    ports:\n      - 9000:80\n",
            9000,
        ),
        (
            "  docs:\n    image: acme/docs\n    profiles: [docs]\n"
            "    ports:\n      - 9000:80\n"
            "  web:\n    image: acme/web\n    ports:\n      - 8080:80\n",
            8080,
        ),
        (
            "  web:\n    image: acme/web\n    ports:\n      - 8080:80/tcp\n"
            "  db:\n    image: postgres:16\n    ports:\n      - 5432:5432\n",
            8080,
        ),
        (
            "  web:\n    <<: *common\n    ports:\n      - target: 80\n"
            '        published: "8080"\n',
            8080,
        ),
        (
            "  web:\n    ports:\n      - 127.0.0.1:8080:80\n"
            "  admin:\n    ports:\n      - 8081:80\n",
            None,
        ),
    ],
    ids=[
        "database on one line",
        "database",
        "udp",
        "profile",
        "profile beside one without",
        "web beside database",
        "merged",
        "two webs",
    ],
)
def test_a_script_project_takes_only_a_web_service_s_compose_port(
    tmp_path: Path, services: str, port: int | None
) -> None:
    """A second reader took any published port, so a script beside a Compose file
    for its database was given 5432, and the database read as the project."""
    make_project(
        tmp_path,
        "proj",
        {
            "start.sh": "exec ./server\n",
            "compose.yaml": f"services:\n{services}",
        },
        "start.sh",
    )

    found = by_name(scan_root(tmp_path))["proj"]

    expected = PortFinding(port, PortRule.COMPOSE, "compose.yaml") if port else None
    assert found.port == expected


@pytest.mark.parametrize(
    "text",
    [
        'x-web: &web\n  ports: ["8080:80"]\nservices:\n  web:\n    <<: *web\n',
        "web:\n  image: acme/web\n  ports:\n    - 8080:80\n",
        "include:\n  - web.yaml\nservices:\n  db:\n    image: postgres:16\n",
        "services:\n  web:\n    extends: base\n",
        "services:\n  web:\n    ports: *web\n",
        "services:\n  web: {ports: ['8080:80']}\n",
        "services: {web: {ports: ['8080:80']}}\n",
    ],
    ids=["x- key", "no services", "include", "extends", "alias", "one line", "all"],
)
def test_a_compose_port_the_reader_cannot_follow_is_said(
    tmp_path: Path, text: str
) -> None:
    """The file may give the port, so the README's is not used in its place, and
    the reading is not clean: a rescan then keeps the port that is stored."""
    files = {"start.sh": "exec ./server\n", "compose.yaml": text}
    files["README.md"] = "Open http://localhost:3000\n"
    make_project(tmp_path, "proj", files, "start.sh")

    result = scan_root(tmp_path)

    found = by_name(result)["proj"]
    assert found.port is None
    assert found.read_cleanly is False
    assert any("compose.yaml may give its port" in reason for reason in result.skipped)


@pytest.mark.parametrize(
    "text",
    [
        "services:\n  db:\n    image: postgres:16\n    ports: *db\n",
        "x-env: &env\n  A: b\nservices:\n  app:\n    <<: *env\n",
        "services:\n  dns:\n    ports:\n      - 5353:53/udp\n",
        "services:\n  app:\n    image: acme/app\n    # ports: none\n",
    ],
    ids=["database", "anchor without ports", "udp", "comment"],
)
def test_a_compose_file_that_gives_no_web_port_leaves_the_others(
    tmp_path: Path, text: str
) -> None:
    """The other half: not every anchor is a doubt, or no such project would
    ever have a port."""
    files = {"start.sh": "exec ./server\n", "compose.yaml": text}
    files["README.md"] = "Open http://localhost:3000\n"
    make_project(tmp_path, "proj", files, "start.sh")

    found = by_name(scan_root(tmp_path))["proj"]

    assert (found.port and found.port.port, found.read_cleanly) == (3000, True)


def test_a_declared_port_needs_no_compose_file(tmp_path: Path) -> None:
    files = {"start.sh": "PORT=4000\nexec ./server\n"}
    files["compose.yaml"] = "services:\n  web:\n    extends: base\n"
    make_project(tmp_path, "proj", files, "start.sh")

    found = by_name(scan_root(tmp_path))["proj"]

    assert (found.port and found.port.port, found.read_cleanly) == (4000, True)


def test_a_rescan_keeps_the_port_a_compose_file_no_longer_shows(
    tmp_path: Path,
) -> None:
    """Through the merge: the stored and the confirmed port both went."""
    files = {"start.sh": "exec ./server\n"}
    files["compose.yaml"] = "x-w: &w\n  ports: ['8080:80']\nservices:\n  w: *w\n"
    project = make_project(tmp_path, "proj", files, "start.sh")
    first = registry.merge([], scan_root(tmp_path), (tmp_path,), lambda: "now")
    stored = replace(first.records[0], port=8080, confirmed_port=8081)

    merged = registry.merge([stored], scan_root(tmp_path), (tmp_path,), lambda: "now")

    (record,) = merged.records
    assert record.path == project
    assert (record.port, record.confirmed_port) == (8080, 8081)


# --- LWSM-1478: what the window shows is translated -------------------------


@pytest.mark.gui
def test_a_scans_reasons_are_translated(tmp_path: Path, qapp) -> None:
    """The entry's name in front of a reason the launcher rules wrote, and a
    list of ports, are sentences inside a sentence."""
    make_project(
        tmp_path,
        "web",
        {
            "start.sh": "#!/bin/sh\nexec python3 -m http.server --port 4321\n",
            ".env": "PORT=3000\n",
            "README.md": "Open http://localhost:7000\n",
        },
        "start.sh",
    )
    make_project(
        tmp_path, "hop", {"run.sh": "#!/bin/sh\nexec python3 ../x.py\n"}, "run.sh"
    )
    (tmp_path / "link").symlink_to(tmp_path / "web")
    (tmp_path / "file").touch()

    skipped = scan_root(tmp_path).skipped

    assert "'hop': hop target '../x.py' is outside the project" in skipped
    assert (
        "'web': port sources disagree; using 4321 from start.sh, "
        "also 3000 from .env, 7000 from README.md"
    ) in skipped
    with in_capitals():
        assert sorted(shown(reason) for reason in skipped) == [
            "'file': IS NOT A DIRECTORY",
            "'hop': HOP TARGET '../x.py' IS OUTSIDE THE PROJECT",
            "'link': IS A SYMLINK, REFUSED",
            "'web': PORT SOURCES DISAGREE; USING 4321 FROM start.sh, "
            "ALSO 3000 FROM .env, 7000 FROM README.md",
        ]


@pytest.mark.gui
def test_a_file_the_scanner_refuses_to_read_is_translated(tmp_path: Path, qapp) -> None:
    """The reason travels as an `OSError`'s `strerror`, then inside a note."""
    make_project(tmp_path, "big", {"package.json": ""})
    limit = scanner.MAX_SOURCE_FILE_BYTES
    os.truncate(tmp_path / "big" / "package.json", limit + 1)

    skipped = scan_root(tmp_path).skipped

    said = f"too large: {limit + 1} bytes, limit {limit}"
    assert f"'big': package.json cannot be read ({said})" in skipped
    with in_capitals():
        assert f"'big': package.json CANNOT BE READ ({said.upper()})" in [
            shown(reason) for reason in skipped
        ]


@pytest.mark.gui
def test_the_tails_of_a_long_scan_are_translated(tmp_path: Path, qapp) -> None:
    for index in range(scanner.MAX_SKIP_REASONS + 2):
        (tmp_path / f"f-{index:04d}").touch()
        (tmp_path / f"d-{index:04d}").mkdir()

    skipped = scan_root(tmp_path).skipped

    with in_capitals():
        said = [shown(reason) for reason in skipped]
    assert "AND 2 MORE PROBLEM(S), NOT SHOWN" in said
    assert "AND 2 MORE FILE(S) AND HIDDEN FOLDER(S), NOT SHOWN" in said
