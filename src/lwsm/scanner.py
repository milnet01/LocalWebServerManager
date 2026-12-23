"""Detect projects, their launchers and their declared ports.

Core module: `QtCore` only marks its sentences for translation
(`docs/standards/coding-overrides.md § O1`). Contract:
`docs/specs/LWSM-1006-scanner-detection.md`.

Everything this module reads belongs to somebody else, so it ships the bounds
that make reading it safe (LWSM-1050): a per-file byte cap, a per-line cap, a
per-line deadline, symlink refusal at both the candidate and the file level, a
non-regular refusal, and a containment check on the one file a launcher names.

Where a project says nothing about its port, it comes back honestly *unknown*.
`PortFinding` is never a guess.
"""

from __future__ import annotations

import ast
import enum
import errno
import io
import json
import os
import re
import stat
import subprocess
import threading
import time
import warnings
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial, reduce
from pathlib import Path
from typing import Protocol

from PySide6.QtCore import QT_TRANSLATE_NOOP

import lwsm
from lwsm import boundedpath, compose
from lwsm.configfile import MAX_DISPLAY_NAME_CHARS, BoundedReasons, display_text
from lwsm.message import Message, counted
from lwsm.registry import (
    DECLARED_PORT_RANGE,
    LauncherKind,
    PortFinding,
    PortRule,
    unit_source,
)
from lwsm.trust import hugo_config, launcher_path, php_server, plain_words

# Re-exported deliberately. `LauncherKind` moved to `registry.py` with LWSM-1007
# because the loader has to validate against it at run time, and this module
# already imported from there — adding the reverse import would have closed a
# cycle that stops the package importing at all. The re-export keeps
# `scanner.LauncherKind` resolving, though no module in this tree spells it
# that way any more (LWSM-1273); `__all__` keeps ruff from calling the import
# unused.
# `MAX_DISPLAY_NAME_CHARS` joins `LauncherKind` here for the same reason: it
# moved to `configfile.py` with the sanitiser that reads it (LWSM-1249), and
# `scanner.MAX_DISPLAY_NAME_CHARS` is cited by two tests and by
# `docs/specs/LWSM-1007-registry-persistence.md`, so the name stays resolvable
# from here. Listed in `__all__` because a re-export is what it is.
# `PortRule` and `PortFinding` followed `LauncherKind` for its reason when
# `ProjectRecord` began to store them (LWSM-1385 § 4.1); the scanner still
# builds every finding, and the tests spell them `scanner.` throughout.
__all__ = ["MAX_DISPLAY_NAME_CHARS", "LauncherKind", "PortFinding", "PortRule"]

# 256 KB for a sibling's source, against `registry.py`'s 1 MiB for a config
# file this app owns. Named MAX_SOURCE_* rather than reusing that constant
# because they are different numbers for different jobs, and one name for two
# values is the ambiguity `documentation-overrides.md § DOC1` bans.
MAX_SOURCE_FILE_BYTES = 256 * 1024
MAX_SOURCE_LINE_CHARS = 4096

# A rejection reason reaches the app log, and the name in it
# is a scan-root subdirectory name — attacker-supplied, and a Linux filename may
# contain a newline. Same name and value as `configfile.py::MAX_REASON_CHARS`,
# since it bounds the same thing for the same reason. It clips each VALUE
# `_quoted` interpolates, not the whole reason, so a reason quoting two values
# runs to about twice this plus its fixed text (LWSM-1273).
MAX_REASON_CHARS = 120


# Clipping each reason bounds how LONG they are and nothing bounds how MANY.
# `registry.py` shipped the first half and needed LWSM-1115 for the second,
# after a file at its size cap produced 524,271 reasons. A scan root with a
# large subdirectory count reaches the same shape by a different road.
#
# The same value as `registry.py::MAX_REASONS` and deliberately not shared: the
# two bound different populations — hand-edited records in one file against
# subdirectories on disk — so they will move independently.
MAX_SKIP_REASONS = 100

# The tail of the second budget, for plain files and dot-named entries
# (LWSM-1384). Named so `firstrun.worth_showing` can recognise it.
MINOR_TAIL = counted(
    "Core", "and %1 more file(s) and hidden folder(s), not shown", None, 0
)

# Entries read from one scan root, or from one project's own directory
# (`_root_files`). Each is held until the sort, so without a
# cap a huge root costs memory in proportion to its size and can spend the
# whole budget listing (review-code 2026-10-01 L4-L4). Far above any folder of
# projects a person keeps.
MAX_ROOT_ENTRIES = 10_000

# Checked before each candidate and, inside a file read, before each line. A
# wall-clock check between files cannot interrupt work already under way.
SCAN_BUDGET_SECONDS = 20.0

# `systemctl`'s OWN budget, not the scan's. Drawing it from the scan deadline
# would let one hung call consume all 20 seconds and set `timed_out`, which
# contradicts § 6's promise that a systemd-less machine scans normally: a scan
# cannot both carry on normally and be out of time.
SYSTEMCTL_TIMEOUT_SECONDS = 2.0

# `design.md`'s exclusion list and depth bound, applied at the only place this
# item still reads a file below the project root (§ 4.5 constraints 3 and 4).
EXCLUDED_DIR_NAMES = frozenset(
    {"node_modules", ".git", ".venv", "venv", "__pycache__", "dist", "build", ".cache"}
)
MAX_HOP_DEPTH = 3

# How many of the paths one project's files name may go unanswered before its other
# hops are refused unasked. Not the first: a log file on a dead share must not hide
# the server named beside it.
MAX_UNANSWERED_HOPS = 2

# How many relative imports of one launcher are followed (§ 4.5, LWSM-1155).
# Measured 2026-08-20 against the project that motivated the rule: its
# `serve.mjs` carries eight imports, of which five are bare (`node:http`,
# `node:fs/promises`, ...) and **three** are relative — and the port is in the
# third. So the bound has to clear 3, and this is a shade under 3x that. The
# `Deadline` bounds the total work either way; this bounds the work ONE hostile
# launcher can demand, which the deadline can only do by spending the whole
# scan's budget on it and degrading every other candidate's row.
MAX_IMPORT_HOPS = 8

# The *declared* range, not ADR-0005's 1024-65535, which governs the override
# the user types. A project may legitimately declare 80.
PORT_RANGE = DECLARED_PORT_RANGE


class Confidence(enum.Enum):
    DETECTED = "detected"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class DetectedProject:
    """One project the Scanner is willing to list.

    **No `actions` field and no user-owned field of any kind.** That is the
    structural half of `design.md § Custom project actions`'s rule that
    detection never authors an executable action: a merge that wanted to promote
    scanned content into an executable one would have to add the field first,
    which is a visible change rather than a forgotten one.
    """

    path: Path  # RESOLVED, absolute; the identity (ADR-0005)
    name: str
    kind: LauncherKind
    argv: tuple[str, ...]  # empty for SYSTEMD; the unit drives it
    unit: str | None
    port: PortFinding | None  # None means "unknown", never a guess
    # The other sources that named a DIFFERENT port than `port`, highest
    # confidence first (`design.md § Robustness` measure 3: the winner is
    # chosen and the disagreement is kept, never silently resolved).
    port_conflicts: tuple[PortFinding, ...] = ()
    # Whether this project's detection raised no problem at all, a harmless one
    # included. Only then is `port=None` an observation
    # that the project declares no port, which the merge may act on; otherwise
    # it stays "could not tell" (LWSM-1309, LWSM-1131 § 4.1). False by default,
    # the direction that keeps a stored port.
    read_cleanly: bool = False

    @property
    def confidence(self) -> Confidence:
        """Derived, never stored: two fields able to disagree is the shape
        `coding-overrides.md § O5` exists to prevent."""
        return Confidence.UNKNOWN if self.port is None else Confidence.DETECTED


@dataclass(frozen=True)
class ScanResult:
    projects: tuple[DetectedProject, ...]
    skipped: tuple[str, ...]
    timed_out: bool  # the budget expired; `projects` is partial

    # Roots `os.scandir` refused, and roots listed only in part (more than
    # `MAX_ROOT_ENTRIES` entries). A separate field rather than a reading of
    # `skipped`, because those are two different kinds of thing (LWSM-1131
    # § 4.3): a per-entry skip — "is not a directory", "no launcher matched" —
    # means the scanner LOOKED at something and rejected it, which is evidence.
    # A root that could not be listed, wholly or in part, means an unknown
    # number of projects were never seen at all, and only that may suppress the
    # merge's *missing* check.
    #
    # `skipped` is `tuple[str, ...]`, so one stray file in a scan root makes it
    # non-empty: a merge reading it as a blanket signal would never flag anything
    # missing on any populated machine, while a clean fixture passed.
    #
    # A project whose launcher rule got no answer from the disk is here too
    # (LWSM-1638): its launcher is unknown, not gone.
    unlistable_roots: tuple[Path, ...] = ()

    # Rule 0 did not run for the whole scan: systemd could not be asked, or a
    # call to it failed and turned the lookup off. Then a project with no unit
    # has not been SEEN to have none, and the merge keeps a stored unit's
    # launch fields (review-code 2026-10-08 L04-M5). A value, for
    # `unlistable_roots`' reason: the reason string may not be parsed.
    units_unavailable: bool = False


@dataclass(slots=True)
class Deadline:
    """The scan's budget as one value, threaded into every read.

    `now` is injected so the budget test is deterministic rather than slow.
    """

    expires_at: float
    now: Callable[[], float]
    # How many paths named by the files of the project being read did not answer in
    # time. Each project has a `Deadline` of its own, with the scan's end.
    unanswered: int = 0

    def expired(self) -> bool:
        return self.now() >= self.expires_at

    def remaining(self) -> float:
        return max(0.0, self.expires_at - self.now())


class SupportsUnitLookup(Protocol):
    """The systemd surface, injected so `testing-overrides.md § T1` holds.

    Both calls are bounded by the scan's own deadline. `OSError` is the ONLY
    exception this Protocol may raise, and the real adapter is responsible for
    making that true — it **translates every other failure mode into one**.
    Three of them are not `OSError` subclasses and each would otherwise escape
    `scan()`: `subprocess.TimeoutExpired`, `subprocess.CalledProcessError` (with
    no user D-Bus session `systemctl --user` exits 1 with empty stdout), and the
    `json.JSONDecodeError` that parsing that empty stdout raises.
    """

    def unit_names(self, timeout: float) -> list[str]: ...

    def properties(
        self, unit: str, names: Sequence[str], timeout: float
    ) -> dict[str, str]:
        """TOTAL over `names`: every one is a key, absent ones map to "".

        Without that, `props["WorkingDirectory"]` on a unit that sets none
        raises `KeyError` — not an `OSError`, so the clause above does not catch
        it and it escapes `scan()`, taking every other project's row with it.
        """
        ...


class _BudgetExpired(Exception):
    """The scan deadline expired mid-read. Deliberately not an `OSError`: the
    candidate in progress is abandoned rather than rejected, because reporting
    what was read so far would hand the caller an honest-looking *unknown* the
    project never earned — and LWSM-1007 is about to persist that list."""


# --------------------------------------------------------------------------
# Turning somebody else's bytes into strings we are willing to show
# --------------------------------------------------------------------------

# Surrogates belong in this class as much as C0 and C1 do: `os.scandir` returns
# a name that is not valid UTF-8 as lone surrogates in \udc80-\udcff through
# `surrogateescape`, and a `str` holding one cannot be encoded back to UTF-8.
# `logging` catches its own encode failure and drops the record with a traceback
# on stderr — so the app keeps running and the evidence is gone — while a
# `json.dumps(...).encode()` raises outright, which is what LWSM-1007 will do to
# persist this list.
# `configfile.display_text` under this module's own name, so the call sites
# below are unchanged. It moved there for LWSM-1249, which needed the same
# treatment for a `.desktop` file's `Name` — see that function's docstring.
_display = display_text


def _quoted(value: object) -> str:
    """Escape and clip a value before it reaches a log or the UI.

    `configfile.py::quoted`'s rule, reimplemented rather than imported for the
    reason § 8 records about `read_bounded`. Escape first, then clip: clipping
    the input bounds the wrong string, because `repr` expands a non-printable
    astral character to a ten-character sequence (LWSM-1111).
    """
    escaped = repr(value)
    if len(escaped) <= MAX_REASON_CHARS:
        return escaped
    return f"{escaped[:MAX_REASON_CHARS]}…"


# --------------------------------------------------------------------------
# § 4.3 — reading somebody else's file
# --------------------------------------------------------------------------


def _open_source(path: Path) -> int:
    """The one place a sibling project's file is opened.

    `O_NONBLOCK` so a FIFO planted at `start.sh` returns instead of waiting for
    a writer, and `O_NOFOLLOW` because a symlinked `start.sh` is read straight
    through otherwise: `S_ISREG` and `os.access(X_OK)` both describe the
    *target*, so neither can see it. This is also the seam INV-20's test patches
    to record every path the scan touches.

    **Every component is walked with `O_NOFOLLOW`, not only the last**
    (LWSM-1332). The containment check that precedes an open resolves the path,
    and the open used to re-walk it by name — so a directory swapped for a
    symlink between the two was followed out of the project (CWE-367). Every
    caller passes a RESOLVED path, which holds no symlink, so a symlink met
    here appeared after the check and is refused: `O_DIRECTORY` makes it
    `ENOTDIR` rather than letting `O_PATH` open the link itself.
    """
    parts = Path(path).parts
    if not parts or parts[0] != os.sep:
        raise OSError(
            errno.EINVAL,
            Message(QT_TRANSLATE_NOOP("Core", "not an absolute path")),
            str(path),
        )
    walk = os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(os.sep, walk)
    try:
        for part in parts[1:-1]:
            child = os.open(part, walk, dir_fd=fd)
            os.close(fd)
            fd = child
        return os.open(
            parts[-1], os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=fd
        )
    finally:
        os.close(fd)


def _checked_descriptor(path: Path) -> int:
    """`_open_source(path)`, refused unless it is a regular file under the cap.

    **A hard link is accepted, and that is a decision, not an oversight**
    (known-issue-020, LWSM-1324). `applog._require_private_regular_file`
    refuses one, because the log is a file WE write and a link would send our
    records somewhere else. Here the file is someone else's and is only read:
    a hard-linked `start.sh` or `package.json` is an ordinary result of a
    backup or copy tool (`cp -al`, rsnapshot), refusing it would hide a real
    project, and what a link could leak is one port number and a rule name —
    `PortFinding` carries no file bytes. `fs.protected_hardlinks=1`, the
    distribution default, also requires the linker to own the target or be
    able to read and write it.
    """
    fd = _open_source(path)
    try:
        # Interrogated on the raw descriptor, before anything wraps it —
        # `os.fdopen` on a directory raises before its `with` block is entered,
        # which is how `registry.py` leaked 50 descriptors in 50 calls.
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise OSError(
                errno.EINVAL,
                Message(QT_TRANSLATE_NOOP("Core", "not a regular file")),
                str(path),
            )
        if info.st_size > MAX_SOURCE_FILE_BYTES:
            raise OSError(
                errno.EFBIG,
                Message(
                    counted(
                        "Core", "too large: %1 bytes, limit %2", None, info.st_size
                    ),
                    info.st_size,
                    MAX_SOURCE_FILE_BYTES,
                ),
                str(path),
            )
    except BaseException:
        os.close(fd)
        raise
    return fd


def _wrap[T](fd: int, open_it: Callable[[int], T]) -> T:
    """`open_it(fd)`, closing `fd` if it raises — typed by what it opens."""
    try:
        return open_it(fd)
    except BaseException:
        os.close(fd)
        raise


def _read_bytes(path: Path) -> bytes:
    """The whole file, under the byte cap — what `package.json` needs.

    JSON has no line structure to cap: a minified `package.json` with 300
    devDependencies is 6,252 characters on one line, and truncating it at 4096
    raises `JSONDecodeError`. Under a single line-capped reader every minified
    one — an ordinary artefact — would be reported as malformed.
    """
    handle = _wrap(_checked_descriptor(path), lambda fd: os.fdopen(fd, "rb"))
    with handle:
        # One byte past the cap, so a file that grew between the fstat and the
        # read is still refused rather than read whole.
        raw = handle.read(MAX_SOURCE_FILE_BYTES + 1)
    if len(raw) > MAX_SOURCE_FILE_BYTES:
        raise OSError(
            errno.EFBIG,
            Message(
                counted(
                    "Core", "too large: over %1 bytes", None, MAX_SOURCE_FILE_BYTES
                ),
                MAX_SOURCE_FILE_BYTES,
            ),
            str(path),
        )
    return raw


def _without_cut_number(kept: str) -> str:
    """The kept part of an over-long line, less a number at its end: the cut may
    have split it, and `8080` would read as `80`."""
    return kept.rstrip("0123456789")


def _cut_short_reason(path: Path) -> str:
    return Message(
        counted(
            "Core",
            "%1: a line over %2 characters was cut short",
            None,
            MAX_SOURCE_LINE_CHARS,
        ),
        _quoted(path.name),
        MAX_SOURCE_LINE_CHARS,
    )


def _read_lines(
    path: Path, deadline: Deadline, note: Callable[[str], None]
) -> list[str]:
    """Capped lines — what the port rules consume.

    A port declaration past character 4096 of one line is not a declaration
    anyone wrote on purpose, so the tail of an over-long line is **discarded
    rather than scanned**: that is what stops a pattern being split across a
    chunk boundary and matching half of itself. A number the cut may have split
    goes with the tail.

    Discarding is still a read cut short, so it is said, once per file, through
    `note`: silence left `DetectedProject.read_cleanly` True, and the merge reads
    a clean "no port" as "declares no port". A discarded part holding nothing but
    the line's newline lost nothing and says nothing.

    Decoded `errors="replace"`: a sibling's file is not required to be text, and
    a `UnicodeDecodeError` three levels into someone else's repo is not a fact
    worth stopping a scan for. `utf-8-sig` drops a leading byte order mark, which
    an editor adds unseen and which hides the first line's setting from the rules.
    """
    # The byte stream and the text over it, built as `fdopen(fd, "r")` builds
    # them, so the byte count below reads `raw` — a `.buffer` typeshed cannot
    # promise a `tell()` on (LWSM-1066).
    raw = _wrap(_checked_descriptor(path), lambda fd: os.fdopen(fd, "rb"))
    handle = io.TextIOWrapper(raw, encoding="utf-8-sig", errors="replace")
    lines: list[str] = []
    with handle:
        discarding = False
        said = False
        while True:
            if deadline.expired():
                raise _BudgetExpired
            chunk = handle.readline(MAX_SOURCE_LINE_CHARS)
            if not chunk:
                break
            # Bytes consumed from the file, not characters decoded: the cap is
            # in bytes, and a character is up to four of them (LWSM-1273).
            if raw.tell() > MAX_SOURCE_FILE_BYTES:
                raise OSError(
                    errno.EFBIG,
                    Message(
                        counted(
                            "Core",
                            "too large: over %1 bytes",
                            None,
                            MAX_SOURCE_FILE_BYTES,
                        ),
                        MAX_SOURCE_FILE_BYTES,
                    ),
                    str(path),
                )
            complete = chunk.endswith("\n")
            if discarding:
                discarding = not complete
                if chunk.rstrip("\n"):
                    lines[-1] = _without_cut_number(lines[-1])
                    if not said:
                        said = True
                        note(_cut_short_reason(path))
                continue
            if not complete and len(chunk) >= MAX_SOURCE_LINE_CHARS:
                discarding = True
            lines.append(chunk.rstrip("\n"))
    return lines


# --------------------------------------------------------------------------
# § 4.6 — the port rules
# --------------------------------------------------------------------------

COMMENT = re.compile(r"(?:^|\s)(?:#|//)")


def strip_comment(line: str) -> str:
    """The code part of `line`.

    A marker counts only at line start or after whitespace, and that single
    condition is the whole rule — **without it the stripper eats
    `http://localhost:3000` at the `//`**, silently killing one of rule 1's six
    documented forms. The first version written here was a quote-aware character
    loop that did exactly that damage, at 766 µs per call against this one's
    64 µs. Truncating a quoted `#` is harmless: the key left of the separator
    decides the match, and `NAME` is not a port key.

    Two markers, not three. In every language this module reads `;` is a
    *statement separator*, and including it lost the port on
    `cd /app ; exec node serve.mjs --port 8080`.

    Not applied to `systemctl` property values, which are not lines of a file
    (§ 4.6) — which is why the stripping happens at the call site rather than
    inside the rules.
    """
    match = COMMENT.search(line)
    return line if not match else line[: match.start()]


# LWSM-1190 — a port number in a sentence is advice, not a setting. Measured
# live 2026-08-24 against the real population: RetroDB's help text for moving
# off a busy port ("… Server Port, or PORT=5001 in the …") was read by rule 1,
# and MAME_Curator's validation message ("… expected an integer in 1024-65535")
# by rule 2. Both rows went from blank or right to CONFIDENTLY WRONG, which is
# the worse failure — the app matches status against whoever holds the port, so
# a wrong number reports a running project stopped.
#
# What separates the two is POSITION, the property LWSM-1183 already leans on
# for `$VAR`: a declaration begins at the start of a line, after a separator,
# or after a word that introduces one. Prose ends in an ordinary word, and
# neither `or` nor `"error:` is any of these.
#
# Deliberately narrow in one direction only. A declarator this set does not
# know costs a detection, and an undetected port is `None` — which this module
# already means as *unknown* and never as a guess. A wrong number is not
# recoverable that way, which is why the trade runs this way round.
_SEPARATORS = ";&|({[,"
# A command starts after these; a declaration is named after those. The bare
# `=` is the right-hand side of an assignment, where `opts = {"port": 5173}`
# puts the key rule 2 is looking for.
_COMMAND_WORDS = frozenset({"export", "env", "then", "do", "else", "elif", "="})
_DECLARATORS = frozenset({"const", "let", "var", "local", "declare", "readonly"})


def _declaration_position(line: str, end: int, known: list[int] | None = None) -> bool:
    """Whether the text before `end` leaves a declaration about to start.

    `_ASSIGNMENT` is defined with the hop rules below and is the same shell
    fact read from the other end: `FOO=1 PORT=8080` chains assignments, so a
    token that IS one still leaves the next one in position.

    Takes the line and an INDEX rather than a prefix, and reads backwards from
    it. The prefix form copied `line[:start]` per candidate match and then ran
    an `rstrip` and seven `rfind` scans over the copy — all of it to find one
    token — so a hostile line paid that for every REJECTED match. Measured
    2026-09-02 on `"x PORT=1 " * n`, where every match is rejected: 247 µs at
    576 characters and 22.9 ms at 9,216, growing about 3x per doubling, while
    `rule_2` on the same input stayed flat at 2.7 µs (LWSM-1222).

    Only the last token before `end` is ever used, and a separator or the
    start of the line ends it — so the work is the length of that token, not
    of the line. Verified against the prefix form over 4,030 shapes before the
    swap: a rewrite for speed that changes an answer is not a rewrite.

    **One token can be the whole line**, and then every match inside it walks
    back over every match before it: `a b.PORT=1.PORT=1…` cost 120 ms a line
    (LWSM-1463). `known` is the caller's record of the previous walk, as
    `[where it began, where it stopped]`. A walk reaching the point where the
    previous one began would retrace it, so it takes that one's answer and
    stops. Matches arrive left to right, so one line costs one walk in total.
    """
    index = end
    while index > 0 and line[index - 1].isspace():
        index -= 1
    stop = index
    while (
        stop > 0 and not line[stop - 1].isspace() and line[stop - 1] not in _SEPARATORS
    ):
        if known is not None and stop == known[0]:
            stop = known[1]
            break
        stop -= 1
    if known is not None:
        known[:] = [index, stop]
    if stop == index:
        # Nothing between the separator (or the line start) and `end`, which
        # is the empty-`words` case: a declaration may start here.
        return True
    last = line[stop:index]
    return (
        last in _COMMAND_WORDS
        or last in _DECLARATORS
        or last.startswith("-")  # `docker run -e PORT=8080 image`
        or _ASSIGNMENT.match(last) is not None
    )


RULE_1 = re.compile(
    # Lookbehinds, not a consumed boundary character: `match.start()` must land
    # on the `P`, or `_declaration_position` judges the token before a
    # separator written with no space after it (L4-L1).
    r"(?<![A-Za-z0-9_])PORT=\$\{PORT:-(\d{1,5})\}(?![0-9])"  # PORT=${PORT:-N}
    r"|(?<![A-Za-z0-9_])PORT=(\d{1,5})(?![0-9])"  # PORT=N
    r"|--port[= ](\d{1,5})(?![0-9])"  # --port N / --port=N
    r"|(?:localhost|127\.0\.0\.1):(\d{1,5})(?![0-9])",  # localhost:N
    re.IGNORECASE,
)


def rule_1(line: str) -> int | None:
    """An explicit port setting, anywhere in the line.

    `\\d{1,5}` alone does not *reject* a longer number, it takes the first five
    digits of one — `PORT=123456` returned 12345, which then passed the range
    check and manufactured a port out of a line declaring none. The lookahead is
    the load-bearing half.

    `finditer` and not `search`, because an out-of-range value is not a match and
    scanning resumes after it: `localhost:99999 ; PORT=8080` yields 8080.
    The separator is load-bearing since LWSM-1190 — `and PORT=8080` is a
    sentence, and rule 1 no longer reads an assignment out of one.
    """
    known = [-1, -1]  # no walk yet; `_declaration_position` keeps it
    for match in RULE_1.finditer(line):
        form = match.lastindex  # exactly one alternation group can have matched
        if form is None:  # unreachable: every alternative of RULE_1 is a group
            continue
        value = int(match.group(form))
        if not PORT_RANGE[0] <= value <= PORT_RANGE[1]:
            continue
        # The first two forms are environment assignments and assign only in
        # command position. `--port` and `localhost:` are neither, and stay
        # readable anywhere — including inside a quoted script value, which is
        # the only place a `package.json` port is ever written.
        if form in (1, 2) and not _declaration_position(line, match.start(), known):
            continue
        return value
    return None


KEY_IS_PORT = re.compile(r"(?:^|[^A-Za-z0-9])port$", re.IGNORECASE)

# What separates a value from its fallback. After the LAST of these, the rest
# of the right-hand side is the default the program falls back to — the one
# number on the line that is the port when nothing overrides it. `:-` is the
# shell's: `${NAME:-8080}` (review-code 2026-10-08 L04-M4).
_FALLBACK = re.compile(r"\|\||\?\?|\bor\b|\belse\b|:-")
# A number base passed to a parse call: `parseInt(x, 10)`, `int(x, 16)`.
_RADIX = re.compile(r"\b(?:parseInt|int)\([^()]*,\s*(\d+)\s*\)")


def _not_a_port_spans(text: str) -> list[tuple[int, int]]:
    """Where in `text` a number is a subscript or a radix, never a port."""
    spans = [match.span(1) for match in _RADIX.finditer(text)]
    depth = 0
    start = 0
    for index, char in enumerate(text):
        if char == "[":
            if depth == 0:
                start = index
            depth += 1
        elif char == "]" and depth:
            depth -= 1
            if depth == 0:
                spans.append((start, index))
    return spans


def rule_2(line: str) -> int | None:
    """An assignment whose key *is* a port — not one that merely ends in it.

    The literal "ends in `port`" rule accepts `const viewport = 1280`,
    `transport = 4`, `report: 7` and `export = 5`, and a viewport is ordinary in
    the exact kind of project this app scans.

    The class here admits `_`, deliberately and unlike rule 1's: without it
    `DEFAULT_PORT` and `server_port` stop matching, which is two of the seven
    detections the acceptance test requires.
    """
    # Each separator is tried against the WHOLE line, `=` first, at its FIRST
    # occurrence only: `DEBUG=1; port = 8000` is unknown. Not `:`
    # applied to `=`'s left side: `'server_port': 5000` has no `=` at all.
    for separator in ("=", ":"):
        left, found, right = line.partition(separator)
        if not found:
            continue
        if separator == "=" and right.startswith("="):
            # `port == 8080` and `elif port == 8000:` test a port, they do not
            # set one (LWSM-1561). `=>` stays: `'port' => 8080` assigns.
            continue
        key = left.strip().strip("'\"").rstrip("'\" \t")
        if key.lower() != "port" and not KEY_IS_PORT.search(key):
            continue
        # `KEY_IS_PORT` accepts any key ENDING in a port word, and a sentence
        # can end in one: `echo "error: PORT` satisfies it through the space.
        # What may precede the name is a declarator, not a verb — the whole
        # key minus its last word has to leave a declaration in position.
        # The whole key minus its last word, as a prefix of its own — this
        # caller synthesises the text rather than pointing into `line`, so it
        # passes the length as the index. `key` is one bounded key here, not a
        # 4096-character line, so LWSM-1222's cost does not arise on this path.
        prefix = " ".join(key.split()[:-1])
        if not _declaration_position(prefix, len(prefix)):
            continue
        # finditer, not search — the range check below must not end the scan at
        # the first out-of-range number: `'server_port': 70000, 'port': 5000`
        # yields None under `search` and 5000 under `finditer`.
        #
        # BOTH boundaries, and `-` on the left. A lookahead alone is not enough
        # in a *search*: the engine, unable to match at the first digit,
        # advances and matches the tail — ` 123456` yields `23456`. Rule 1 is
        # immune only because `PORT=` anchors its digits to a fixed position.
        #
        # Not the FIRST integer on the right, which is what this took until
        # review-code 2026-10-01 (L4-H2): `parseInt(process.env.PORT, 10) ||
        # 3000` gave 10, and `int(sys.argv[1]) if ... else 8000` gave 1. After
        # a fallback operator only the text past the last one is read, and a
        # number in a subscript or a radix position is never the port.
        fallbacks = list(_FALLBACK.finditer(right))
        if fallbacks:
            right = right[fallbacks[-1].end() :]
        # A mark per character rather than a test against every span: a line
        # of `[1][1]…` has as many spans as digits, and checking each digit
        # against each span cost 70 ms a line (LWSM-1463).
        excluded = bytearray(len(right))
        for low, high in _not_a_port_spans(right):
            excluded[low:high] = b"\x01" * (high - low)
        for digits in re.finditer(r"(?<![0-9-])\d{1,5}(?![0-9])", right):
            if excluded[digits.start()]:
                continue
            # The range check lives HERE, not at the call site: an out-of-range
            # value must let the search carry on to the next separator, the next
            # line and the next source, which a returned int cannot express.
            if PORT_RANGE[0] <= int(digits.group()) <= PORT_RANGE[1]:
                return int(digits.group())
    return None


_BOTH_RULES: tuple[tuple[Callable[[str], int | None], PortRule], ...] = (
    (rule_1, PortRule.EXPLICIT),
    (rule_2, PortRule.ASSIGNMENT),
)
_RULE_1_ONLY: tuple[tuple[Callable[[str], int | None], PortRule], ...] = (
    (rule_1, PortRule.EXPLICIT),
)


_WARNINGS_LOCK = threading.Lock()


def _without_docstrings(lines: Sequence[str]) -> Sequence[str]:
    """`lines` with every Python docstring blanked, line count unchanged.

    LWSM-1308: a docstring documents how to override a port —
    `PORT=5000 python3 serve.py` — and line-major scanning let that example
    beat the real `DEFAULT_PORT = 4322` below it. A docstring here is any
    bare string STATEMENT, which covers module, class and function docstrings
    and nothing a program can read; a string bound to a name is still data.

    A file that does not parse keeps its lines, because losing a port is
    worse than the old behaviour. The catch is wider than `SyntaxError` on
    purpose (CLAUDE.md's per-item containment trap): a long expression raises
    `RecursionError` or `MemoryError` (measured on 3.13), and `ValueError`
    is kept for interpreters that report a NUL byte that way.
    """
    try:
        # The source is someone else's, and its `"\d"` is not ours to warn
        # about: the warning reached stderr once per file, and under an
        # `error` filter it raised, which kept every docstring (LWSM-1466).
        # `catch_warnings` swaps process-wide state; nothing else in this
        # app changes the filters, and only `SyntaxWarning` is silenced.
        # The lock keeps two overlapping scans from interleaving their save
        # and restore of the filter list, which would leave `ignore` installed
        # (LWSM-1561, 03.3).
        with _WARNINGS_LOCK, warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            tree = ast.parse("\n".join(lines))
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return lines
    blank: set[int] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
            and node.end_lineno is not None
        ):
            blank.update(range(node.lineno - 1, node.end_lineno))
    if not blank:
        return lines
    return ["" if index in blank else line for index, line in enumerate(lines)]


def _scan_source(
    name: str,
    lines: Sequence[str],
    *,
    deadline: Deadline | None,
    rules: tuple[tuple[Callable[[str], int | None], PortRule], ...] = _BOTH_RULES,
    strip: bool = True,
) -> PortFinding | None:
    """Line-major: each line is offered to rule 1 then rule 2 before the next
    line is read, and the first line to yield a port wins.

    Proximity to the top of the file beats rule precedence, because a
    declaration near the top is the one a human reads as authoritative — on a
    launcher holding `SERVER_PORT = 3000` above `exec node serve.js --port
    8080`, line-major returns 3000 and rule-major returns 8080.

    `deadline` is checked before each line, as `_read_lines` checks it before
    each read: a file read within the budget was then matched outside it
    (LWSM-1463). It is required so a new caller has to choose; `None` is for
    a value that is not a file — one unit property, one `scripts` entry.

    `strip=False` is for a value that is already one bare field, such as a
    unit's `ExecStart`: it skips both the comment stripping and, for a `.py`
    name, the docstring blanking.
    """
    if strip and name.endswith(".py"):
        lines = _without_docstrings(lines)
    for line in lines:
        if deadline is not None and deadline.expired():
            raise _BudgetExpired
        text = strip_comment(line) if strip else line
        for rule, produced_by in rules:
            value = rule(text)
            if value is not None:
                return PortFinding(port=value, rule=produced_by, source=_display(name))
    return None


# --------------------------------------------------------------------------
# § 4.6 rule 3 — a framework default, from evidence already read
# --------------------------------------------------------------------------

_FRAMEWORK_IMPORT = re.compile(r"^\s*(?:import|from)\s+(flask|django)\b", re.IGNORECASE)

# Whole-word, not a bare substring. § 4.6's table says "as a **substring** of
# the chosen `scripts` value" and its own general rule two paragraphs later says
# "every evidence test is exact or whole-word, never a substring" — the two
# contradict, and running them settled it: `{"scripts": {"dev": "vitest"}}` is
# § 7's own fixture, expected *unknown*, and the substring form reports it
# DETECTED on 5173. Every real Vite dev script (`vite`, `vite --host`,
# `./node_modules/.bin/vite`) still matches. Spec amendment surfaced, not
# absorbed (the "never silently drift" rule in CLAUDE.md § Review cadence).
_VITE_SCRIPT = re.compile(r"\bvite\b")
_ASTRO_SCRIPT = re.compile(r"\bastro\b")

# Each framework's documented port; LWSM-1023 § 4.4 cites the sources.
FRAMEWORK_DEFAULTS = {
    "Vite": 5173,
    "Django": 8000,
    "Flask": 5000,
    "Astro": 4321,
    "Laravel": 8000,
    "Rails": 3000,
    "Hugo": 1313,
    "Jekyll": 4000,
    "ASP.NET Core": 5000,
}


def _imports(lines: Sequence[str], framework: str) -> bool:
    """Whole-word, never a substring: `import flask_login` **contains**
    `import flask`, so a substring test reports 5000 for a project with no Flask
    app."""
    for line in lines:
        match = _FRAMEWORK_IMPORT.match(strip_comment(line))
        if match and match.group(1).lower() == framework:
            return True
    return False


def _framework_finding(name: str) -> PortFinding:
    return PortFinding(
        port=FRAMEWORK_DEFAULTS[name], rule=PortRule.FRAMEWORK_DEFAULT, source=name
    )


def _is_plain_file(path: Path) -> bool:
    """A regular file that is not a symlink, never raising.

    `Path.is_file` follows a link and re-raises EACCES on 3.13, so a planted
    `manage.py` link into an unreadable directory dropped the project it sat
    in, and a link to any regular file counted as evidence (review-code
    2026-10-01 L4-M4). `lstat` judges the entry itself.
    """
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def _python_framework(root: Path, lines: Sequence[str]) -> PortFinding | None:
    """Django before Flask, because the table order is the precedence: a project
    with a root-level `manage.py` *and* an `import flask` matches both, and
    nothing else breaks the tie. `source` names the framework that won, so a
    wrong guess is diagnosable rather than mysterious.

    Docstrings blanked first: an import shown as an example inside one does
    not run, and gave a project with no Flask app Flask's 5000 (review-code
    2026-10-08 L04-L1)."""
    code = _without_docstrings(lines)
    if _is_plain_file(root / "manage.py") or _imports(code, "django"):
        return _framework_finding("Django")
    if _imports(code, "flask"):
        return _framework_finding("Flask")
    return None


# --------------------------------------------------------------------------
# § 4.5 — the one-hop port-bearing file
# --------------------------------------------------------------------------

# LWSM-1183 — the interpreter is not always spelled out. A launcher that picks
# one at runtime (`PYTHON=python3` … later `$PYTHON app.py`) invokes through a
# VARIABLE, which `\bpython\b` cannot see. Measured live 2026-08-24: the last
# line the keyword did match was the assignment itself, so the walk tried to
# open a file named `PYTHON=python`.
#
# A variable reference therefore counts as a keyword **in command position
# only** — starting a line, or following the `;`, `&`, `|` or `(` that ended the
# previous command. Any `$VAR` anywhere on the line would be far wider: every
# `echo "${MSG}"` would become an invocation, and command position is the
# property that actually makes one. The variable is still never expanded, which
# `_hop_target` below states as a rule; what makes this reach a file is that the
# token beside it, `app.py`, is a literal.
_HOP_KEYWORD = re.compile(
    r"\b(?:exec|python3|python|node)\b" r'|(?:^|[;&|(])\s*+!?\s*+"?\$\{?[A-Za-z_]'
)
# Possessive `\s*+` on both sides of `!?`: plain `\s*` twice over the same
# spaces tried every split of the run before failing, quadratic in a line of
# `;` and spaces (LWSM-1509). What matches is unchanged.

# `NAME=value` is a shell assignment and can never name a file to run. `exec env
# FOO=1 python3 launcher.py` already survived it by having a later token win;
# a line that is ONLY an assignment had nothing later to fall back to.
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def _accept_hop(
    token: str, root: Path, importer: Path, base: Path | None = None
) -> tuple[Path | None, str | None]:
    """§ 4.5's six constraints, on a path.

    `importer` is the file the token was read from: the launcher for an
    invocation hop, the file whose imports are being walked for an import hop.
    A token that resolves to it is refused.

    `token` is resolved against `base`, the project root when omitted; every
    constraint is still judged against `root`. An import passes the importing
    file's directory, since that is where Python's `sys.path[0]` and a JS
    relative specifier both start (review-code 2026-10-01 L4-M3).

    Returns `(target, None)` when the token passes all six and `(None, reason)`
    when it does not; there is no third outcome (LWSM-1273). Whether a passing
    token names a file at all is learned only when the caller reads it, as a
    `FileNotFoundError`. After a refusal the previous token is tried, since step
    4 selects the last token that satisfies all six — the caller keeps the
    first refusal for the case where no token is acceptable at all.
    """
    if "\x00" in token:
        # `os.path.commonpath` accepts a NUL happily, and then `Path.resolve()`
        # and `os.open()` both raise ValueError — not an OSError, so the "any
        # OSError rejects that file and continues" rule does not catch it and
        # the whole scan raises. `registry.py` already refuses a NUL in a path,
        # and its comment names P03 as the consumer; the guard did not arrive.
        return None, Message(
            QT_TRANSLATE_NOOP("Core", "hop target %1 contains a NUL byte"),
            _quoted(token),
        )
    written = (root if base is None else base) / token
    # Within a time limit: a project's file can name a folder on a dead mount,
    # which would hold the whole scan.
    target = boundedpath.resolve_folder(written)
    try:
        contained = os.path.commonpath([str(root), str(target)]) == str(root)
    except ValueError:
        contained = False
    if not contained:
        # What stops `exec python3 ../../../.ssh/config` being read and its
        # contents surfacing in the UI as a detected value.
        return None, Message(
            QT_TRANSLATE_NOOP("Core", "hop target %1 is outside the project"),
            _quoted(token),
        )
    parts = target.relative_to(root).parts
    if any(part in EXCLUDED_DIR_NAMES for part in parts):
        return None, Message(
            QT_TRANSLATE_NOOP("Core", "hop target %1 is under an excluded directory"),
            _quoted(token),
        )
    if len(parts) > MAX_HOP_DEPTH:
        return None, Message(
            counted("Core", "hop target %1 is more than %2 deep", None, MAX_HOP_DEPTH),
            _quoted(token),
            MAX_HOP_DEPTH,
        )
    if target == importer:
        return None, Message(
            QT_TRANSLATE_NOOP("Core", "hop target %1 is the launcher itself"),
            _quoted(token),
        )
    if written.is_symlink():
        # Constraints 1-5 all pass for an in-project symlink whose target is
        # also in-project, and `O_NOFOLLOW` would then refuse it unread — a
        # rejection with no reason attached to the thing that caused it.
        return None, Message(
            QT_TRANSLATE_NOOP("Core", "hop target %1 is a symlink"), _quoted(token)
        )
    return target, None


def _accept_hop_contained(
    token: str,
    root: Path,
    importer: Path,
    deadline: Deadline,
    base: Path | None = None,
) -> tuple[Path | None, str | None]:
    """`_accept_hop`, with an `OSError` turned into a refusal.

    A path that does not answer costs its whole time limit. After
    `MAX_UNANSWERED_HOPS` of them no other path of this project is asked about, or
    one project could use up the time of the scan.

    Contained at the HOP, which is the unit, and deliberately not at the
    `is_symlink` inside it — `Path.exists` / `is_symlink` / `is_file` re-raise
    EACCES and ENAMETOOLONG on 3.13, and patching each call site is the
    fifth-guard-on-a-fifth-call-site this project has already paid for four
    times.

    Uncontained it reached `scan()`'s per-candidate handler, which dropped the
    WHOLE PROJECT: measured, a `sub/` directory at 0o000 took a project whose
    own directory and launcher are both perfectly readable out of the list
    entirely (LWSM-1221, review-code 2026-10-01 L4-M1). Losing the project is
    out of all proportion to one unreadable file that the port merely might
    have been in, so the hop is skipped and the port stays unknown.
    """
    unresolved = Message(
        QT_TRANSLATE_NOOP("Core", "hop target %1 cannot be resolved"), _quoted(token)
    )
    if deadline.unanswered >= MAX_UNANSWERED_HOPS:
        return None, unresolved
    try:
        return _accept_hop(token, root, importer, base)
    except TimeoutError:
        deadline.unanswered += 1
        return None, unresolved
    except OSError as exc:
        return None, (
            Message(
                QT_TRANSLATE_NOOP("Core", "hop target %1 cannot be examined (%2)"),
                _quoted(token),
                exc.strerror or exc,
            )
        )


# LWSM-1155 — the same one hop, taken along an IMPORT rather than an
# invocation. `_HOP_KEYWORD` above matches `exec`/`python3`/`python`/`node`,
# which is a launcher *running* another file; a launcher that IS the program
# reaches its port by importing it, and nothing here saw that.
#
# Two things follow, and neither is a wider keyword set:
#
# - The tokenise-and-select rule above examines exactly ONE line — the last
#   one holding the keyword, because the rule is "the last invocation". Imports
#   are many lines and the port-bearing one need not be last, so this walks
#   every import line instead.
# - It takes the first specifier whose file yields a PORT, not the first that
#   can be read. Measured 2026-08-20: the launcher that motivated this imports
#   `./stats.mjs`, `./lib/github.mjs` and `./lib/port.mjs` in that order, and
#   only the third declares anything. "First readable" stops at `stats.mjs`.
#
# **Relative specifiers only.** A bare `node:fs/promises`, or a bare package
# name, is not a path and must not become one — or the hop walks into
# `node_modules` on every Node project, which is also the one place § 4.5
# constraint 3 exists to keep it out of.
# The keyword has to be in STATEMENT position, not merely present. Measured
# 2026-08-20 against the real population: `\bimport\b` matches inside
# `console.log("./not-an-import")`, because `-` is a word boundary — so any
# line carrying the word in a string, beside a relative-looking path, hopped.
#
# The last form is the end of an import wrapped over several lines, where the
# path is and the keyword is not (LWSM-1694). Only imported names may stand
# before its brace, so a string or a comment holding the same text is not one.
_JS_IMPORT_LINE = re.compile(
    r"(?:^|[;{}])\s*(?:import|export)\b|\b(?:require|import)\s*\("
    r"|^[\w$\s,]*\}\s*from\s*['\"]"
)
_JS_RELATIVE = re.compile(r"""['"](\.{1,2}/[^'"]*)['"]""")
_PY_IMPORT_LINE = re.compile(
    r"^\s*(?:from\s+(?P<from>\.*+[\w.]*+)\s+import\b|import\s+(?P<plain>[\w.]+))"
)
# Possessive, because `\.*` and `[\w.]*` both take dots and plain quantifiers
# tried every split of a run of them, quadratic in `from ....` (LWSM-1509).
# The group still covers the same text, so what matches is unchanged.
# Named rather than "anything not `.py`" (LWSM-1273): a shell hop target took
# the JavaScript branch, and `export FOO="./bin"` read as an import of `./bin`.
_JS_SUFFIXES = frozenset({".js", ".mjs", ".cjs"})


def _import_specifiers(line: str, suffix: str) -> list[str]:
    """The in-project files `line` imports, as paths relative to the project.

    Returns `[]` for a line that imports nothing, for one that imports only
    things outside the project — which is the common case and the safe default —
    and for any file that is neither Python nor JavaScript by its suffix. An
    extensionless `node` script is therefore not walked; its port stays unknown.
    """
    if suffix == ".py":
        match = _PY_IMPORT_LINE.match(line)
        if match is None:
            return []
        # `from .lib.port import X`, `from lib.port import X` and
        # `import lib.port` all name `lib/port.py`. A Python script's own
        # directory is on `sys.path`, so the dotless form IS the local-file
        # form here — unlike JS, where a bare specifier is a package.
        module = match.group("from") or match.group("plain") or ""
        if module.startswith(".."):
            # A parent package is outside the project by construction, so this
            # is constraint 1's case — and `lstrip(".")` would quietly turn
            # `from ..up import x` into a ROOT-level `up.py`, reading a file the
            # import never named rather than refusing one it did.
            return []
        module = module.lstrip(".")
        if not module:
            # `from . import port` names the package, not a module in it.
            return []
        return [module.replace(".", "/") + ".py"]
    if suffix not in _JS_SUFFIXES or not _JS_IMPORT_LINE.search(line):
        return []
    # The specifier as written, extension included. `./lib/port` (legal under
    # CommonJS, where the extension is optional) is NOT resolved against `.js`
    # and `.mjs` — the same honest limit § 4.5 already takes on two hops.
    return _JS_RELATIVE.findall(line)


def _import_hop_port(
    candidate: Path,
    importer: Path,
    lines: Sequence[str],
    deadline: Deadline,
    note: Callable[[str], None],
) -> PortFinding | None:
    """§ 4.5's one hop, taken along an import.

    `importer` is the file whose `lines` are walked: the launcher itself, or
    the file a shell launcher's invocation hop named.

    Reached two ways: from launcher rules 3 and 4, where the launcher IS the
    program and there is no `exec` line to read; and from the shell rule's
    invocation hop, where the program is the file that line named (LWSM-1184).

    Every one of § 4.5's six constraints still applies, because the target
    still goes through `_accept_hop`: in-project, not the launcher, not under an
    excluded directory, within `MAX_HOP_DEPTH`, not a symlink, no NUL.

    Still exactly ONE hop. A launcher importing a module that imports another is
    out of scope and comes back *unknown*. `project-e` is within it, by the second
    way above; `project-e-deep`, one import further, is not.
    """
    # The first reason is kept and the rest counted, as `_hop_target` keeps its
    # first refusal (LWSM-1273). Noting each one let a launcher with enough
    # refused imports fill `MAX_SKIP_REASONS` alone, crowding out every other
    # project's reasons.
    held = 0

    def hop_note(reason: str) -> None:
        nonlocal held
        held += 1
        if held == 1:
            note(reason)

    if importer.suffix == ".py":
        # An import shown inside a docstring does not run, as
        # `_python_framework` says (LWSM-1609).
        lines = _without_docstrings(lines)
    try:
        return _walk_imports(candidate, importer, lines, deadline, hop_note)
    finally:
        if held > 1:
            note(
                Message(
                    counted(
                        "Core", "%1: %2 more import hop(s) refused", None, held - 1
                    ),
                    _quoted(candidate.name),
                    held - 1,
                )
            )


def _walk_imports(
    candidate: Path,
    importer: Path,
    lines: Sequence[str],
    deadline: Deadline,
    note: Callable[[str], None],
) -> PortFinding | None:
    """`_import_hop_port`'s walk, with its reasons already rationed."""
    seen: set[Path] = set()
    hops = 0
    for line in lines:
        for specifier in _import_specifiers(strip_comment(line), importer.suffix):
            # Two different budgets, and they end the walk in two DIFFERENT
            # ways — which is the whole of LWSM-1220. `MAX_IMPORT_HOPS` bounds
            # the files actually READ, which is the expensive half; the
            # deadline bounds the attempts, which are one failed `open` each
            # and would otherwise be limited only by how many import lines a
            # hostile launcher cares to write.
            if deadline.expired():
                # ABANDON, never `return None`. `_BudgetExpired` states the
                # rule: "the candidate in progress is abandoned rather than
                # rejected, because reporting what was read so far would hand
                # the caller an honest-looking *unknown* the project never
                # earned". Returning None did exactly that — measured, the
                # project was listed with `port=None` AND `timed_out` came
                # back False, so the caller was told the list was complete.
                #
                # An expiry noticed two lines below, inside `_read_lines`,
                # has always raised. One budget must not have two answers
                # depending on which line of this function noticed it.
                raise _BudgetExpired
            if hops >= MAX_IMPORT_HOPS:
                # Exhausting the hops is not a failure, and an unknown port
                # here IS honest -- but it is a read cut short, so it is said:
                # silence left `read_cleanly` True, and the merge reads a
                # clean `None` as "declares no port" (review-code 2026-10-08
                # L04-M3).
                note(
                    Message(
                        counted(
                            "Core",
                            "%1: stopped following imports after %2 files",
                            None,
                            MAX_IMPORT_HOPS,
                        ),
                        _quoted(candidate.name),
                        MAX_IMPORT_HOPS,
                    )
                )
                return None
            target, reason = _accept_hop_contained(
                specifier, candidate, importer, deadline, importer.parent
            )
            if reason is not None:
                note(reason)
                continue
            if target is None or target in seen:
                continue
            seen.add(target)
            try:
                hop_lines = _read_lines(target, deadline, note)
            except (FileNotFoundError, NotADirectoryError):
                # A specifier naming nothing in the project. The commonest shape
                # by far on the Python side, where `import os` is spelled
                # exactly like `import config`. **It must not count against
                # MAX_IMPORT_HOPS**: measured 2026-08-20, a real Flask launcher
                # yields 95 specifiers whose first eight are all stdlib, so
                # counting the misses spends the whole budget before reaching a
                # single in-project module. It is not worth a reason either.
                continue
            except OSError as exc:
                note(
                    Message(
                        QT_TRANSLATE_NOOP("Core", "%1 cannot be read (%2)"),
                        _quoted(specifier),
                        exc.strerror or exc,
                    )
                )
                continue
            hops += 1
            found = _scan_source(
                target.relative_to(candidate).as_posix(), hop_lines, deadline=deadline
            )
            if found is not None:
                # INV-11: `source` names the file actually read, never the
                # launcher that pointed at it.
                return found
    return None


def _hop_target(
    lines: Sequence[str],
    root: Path,
    launcher: Path,
    deadline: Deadline,
    note: Callable[[str], None],
) -> tuple[Path | None, list[str], str | None]:
    """Tokenise and select, in four steps.

    The lines arrive comment-stripped, because the rule takes the **last**
    invocation: a script ending `exec python3 new.py` / `# exec python3 old.py`
    resolves to `old.py` unstripped.

    Steps 3 and 4 are what prose left open. `exec python3 -u launcher.py` gives
    `python3` under "the token after the keyword", `exec env FOO=1 python3
    launcher.py` gives `env`, and `python3 -m http.server 8080` gives `-m`.
    Under this rule the first two give `launcher.py` and the third gives no hop,
    which is correct: `http.server` runs no file in the project. This module
    does not expand shell variables and must not start.
    """
    first_refusal: str | None = None
    unread: str | None = None
    for line in reversed(lines):
        if not _HOP_KEYWORD.search(line):
            continue
        stripped = (token.strip("'\"") for token in line.split())
        tokens = [
            token
            for token in stripped
            if not token.startswith("-") and not _ASSIGNMENT.match(token)
        ]
        refusal: str | None = None
        # The first token whose file is there and cannot be read.
        unread_here: str | None = None
        for token in reversed(tokens):
            if deadline.expired():
                # The only deadline check on this path was inside
                # `_read_lines`, which a token naming nothing never reaches —
                # so the walk ran unchecked and the budget was re-tested only
                # at the NEXT candidate. Measured 2026-09-02: a 20,000-line
                # launcher of `node a` took 2,326 ms against a 10 ms budget,
                # 238x over, and reported `timed_out=False` (LWSM-1223).
                #
                # Per TOKEN rather than per line, which is where the cost
                # actually is: every `_accept_hop` below is a `resolve` plus an
                # `open` attempt. Measured on the same day, a per-line check
                # still left ONE 4,096-character line of tokens running 107 ms
                # against that 10 ms budget, because a line is checked once
                # however many syscalls it asks for. `_import_hop_port` checks
                # per specifier for the same reason.
                #
                # Raises, like every other expiry: the candidate is abandoned
                # rather than listed with a port nobody finished looking for
                # (LWSM-1220, `_BudgetExpired`).
                raise _BudgetExpired
            # A refusal on an OSError too, so the token before it is still
            # tried.
            target, reason = _accept_hop_contained(token, root, launcher, deadline)
            if reason is not None:
                # Step 4 takes the last token that satisfies the six
                # constraints, which is not the same as *the last token*: a
                # refused one is one token that failed, and the token before it
                # may still be the target. `exec python3 app.py >>
                # /var/log/app.log` is an ordinary launcher line, and
                # abandoning at the redirect both loses the port and records a
                # reason about a hop the launcher never asked for. The first
                # refusal is kept for the case where no token is acceptable at
                # all, so falling back cannot turn a refusal into silence.
                if refusal is None:
                    refusal = reason
                continue
            if target is None:
                continue
            try:
                found = _read_lines(target, deadline, note)
                if unread is not None:
                    # A later line named a file that may well be the program, so
                    # what this one leads to is not a clean read.
                    note(unread)
                return target, found, None
            except (FileNotFoundError, NotADirectoryError):
                # Not a path at all — an argument, a module name, a bare word.
                continue
            except OSError as exc:
                # A refused hop target leaves the project listed: the launcher
                # is still runnable and only the port is unknown. And it is a
                # REFUSAL like any other, so the token before it is tried: "a
                # regular file" is one of § 4.5's constraints, and returning
                # here let `exec node server.js public` stop at the directory
                # and never reach `server.js` (L4-M2).
                said = Message(
                    QT_TRANSLATE_NOOP("Core", "%1 cannot be read (%2)"),
                    _quoted(token),
                    exc.strerror or exc,
                )
                if refusal is None:
                    refusal = said
                if unread_here is None and os.path.isfile(target):
                    # Not a folder, which is no program: `node build.js public`.
                    unread_here = said
                continue
        # LWSM-1183 — "the last invocation" is the last one that RESOLVES, not
        # the last line carrying the keyword. A line can hold the keyword and
        # name no runnable file at all — a trailing `echo "re-run with python3
        # start.sh"`, or a launcher whose last variable-led line is a `-c`
        # one-liner — and abandoning the walk there loses the port the line
        # above was holding. Widening the keyword to reach `$VAR` widens what
        # can land last, so this is the half that keeps that safe. The first
        # refusal is still what gets reported when NO line yields a hop, so
        # falling through cannot turn a refusal into silence.
        if first_refusal is None:
            first_refusal = refusal
        if unread is None:
            unread = unread_here
    return None, [], first_refusal


# --------------------------------------------------------------------------
# § 4.4 rule 0 — the systemd path
# --------------------------------------------------------------------------

UNIT_PROPERTIES = (
    "LoadState",
    "FragmentPath",
    "WorkingDirectory",
    "Environment",
    "ExecStart",
)

# ADR-0003's pattern, widened by `\\`. The escaped form is the only one
# `systemctl` accepts, and the class as written has no backslash — so
# `app-ai\x2dprompts\x2dtray@autostart.service`, a real unit, could never pass
# validation and the unescaping step would be dead code. A backslash is inert
# in an `execve` argv; the leading-`-` rejection and the `--` separator remain
# the actual defence.
UNIT_NAME = re.compile(r"^[A-Za-z0-9@:_.\\\-]{1,255}\.(service|socket|target|timer)\Z")


def valid_unit_name(name: str) -> bool:
    """A name beginning with `-` is consumed by `systemctl` as an option —
    `--host=`, `-M` and `--machine=` all redirect which manager is driven, and
    such a name exits 0 with an empty record, so this is the guard rather than a
    belt-and-braces addition to one `systemctl` performs."""
    return bool(UNIT_NAME.match(name)) and not name.startswith("-")


def _unescape_unit_name(name: str) -> str:
    """Undo systemd's `\\xNN` escaping, for the name comparison only.

    Two different strings: `systemctl` accepts only the escaped form, while
    matching a unit to a directory needs the unescaped one.
    """
    # Runs of escapes, decoded as UTF-8: `caf\xc3\xa9` is two bytes of one
    # character, not two Latin-1 characters (LWSM-1561, 03.2).
    return re.sub(
        r"(?:\\x[0-9a-fA-F]{2})+",
        lambda m: bytes.fromhex(m.group().replace("\\x", "")).decode(
            "utf-8", errors="replace"
        ),
        name,
    )


def _show_argv(unit: str) -> list[str]:
    """**Every `-p` goes before the `--`.** With the options after it,
    `systemctl` reads `-p` and `FragmentPath` as further unit names and dumps
    all 832 property lines of the real unit. The separator `coding.md § 7`
    requires still applies — it just has to be the last thing before the name.

    A pure function because the argv is built inside the real adapter, which
    every test replaces with a fake: without calling this directly, an adapter
    shipping no separator at all would keep every test green.
    """
    argv = ["systemctl", "--user", "show"]
    for name in UNIT_PROPERTIES:
        argv += ["-p", name]
    argv += ["--", unit]
    return argv


def _exec_start_argv(record: str) -> str | None:
    """`ExecStart` is a structured record, not a command line —
    `ExecStart={ path=/usr/bin/node ; argv[]=/usr/bin/node serve.mjs ; … }` — so
    only the `argv[]=` field is scanned, and rule 2 is not run over it at all,
    because `path=` and `pid=` are `systemctl`'s own keys."""
    match = re.search(r"argv\[\]=([^;]*)", record)
    return match.group(1) if match else None


class SystemctlUnits:
    """The real `systemctl --user` surface.

    Every failure mode becomes an `OSError`, which is the Protocol's contract
    and the only reason § 6's "a machine without systemd scans normally" is
    true. Nothing in the test suite reaches this class (`testing-overrides.md § T1`), so
    the measurements behind it are dated and reproducible by hand rather than
    re-run — recorded in the spec's § 11 as one of its `nothing` rows.
    """

    def unit_names(self, timeout: float) -> list[str]:
        raw = self._run(
            [
                "systemctl",
                "--user",
                "list-unit-files",
                "--type=service",
                "--output=json",
            ],
            timeout,
        )
        try:
            listed = json.loads(raw)
        except ValueError as exc:
            # Not a JSONDecodeError from the caller's point of view: with no
            # user D-Bus session the command exits 1 with empty stdout, and a
            # ValueError is not an OSError.
            raise OSError(
                errno.EIO,
                Message(
                    QT_TRANSLATE_NOOP("Core", "systemctl produced no usable JSON (%1)"),
                    exc,
                ),
            ) from exc
        if not isinstance(listed, list):
            raise OSError(
                errno.EIO,
                Message(
                    QT_TRANSLATE_NOOP("Core", "systemctl's unit list is not a list")
                ),
            )
        return [
            entry["unit_file"]
            for entry in listed
            if isinstance(entry, dict) and isinstance(entry.get("unit_file"), str)
        ]

    def properties(
        self, unit: str, names: Sequence[str], timeout: float
    ) -> dict[str, str]:
        raw = self._run(_show_argv(unit), timeout)
        held: dict[str, str] = {}
        for line in raw.splitlines():
            key, found, value = line.partition("=")
            if found:
                held[key] = value
        # TOTAL over `names`, per the Protocol: a missing key would raise
        # KeyError in the caller, which is not an OSError.
        return {name: held.get(name, "") for name in names}

    @staticmethod
    def _run(argv: list[str], timeout: float) -> str:
        try:
            completed = subprocess.run(  # noqa: S603 - argv, never a shell; the
                # unit name is validated against UNIT_NAME and passed after `--`
                argv,
                capture_output=True,
                text=True,
                # Not strict: a `UnicodeDecodeError` is a `ValueError`, which
                # the Protocol's "OSError only" does not admit (L4-L3).
                errors="replace",
                timeout=max(timeout, 0.0),
                check=True,
            )
        except subprocess.SubprocessError as exc:
            # TimeoutExpired and CalledProcessError are SubprocessError, which
            # is NOT an OSError. Translating them here is what stops a hung or
            # session-less systemctl raising out of `scan()`.
            raise OSError(
                errno.EIO,
                Message(
                    QT_TRANSLATE_NOOP("Core", "systemctl failed (%1: %2)"),
                    type(exc).__name__,
                    exc,
                ),
            ) from exc
        return completed.stdout


class _UnitLookup:
    """Rule 0's state for one scan: the unit list, fetched once, and one
    recorded reason if the service manager is unreachable.

    "Recorded once, not once per candidate" is the whole point — a machine with
    no systemd would otherwise put a line in `skipped` for every project on it.
    """

    def __init__(
        self,
        source: SupportsUnitLookup | None,
        deadline: Deadline,
        note: Callable[[str], None],
    ) -> None:
        self._source = source
        self._deadline = deadline
        self._note = note
        self._names: list[str] | None = None
        self._disabled = source is None

    @property
    def unavailable(self) -> bool:
        """Whether rule 0 was off for any of this scan."""
        return self._disabled

    def _timeout(self) -> float:
        return min(SYSTEMCTL_TIMEOUT_SECONDS, self._deadline.remaining())

    def _disable(self, exc: OSError) -> None:
        self._disabled = True
        self._note(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core", "systemctl is unavailable (%1); no unit is bound"
                ),
                exc.strerror or exc,
            )
        )

    def names(self) -> list[str]:
        source = self._source
        if self._disabled or source is None:
            return []
        if self._names is None:
            try:
                self._names = list(source.unit_names(self._timeout()))
            except OSError as exc:
                self._names = []
                self._disable(exc)
        return self._names

    def properties(self, unit: str) -> dict[str, str] | None:
        source = self._source
        if self._disabled or source is None:
            return None
        try:
            return source.properties(unit, UNIT_PROPERTIES, self._timeout())
        except OSError as exc:
            self._disable(exc)
            return None


def bound_inside(value: str, candidate: Path) -> bool:
    """`FragmentPath` / `WorkingDirectory` containment.

    **An empty value contributes no evidence and is never resolved.**
    `Path("").resolve()` is the *current working directory*, so resolving an
    absent `WorkingDirectory` makes any name-matched unit bind whenever the
    manager was launched from inside a scan-root project — which is precisely
    the empty-directory-drives-somebody-else's-service outcome this check exists
    to stop, arriving through the check meant to prevent it.

    systemd prefixes the value with `-` (ignore if missing) or `!` (run
    privileged) and prints both: 13 of the 14 real user units on this machine
    print a `!`-prefixed path, so unstripped this compares a path that cannot
    exist and nothing ever binds.
    """
    cleaned = value.lstrip("-!")
    if not cleaned or not Path(cleaned).is_absolute():
        # A relative value resolves against OUR cwd, the empty value's hazard
        # by another spelling (review-code 2026-10-01 L4-L2).
        return False
    try:
        resolved = Path(cleaned).resolve()
    except (OSError, ValueError):
        return False
    return resolved == candidate or candidate in resolved.parents


# --------------------------------------------------------------------------
# § 4.4 — launcher rules, first match wins
# --------------------------------------------------------------------------


@dataclass
class _Launcher:
    kind: LauncherKind
    argv: tuple[str, ...]
    unit: str | None = None
    port: PortFinding | None = None
    # Which of `.env` and compose the command would serve on. Those outrank a
    # framework's default in `port`; the rest `_settle_port` leaves out.
    outranks_default: frozenset[PortRule] = frozenset(
        {PortRule.ENV_FILE, PortRule.COMPOSE}
    )


def _match_systemd(
    candidate: Path,
    raw_name: str,
    quoted: str,
    units: _UnitLookup,
    note: Callable[[str], None],
) -> _Launcher | None:
    for listed in units.names():
        stem = listed.rsplit(".", 1)[0]
        if _unescape_unit_name(stem) != raw_name:
            continue
        if not valid_unit_name(listed):
            note(
                Message(
                    QT_TRANSLATE_NOOP("Core", "%1: unit %2 is not a usable unit name"),
                    quoted,
                    _quoted(listed),
                )
            )
            continue
        props = units.properties(listed)
        if props is None:
            return None
        load_state = props["LoadState"]
        if load_state == "not-found":
            # Silent: a project simply having no unit is the ordinary case and
            # would otherwise put a line in `skipped` for every candidate.
            continue
        if load_state == "masked":
            # A user who *disabled* something this app was about to drive is
            # worth one line — and it is the only observable that separates a
            # masked unit from an absent one, both of which exit 0 with an
            # empty FragmentPath.
            note(
                Message(
                    QT_TRANSLATE_NOOP("Core", "%1: unit %2 is masked"),
                    quoted,
                    _quoted(listed),
                )
            )
            continue
        # Within a time limit: the folder a unit names can be on a dead mount. A
        # timeout is not an answer, so it goes on to `scan`.
        places = (props["FragmentPath"], props["WorkingDirectory"])
        if not boundedpath.ask(
            f"{listed} for {candidate}",
            lambda places=places: any(bound_inside(at, candidate) for at in places),
        ):
            # A real unit belonging to someone else, carrying this project's
            # name — the `mkdir <scan root>/project-a` case the step exists for,
            # and the one branch an operator will want to see.
            note(
                Message(
                    QT_TRANSLATE_NOOP(
                        "Core", "%1: unit %2 is not bound to this directory"
                    ),
                    quoted,
                    _quoted(listed),
                )
            )
            continue
        return _Launcher(
            kind=LauncherKind.SYSTEMD,
            argv=(),
            unit=listed,
            port=_systemd_port(props, listed),
        )
    return None


def _systemd_port(props: dict[str, str], unit: str) -> PortFinding | None:
    """A `systemd` project runs no script this app can open, so its port lives
    in the two properties already fetched: `Environment=` first, then
    `ExecStart=`.

    `properties()` returns the value with its `NAME=` prefix removed, and that
    removal is load-bearing: split with the prefix left on, the first token is
    `Environment=STATS_PORT=4321`, on which rule 2 partitions at the first `=`
    and gets the key `Environment` while rule 1's `PORT=` is preceded by `_` —
    so neither rule matches and the project comes back *unknown*.

    Split on whitespace because `partition` examines only the FIRST `KEY=` on a
    line: unsplit, `REFRESH=24 STATS_PORT=4321` yields None, and a port that is
    not the first variable is invisible.
    """
    source = unit_source(unit)
    environment = props["Environment"]
    if environment:
        found = _scan_source(source, environment.split(), deadline=None, strip=False)
        if found is not None:
            return found
    argv_field = _exec_start_argv(props["ExecStart"])
    if argv_field:
        return _scan_source(
            source, [argv_field], deadline=None, rules=_RULE_1_ONLY, strip=False
        )
    return None


def _is_present(path: Path) -> bool:
    """Whether something is at `path`, a dangling symlink included: that one is
    a refused file to report, not an absent one to skip. Raises `OSError`."""
    if path.parent.is_symlink():
        # `bin/rails` through a linked `bin`, which can lead to a dead mount.
        return boundedpath.ask(str(path), partial(os.path.lexists, path))
    return path.is_symlink() or path.exists()


def _read_project_file(
    candidate: Path,
    filename: str,
    quoted: str,
    deadline: Deadline,
    note: Callable[[str], None],
) -> list[str] | None:
    """One named file of a project — a launcher alternate, `.env`, a compose
    file or the README — as lines, or `None` with a reason recorded.

    **A refused launcher file is not a match, and the rules continue.** Stopping
    at the first refused file would mean anyone able to drop a symlink named
    `start.sh` into a project directory could delete that project from the
    manager — a denial of service bought with one file.
    """
    path = candidate / filename
    try:
        # Inside the `try`: on 3.13 both checks re-raise EACCES and
        # ENAMETOOLONG, and outside it that error cost the whole project
        # rather than this file (LWSM-1464).
        if not _is_present(path):
            return None
        return _read_lines(path, deadline, note)
    except OSError as exc:
        # A name out of `_root_files` is the project's own, and may hold a
        # newline or a character that reverses the text after it.
        shown = filename if filename.isprintable() else _quoted(filename)
        note(
            Message(
                QT_TRANSLATE_NOOP("Core", "%1: %2 cannot be read (%3)"),
                quoted,
                shown,
                exc.strerror or exc,
            )
        )
        return None


def _match_shell(
    candidate: Path, quoted: str, deadline: Deadline, note: Callable[[str], None]
) -> _Launcher | None:
    for filename in ("start.sh", "run.sh"):
        lines = _read_project_file(candidate, filename, quoted, deadline, note)
        if lines is None:
            continue
        path = candidate / filename
        if not os.access(path, os.X_OK):
            # Running it would fail at spawn time with a message about a file
            # the user never chose.
            note(
                Message(
                    QT_TRANSLATE_NOOP("Core", "%1: %2 is not executable"),
                    quoted,
                    filename,
                )
            )
            continue
        return _Launcher(
            kind=LauncherKind.SHELL,
            argv=(f"./{filename}",),
            port=_shell_port(candidate, path, lines, deadline, note),
        )
    return None


def _shell_port(
    candidate: Path,
    launcher: Path,
    lines: Sequence[str],
    deadline: Deadline,
    note: Callable[[str], None],
) -> PortFinding | None:
    """File-major: rules 1 then 2 in the launcher, then rules 1 then 2 in the
    one-hop file, then rule 3 across both.

    The launcher is the file that actually runs, and rule 3's own scope ("only
    when neither port rule found anything") is coherent only under file-major.
    With `SERVER_PORT = 3000` in the launcher and `--port 8080` in the hop file,
    rule-major returns 8080 and this returns 3000.
    """
    found = _scan_source(launcher.name, lines, deadline=deadline)
    if found is not None:
        return found

    stripped = [strip_comment(line) for line in lines]
    target, hop_lines, reason = _hop_target(
        stripped, candidate, launcher, deadline, note
    )
    if reason is not None:
        note(reason)
    if target is None:
        return None

    found = _scan_source(
        target.relative_to(candidate).as_posix(), hop_lines, deadline=deadline
    )
    if found is not None:
        return found
    # LWSM-1184 — the wrapper is not the program. Measured live 2026-08-24:
    # Contact_List's `run.sh` builds a venv and runs `launcher.py`, which
    # declares no port and imports one from `config.py`; the scan opened two
    # files and stopped. The invocation hop already grants its target program
    # status for rule 3 below, and this is the same grant for the port rules.
    #
    # It does not deepen the walk. The budget was one hop per launcher shape
    # and still is — one INVOCATION and one IMPORT — so a module the hop file
    # imports that imports another is out of scope exactly as before.
    #
    # Ahead of rule 3, because a port another file DECLARES outranks one a
    # framework merely defaults to. That is § 4.6's own ordering ("only when
    # neither port rule found anything"), and the import walk is those rules
    # read in another file.
    found = _import_hop_port(candidate, target, hop_lines, deadline, note)
    if found is not None:
        return found
    # A shell project reaches Django and Flask evidence only through a `.py`
    # hop: a `start.sh` reading `exec node serve.mjs`, with a stray `manage.py`
    # beside it, would otherwise reach Django's 8000 — a Python default
    # fabricated for a project that runs no Python.
    if target.suffix == ".py":
        return _python_framework(candidate, hop_lines)
    return None


# A JSON string, or the rest of the text when it never closes: a failed match would
# be retried at each quote inside, which on one long value is quadratic.
_JSON_STRING = r'"[^"\\]*(?:\\.[^"\\]*)*"?'
# Group 1 is what to drop: a comment, then a comma before a closing bracket. A
# string is matched to be stepped over, and so is a comment that never closes.
_JSON_COMMENT = re.compile(rf"(//[^\r\n]*|/\*.*?\*/)|/\*.*|{_JSON_STRING}", re.DOTALL)
_JSON_LAST_COMMA = re.compile(
    rf"(?<![\[{{,:\s])(\s*,)(?=\s*[}}\]])|{_JSON_STRING}", re.DOTALL
)


def _plain_json(text: str) -> str:
    """`text` less its comments and the comma after a last element, which is what
    `dotnet run` allows in `launchSettings.json` (LWSM-1023 § 4.3)."""
    for pattern in (_JSON_COMMENT, _JSON_LAST_COMMA):
        text = pattern.sub(lambda found: " " if found[1] else found[0], text)
    return text


def _read_json_object(
    candidate: Path,
    filename: str,
    quoted: str,
    note: Callable[[str], None],
    *,
    relaxed: bool = False,
) -> dict[str, object] | None:
    """One JSON file of a project through `_read_bytes`, as an object, or `None`
    with a reason recorded. The caller type-checks every container inside.
    `relaxed` is for a file whose own reader takes what `_plain_json` drops.

    Three malformed shapes are **not** `JSONDecodeError` and each would
    otherwise escape `scan()`: 20,000 nested arrays raise `RecursionError` (a
    `RuntimeError`), invalid UTF-8 raises `UnicodeDecodeError`, and a root of
    `5` or `[1,2]` raises `AttributeError` on `.get`.
    `registry.py::load_projects` already names all three.
    """
    path = candidate / filename
    try:
        # Inside the `try` for `_read_project_file`'s reason (LWSM-1464).
        if not _is_present(path):
            return None
        raw = _read_bytes(path)
    except OSError as exc:
        note(
            Message(
                QT_TRANSLATE_NOOP("Core", "%1: %2 cannot be read (%3)"),
                quoted,
                filename,
                exc.strerror or exc,
            )
        )
        return None
    try:
        # utf-8-sig: an editor-added BOM is invisible in that editor, and
        # `registry.py::load_projects` records the same reasoning.
        text = raw.decode("utf-8-sig")
        data = json.loads(_plain_json(text) if relaxed else text)
    except (ValueError, RecursionError) as exc:
        note(
            Message(
                QT_TRANSLATE_NOOP("Core", "%1: %2 cannot be parsed (%3)"),
                quoted,
                filename,
                type(exc).__name__,
            )
        )
        return None
    if not isinstance(data, dict):
        note(
            Message(
                QT_TRANSLATE_NOOP("Core", "%1: %2's top level is not an object"),
                quoted,
                filename,
            )
        )
        return None
    return data


def _match_node_package(
    candidate: Path, quoted: str, note: Callable[[str], None]
) -> _Launcher | None:
    """`package.json`, with every container type-checked before it is touched:
    `{"dependencies": 5}` makes `"vite" in deps` raise `TypeError`, which no
    handler here names, so one hostile file deleted every other project's row.
    """
    data = _read_json_object(candidate, "package.json", quoted, note)
    if data is None:
        return None
    scripts = data.get("scripts")
    if not isinstance(scripts, dict):
        note(
            Message(
                QT_TRANSLATE_NOOP("Core", "%1: package.json has no 'scripts' object"),
                quoted,
            )
        )
        return None

    # `dev` can be present and INVALID — "", null and {} are all trivially
    # plantable — and "dev, else start" alone admits two readings that give the
    # same file two different launchers. The chosen entry is the first whose
    # value is a non-empty string.
    chosen: tuple[str, str] | None = None
    for key in ("dev", "start"):
        value = scripts.get(key)
        if isinstance(value, str) and value:
            chosen = (key, value)
            break
    if chosen is None:
        note(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core", "%1: package.json has no usable 'dev' or 'start' script"
                ),
                quoted,
            )
        )
        return None

    dependencies: set[str] = set()
    for field in ("dependencies", "devDependencies"):
        block = data.get(field)
        if isinstance(block, dict):
            dependencies.update(block)
        elif block is not None:
            note(
                Message(
                    QT_TRANSLATE_NOOP("Core", "%1: package.json's %2 is not an object"),
                    quoted,
                    field,
                )
            )

    if len(chosen[1]) > MAX_SOURCE_LINE_CHARS:
        # `_node_package_port` clips the script, the same discard `_read_lines`
        # reports for a launcher.
        note(
            Message(
                counted(
                    "Core",
                    "%1: package.json's %2 script is over %3 characters and "
                    "was cut short",
                    None,
                    MAX_SOURCE_LINE_CHARS,
                ),
                quoted,
                chosen[0],
                MAX_SOURCE_LINE_CHARS,
            )
        )

    return _Launcher(
        kind=LauncherKind.NODE,
        argv=("npm", "run", chosen[0]),
        port=_node_package_port(chosen[1], dependencies),
    )


def _node_package_port(script: str, dependencies: set[str]) -> PortFinding | None:
    """**The port rules see exactly one value from `package.json`: the
    `scripts` entry this rule chose.** Not every script, and never the
    dependency block.

    `"get-port": "^7.0.0"` — a real npm package — partitions on `:` and
    satisfies `KEY_IS_PORT` through the hyphen, so a dependency block returns
    port 7. And with `"build": "vite build --port 9000"` above `"dev": "vite
    --port 3000"`, scanning every script in document order returns the port of
    a build step.

    Vite's two evidence tests, and Astro's, differ in *form* and agree in
    strictness: a
    dependency block has keys, so the test is exact-key membership; a script
    value is a string, so the test there is whole-word. Neither is a bare
    substring — `vitest`, a test runner and among the commonest devDependencies
    there is, contains `vite` and is not a server at all.
    """
    if len(script) > MAX_SOURCE_LINE_CHARS:
        script = _without_cut_number(script[:MAX_SOURCE_LINE_CHARS])
    found = _scan_source("package.json", [script], deadline=None)
    if found is not None:
        return found
    # The script value is stripped and clipped exactly as the port rules above
    # see it (§ 4.6: the stripper is shared by both rules **and by rule 3's
    # evidence scan**). `#` is a real comment in an npm script — the value is
    # handed to `sh` — so `node server.js # switch to vite later` is a note
    # about a future migration, not evidence of a Vite server. The dependency
    # test stays exact-key membership and this one stays whole-word: `vitest`,
    # among the commonest devDependencies there is, contains `vite`.
    command = strip_comment(script)
    # Astro first: an Astro site may list `vite` too, and serves on Astro's port.
    if "astro" in dependencies or _ASTRO_SCRIPT.search(command):
        return _framework_finding("Astro")
    if "vite" in dependencies or _VITE_SCRIPT.search(command):
        return _framework_finding("Vite")
    return None


def _match_named_file(
    candidate: Path,
    quoted: str,
    alternates: Sequence[str],
    kind: LauncherKind,
    argv0: str,
    deadline: Deadline,
    note: Callable[[str], None],
    framework: bool,
) -> _Launcher | None:
    """Launcher rules 3 and 4: the file they run is the file § 4.6 reads — and
    since LWSM-1155 also the file whose *imports* § 4.5 follows.

    That second clause is the correction. The docstring here read "so there is
    nothing to follow", and § 4.5 opened "only for `kind == SHELL`", both on the
    reasoning that a shell launcher names another file while these two ARE the
    file. True of `exec`, and false of `import`: measured 2026-08-20, a real
    `serve.mjs` keeps its port in `./lib/port.mjs` one import away, and came
    back *unknown* because no hop was attempted at all.

    Order is `INV-10`'s, unchanged and extended the way `_shell_port` already
    extends it: the launcher's own lines first, then the one hop, then — for
    rule 3 only — the framework default, which is the weakest evidence of the
    three and so goes last.
    """
    for filename in alternates:
        lines = _read_project_file(candidate, filename, quoted, deadline, note)
        if lines is None:
            continue
        port = _scan_source(filename, lines, deadline=deadline)
        if port is None:
            port = _import_hop_port(
                candidate, candidate / filename, lines, deadline, note
            )
        if port is None and framework:
            port = _python_framework(candidate, lines)
        return _Launcher(kind=kind, argv=(argv0, filename), port=port)
    return None


# --------------------------------------------------------------------------
# LWSM-1023 — launcher rules 5 to 11: one framework each; LWSM-1628 — rule 12
# --------------------------------------------------------------------------

# Root `.go` files examined for the main package, and the characters read from
# them in all; the file that passes the second is the last. Without it 32 files
# of blank lines at `MAX_SOURCE_FILE_BYTES` took 13 s, most of the scan's budget,
# and with it 1.3 s (measured 2026-12-22).
MAX_GO_FILES = 32
MAX_GO_CHARS = 512 * 1024

# Laravel's .env also holds DB_PORT=3306, REDIS_PORT=6379 and MAIL_PORT, each of
# which port rule 2 accepts. Only the variable `artisan serve` reads counts.
_LARAVEL_PORT = re.compile(
    r"""^\s*(?:export\s+)?SERVER_PORT\s*=\s*(["']?)(\d{1,5})\1\s*(?:\#.*)?$"""
)
# Jekyll's _config.yml may hold livereload_port, which port rule 2 accepts.
# Only the top-level key `port`, at column 0.
_JEKYLL_PORT = re.compile(r"""^port\s*:\s*(["']?)(\d{1,5})\1\s*(?:\#.*)?$""")
# Go's net/http takes an address string: ":8080", "localhost:8080".
_GO_ADDRESS_TEXT = (
    r"""["`](?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\])?:(\d{1,5})["`]"""
)
_GO_ADDRESS = re.compile(_GO_ADDRESS_TEXT)
# The call that starts the server, given its address: net/http, `net.Listen`, and
# the methods of gin (Run), echo (Start) and fiber (Listen).
_GO_LISTEN = re.compile(
    r"""\.(?:ListenAndServe|Listen|Run|Start)(?:TLS)?\(\s*(?:"tcp[46]?"\s*,\s*)?"""
    + _GO_ADDRESS_TEXT
)
_GO_SERVER_ADDR = re.compile(r"\bAddr\s*:\s*" + _GO_ADDRESS_TEXT)
# The port of a URL, in the forms `applicationUrl` takes.
_URL_PORT = re.compile(
    r"https?://(?:\[[^\]]*\]|[^/:]*):(\d{1,5})(?:/|$)", re.IGNORECASE
)

# The gem name has to be the whole quoted string: `gem "jekyll-feed"` is a plugin,
# and a theme's Gemfile may name one without Jekyll itself.
_JEKYLL_GEM = re.compile(r"""^\s*gem[\s(]\s*(["'])(?:jekyll|github-pages)\1""")
# A whole token: `Microsoft.NET.Sdk.WebAssembly` serves nothing.
_WEB_SDK = re.compile(r"(?<![\w.-])Microsoft\.NET\.Sdk\.Web(?![\w.-])")
_GO_PACKAGE = re.compile(r"package\s+(\w+)")


def _port_from(pattern: re.Pattern[str], group: int) -> Callable[[str], int | None]:
    """A port rule for `_scan_source`: `pattern`'s first match that is in range."""

    def rule(line: str) -> int | None:
        for match in pattern.finditer(line):
            port = int(match.group(group))
            if PORT_RANGE[0] <= port <= PORT_RANGE[1]:
                return port
        return None

    return rule


_LARAVEL_RULES = ((_port_from(_LARAVEL_PORT, 2), PortRule.ASSIGNMENT),)
_JEKYLL_RULES = ((_port_from(_JEKYLL_PORT, 2), PortRule.ASSIGNMENT),)
_GO_RULES = (*_BOTH_RULES, (_port_from(_GO_ADDRESS, 1), PortRule.EXPLICIT))
_GO_LISTEN_RULES = (
    (_port_from(_GO_LISTEN, 1), PortRule.EXPLICIT),
    (_port_from(_GO_SERVER_ADDR, 1), PortRule.EXPLICIT),
)


def _framework_launcher(
    kind: LauncherKind,
    argv: tuple[str, ...],
    framework: str,
    port: PortFinding | None = None,
    outranks_default: frozenset[PortRule] = frozenset(),
) -> _Launcher:
    """A launcher of rules 5 to 10: the port its own files declare, else the
    framework's default. A compose file describes containers and only Rails reads
    `PORT`, so by default no general source outranks that default: a project
    whose compose file runs its database would be given the database's port, and
    the running database taken for the project (LWSM-1023 § 4.3)."""
    return _Launcher(
        kind=kind,
        argv=argv,
        port=port or _framework_finding(framework),
        outranks_default=outranks_default,
    )


def _is_marker(
    candidate: Path, filename: str, quoted: str, note: Callable[[str], None]
) -> bool:
    """Whether `filename` is a regular file at the project root. Something else
    by that name is refused with a reason, as a symlinked `start.sh` is."""
    if _is_plain_file(candidate / filename):
        return True
    if os.path.lexists(candidate / filename):
        note(
            Message(
                QT_TRANSLATE_NOOP("Core", "%1: %2 is not a regular file"),
                quoted,
                filename,
            )
        )
    return False


def _root_files(
    candidate: Path, suffix: str, deadline: Deadline, note: Callable[[str], None]
) -> list[str]:
    """The project's own root files ending in `suffix`, sorted by name.

    One listing, recursing into nothing. A symlink is not counted, so a linked
    `.csproj` cannot make a project's only real one ambiguous.
    """
    quoted = _quoted(candidate.name)
    names: list[str] = []
    try:
        with os.scandir(candidate) as listing:
            for count, entry in enumerate(listing):
                if deadline.expired():
                    raise _BudgetExpired
                if count >= MAX_ROOT_ENTRIES:
                    note(
                        Message(
                            counted(
                                "Core",
                                "%1: holds more than %2 entries; the rest were "
                                "not examined",
                                None,
                                MAX_ROOT_ENTRIES,
                            ),
                            quoted,
                            MAX_ROOT_ENTRIES,
                        )
                    )
                    break
                if entry.name.endswith(suffix) and entry.is_file(follow_symlinks=False):
                    names.append(entry.name)
    except OSError as exc:
        note(
            Message(
                QT_TRANSLATE_NOOP("Core", "%1: cannot be listed (%2)"),
                quoted,
                exc.strerror or exc,
            )
        )
    return sorted(names)


def _match_laravel(
    candidate: Path, quoted: str, deadline: Deadline, note: Callable[[str], None]
) -> _Launcher | None:
    if not _is_marker(candidate, "artisan", quoted, note):
        return None
    # No reason from here: `_settle_port` reads `.env` too, and says it.
    lines = _read_project_file(candidate, ".env", quoted, deadline, lambda _: None)
    port = _scan_source(".env", lines or [], deadline=deadline, rules=_LARAVEL_RULES)
    return _framework_launcher(
        LauncherKind.PHP, ("php", "artisan", "serve"), "Laravel", port
    )


def _match_rails(
    candidate: Path, quoted: str, deadline: Deadline, note: Callable[[str], None]
) -> _Launcher | None:
    """Both files are read, though neither text is used: `_open_source` is what
    refuses a symlinked `bin` or `config`, which an `lstat` would follow."""
    for filename in ("bin/rails", "config/application.rb"):
        if _read_project_file(candidate, filename, quoted, deadline, note) is None:
            return None
    if not os.access(candidate / "bin/rails", os.X_OK):
        note(
            Message(
                QT_TRANSLATE_NOOP("Core", "%1: bin/rails is not executable"), quoted
            )
        )
        return None
    # Rails reads `PORT`, and the app starts it with `PORT` set.
    return _framework_launcher(
        LauncherKind.RUBY,
        ("./bin/rails", "server"),
        "Rails",
        outranks_default=frozenset({PortRule.ENV_FILE}),
    )


def _match_django(
    candidate: Path, quoted: str, note: Callable[[str], None]
) -> _Launcher | None:
    if not _is_marker(candidate, "manage.py", quoted, note):
        return None
    return _framework_launcher(
        LauncherKind.PYTHON, ("python3", "manage.py", "runserver"), "Django"
    )


def _match_hugo(
    candidate: Path, quoted: str, note: Callable[[str], None]
) -> _Launcher | None:
    config = hugo_config(candidate)
    if config is None or not _is_marker(candidate, config, quoted, note):
        return None
    return _framework_launcher(LauncherKind.HUGO, ("hugo", "server"), "Hugo")


def _match_jekyll(
    candidate: Path, quoted: str, deadline: Deadline, note: Callable[[str], None]
) -> _Launcher | None:
    config = _read_project_file(candidate, "_config.yml", quoted, deadline, note)
    if config is None:
        return None
    gems = _read_project_file(candidate, "Gemfile", quoted, deadline, note)
    if gems is None or not any(_JEKYLL_GEM.match(strip_comment(line)) for line in gems):
        return None
    port = _scan_source("_config.yml", config, deadline=deadline, rules=_JEKYLL_RULES)
    return _framework_launcher(
        LauncherKind.RUBY, ("bundle", "exec", "jekyll", "serve"), "Jekyll", port
    )


def _match_dotnet(
    candidate: Path, quoted: str, deadline: Deadline, note: Callable[[str], None]
) -> _Launcher | None:
    names = _root_files(candidate, ".csproj", deadline, note)
    if not names:
        return None
    if len(names) > 1:
        note(
            Message(
                counted(
                    "Core",
                    "%1: holds %2 project files; set a Start command",
                    None,
                    len(names),
                ),
                quoted,
                len(names),
            )
        )
        return None
    name = names[0]
    if not name.isprintable():
        # The one rule whose argv holds a name taken from the project. A lone
        # surrogate in it could not be saved, and would cost the whole row.
        note(
            Message(
                QT_TRANSLATE_NOOP("Core", "%1: the project file's name cannot be used"),
                quoted,
            )
        )
        return None
    lines = _read_project_file(candidate, name, quoted, deadline, note)
    if lines is None or not any(_WEB_SDK.search(line) for line in lines):
        return None
    return _framework_launcher(
        LauncherKind.DOTNET,
        ("dotnet", "run", "--project", name),
        "ASP.NET Core",
        _launch_settings_port(candidate, quoted, note),
    )


def _launch_settings_port(
    candidate: Path, quoted: str, note: Callable[[str], None]
) -> PortFinding | None:
    """The first `http://` port of the profile `dotnet run` uses, else its first
    `https://` one. That profile is the first whose `commandName` is `Project`: an
    IIS Express profile's port is not served.

    An https port serves as well as an http one: the row's state is read from the
    port the server holds, and Open and the health check ask that server which of
    the two it speaks (LWSM-1632)."""
    filename = "Properties/launchSettings.json"
    data = _read_json_object(candidate, filename, quoted, note, relaxed=True)
    profiles = None if data is None else data.get("profiles")
    if not isinstance(profiles, dict):
        return None
    used = next(
        (
            profile
            for profile in profiles.values()
            if isinstance(profile, dict) and profile.get("commandName") == "Project"
        ),
        {},
    )
    urls = used.get("applicationUrl")
    if not isinstance(urls, str):
        return None
    addresses = [url.strip() for url in urls.split(";")]
    for scheme in ("http://", "https://"):
        address = next(
            (url for url in addresses if url[: len(scheme)].lower() == scheme), None
        )
        if address is None:
            continue
        # Matched once, at its start, and not when over the cap: a search retries
        # at every `http://` inside, which on one long value is quadratic.
        if len(address) > MAX_SOURCE_LINE_CHARS:
            return None
        match = _URL_PORT.match(address)
        port = int(match.group(1)) if match else 0
        if not PORT_RANGE[0] <= port <= PORT_RANGE[1]:
            return None
        return PortFinding(port=port, rule=PortRule.EXPLICIT, source=filename)
    return None


def _go_package(lines: Sequence[str]) -> str | None:
    """The package a Go file declares. Its `package` clause comes before any other
    code, so the first text that is not a comment decides."""
    in_comment = False
    for line in lines:
        text = line.strip()
        while in_comment or text.startswith("/*"):
            if not in_comment:
                text = text[2:]  # or the `*/` of `/*/` would close it
            _, closed, text = text.partition("*/")
            in_comment = not closed
            if in_comment:
                break
            text = text.lstrip()
        if in_comment or not text or text.startswith("//"):
            continue
        clause = _GO_PACKAGE.match(text)
        return clause.group(1) if clause else None
    return None


def _go_server_lines(lines: Sequence[str]) -> list[str]:
    """The code `_GO_LISTEN_RULES` may read: `lines` less every `Addr` field outside
    an `http.Server` literal, because go-redis names the cache's address `Addr` too.

    A literal ends at the first line indented no deeper than the one that opens it,
    which is how gofmt writes it.
    """
    kept: list[str] = []
    literal: int | None = None  # the indent of the open literal's first line
    for line in lines:
        code = strip_comment(line)
        text = code.lstrip()
        if not text:
            continue
        indent = len(code) - len(text)
        if literal is not None and indent <= literal:
            literal = None
        if "http.Server{" in text:
            literal = indent
        if literal is not None or not _GO_SERVER_ADDR.search(text):
            kept.append(code)
    return kept


def _match_go(
    candidate: Path, quoted: str, deadline: Deadline, note: Callable[[str], None]
) -> _Launcher | None:
    """The port on the first line that starts a server, in any file, else the first
    port any line names: that one is often a database's or a cache's."""
    if not _is_marker(candidate, "go.mod", quoted, note):
        return None
    names = [
        name
        for name in _root_files(candidate, ".go", deadline, note)
        # The go tool ignores a file whose name starts with either character.
        if not name.endswith("_test.go") and not name.startswith(("_", "."))
    ]
    names.sort(key=lambda name: (name != "main.go", name))
    if len(names) > MAX_GO_FILES:
        note(
            Message(
                counted(
                    "Core", "%1: only %2 of its %3 Go files were read", None, len(names)
                ),
                quoted,
                MAX_GO_FILES,
                len(names),
            )
        )
    launcher: _Launcher | None = None
    examined = 0
    for name in names[:MAX_GO_FILES]:
        if examined >= MAX_GO_CHARS:
            note(
                Message(
                    QT_TRANSLATE_NOOP(
                        "Core", "%1: its Go files are too long to read in full"
                    ),
                    quoted,
                )
            )
            break
        lines = _read_project_file(candidate, name, quoted, deadline, note)
        if lines is None:
            continue
        examined += sum(len(line) + 1 for line in lines)
        if _go_package(lines) != "main":
            continue
        if launcher is None:
            launcher = _Launcher(kind=LauncherKind.GO, argv=("go", "run", "."))
        served = _scan_source(
            name, _go_server_lines(lines), deadline=deadline, rules=_GO_LISTEN_RULES
        )
        if served is not None:
            launcher.port = served
            break
        if launcher.port is None:
            launcher.port = _scan_source(
                name, lines, deadline=deadline, rules=_GO_RULES
            )
    return launcher


# The scripts of a `composer.json` that may name its server, in the order tried.
_COMPOSER_SCRIPTS = ("start", "serve", "dev")
# Composer's own call that lifts its time limit; it runs nothing of the project's.
_COMPOSER_NO_TIMEOUT = "Composer\\Config::disableProcessTimeout"


def _match_composer(
    candidate: Path, quoted: str, note: Callable[[str], None]
) -> _Launcher | None:
    """Launcher rule 12: a `composer.json` script that is one `php -S` command
    (LWSM-1628 § 4.1). An `index.php` alone marks a site for any web server, so
    it is no match."""
    data = _read_json_object(candidate, "composer.json", quoted, note)
    scripts = data.get("scripts") if data is not None else None
    if not isinstance(scripts, dict):
        return None
    for key in _COMPOSER_SCRIPTS:
        argv = _composer_command(scripts.get(key))
        server = php_server(argv)
        if server is None:
            continue
        if not _serves_own_file(candidate, argv):
            note(
                Message(
                    QT_TRANSLATE_NOOP(
                        "Core",
                        "%1: composer.json's %2 script serves no regular file of "
                        "the project",
                    ),
                    quoted,
                    key,
                )
            )
            return None
        return _Launcher(
            kind=LauncherKind.PHP,
            argv=argv,
            port=PortFinding(
                port=server.port, rule=PortRule.EXPLICIT, source="composer.json"
            ),
            # `php -S` reads neither `PORT` nor a compose file.
            outranks_default=frozenset(),
        )
    return None


def _composer_command(value: object) -> tuple[str, ...]:
    """The words of a Composer script that is one plain command, else ().

    One over the line cap is none: it is longer than any path Linux opens, and
    resolving a path costs the square of its length, minutes for one that fills
    a file under the byte cap.
    """
    if isinstance(value, list):
        commands = [entry for entry in value if entry != _COMPOSER_NO_TIMEOUT]
        value = commands[0] if len(commands) == 1 else None
    if not isinstance(value, str) or len(value) > MAX_SOURCE_LINE_CHARS:
        return ()
    words = plain_words(value)
    if not words:
        return ()
    # `@php` is Composer's name for the PHP it runs on.
    return ("php", *words[1:]) if words[0] == "@php" else words


def _serves_own_file(candidate: Path, argv: tuple[str, ...]) -> bool:
    """Whether the file `argv` serves is a regular one in the project reached
    through no symlink, as every file a scan reads is."""

    def judged() -> bool:
        named = launcher_path(candidate, argv)
        if named is None:
            return False
        plain = Path(os.path.normpath(named))
        return (
            plain.is_relative_to(candidate)
            and named.resolve() == plain
            and _is_plain_file(plain)
        )

    # Within a time limit: a folder in `argv` can link to a dead mount. A
    # timeout is not an answer, so it goes on to `scan`.
    try:
        return boundedpath.ask(f"{candidate}: {' '.join(argv)}", judged)
    except TimeoutError:
        raise
    except (OSError, ValueError):
        return False


def _match_compose(
    candidate: Path, quoted: str, deadline: Deadline, note: Callable[[str], None]
) -> _Launcher | None:
    """Launcher rule 13: Compose files that run a web server, and not only the
    database and queue of one (LWSM-1628 § 4.3)."""
    names = compose.compose_files(candidate)
    if not names:
        return None
    main = _read_project_file(candidate, names[0], quoted, deadline, note)
    if main is None:
        return None
    files = [main]
    for name in names[1:]:
        override = _read_project_file(candidate, name, quoted, deadline, note)
        files += [] if override is None else [override]
    web = compose.web_project(files)
    if not web.found:
        if web.unclear:
            note(
                Message(
                    QT_TRANSLATE_NOOP(
                        "Core",
                        "%1: %2 uses extends, include, << or a one-line map, "
                        "which this app does not read, and no other service in "
                        "it is a web server",
                    ),
                    quoted,
                    names[0],
                )
            )
        elif web.profiled:
            note(
                Message(
                    QT_TRANSLATE_NOOP(
                        "Core",
                        "%1: the web server in %2 has a profiles key, so docker "
                        "compose up alone does not start it",
                    ),
                    quoted,
                    names[0],
                )
            )
        elif web.on_host_network:
            note(
                Message(
                    QT_TRANSLATE_NOOP(
                        "Core",
                        "%1: %2 puts a service on this computer's own network "
                        "(network_mode: host), so Docker does not say which port "
                        "it uses",
                    ),
                    quoted,
                    names[0],
                )
            )
        return None
    port = None
    if web.port is not None:
        from_main = compose.web_project([main]).port == web.port
        source = names[0] if from_main else names[-1]
        port = PortFinding(port=web.port, rule=PortRule.COMPOSE, source=source)
    return _Launcher(kind=LauncherKind.COMPOSE, argv=compose.UP, port=port)


# --------------------------------------------------------------------------
# LWSM-1121 — the port sources beyond the launcher
# --------------------------------------------------------------------------

_ENV_PORT = re.compile(
    r"""^\s*(?:export\s+)?PORT\s*=\s*(["']?)(\d{1,5})\1\s*(?:\#.*)?$"""
)
_README_ADDRESS = re.compile(
    r"\b(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\]):(\d{1,5})(?![0-9])"
)


def _one_port(found: Sequence[str], rule: PortRule, source: str) -> PortFinding | None:
    """The file's port when it names exactly one, else no answer.

    Two different ports in ONE file is not a conflict between sources, and
    picking one is how a confidently wrong port is born: a README carrying a
    preview server's `localhost:3000` above the real `127.0.0.1:4321` would
    otherwise report 3000 (LWSM-1121's own evidence).
    """
    ports = {int(value) for value in found}
    ports = {port for port in ports if PORT_RANGE[0] <= port <= PORT_RANGE[1]}
    if len(ports) != 1:
        return None
    return PortFinding(port=ports.pop(), rule=rule, source=source)


def _env_port(lines: Sequence[str], source: str) -> PortFinding | None:
    found = [m.group(2) for line in lines if (m := _ENV_PORT.match(line))]
    return _one_port(found, PortRule.ENV_FILE, source)


def _readme_port(lines: Sequence[str], source: str) -> PortFinding | None:
    found = [m.group(1) for line in lines for m in _README_ADDRESS.finditer(line)]
    return _one_port(found, PortRule.README, source)


def _settle_port(
    candidate: Path,
    quoted: str,
    launcher: _Launcher,
    deadline: Deadline,
    note: Callable[[str], None],
) -> tuple[PortFinding | None, tuple[PortFinding, ...]]:
    """The port to use, and every other source that named a different one.

    Ranked by how directly each source says what the server binds: a port the
    launcher declares, then `.env.local` (which overrides `.env` by
    convention), `.env`, the compose mapping, a framework's default, and last
    the README, which describes the project rather than running it. A source
    outside the launcher's `outranks_default` is neither used nor a conflict: the
    command would not serve on what it names, so the two do not disagree.

    A framework default that is outranked is not reported as a conflict:
    nobody wrote it, and a declared port overriding it is the ordinary case.

    A Compose file whose ports the reader does not follow may name the port. No
    source ranked below it is used then, and a reason is noted, so a rescan
    keeps the port it has rather than one worth less.
    """
    found: dict[PortRule, list[PortFinding]] = {}

    def keep(finding: PortFinding | None) -> None:
        if finding is not None:
            found.setdefault(finding.rule, []).append(finding)

    for filename in (".env.local", ".env"):
        env = _read_project_file(candidate, filename, quoted, deadline, note)
        keep(_env_port(env or (), filename))
    unfollowed: str | None = None
    for filename in compose.COMPOSE_FILES:
        lines = _read_project_file(candidate, filename, quoted, deadline, note)
        if lines is None:
            continue
        # A database's port, or a UDP one, is not where a project is served.
        host = compose.web_host_ports(lines)
        ports = [str(port) for port in host.ports]
        keep(_one_port(ports, PortRule.COMPOSE, filename))
        unfollowed = filename if host.unclear else None
        # Compose itself reads the first of these it finds.
        break
    readme = _read_project_file(candidate, "README.md", quoted, deadline, note)
    keep(_readme_port(readme or (), "README.md"))

    declared = default = None
    if launcher.port is not None:
        if launcher.port.rule is PortRule.FRAMEWORK_DEFAULT:
            default = launcher.port
        else:
            declared = launcher.port
    if (
        unfollowed is not None
        and PortRule.COMPOSE in launcher.outranks_default
        and declared is None
        and PortRule.ENV_FILE not in found
    ):
        note(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core",
                    "%1: %2 may give its port by extends, include, an alias, "
                    "an x- key or no services key, which this app does not "
                    "read, so its port is not known",
                ),
                quoted,
                unfollowed,
            )
        )
        return None, ()
    general = [
        *found.get(PortRule.ENV_FILE, ()),
        *found.get(PortRule.COMPOSE, ()),
    ]
    ranked = [
        finding
        for finding in (
            declared,
            *(f for f in general if f.rule in launcher.outranks_default),
            default,
            *found.get(PortRule.README, ()),
        )
        if finding is not None
    ]
    if not ranked:
        return None, ()
    winner = ranked[0]
    conflicts = tuple(
        finding
        for finding in ranked[1:]
        if finding.port != winner.port
        and finding.rule is not PortRule.FRAMEWORK_DEFAULT
    )
    if conflicts:
        others = reduce(
            lambda whole, part: Message(
                QT_TRANSLATE_NOOP("Core", "%1, %2"), whole, part
            ),
            [
                Message(QT_TRANSLATE_NOOP("Core", "%1 from %2"), c.port, c.source)
                for c in conflicts
            ],
        )
        note(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core", "%1: port sources disagree; using %2 from %3, also %4"
                ),
                quoted,
                winner.port,
                winner.source,
                others,
            )
        )
    return winner, conflicts


def _detect(
    candidate: Path,
    raw_name: str,
    quoted: str,
    units: _UnitLookup,
    deadline: Deadline,
    note: Callable[[str], None],
) -> _Launcher | None:
    """The launcher rules, first match wins, in LWSM-1023 § 4.2's order.

    The framework rules come before `package.json` because a framework's own
    entry file is stronger evidence of the server than a `dev` script, which in
    a mixed project usually runs the asset watcher.
    """
    return (
        _match_systemd(candidate, raw_name, quoted, units, note)
        or _match_shell(candidate, quoted, deadline, note)
        or _match_laravel(candidate, quoted, deadline, note)
        or _match_rails(candidate, quoted, deadline, note)
        or _match_django(candidate, quoted, note)
        or _match_hugo(candidate, quoted, note)
        or _match_jekyll(candidate, quoted, deadline, note)
        or _match_dotnet(candidate, quoted, deadline, note)
        or _match_go(candidate, quoted, deadline, note)
        # Beside it, a `package.json` usually builds the pages' assets.
        or _match_composer(candidate, quoted, note)
        or _match_node_package(candidate, quoted, note)
        or _match_named_file(
            candidate,
            quoted,
            ("serve.py", "server.py", "app.py"),
            LauncherKind.PYTHON,
            "python3",
            deadline,
            note,
            framework=True,
        )
        # A `serve.mjs` identifies no framework, so it takes no default port.
        or _match_named_file(
            candidate,
            quoted,
            ("serve.mjs", "serve.js"),
            LauncherKind.NODE,
            "node",
            deadline,
            note,
            framework=False,
        )
        # Last: most such files run only what the project's own server needs.
        or _match_compose(candidate, quoted, deadline, note)
    )


# --------------------------------------------------------------------------
# § 4.2 — choosing candidates
# --------------------------------------------------------------------------


def _own_package_file() -> Path | None:
    """This application's own `lwsm/__init__.py`, resolved; the scan refuses
    any candidate among its parents (the checkout root, `src`).

    Exact for a source checkout. Installed as a wheel, `lwsm` resolves inside
    `site-packages`, which is not under a scan root, so the guard does not fire
    for the application's own files. It still fires when that environment sits
    inside a project under a scan root (a `.venv` there): every parent of the
    resolved path is refused, so that project is refused too (LWSM-1561, 03.5).
    """
    try:
        return Path(lwsm.__file__).resolve()
    except (AttributeError, OSError, TypeError, ValueError):  # pragma: no cover
        return None


def scan(
    roots: Sequence[Path],
    *,
    units: SupportsUnitLookup | None = None,
    now: Callable[[], float] = time.monotonic,
    budget_seconds: float = SCAN_BUDGET_SECONDS,
) -> ScanResult:
    """Every candidate project under `roots`, with its launcher and its port.

    `roots` is passed in rather than read from settings: settings persistence is
    LWSM-1007's, and a Scanner that read the real config could not satisfy
    `testing-overrides.md § T1`.

    A scan root that is itself a symlink is **followed**, deliberately: the user
    typed this path, so it is a choice rather than something planted in a
    directory this app happened to walk into. Candidates arrive from the
    filesystem instead, and are refused.
    """
    deadline = Deadline(expires_at=now() + budget_seconds, now=now)
    bounded = BoundedReasons(
        MAX_SKIP_REASONS,
        counted("Core", "and %1 more problem(s), not shown", None, 0),
    )
    # Plain files and dot-named entries get a budget of their own (LWSM-1384).
    # The first-run dialog hides them, so sharing one budget let a root full of
    # them push real folders' reasons into the uncounted tail. The log still
    # gets both lists.
    minor = BoundedReasons(MAX_SKIP_REASONS, MINOR_TAIL)
    problems = 0

    def note(reason: str) -> None:
        # Counted, so each project can say whether its own detection raised
        # anything (`DetectedProject.read_cleanly`).
        nonlocal problems
        problems += 1
        bounded.note(reason)

    def minor_note(reason: str) -> None:
        nonlocal problems
        problems += 1
        minor.note(reason)

    # Not the counting `note`: the lookup records its reason once per scan, and
    # the merge reads that state from `units_unavailable`. Counted, it marked
    # only the first candidate as not read cleanly.
    lookup = _UnitLookup(
        units if units is not None else SystemctlUnits(), deadline, bounded.note
    )
    own = _own_package_file()
    projects: list[DetectedProject] = []
    seen: set[Path] = set()
    unlistable: list[Path] = []
    timed_out = False

    try:
        for root in roots:
            try:
                with os.scandir(root) as listing:
                    # Listed inside the budget, then sorted (LWSM-1273): a
                    # `sorted(listing)` reads the whole root before the first
                    # deadline check, however many entries it holds.
                    entries = []
                    for entry in listing:
                        if deadline.expired():
                            raise _BudgetExpired
                        if len(entries) >= MAX_ROOT_ENTRIES:
                            # Partly listed is unlistable to the merge: the
                            # projects past the cap were never seen, and must
                            # not be reported missing.
                            note(
                                Message(
                                    counted(
                                        "Core",
                                        "%1: holds more than %2 entries; the rest were "
                                        "not examined",
                                        None,
                                        MAX_ROOT_ENTRIES,
                                    ),
                                    _quoted(str(root)),
                                    MAX_ROOT_ENTRIES,
                                )
                            )
                            unlistable.append(Path(root))
                            break
                        entries.append(entry)
                    entries.sort(key=lambda entry: entry.name)
            except (OSError, ValueError) as exc:
                # A missing root is ordinary — an unmounted drive — and must not
                # blank the result. `ValueError` is a NUL in the root, which
                # failed the whole scan (review-code 2026-10-08 L04-L2).
                why = getattr(exc, "strerror", None) or exc
                note(
                    Message(
                        QT_TRANSLATE_NOOP("Core", "%1: cannot be listed (%2)"),
                        _quoted(str(root)),
                        why,
                    )
                )
                # Recorded as a value as well as a reason: LWSM-1131's merge has
                # to distinguish "this root hid an unknown number of projects"
                # from an ordinary per-entry skip, and parsing the reason string
                # back out is the wording-dependence that spec rejects.
                unlistable.append(Path(root))
                continue

            root_real: Path | None = None
            for entry in entries:
                if deadline.expired():
                    raise _BudgetExpired
                raw_name = entry.name
                quoted = _quoted(raw_name)
                entry_note = minor_note if raw_name.startswith(".") else note
                try:
                    # Symlink before directory, so the reason names what
                    # actually happened: `is_dir(follow_symlinks=False)` reports
                    # a symlinked directory as "not a directory", which is true
                    # and useless. Both are one lstat.
                    if entry.is_symlink():
                        # Refused rather than resolved. `os.walk(followlinks=
                        # False)` declines to *descend* into a symlinked
                        # subdirectory but still lists it, and walking one as
                        # the top follows it — so that flag is not the guard at
                        # candidate level; this is.
                        entry_note(
                            Message(
                                QT_TRANSLATE_NOOP("Core", "%1: is a symlink, refused"),
                                quoted,
                            )
                        )
                        continue
                    if not entry.is_dir(follow_symlinks=False):
                        minor_note(
                            Message(
                                QT_TRANSLATE_NOOP("Core", "%1: is not a directory"),
                                quoted,
                            )
                        )
                        continue
                    candidate = Path(entry.path).resolve()
                    # `is_symlink` answered from the listing, and `resolve`
                    # walked the name afresh: a directory swapped for a
                    # symlink between the two is followed. A real directory
                    # resolves to its own name under the resolved root, and
                    # anything else was swapped (LWSM-1561, 03.4).
                    if root_real is None:
                        root_real = Path(root).resolve()
                    if candidate != root_real / raw_name:
                        entry_note(
                            Message(
                                QT_TRANSLATE_NOOP("Core", "%1: is a symlink, refused"),
                                quoted,
                            )
                        )
                        continue
                except OSError as exc:
                    entry_note(
                        Message(
                            QT_TRANSLATE_NOOP("Core", "%1: cannot be examined (%2)"),
                            quoted,
                            exc.strerror or exc,
                        )
                    )
                    continue

                if own is not None and candidate in own.parents:
                    # Once P01's launcher exists the manager would otherwise
                    # list and offer to launch itself.
                    entry_note(
                        Message(
                            QT_TRANSLATE_NOOP(
                                "Core", "%1: is this application's own directory"
                            ),
                            quoted,
                        )
                    )
                    continue
                if candidate in seen:
                    # Two scan roots may overlap, or one may sit inside another.
                    # ADR-0005 makes the absolute path the identity, so two
                    # records sharing one is a malformed result.
                    entry_note(
                        Message(
                            QT_TRANSLATE_NOOP(
                                "Core", "%1: already scanned under another root"
                            ),
                            quoted,
                        )
                    )
                    continue
                seen.add(candidate)

                problems_before = problems
                # Its own, for its own count of unanswered paths.
                project_deadline = Deadline(deadline.expires_at, now)

                def named_note(
                    reason: str,
                    quoted: str = quoted,
                    entry_note: Callable[[str], None] = entry_note,
                ) -> None:
                    # Every reason names its folder (known-issue-017): the
                    # first-run screen shows them to the user, and a hop
                    # refusal reached it naming no project at all. Default
                    # arguments, not a closure over the loop variables.
                    entry_note(
                        reason
                        if reason.startswith(f"{quoted}: ")
                        else Message(
                            QT_TRANSLATE_NOOP("Core", "%1: %2"), quoted, reason
                        )
                    )

                try:
                    launcher = _detect(
                        candidate,
                        raw_name,
                        quoted,
                        lookup,
                        project_deadline,
                        named_note,
                    )
                    if launcher is None:
                        port, conflicts = None, ()
                    elif launcher.kind in (LauncherKind.SYSTEMD, LauncherKind.COMPOSE):
                        # INV-17: the unit's port or none, never one from a
                        # file in the project directory (LWSM-1512). For
                        # Compose, the general reading could be a database's.
                        port, conflicts = launcher.port, ()
                    else:
                        port, conflicts = _settle_port(
                            candidate, quoted, launcher, project_deadline, named_note
                        )
                except TimeoutError:
                    # Its launcher is unknown, not gone: said as a folder that
                    # could not be listed, so the merge leaves the record alone
                    # and does not call it missing.
                    entry_note(
                        Message(
                            QT_TRANSLATE_NOOP(
                                "Core", "%1: cannot be examined (no answer in time)"
                            ),
                            quoted,
                        )
                    )
                    unlistable.append(candidate)
                    continue
                except OSError as exc:
                    # Contained per candidate, and deliberately at the class
                    # rather than at the metadata calls that raise today:
                    # `Path.exists` / `is_symlink` / `is_file` re-raise EACCES
                    # and ENAMETOOLONG on 3.13 (`pathlib._abc._IGNORED_ERRNOS`
                    # swallows only ENOENT/ENOTDIR/EBADF/ELOOP), and § 4.3
                    # requires one unreadable project to cost that project
                    # only. Four call sites had already been found; patching
                    # those four would leave the fifth. `_BudgetExpired` is not
                    # an `OSError`, so INV-5's abandonment still propagates.
                    entry_note(
                        Message(
                            QT_TRANSLATE_NOOP("Core", "%1: cannot be examined (%2)"),
                            quoted,
                            exc.strerror or exc,
                        )
                    )
                    continue
                if launcher is None:
                    entry_note(
                        Message(
                            QT_TRANSLATE_NOOP("Core", "%1: no launcher matched"), quoted
                        )
                    )
                    continue
                projects.append(
                    DetectedProject(
                        path=candidate,
                        name=_display(raw_name),
                        kind=launcher.kind,
                        argv=launcher.argv,
                        unit=launcher.unit,
                        port=port,
                        port_conflicts=conflicts,
                        read_cleanly=problems == problems_before,
                    )
                )
    except _BudgetExpired:
        # The candidate in progress is abandoned: not listed, no partial port.
        timed_out = True

    # The tail is always said once anything was dropped: nothing downstream
    # could otherwise tell a root with 100 unusable subdirectories from one
    # with half a million.
    return ScanResult(
        projects=tuple(projects),
        skipped=(*bounded.close(), *minor.close()),
        timed_out=timed_out,
        unlistable_roots=tuple(unlistable),
        units_unavailable=lookup.unavailable,
    )
