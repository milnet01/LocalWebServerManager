"""The project list, read from a hand-editable JSON file.

Core module — may import QtCore, never QtWidgets (`docs/standards/coding-overrides.md
§ O1`). Contracts: `docs/specs/LWSM-1007-registry-persistence.md` (the file, its
loader and writer), `docs/specs/LWSM-1131-rescan-merge.md` (the rescan merge),
`docs/specs/LWSM-1385-port-provenance.md` (port provenance) and
`docs/specs/LWSM-1038-confirmed-ports.md` (confirmed ports).

The file is hand-editable and therefore attacker-editable (ADR-0007's
reasoning about settings.json, applied here), so every field is type-checked
before use rather than trusted.
"""

from __future__ import annotations

import enum
import hashlib
import json
import os
import re
import shlex
import shutil
from collections.abc import Callable, Sequence
from dataclasses import MISSING as _NO_DEFAULT
from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from dataclasses import fields as dataclass_fields
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol, TypeGuard

from PySide6.QtCore import QT_TRANSLATE_NOOP

from lwsm import applog
from lwsm.configfile import (
    MAX_DISPLAY_NAME_CHARS,
    MAX_FILE_BYTES,
    BoundedReasons,
    ConfigFileError,
    ConfigFileNotDurable,
    JsonFileRefused,
    canonical_json,
    display_text,
    encode_each,
    is_writable_text,
    load_json_object,
    quoted,
    quoted_error,
    read_bounded,
    refuse_existing_target,
    write_atomically,
)
from lwsm.message import Message, counted, joined, why

log = applog.get_logger(__name__)

SCHEMA_VERSION = 1

# `MAX_REASON_CHARS` bounds how LONG each reason is; this bounds how MANY there
# are, which nothing did until LWSM-1115. The cheapest malformed element is two
# bytes, so a file at `MAX_FILE_BYTES` measured **524,271** reasons totalling
# **20,859,730** characters on 2026-08-07 — which `build_window` then wrote as
# one `log.warning` each: 28.7 MB through a handler that rotates at 1 MiB
# keeping 5, i.e. the whole history the user is told to consult, and 8.7 s of it
# before `window.show()` with no window on screen to interrupt.
#
# 100 is chosen against a legitimate file, not against the attack: a user
# with a thousand projects who has broken a hundred of them has
# a systematic problem the hundred-and-first line will not clarify. The
# suppressed count is always reported (see `load_projects`), on the rule
# `controller._flush_repeated_error` already follows — silence and suppression
# must never be indistinguishable.
MAX_REASONS = 100

# How many projects one registry may hold. `MAX_FILE_BYTES` bounds memory but
# admits about 38,000 minimal records, and 29,743 took 11.1 s to build the
# window before it showed (known-issue-002). Chosen against a legitimate
# registry — the author's scan of a whole projects drive finds seven — so it
# costs a real user nothing and bounds startup (LWSM-1322).
MAX_RECORDS = 1000

# The declared port is the "detected" half and may legitimately be 80 or 443;
# ADR-0005's 1024-65535 floor governs the *override*, which the user types.
DECLARED_PORT_RANGE = (1, 65535)
OVERRIDE_PORT_RANGE = (1024, 65535)
# A usual start time in whole seconds (LWSM-1403 § 4.2). The top is an hour: a
# start that took longer is not recorded, and a stored value past it is refused.
USUAL_START_RANGE = (1, 3600)

# The page a health check asks for (LWSM-1034 § 4.3). It becomes the request
# line `health.ask` sends to someone else's server, so it is held to RFC 3986's
# path-and-query characters: no space, no control character, no `#`, nothing
# outside ASCII, and a leading `/` so it can only ever be a path on that server.
MAX_HEALTH_PATH_CHARS = 512
HEALTH_PATH_PATTERN = re.compile(r"\A/[A-Za-z0-9\-._~!$&'()*+,;=:@/%?]*\Z")

# The kernel's limit on a unix socket's path: `sun_path` is 108 bytes with its
# terminating NUL, so binding a longer one fails (LWSM-1020 § 4.1).
MAX_SOCKET_PATH_BYTES = 107


def health_path_ok(value: str) -> bool:
    """The one test the loader and the menu both apply (LWSM-1034 § 4.3)."""
    return (
        len(value) <= MAX_HEALTH_PATH_CHARS
        and HEALTH_PATH_PATTERN.match(value) is not None
    )


def socket_path_ok(value: str) -> bool:
    """The one test the loader and the menu both apply (LWSM-1020 § 4.1)."""
    return (
        value.startswith("/")
        and is_writable_text(value)
        and not any(ord(char) < 0x20 or ord(char) == 0x7F for char in value)
        and len(value.encode("utf-8")) <= MAX_SOCKET_PATH_BYTES
    )


class LauncherKind(enum.Enum):
    """How a project is started. Serialised as the `value`, never the name.

    **Lives here rather than in `scanner.py`, and the reason is runtime
    validation rather than the annotation** (LWSM-1007 § 4.1). This module
    carries `from __future__ import annotations`, so `kind: LauncherKind | None`
    is never evaluated and a `TYPE_CHECKING`-only import would satisfy typing
    alone — but the loader has to *check* a value against the enum, which needs
    the class at run time. `scanner.py` already imports `DECLARED_PORT_RANGE`
    from here, so a runtime `from lwsm.scanner import LauncherKind` in this file
    closes a cycle and **the package stops importing at all**, both entry orders.
    Moving the enum down keeps the existing direction (`scanner` → `registry`)
    instead of adding a second one.
    """

    SYSTEMD = "systemd"
    SHELL = "shell"
    NODE = "node"
    PYTHON = "python"
    PHP = "php"
    RUBY = "ruby"
    GO = "go"
    DOTNET = "dotnet"
    HUGO = "hugo"
    COMPOSE = "compose"


# The `kind` values 0.7.0 reads. Its profile import refuses the whole file over
# one it does not, so an export writes no other (LWSM-1023 § 4.8).
KINDS_BEFORE_0_8 = frozenset({"systemd", "shell", "node", "python"})


class PortRule(enum.Enum):
    """Which rule produced a port.

    The value is English display text, so the file stores the member's NAME,
    lower-cased (LWSM-1385 § 4.3): rewording a value must not make every saved
    rule unreadable. Lives here, not in `scanner.py`, for `LauncherKind`'s
    reason — `ProjectRecord` holds it and the loader checks it at run time.
    """

    EXPLICIT = "an explicit port setting"  # port rule 1
    ASSIGNMENT = "a port assignment"  # port rule 2
    FRAMEWORK_DEFAULT = "a framework default"  # port rule 3
    # The sources beyond the launcher (LWSM-1121, `design.md § Robustness`
    # measure 2), in the order `scanner._settle_port` ranks them.
    ENV_FILE = "a PORT setting in an env file"
    COMPOSE = "a docker-compose port mapping"
    README = "a local address in the README"


@dataclass(frozen=True)
class PortFinding:
    """Where a port came from, without the bytes it came from.

    An earlier draft carried the matched line, and it was the one string in this
    design that took a hostile file's bytes to the log and the status bar — the
    defect LWSM-1078, LWSM-1102 and LWSM-1114 each closed at one call site. The
    rule plus the source is the whole of the provenance the UI needs, so the
    field was deleted rather than defended.
    """

    port: int
    rule: PortRule
    source: str


def unit_source(unit: str) -> Message:
    """The `PortFinding.source` of a port read from a systemd unit.

    `projects.json` holds its English and `said_source` reads that back, so
    another wording would leave the ports already saved in English.
    """
    return Message(
        #: Where a port number was read, as in "From the site.service unit".
        QT_TRANSLATE_NOOP("Core", "the %1 unit"),
        unit,
    )


_UNIT_SOURCE = re.compile(r"the (\S+\.service) unit")


def said_source(source: str) -> str:
    """A stored `PortFinding.source`, cleaned to show; `shown()` translates it
    where the app worded it. Any other source is a file's or a framework's name."""
    cleaned = display_text(source)
    unit = _UNIT_SOURCE.fullmatch(cleaned)
    return cleaned if unit is None else unit_source(unit[1])


# How many conflicting sources one record may store. `scanner._settle_port`
# produces at most four; this is twice that, so a source added there later does
# not silently start losing the field on load (LWSM-1385 § 4.3).
MAX_PORT_CONFLICTS = 8


class RegistryError(ConfigFileError):
    """The file itself is unusable, so nothing is returned from it.

    ADR-0005 forbids partially parsing a file whose version we do not know.
    """


class RegistryNewer(RegistryError):
    """The file was written by a NEWER version of this app.

    A subclass, so every `except RegistryError` handler keeps working and the
    write gate still refuses. The startup restore offer keys on it: the file
    is not damaged, so restoring its backup would roll the newer file back
    (LWSM-1599).
    """


class RegistryNotDurable(RegistryError):
    """The registry WAS written; the directory entry may not survive a crash.

    LWSM-1007 § 4.3 step 6 and INV-2: a step-4 failure is reported and not
    reversed. A subclass for `RegistryMissing`'s reason — existing handlers
    keep working — so a caller can refuse to call a written file unsaved
    (known-issue-047, LWSM-1322).

    `set_aside` is where the save kept a hand edit, or None: this exception
    replaces `save_projects`' return value, so it carries that path itself
    for a caller that shows nothing else (LWSM-1495).
    """

    def __init__(self, message: str, set_aside: Path | None = None) -> None:
        super().__init__(message)
        self.set_aside = set_aside


class RegistryMissing(RegistryError):
    """There is no file — first run.

    A **subclass**, so every existing `except RegistryError` handler keeps its
    behaviour untouched and only the write gate discriminates. Separating it is
    what stops a clean machine, where `projects.json` has never existed, being
    permanently unable to persist anything (LWSM-1007 § 4.3).
    """


@dataclass(frozen=True)
class ProjectRecord:
    path: Path
    name: str
    port: int | None = None
    port_override: int | None = None
    kind: LauncherKind | None = None
    # The detected launcher only. A start runs `effective_argv`, which puts the
    # user's `launcher_override` first (LWSM-1314).
    argv: tuple[str, ...] = ()
    unit: str | None = None
    hidden: bool = False
    launcher_override: str | None = None
    notes: str = ""
    start_at_login: bool = False
    actions: tuple[str, ...] = ()
    added: str | None = None
    # The desktop entry id of the browser Open uses for this project
    # (`firefox.desktop`), or None for the desktop default (LWSM-1187). An id
    # rather than a command: `browsers.py` resolves it against the desktop's
    # own registered handlers, so nothing here is ever executed as text.
    browser: str | None = None
    # Where `port` came from, and every other source that named a different
    # port, as the last scan saw them (LWSM-1385). `port_from.port` always
    # equals `port`: the loader drops a pair that disagrees, which is how
    # provenance an older build left behind a changed port is caught.
    port_from: PortFinding | None = None
    port_conflicts: tuple[PortFinding, ...] = ()
    # The port this project was last seen listening on, by our own process
    # group or a holder that is plausibly the project (LWSM-1038). An
    # observation rather than a choice, so classified DETECTED: an import
    # clears it, and a rescan keeps it only while `port` is unchanged.
    confirmed_port: int | None = None
    # How long this project usually takes to come up when this app starts it,
    # in whole seconds (LWSM-1403). Observed like `confirmed_port`, so DETECTED:
    # an import clears it, and a rescan keeps it only while the launcher is
    # unchanged.
    usual_start_seconds: int | None = None
    # Whether the app asks this project's site for a page while it runs, and
    # which page; None means `/` (LWSM-1034). The user's choice, so USER, and
    # never taken from an imported profile: together they decide what request
    # this app sends to a server.
    health_check: bool = False
    health_path: str | None = None
    # The unix socket this project's server listens on, an absolute path, or
    # None for a TCP project (LWSM-1020). While set, the socket decides the
    # state and the port fields are kept but not used. The user's choice, so
    # USER, and never imported: the health check sends a request to it.
    socket_path: str | None = None
    # Keys this build does not recognise, kept so it cannot delete what a
    # newer one wrote. Pairs of (key, canonical JSON text), sorted — the shape
    # `actions` uses and for its reason: a `dict` here would make the frozen
    # dataclass unhashable, and a `list` would fail INV-3's `==` round-trip
    # (LWSM-1218).
    #
    # Classified USER below, which is the honest half: a rescan must PRESERVE
    # these rather than re-derive them, and preserve-vs-refresh is the only
    # question INV-1's classification answers. It does not claim they came
    # from the user.
    unknown: tuple[tuple[str, str], ...] = ()

    @property
    def effective_port(self) -> int | None:
        """Override first, then the port the project was seen on, then declared.

        `docs/design.md § The effective port`'s first three rungs; the
        framework default (rung 4) is LWSM-1006.

        None while `socket_path` is set (LWSM-1020), so nothing that asks for
        the port can probe it, pass it as `PORT` or claim it by mistake.
        """
        if self.socket_path is not None:
            return None
        if self.port_override is not None:
            return self.port_override
        if self.confirmed_port is not None:
            return self.confirmed_port
        return self.port

    @property
    def endpoint(self) -> int | str | None:
        """What the project's server is looked for on: its socket's path, else
        its effective port, else None for nothing known (LWSM-1020 § 4.1)."""
        return self.effective_port if self.socket_path is None else self.socket_path

    @property
    def effective_argv(self) -> tuple[str, ...]:
        """The start command the user chose, else the detected launcher.

        The one place a start reads its argv (LWSM-1314), so a Start, a
        restart and a login start cannot disagree about what runs. Raises
        `ValueError` with `parse_start_command`'s reason when the stored
        command cannot be used: the file is hand-editable, and running the
        detected launcher instead would run something the user replaced.
        """
        if self.launcher_override is None:
            return self.argv
        return parse_start_command(self.launcher_override)


# The record's two halves, as explicit membership rather than two types:
# `ProjectController` and `ProjectRow` read `path`, `name` and `effective_port`
# today, and splitting the dataclass would rewrite them for no gain
# (`coding.md § 1.3`). INV-1 makes a field belonging to neither a failing build,
# because LWSM-1131's merge would then neither refresh nor preserve it.
#
# `path` is classified *detected* — a scan is what observes it — while being the
# one field no write may resolve. `added` is *user*-owned because ADR-0005 makes
# it the duplicate-port tie-break, and a rescan must not reorder that.
DETECTED_FIELDS: frozenset[str] = frozenset(
    {
        "path",
        "port",
        "port_from",
        "port_conflicts",
        "confirmed_port",
        "usual_start_seconds",
        "kind",
        "argv",
        "unit",
    }
)
USER_FIELDS: frozenset[str] = frozenset(
    {
        "name",
        "port_override",
        "hidden",
        "launcher_override",
        "notes",
        "start_at_login",
        "actions",
        "added",
        "browser",
        "health_check",
        "health_path",
        "socket_path",
        # See `ProjectRecord.unknown`: preserved by a rescan, which is what
        # this half means. INV-1 requires every field to be in exactly one.
        "unknown",
    }
)


def override_from_text(text: str) -> int | None:
    """The port the user typed, or None for empty; ValueError if refused.

    ADR-0005's 1024–65535 floor, the range the loader holds a stored override
    to, so a port saved here is never dropped on the next start (LWSM-1014).
    ASCII digits only: `str.isdigit` also accepts `²` and Arabic-Indic digits.
    """
    text = text.strip()
    if not text:
        return None
    low, high = OVERRIDE_PORT_RANGE
    if not (text.isascii() and text.isdigit() and low <= int(text) <= high):
        raise ValueError(text)
    return int(text)


# The scripts npm runs by a command of their own, `npm start` for `npm run start`
# (`npm help start`, `stop`, `restart` and `test`).
_NPM_OWN_SCRIPTS = frozenset({"start", "stop", "restart", "test"})


# What `shlex` says of a line it cannot split, in words that can be translated.
_SPLIT_REASONS = {
    "No closing quotation": Message(
        QT_TRANSLATE_NOOP("Core", "a quotation mark is not closed")
    ),
    "No escaped character": Message(
        QT_TRANSLATE_NOOP("Core", "it ends in a backslash")
    ),
}


def split_command(text: str) -> list[str]:
    """`text` split as a POSIX shell splits a line; ValueError with the reason."""
    try:
        return shlex.split(text)
    except ValueError as exc:
        reason = _SPLIT_REASONS.get(str(exc))
        if reason is None:
            raise
        raise ValueError(reason) from None


def parse_start_command(text: str) -> tuple[str, ...]:
    """A start command as the argv it runs; ValueError with the reason if refused.

    Split as a POSIX shell splits a line, then run without a shell in the
    project folder, as a detected launcher is (ADR-0003): quotes group words,
    and `|`, `&&` or `$VAR` are passed through as plain arguments.

    `npm start` and its like become `npm run start`, so that the trust gate checks,
    shows and runs one form (LWSM-1641). They differ only where `package.json` has
    no such script: `npm start` then runs `server.js`, and `npm restart` the stop
    and start scripts, which the gate never showed. `npm run` is refused there.
    """
    try:
        argv = tuple(split_command(text))
    except ValueError as exc:
        raise ValueError(
            Message(QT_TRANSLATE_NOOP("Core", "it cannot be read (%1)"), why(exc))
        ) from None
    if not argv:
        raise ValueError(Message(QT_TRANSLATE_NOOP("Core", "it is empty")))
    if len(argv) == 2 and argv[0] == "npm" and argv[1] in _NPM_OWN_SCRIPTS:
        return ("npm", "run", argv[1])
    return argv


def with_launcher_override(record: ProjectRecord, command: str | None) -> ProjectRecord:
    """`record` with its start command set; None restores the detected one.

    Side effect: a changed command forgets `usual_start_seconds`, which was
    learned from the old command, as `with_port_override` forgets a port
    observed on the old override (LWSM-1314). A new override field owes the
    same thought.
    """
    if command == record.launcher_override:
        return record
    return replace(record, launcher_override=command, usual_start_seconds=None)


def with_port_override(record: ProjectRecord, port: int | None) -> ProjectRecord:
    """`record` with its port override set, forgetting its confirmed port if
    the override changed (LWSM-1038 § 4.4).

    A project that honours `PORT` was seen on the old override, so keeping that
    observation would hand the old port back as `PORT` once the override is
    removed. `merge_imported` applies the same rule to an import.
    """
    if port == record.port_override:
        return record
    return replace(record, port_override=port, confirmed_port=None)


@dataclass(frozen=True)
class LoadResult:
    """What `load_projects` returns, and the licence `save_projects` and
    `export_profile` check before they write.

    The load is the licence: `path`, `rows_refused` and `unknown` say whether a
    write over THIS file may go ahead and what it must hand back. A result built
    by hand binds no file and licenses any.

    `rows_refused` cannot be derived from `reasons`: a **field** refusal appends
    a reason and keeps the row, a **row** refusal drops the object. The write
    gate keys on the count, because keying it on `reasons` being non-empty would
    let one hand-typed `"port": "3000"` disable persistence for a whole session
    on a file with nothing at risk (LWSM-1007 § 4.3, INV-6).
    """

    records: list[ProjectRecord]
    reasons: list[str]  # every refusal, row-level and field-level alike
    rows_refused: int  # ROW refusals only; `reasons` is not a proxy for it
    # Which USER fields were dropped, by name. Carried structurally for the
    # reason `MergeResult.counts` is a field rather than something a caller
    # derives: the only other way to answer "was a user field refused?" is to
    # match words inside `reasons`, which breaks silently the first time an
    # entry is reworded. `export_profile` is the caller (LWSM-1215) — a
    # dropped DETECTED field is harmless in a profile because a rescan
    # re-derives it, and a dropped USER field is the profile's whole point.
    user_fields_refused: frozenset[str] = frozenset()
    # The same refusals with each one's record, so `load_after_save` can tell
    # which the user has set again since.
    refused_values: frozenset[tuple[Path, str]] = frozenset()
    # The file this load read. The write gate answers "is it safe to write
    # over THIS file?" from a load, so a load of one file must not license a
    # write to another (known-issue-056, LWSM-1322). None for a result built
    # by hand, which binds nothing.
    path: Path | None = None
    # Top-level keys this build has no name for, as sorted (key, canonical
    # JSON) pairs, handed back by `save_projects`. A record's unknown keys
    # were kept (LWSM-1218) and the document's were erased on the first save,
    # so a key a newer build added inside v1 was lost on downgrade with no
    # message (review-code 2026-10-01 L5-M3).
    unknown: tuple[tuple[str, str], ...] = ()
    # The file's bytes as this load read them. Non-empty only on a load read
    # from disk, so the first save after one backs those bytes up and a save
    # after a load rebuilt in memory does not (LWSM-1039). `repr=False`: a
    # registry is not something to print into a log line by accident.
    raw: bytes = dataclass_field(default=b"", repr=False)
    # The SHA-256 of the bytes this session last read from `path` or wrote to
    # it. `save_projects` compares the file against it, so a hand edit made
    # while the app runs is set aside rather than overwritten (LWSM-1434).
    # A digest, not the bytes: `raw` is emptied after the first save, and the
    # check has to outlive it. None for a result built by hand, which binds
    # nothing.
    on_disk: str | None = None


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def default_projects_path() -> Path:
    """$XDG_CONFIG_HOME/localwebservermanager/projects.json.

    Falls back to ~/.config when the variable is unset or not absolute — the
    config half of `docs/standards/coding-overrides.md § O3`'s XDG rule, whose state
    half
    is already `applog.py::default_state_dir`.
    """
    raw = os.environ.get("XDG_CONFIG_HOME", "")
    if raw and Path(raw).is_absolute():
        base = Path(raw)
    else:
        try:
            base = Path.home() / ".config"
        except RuntimeError as exc:
            # Path.home() raises when neither HOME nor a passwd entry resolves —
            # rare, but real in a stripped container, and it happened before any
            # window or log existed. RegistryError is what the caller already
            # turns into an empty window with a reason (INV-15).
            raise RegistryError(
                Message(
                    QT_TRANSLATE_NOOP("Core", "cannot locate a home directory (%1)"),
                    exc,
                )
            ) from exc
    return base / "localwebservermanager" / "projects.json"


def _is_int(value: object) -> TypeGuard[int]:
    """`type(...) is int`, not isinstance: `isinstance(True, int)` is True, so a
    hand-edited `"port": true` would otherwise be accepted as port 1.

    `TypeGuard[int]` rather than `bool` so a checker can narrow the `object` at
    the call site. A plain `bool` left `_port_or_reason`'s range comparison and
    its return both unresolvable — correct at runtime, because the `or`
    short-circuits, and three reported errors (LWSM-1080).
    """
    return type(value) is int


def _port_or_reason(
    value: object, field: str, low: int, high: int, name: str
) -> tuple[int | None, str | None]:
    if value is None:
        return None, None
    if not _is_int(value) or not low <= value <= high:
        # quoted, not {value!r}: repr escapes but does not clip, and a 200 KB
        # string in `port` produced a 200,038-character reason (LWSM-1102).
        return None, Message(
            QT_TRANSLATE_NOOP("Core", "%1: %2 %3 is not an integer %4-%5"),
            name,
            field,
            quoted(value),
            low,
            high,
        )
    return value, None


# Every helper below implements one blanket rule (LWSM-1007 § 4.2): a key that
# is present with the wrong type **loses the field and is reported**, exactly as
# `_port_or_reason` already does for a bad port. It is a *field* refusal, so it
# never makes the session read-only — only a **row** refusal does, and the two
# required keys `name` and `path` are the only row refusals.
#
# A dropped field's original text is lost on the next write, and that is accepted
# rather than defended: a refused field's text is not a valid value of that field
# to this build, while a refused row may be entirely valid apart from one typo. A
# newer build's fifth `kind` is lost the same way until its next rescan, which
# costs nothing while no code outside the scanner reads `kind` (LWSM-1353).


def _string_or_reason(
    value: object, field: str, name: str
) -> tuple[str | None, str | None]:
    """A `str | None` field — `unit`, `launcher_override`, `browser` — or the
    first half of the check of `added`."""
    if value is None:
        return None, None
    if not isinstance(value, str):
        return None, Message(
            QT_TRANSLATE_NOOP("Core", "%1: %2 %3 is not a string"),
            name,
            field,
            quoted(value),
        )
    if not is_writable_text(value):
        return None, Message(
            QT_TRANSLATE_NOOP("Core", "%1: %2 %3 holds an unpaired surrogate"),
            name,
            field,
            quoted(value),
        )
    return value, None


def _text_or_reason(value: object, field: str, name: str) -> tuple[str, str | None]:
    """A `str` field defaulting to `""` — `notes`."""
    text, reason = _string_or_reason(value, field, name)
    return ("" if text is None else text), reason


def _bool_or_reason(value: object, field: str, name: str) -> tuple[bool, str | None]:
    """`hidden`, `start_at_login`. `type(...) is bool` for `_is_int`'s reason
    inverted: `isinstance(1, bool)` is False, but a bare `1` is not `true` and
    accepting it would make the file's two spellings of the same flag unequal."""
    if value is None:
        return False, None
    if type(value) is not bool:
        return False, Message(
            QT_TRANSLATE_NOOP("Core", "%1: %2 %3 is not true or false"),
            name,
            field,
            quoted(value),
        )
    return value, None


def _health_path_or_reason(value: object, name: str) -> tuple[str | None, str | None]:
    """`health_path`: None, or a page `health_path_ok` accepts (LWSM-1034 § 4.3)."""
    page, reason = _string_or_reason(value, "health_path", name)
    if reason or page is None:
        return None, reason
    if not health_path_ok(page):
        return None, (
            Message(
                QT_TRANSLATE_NOOP(
                    "Core",
                    "%1: health_path %2 is not a page starting with / and "
                    "holding only URL path characters",
                ),
                name,
                quoted(page),
            )
        )
    return page, None


def _socket_path_or_reason(value: object, name: str) -> tuple[str | None, str | None]:
    """`socket_path`: None, or a path `socket_path_ok` accepts (LWSM-1020 § 4.1)."""
    path, reason = _string_or_reason(value, "socket_path", name)
    if reason or path is None:
        return None, reason
    if not socket_path_ok(path):
        return None, (
            Message(
                counted(
                    "Core",
                    "%1: socket_path %2 is not a path starting with / of at "
                    "most %3 bytes with no control characters",
                    None,
                    MAX_SOCKET_PATH_BYTES,
                ),
                name,
                quoted(path),
                MAX_SOCKET_PATH_BYTES,
            )
        )
    return path, None


def _kind_or_reason(value: object, name: str) -> tuple[LauncherKind | None, str | None]:
    """`kind` accepts only a `LauncherKind` **value** — never its name."""
    if value is None:
        return None, None
    if not isinstance(value, str):
        return None, Message(
            QT_TRANSLATE_NOOP("Core", "%1: kind %2 is not a string"),
            name,
            quoted(value),
        )
    try:
        return LauncherKind(value), None
    except ValueError:
        known = ", ".join(sorted(member.value for member in LauncherKind))
        return None, Message(
            QT_TRANSLATE_NOOP("Core", "%1: kind %2 is not one of %3"),
            name,
            quoted(value),
            known,
        )


def _argv_or_reason(value: object, name: str) -> tuple[tuple[str, ...], str | None]:
    """`argv` loads back as a **tuple**, not a list.

    JSON has only arrays, so a loader returning a `list` produces a record
    unequal to the one written while every value looks right — INV-3's failure
    mode exactly. The tuple form also matches `scanner.DetectedProject.argv`, so
    LWSM-1131's merge compares like with like.
    """
    if value is None:
        return (), None
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        return (), Message(
            QT_TRANSLATE_NOOP("Core", "%1: argv %2 is not a list of strings"),
            name,
            quoted(value),
        )
    if not all(is_writable_text(item) for item in value):
        return (), Message(
            QT_TRANSLATE_NOOP("Core", "%1: argv %2 holds an unpaired surrogate"),
            name,
            quoted(value),
        )
    return tuple(value), None


def _actions_or_reason(value: object, name: str) -> tuple[tuple[str, ...], str | None]:
    """`actions` is persisted **opaquely**, one canonical-JSON string per element.

    Its per-action schema and validation are `actions.parse`'s (LWSM-1029),
    which keeps an element it cannot use rather than dropping it, so this
    loader checks only that the value is a list.

    Canonical strings rather than the decoded objects for three reasons. A
    `tuple[dict, ...]` makes `ProjectRecord` **unhashable**: the dataclass is
    `frozen=True`, so its generated `__hash__` raises `TypeError` the moment
    anything hashes a record with actions. A `list` fails INV-3's `==` round-trip
    for the same reason `argv` does. And leaving the type unstated makes an
    implementer pick one of those two. The stated cost is that key order inside
    an action is normalised, though its value is not.
    """
    if value is None:
        return (), None
    if not isinstance(value, list):
        return (), Message(
            QT_TRANSLATE_NOOP("Core", "%1: actions %2 is not a list"),
            name,
            quoted(value),
        )
    try:
        return tuple(canonical_json(element) for element in value), None
    except (TypeError, ValueError, RecursionError):
        # `RecursionError` is not a `ValueError` and has to be named, which is
        # the guard `configfile.load_json_object` carries around its `json.loads` and
        # this call site did not (LWSM-1217, and LWSM-1164 before it).
        #
        # MEASURED, and the filed reasoning does not hold: there is no depth
        # at which the document clears `json.loads` and this `json.dumps` then
        # fails. At 9,800 levels both succeed; at 10,000 the LOAD raises first
        # and is already converted. That is structural rather than lucky — the
        # actions element is a sub-tree of the document the load just
        # accepted, so it is strictly shallower.
        #
        # Kept anyway, because what makes it right is not a reachable input:
        # two call sites doing the same thing should not disagree about which
        # exceptions that thing raises, and the margin above is a property of
        # CPython's C scanner rather than anything this file guarantees.
        return (), Message(
            QT_TRANSLATE_NOOP("Core", "%1: actions %2 could not be re-serialised"),
            name,
            quoted(value),
        )


# The three keys of one stored port finding.
_FINDING_KEYS = frozenset({"port", "rule", "source"})


def _finding_or_reason(value: object) -> tuple[PortFinding | None, str | None]:
    """One `{port, rule, source}` object (LWSM-1385 § 4.3), or why not.

    The reason is the tail of a sentence; the caller names the field. `source`
    is checked for length and encoding only — the row sanitises it again at
    render time, because this file is hand-editable.
    """
    if not isinstance(value, dict) or set(value) != _FINDING_KEYS:
        return None, Message(
            #: Goes after a project and one of its fields, as in "blog: port_from is
            #: not an object holding exactly port, rule and source".
            QT_TRANSLATE_NOOP(
                "Core", "is not an object holding exactly port, rule and source"
            )
        )
    port = value["port"]
    low, high = DECLARED_PORT_RANGE
    if not _is_int(port) or not low <= port <= high:
        return None, Message(
            #: Goes after a project and one of its fields, as in "blog: port_from
            #: port 0 is not an integer 1-65535".
            QT_TRANSLATE_NOOP("Core", "port %1 is not an integer %2-%3"),
            quoted(port),
            low,
            high,
        )
    rule = value["rule"]
    # Lower-case only, so the file has one spelling per rule.
    member = PortRule.__members__.get(rule.upper()) if isinstance(rule, str) else None
    if member is None or rule != member.name.lower():
        return None, Message(
            #: Goes after a project and one of its fields, as in "blog: port_from
            #: rule 'x' is not a known rule".
            QT_TRANSLATE_NOOP("Core", "rule %1 is not a known rule"),
            quoted(rule),
        )
    source = value["source"]
    if (
        not isinstance(source, str)
        or not 0 < len(source) <= MAX_DISPLAY_NAME_CHARS
        or not is_writable_text(source)
    ):
        return None, (
            Message(
                #: Goes after a project and one of its fields, as in "blog: port_from
                #: source '' is not text of 1-120 characters".
                counted(
                    "Core",
                    "source %1 is not text of 1-%2 characters",
                    None,
                    MAX_DISPLAY_NAME_CHARS,
                ),
                quoted(source),
                MAX_DISPLAY_NAME_CHARS,
            )
        )
    return PortFinding(port=port, rule=member, source=source), None


def _provenance_or_reason(
    raw_from: object, raw_conflicts: object, port: int | None, name: str
) -> tuple[PortFinding | None, tuple[PortFinding, ...], str, str | None]:
    """`port_from` and `port_conflicts`, judged together (LWSM-1385 § 4.3).

    Together because the second only means something beside the first. Returns
    the field a refusal belongs to, and at most ONE reason: a refused
    `port_from` takes `port_conflicts` with it under its own reason (INV-3).
    """
    port_from: PortFinding | None = None
    if raw_from is not None:
        port_from, why = _finding_or_reason(raw_from)
        if port_from is not None and port_from.port != port:
            # An older build changed `port` and carried this through `unknown`
            # untouched, or a hand edit did (INV-2).
            port_from, why = (
                None,
                Message(
                    #: Goes after a project and one of its fields, as in "blog:
                    #: port_from names port 8000, not the stored port".
                    QT_TRANSLATE_NOOP("Core", "names port %1, not the stored port"),
                    port_from.port,
                ),
            )
        if why:
            return (
                None,
                (),
                "port_from",
                Message(
                    #: %1 is a project's name, and %2 a sentence without its start, such
                    #: as "names port 8000, not the stored port". port_from is the
                    #: name of a field in a file: leave it as it is.
                    QT_TRANSLATE_NOOP("Core", "%1: port_from %2"),
                    name,
                    why,
                ),
            )
    if raw_conflicts is None or raw_conflicts == []:
        return port_from, (), "port_conflicts", None
    if not isinstance(raw_conflicts, list):
        return (
            port_from,
            (),
            "port_conflicts",
            Message(
                QT_TRANSLATE_NOOP("Core", "%1: port_conflicts is not an array"), name
            ),
        )
    if len(raw_conflicts) > MAX_PORT_CONFLICTS:
        return (
            port_from,
            (),
            "port_conflicts",
            Message(
                counted(
                    "Core",
                    "%1: port_conflicts holds more than %2 entries",
                    None,
                    MAX_PORT_CONFLICTS,
                ),
                name,
                MAX_PORT_CONFLICTS,
            ),
        )
    if port_from is None:
        return (
            None,
            (),
            "port_conflicts",
            Message(
                QT_TRANSLATE_NOOP(
                    "Core", "%1: port_conflicts is set without port_from"
                ),
                name,
            ),
        )
    conflicts: list[PortFinding] = []
    for element in raw_conflicts:
        finding, why = _finding_or_reason(element)
        if finding is None:
            return (
                port_from,
                (),
                "port_conflicts",
                Message(
                    #: %1 is a project's name, and %2 a sentence without its start, such
                    #: as "rule 'x' is not a known rule". port_conflicts is the name
                    #: of a field in a file: leave it as it is.
                    QT_TRANSLATE_NOOP("Core", "%1: port_conflicts entry %2"),
                    name,
                    why,
                ),
            )
        if finding.port == port_from.port:
            return (
                port_from,
                (),
                "port_conflicts",
                Message(
                    QT_TRANSLATE_NOOP(
                        "Core", "%1: port_conflicts repeats the stored port"
                    ),
                    name,
                ),
            )
        conflicts.append(finding)
    return port_from, tuple(conflicts), "port_conflicts", None


_BLANK_RECORD_PATH = Path("/")


# Every key this build writes. Anything else in a record is carried through
# untouched — see `ProjectRecord.unknown`. Derived from the writer rather than
# retyped, so a key added to `_serialised` cannot be treated as unknown by the
# loader in the same commit that starts emitting it.
def _known_keys() -> frozenset[str]:
    return frozenset(_serialised(ProjectRecord(path=_BLANK_RECORD_PATH, name="")))


def _unknown_or_reason(
    entry: dict[str, object], name: str
) -> tuple[tuple[tuple[str, str], ...], str | None]:
    """The record's unrecognised keys, as sorted (key, canonical JSON) pairs.

    A build that drops what it does not recognise DELETES data a newer build
    wrote, silently, on the first save — `browser` was added inside schema v1
    with no bump, correctly per INV-5, so an older build round-tripping the
    file erased every per-project browser choice (LWSM-1218).

    Anything that will not re-serialise loses only itself, like every other
    field here: the row survives and the key is reported. Nothing is
    interpreted — the point is to hand it back unchanged.
    """
    # Once per record, not once per key: each call serialises a blank record.
    known = _known_keys()
    kept, lost = encode_each(entry, sorted(key for key in entry if key not in known))
    if not lost:
        return kept, None
    return kept, (
        Message(
            QT_TRANSLATE_NOOP("Core", "%1: unrecognised keys could not be kept (%2)"),
            name,
            quoted(", ".join(lost)),
        )
    )


def _added_or_reason(value: object, name: str) -> tuple[str | None, str | None]:
    """`added` must be an RFC 3339 **instant**, and the tz clause is the whole rule.

    `fromisoformat` is far broader than RFC 3339 and admits two spellings that
    denote no instant — `'2026-08-12'` and `'2026-08-12T14:03:11'` both parse
    with `tzinfo=None`. "Must carry a time" would not catch them, because a
    date-only value parses to midnight and has one. A value with no offset cannot
    be ordered against one that has an offset, and LWSM-1131's INV-7 tie-breaks
    on exactly that ordering.

    The value is kept **verbatim**, not reformatted: this app stamps new values
    as `Z` with second precision, but a hand-edited `+01:00` already in the file
    is written back as it was. "Never rewritten once set" and "written with a Z
    suffix" cannot both hold for a stamp the reader accepts in any spelling.
    """
    # `fromisoformat` takes any character between the date and the time, one the
    # writer cannot encode included.
    text, reason = _string_or_reason(value, "added", name)
    if text is None:
        return None, reason
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None, Message(
            QT_TRANSLATE_NOOP("Core", "%1: added %2 is not an RFC 3339 instant"),
            name,
            quoted(value),
        )
    if parsed.tzinfo is None:
        return (
            None,
            Message(
                QT_TRANSLATE_NOOP(
                    "Core",
                    "%1: added %2 has no time-zone offset, so it denotes no instant",
                ),
                name,
                quoted(value),
            ),
        )
    return text, None


def _refusal_reason(path: Path, refused: JsonFileRefused) -> str:
    """The registry's wording for each way `load_json_object` refuses a file.

    The causes behind each stage were measured here first (LWSM-1357 moved the
    reading itself to `configfile.load_json_object`):

    - `unreadable` is any OSError but a missing file: a directory at that
      path, a permission denial, a FIFO or an oversized file must all arrive as
      RegistryError, the only exception `build_window` tolerates.
      `exc.strerror` rather than `exc` keeps the reason readable.
    - `unparseable` is a `NaN`/`Infinity` (known-issue-056), a 5000-digit
      `port` past CPython's 4300-digit integer-parse cap, or nesting deep
      enough to raise RecursionError. Before they were caught, each escaped as
      itself and the app died with a traceback and no window. RecursionError
      is RecursionError -> RuntimeError -> Exception, not BaseException: a
      reader who believed otherwise would widen ports.py's `except Exception`
      and start swallowing KeyboardInterrupt (LWSM-1108).
    """
    where = quoted(str(path))
    cause = refused.cause
    if refused.stage == "unreadable" and isinstance(cause, OSError):
        return Message(
            QT_TRANSLATE_NOOP("Core", "%1: cannot be read (%2)"),
            where,
            cause.strerror or cause,
        )
    if refused.stage == "not_utf8":
        return Message(
            QT_TRANSLATE_NOOP("Core", "%1: not valid UTF-8 (%2)"), where, cause
        )
    if refused.stage == "not_json":
        return Message(
            QT_TRANSLATE_NOOP("Core", "%1: not valid JSON (%2)"), where, cause
        )
    if refused.stage == "not_object" or cause is None:
        # json.loads happily returns a list or a string; nothing raises for these.
        return Message(
            QT_TRANSLATE_NOOP("Core", "%1: top level is %2, not an object"),
            where,
            refused.found,
        )
    return Message(
        QT_TRANSLATE_NOOP("Core", "%1: cannot be parsed (%2: %3)"),
        where,
        type(cause).__name__,
        why(cause),
    )


def load_projects(path: Path) -> LoadResult:
    """Return the records, every rejection reason, and the ROW-refusal count.

    Raises RegistryError only when the file itself is unusable — the four
    shapes in the spec's § 4.1. A single bad record never blanks the list.
    An absent file raises `RegistryMissing`, which is the one subclass the
    write gate treats as writable (LWSM-1007 § 4.3).
    """
    try:
        loaded = load_json_object(path)
    except FileNotFoundError as exc:
        # Not "unreadable": that would leave a clean machine permanently unable
        # to persist anything — the write gate would refuse to create the very
        # file whose absence it is reading.
        raise RegistryMissing(
            Message(
                QT_TRANSLATE_NOOP("Core", "%1: does not exist yet"), quoted(str(path))
            )
        ) from exc
    except JsonFileRefused as exc:
        raise RegistryError(_refusal_reason(path, exc)) from exc
    data = loaded.data

    version = data.get("schema_version")
    if not _is_int(version) or version != SCHEMA_VERSION:
        newer = _is_int(version) and version > SCHEMA_VERSION
        # quoted, not {version!r}, for the reason `_port_or_reason` records —
        # and this was the last call site still carrying the defect after
        # LWSM-1078 fixed name/path and LWSM-1102 fixed the port fields. It is
        # the worst of the three: this string is raised, so it reaches both the
        # log and the message banner with no per-reason bound anywhere in its path
        # (LWSM-1114).
        if newer:
            raise RegistryNewer(
                Message(
                    QT_TRANSLATE_NOOP(
                        "Core",
                        "%1: schema_version %2 is not %3; it was written by a "
                        "newer version of this app, so it is left alone",
                    ),
                    quoted(str(path)),
                    quoted(version),
                    SCHEMA_VERSION,
                )
            )
        raise RegistryError(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core",
                    "%1: schema_version %2 is not %3; refusing to guess at "
                    "its contents",
                ),
                quoted(str(path)),
                quoted(version),
                SCHEMA_VERSION,
            )
        )

    projects = data.get("projects")
    if not isinstance(projects, list):
        raise RegistryError(
            Message(
                QT_TRANSLATE_NOOP("Core", "%1: 'projects' is %2, not a list"),
                quoted(str(path)),
                type(projects).__name__,
            )
        )

    records: list[ProjectRecord] = []
    bounded = BoundedReasons(
        MAX_REASONS,
        counted("Core", "and %1 more problem(s) in this file, not shown", None, 0),
    )
    reasons = bounded.reasons
    top_level_unknown, top_level_lost = encode_each(
        data, sorted(key for key in data if key not in ("schema_version", "projects"))
    )
    if top_level_lost:
        reasons.append(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core", "unrecognised top-level keys could not be kept (%1)"
                ),
                quoted(", ".join(top_level_lost)),
            )
        )
    rows_refused = 0
    refused_values: set[tuple[Path, str]] = set()
    seen: set[Path] = set()

    note = bounded.note

    def note_field(field: str, reason: str) -> None:
        """A field refusal: the row survives, and the FIELD is named.

        Named rather than inferred from the reason text, so a reworded message
        cannot quietly stop a gate firing (LWSM-1215). Only `USER_FIELDS` are
        recorded — a detected field is re-derived by the next scan, so nothing
        downstream needs to know it was dropped.
        """
        note(reason)
        if field in USER_FIELDS:
            refused_values.add((project_path, field))

    def refuse_row(reason: str) -> None:
        """A reason that also DROPS the object.

        Counted separately from `reasons` because that count, and not the reason
        list, is what the write gate reads (INV-6). The count is incremented even
        once `MAX_REASONS` reasons are held and `note` starts suppressing — a
        refusal the user is not shown is still a refusal the writer must not
        write over.
        """
        nonlocal rows_refused
        rows_refused += 1
        note(reason)

    if len(projects) > MAX_RECORDS:
        # Refused rows, not a silent truncation: the count feeds the write gate,
        # so a file holding more than this is never written over and loses
        # nothing (known-issue-002, LWSM-1322).
        over = len(projects) - MAX_RECORDS
        rows_refused += over
        note(
            Message(
                counted(
                    "Core",
                    "%1 project(s) past the first %2 were not loaded",
                    None,
                    over,
                ),
                over,
                MAX_RECORDS,
            )
        )
        projects = projects[:MAX_RECORDS]

    # Last-wins is what `json` does and what the user sees in their editor is
    # both values, so the loss is said out loud (known-issue-056, LWSM-1322).
    if "projects" in loaded.top_level_duplicates:
        # Whole rows, not one value: refused like any other, so no save writes
        # over the only file that holds them. Deeper in the file the name means
        # nothing, and a repeat there is one value.
        refuse_row(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core",
                    '"projects" is in the file twice; only the last list was read',
                )
            )
        )
    for key in loaded.duplicate_keys:
        note(
            Message(
                QT_TRANSLATE_NOOP("Core", "duplicate key %1; the last value was used"),
                quoted(key),
            )
        )

    for index, entry in enumerate(projects):
        if not isinstance(entry, dict):
            refuse_row(
                Message(
                    QT_TRANSLATE_NOOP("Core", "projects[%1]: not an object, skipped"),
                    index,
                )
            )
            continue

        raw_name = entry.get("name")
        if not isinstance(raw_name, str) or not raw_name:
            refuse_row(
                Message(
                    QT_TRANSLATE_NOOP(
                        "Core", "projects[%1]: 'name' must be a non-empty string"
                    ),
                    index,
                )
            )
            continue
        if not is_writable_text(raw_name):
            # Refused here, by name, rather than by every later save failing
            # to encode it (review-code 2026-10-01 L5-M1).
            refuse_row(
                Message(
                    QT_TRANSLATE_NOOP(
                        "Core", "projects[%1]: 'name' holds an unpaired surrogate"
                    ),
                    index,
                )
            )
            continue

        name = quoted(raw_name)

        raw_path = entry.get("path")
        if not isinstance(raw_path, str) or not raw_path:
            refuse_row(
                Message(
                    QT_TRANSLATE_NOOP("Core", "%1: 'path' must be a non-empty string"),
                    name,
                )
            )
            continue
        if not is_writable_text(raw_path):
            refuse_row(
                Message(
                    QT_TRANSLATE_NOOP(
                        "Core", "%1: path %2 holds an unpaired surrogate"
                    ),
                    name,
                    quoted(raw_path),
                )
            )
            continue
        if "\x00" in raw_path:
            # It passes is_absolute() and would load, but every later os call on
            # it raises ValueError — and P03 passes this path as a spawn cwd.
            refuse_row(
                Message(
                    QT_TRANSLATE_NOOP("Core", "%1: path %2 contains a NUL byte"),
                    name,
                    quoted(raw_path),
                )
            )
            continue

        project_path = Path(raw_path)
        if not project_path.is_absolute():
            refuse_row(
                Message(
                    QT_TRANSLATE_NOOP("Core", "%1: path %2 is not absolute"),
                    name,
                    quoted(raw_path),
                )
            )
            continue
        if project_path.parts[:1] == ("//",):
            # POSIX gives EXACTLY two leading slashes an implementation-defined
            # meaning, and PurePosixPath keeps them as a distinct root, while
            # realpath resolves '//srv/a' and '/srv/a' to the same directory —
            # so both loaded, two records under one identity. Three or more
            # slashes collapse; two do not. Refused rather than normalised, for
            # the same reason as '..' below.
            refuse_row(
                Message(
                    QT_TRANSLATE_NOOP("Core", "%1: path %2 must not begin with '//'"),
                    name,
                    quoted(raw_path),
                )
            )
            continue
        if ".." in project_path.parts:
            # PurePath keeps '..', so /srv/a and /srv/c/../a are unequal and both
            # would load — two records with one identity, which § 6 calls a
            # malformed file. Refused rather than normalised: collapsing '..'
            # lexically is wrong when a component is a symlink, and this path
            # becomes a spawn cwd in P03.
            refuse_row(
                Message(
                    QT_TRANSLATE_NOOP("Core", "%1: path %2 must not contain '..'"),
                    name,
                    quoted(raw_path),
                )
            )
            continue
        if project_path in seen:
            # ADR-0005 makes the absolute path the identity, so two records
            # sharing one is a malformed file, not a merge question.
            refuse_row(
                Message(
                    QT_TRANSLATE_NOOP("Core", "%1: path %2 is already registered"),
                    name,
                    quoted(raw_path),
                )
            )
            continue
        seen.add(project_path)

        # A bad port loses the field, not the row: the project still exists and
        # the user still needs to see it.
        port, reason = _port_or_reason(
            entry.get("port"), "port", *DECLARED_PORT_RANGE, name
        )
        if reason:
            note_field("port", reason)
        override, reason = _port_or_reason(
            entry.get("port_override"), "port_override", *OVERRIDE_PORT_RANGE, name
        )
        if reason:
            note_field("port_override", reason)
        port_from, port_conflicts, provenance_field, reason = _provenance_or_reason(
            entry.get("port_from"), entry.get("port_conflicts"), port, name
        )
        if reason:
            note_field(provenance_field, reason)
        confirmed, reason = _port_or_reason(
            entry.get("confirmed_port"), "confirmed_port", *DECLARED_PORT_RANGE, name
        )
        if reason:
            note_field("confirmed_port", reason)
        usual_start, reason = _port_or_reason(
            entry.get("usual_start_seconds"),
            "usual_start_seconds",
            *USUAL_START_RANGE,
            name,
        )
        if reason:
            note_field("usual_start_seconds", reason)

        # The remaining keys, each defaulting when absent and each losing
        # only itself when present at the wrong type. Collected through one list
        # so no field can be parsed and then forgotten on the way to the record —
        # the shape an earlier draft of § 4.2 missed `kind` through.
        # Each pair is TAGGED with its own field name, so a refusal can be
        # attributed without reading the reason text (LWSM-1215).
        fields_and_reasons = [
            ("kind", _kind_or_reason(entry.get("kind"), name)),
            ("argv", _argv_or_reason(entry.get("argv"), name)),
            ("unit", _string_or_reason(entry.get("unit"), "unit", name)),
            ("hidden", _bool_or_reason(entry.get("hidden"), "hidden", name)),
            (
                "launcher_override",
                _string_or_reason(
                    entry.get("launcher_override"), "launcher_override", name
                ),
            ),
            ("notes", _text_or_reason(entry.get("notes"), "notes", name)),
            (
                "start_at_login",
                _bool_or_reason(entry.get("start_at_login"), "start_at_login", name),
            ),
            ("actions", _actions_or_reason(entry.get("actions"), name)),
            ("added", _added_or_reason(entry.get("added"), name)),
            ("browser", _string_or_reason(entry.get("browser"), "browser", name)),
            (
                "health_check",
                _bool_or_reason(entry.get("health_check"), "health_check", name),
            ),
            ("health_path", _health_path_or_reason(entry.get("health_path"), name)),
            ("socket_path", _socket_path_or_reason(entry.get("socket_path"), name)),
        ]
        for field_name, (_value, reason) in fields_and_reasons:
            if reason:
                note_field(field_name, reason)
        (
            kind,
            argv,
            unit,
            hidden,
            launcher_override,
            notes,
            start_at_login,
            actions,
            added,
            browser,
            health_check,
            health_path,
            socket_path,
        ) = (value for _field, (value, _reason) in fields_and_reasons)

        # Everything this build has no name for. Serialised to canonical text
        # here for the same reason `actions` is, and sorted so a rewrite is
        # byte-stable (LWSM-1218).
        unknown, unknown_reason = _unknown_or_reason(entry, name)
        if unknown_reason:
            note_field("unknown", unknown_reason)

        records.append(
            ProjectRecord(
                path=project_path,
                name=raw_name,
                port=port,
                port_override=override,
                kind=kind,
                argv=argv,
                unit=unit,
                hidden=hidden,
                launcher_override=launcher_override,
                notes=notes,
                start_at_login=start_at_login,
                actions=actions,
                added=added,
                browser=browser,
                health_check=health_check,
                health_path=health_path,
                socket_path=socket_path,
                port_from=port_from,
                port_conflicts=port_conflicts,
                confirmed_port=confirmed,
                usual_start_seconds=usual_start,
                unknown=unknown,
            )
        )

    # The tail is always said once anything was dropped: nothing downstream
    # could otherwise tell a file with 100 problems from one with 524,271.
    bounded.close()

    return LoadResult(
        records=records,
        reasons=reasons,
        rows_refused=rows_refused,
        user_fields_refused=frozenset(field for _path, field in refused_values),
        refused_values=frozenset(refused_values),
        path=path,
        unknown=top_level_unknown,
        raw=loaded.raw,
        on_disk=_digest(loaded.raw),
    )


# --------------------------------------------------------------------------
# § 4.3 — writing the file
# --------------------------------------------------------------------------


def _finding_payload(finding: PortFinding | None) -> dict[str, object] | None:
    """The file's form of a finding: the rule by lower-cased NAME (§ 4.3)."""
    if finding is None:
        return None
    return {
        "port": finding.port,
        "rule": finding.rule.name.lower(),
        "source": finding.source,
    }


def _serialised(record: ProjectRecord) -> dict[str, object]:
    """One record as the file's object.

    `path` is written as the loader's `Path`, not the user's raw text — nothing
    here resolves a path or follows a symlink, but `Path` normalises on
    construction, so a hand-written `/srv/a/` comes back as `/srv/a`. Stated
    rather than promised against; carrying the raw string would put a second
    field in `ProjectRecord` that no consumer reads.
    """
    payload: dict[str, object] = {
        "path": str(record.path),
        "name": record.name,
        "port": record.port,
        "port_from": _finding_payload(record.port_from),
        "port_conflicts": [_finding_payload(c) for c in record.port_conflicts],
        "confirmed_port": record.confirmed_port,
        "usual_start_seconds": record.usual_start_seconds,
        "port_override": record.port_override,
        "kind": None if record.kind is None else record.kind.value,
        "argv": list(record.argv),
        "unit": record.unit,
        "hidden": record.hidden,
        "launcher_override": record.launcher_override,
        "notes": record.notes,
        "start_at_login": record.start_at_login,
        # Back to objects: the record holds each action as canonical JSON text,
        # and writing the strings would nest a document inside a string field.
        "actions": [json.loads(action) for action in record.actions],
        "added": record.added,
        "browser": record.browser,
        "health_check": record.health_check,
        "health_path": record.health_path,
        "socket_path": record.socket_path,
    }
    # Written back exactly as they arrived, and never over a key this writer
    # owns (LWSM-1218). The loader cannot produce a collision — it collects
    # only keys absent from this payload — so the guard is for a record built
    # any other way: without it, one carrying `name` would rewrite the file
    # with that value instead of its own.
    #
    # Stated as a condition rather than left to insertion order. Ordering
    # decides this silently and in the opposite direction to the intuition:
    # writing them last makes them WIN.
    for key, encoded in record.unknown:
        if key not in payload:
            payload[key] = json.loads(encoded)
    return payload


def _saveable(record: ProjectRecord) -> bool:
    """Whether `_encoded` could write this record: the writer's own test,
    one record at a time, so no field is left out of the check."""
    try:
        json.dumps(_serialised(record), ensure_ascii=False, allow_nan=False).encode(
            "utf-8"
        )
    except (TypeError, ValueError, UnicodeEncodeError):
        return False
    return True


def _encoded(
    path: Path,
    records: Sequence[ProjectRecord],
    unknown: tuple[tuple[str, str], ...] = (),
) -> bytes:
    """The file's bytes, or `RegistryError` naming why they could not be made.

    Extracted from `save_projects` by LWSM-1148, which writes the same format
    to a second, user-chosen path. Serialising and bounding are the half both
    writers share; the gate above them is not, because what a write would
    destroy differs between the registry and a profile.

    `path` is a parameter only so the refusals can name the file. Nothing here
    touches it.
    """
    try:
        # Inside the handler (LWSM-1272): `_serialised` decodes each record's
        # stored JSON text, and a record built any way but the loader can hold
        # text that does not decode — a bare `ValueError` here escaped the
        # `RegistryError` contract.
        if len(records) > MAX_RECORDS:
            # The reader refuses rows past this, so a file written with more
            # would load read-only next time — the "written and then found
            # unreadable" case the byte bound below exists for (L5-L1).
            raise ValueError(
                Message(
                    counted(
                        "Core", "%1 records, over the %2 limit", None, len(records)
                    ),
                    len(records),
                    MAX_RECORDS,
                )
            )
        payload: dict[str, object] = {
            "schema_version": SCHEMA_VERSION,
            "projects": [_serialised(record) for record in records],
        }
        # Never over a key this writer owns, as `_serialised` guards for a
        # record's (LWSM-1218): the loader cannot collide, a hand-built load
        # can (review-code 2026-10-08 L03-L3).
        for key, encoded in unknown:
            if key not in payload:
                payload[key] = json.loads(encoded)
        # ensure_ascii=False so a non-Latin project name stays readable in the
        # file the user is invited to hand-edit; the bound below is on the
        # encoded bytes, which is what the reader's cap measures.
        # allow_nan=False: `NaN` is not JSON, and another tool reading the file
        # would refuse it (known-issue-056, LWSM-1322).
        text = json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
        data = text.encode("utf-8")
        if len(data) > MAX_FILE_BYTES:
            # As `settings.save`: indenting can grow a file that loaded many
            # times over, and then every save was refused. Compact, it fits.
            text = json.dumps(
                payload, separators=(",", ":"), ensure_ascii=False, allow_nan=False
            )
            data = (text + "\n").encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise RegistryError(
            Message(
                QT_TRANSLATE_NOOP("Core", "%1: cannot be serialised (%2: %3)"),
                quoted(str(path)),
                type(exc).__name__,
                quoted_error(exc),
            )
        ) from exc

    if len(data) > MAX_FILE_BYTES:
        # Refused before anything is written, rather than written and then found
        # unreadable on the next start by the reader's own cap.
        raise RegistryError(
            Message(
                counted(
                    "Core",
                    "%1: would be %2 bytes, over the %3 limit; not written",
                    None,
                    len(data),
                ),
                quoted(str(path)),
                len(data),
                MAX_FILE_BYTES,
            )
        )
    return data


def _refuse_unwritable_load(path: Path, load: LoadResult | RegistryError) -> None:
    """The read-only gate, and it lives HERE rather than in a caller.

    This item builds no caller, so a gate in the caller would be a gate nothing
    implements — and LWSM-1131 § 4.4 says the merge "calls a writer that enforces
    it" rather than re-implementing the check.

    Two states may write: `RegistryMissing` (first run, so a fresh file is
    created), and a `LoadResult` of this file with no ROW refusal (including one
    that dropped fields). Three are refused: a `LoadResult` read from a
    different file, a `LoadResult` that refused a row, and any other
    `RegistryError`.

    The last is the one a `reasons`-only gate misses entirely: a raised
    `RegistryError` produces **no reasons at all**, so such a gate would write a
    fresh file over a hand-edited registry that had only a JSON typo or a stale
    `schema_version` — destroying a fully recoverable file through the very
    check written to prevent destruction.
    """
    if isinstance(load, RegistryMissing):
        return
    if isinstance(load, RegistryError):
        raise RegistryError(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core",
                    "%1: not writing over a registry that could not be loaded (%2)",
                ),
                quoted(str(path)),
                quoted_error(load),
            )
        )
    if (
        load.path is not None
        and _resolve_or_lexical(load.path)[0] != (_resolve_or_lexical(path)[0])
    ):
        raise RegistryError(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core",
                    "%1: not writing; the load that would license it was read from %2",
                ),
                quoted(str(path)),
                quoted(str(load.path)),
            )
        )
    if load.rows_refused:
        raise RegistryError(
            Message(
                counted(
                    "Core",
                    "%1: not writing; %2 row(s) were refused at load and "
                    "would be deleted by a write",
                    None,
                    load.rows_refused,
                ),
                quoted(str(path)),
                load.rows_refused,
            )
        )


def save_projects(
    path: Path,
    records: Sequence[ProjectRecord],
    *,
    load: LoadResult | RegistryError,
) -> Path | None:
    """Write atomically, or raise `RegistryError` naming why it refused.

    `load` is the load these records came from, and it is a parameter rather
    than something recomputed here: whether the session may write is a fact
    about that load, and re-reading the file would answer about a different one.

    Returns where a hand edit was kept, or None. A file whose bytes are no
    longer the ones `load` read or last wrote was changed outside the app, so
    it is copied aside before the write replaces it (LWSM-1434).

    The order is the one that survives a failure at any step. Records are
    written **in the order given** and nothing may sort them — LWSM-1131 depends
    on file order twice over, and each write becomes the next load's file order,
    so a writer that sorted by name would silently flip both on every run.
    """
    _refuse_unwritable_load(path, load)
    # The gate above guarantees `load` is a `LoadResult` or a first run.
    data = _encoded(path, records, load.unknown if isinstance(load, LoadResult) else ())
    if isinstance(load, LoadResult) and load.raw:
        _back_up(path, load.raw)
    # Before the copy: a target the write will refuse (a symlink, a FIFO) would
    # otherwise leave a copy behind on every attempt (LWSM-1525).
    try:
        refuse_existing_target(path)
    except ConfigFileError as exc:
        raise RegistryError(why(exc)) from exc
    # A first run read no file, so absent is its fingerprint and a file that
    # is there now was written by hand (LWSM-1495). A load built with no
    # digest at all has nothing to compare against.
    if isinstance(load, RegistryMissing):
        set_aside = _set_aside_if_edited(path, None)
    elif isinstance(load, LoadResult) and load.on_disk is not None:
        set_aside = _set_aside_if_edited(path, load.on_disk)
    else:
        set_aside = None

    try:
        # The directory, the hostile-target refusal and the durable write, in
        # the order that survives a failure at any step — `configfile.py` owns
        # it now because `settings.json` needs the same sequence and a second
        # copy of it would be a second set of the four defects it records.
        write_atomically(path, data, prefix=".projects-")
    except ConfigFileNotDurable as exc:
        # Written, and the caller must be able to say so (known-issue-047).
        # The exception replaces the return value, so it carries the set-aside
        # file in its text: otherwise the one save that moved a hand edit
        # would be the one that did not say where.
        raise RegistryNotDurable(
            _with_set_aside(why(exc), set_aside), set_aside
        ) from exc
    except ConfigFileError as exc:
        # Converted rather than propagated: this function's contract, § 6 and
        # four tests all promise `RegistryError`, and `ConfigFileError` is its
        # base, so an `except RegistryError` would not catch it.
        # The copy was made before the write failed, so the refusal says where
        # it is (LWSM-1525), as the not-durable branch does.
        raise RegistryError(_with_set_aside(why(exc), set_aside)) from exc
    return set_aside


def _with_set_aside(said: str, set_aside: Path | None) -> str:
    """`said`, and where the hand edit was kept when one was."""
    return said if set_aside is None else joined([said, set_aside_notice(set_aside)])


def set_aside_notice(set_aside: Path) -> str:
    """What a save that moved a hand edit tells the user (LWSM-1434)."""
    return Message(
        QT_TRANSLATE_NOOP(
            "Core",
            "the list was changed outside the app since it was read; "
            "that version is kept as %1",
        ),
        quoted(str(set_aside)),
    )


def _unused_name(path: Path, label: str) -> Path:
    """`<path>.<label>-<time>` beside `path`, numbered where that name is
    taken, so an earlier file is never overwritten. May raise OSError: on
    Python 3.13 `exists()` raises where a name cannot be checked."""
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    candidate = path.with_name(f"{path.name}.{label}-{stamp}")
    count = 1
    while candidate.exists():
        count += 1
        candidate = path.with_name(f"{path.name}.{label}-{stamp}-{count}")
    return candidate


def _copy_private(source: Path, target: Path) -> None:
    """Copy `source` to a NEW `target` created with mode 0600 (LWSM-1599)."""
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        # The descriptor first, or a source that cannot be opened would leak it.
        with os.fdopen(fd, "wb") as dst, source.open("rb") as src:
            shutil.copyfileobj(src, dst)
            # On the disk before the original is replaced: it is the only copy.
            dst.flush()
            os.fsync(dst.fileno())
    except BaseException:
        target.unlink(missing_ok=True)
        raise


def _set_aside_if_edited(path: Path, expected: str | None) -> Path | None:
    """Copy `path` aside when its bytes are not the `expected` digest.

    `expected` None means the file was absent at load, so any file now is an
    edit (LWSM-1495).

    A copy, not a rename: renamed away, a failed write after it would leave
    no file at `path`, and the next launch would read that as a first run
    (the restore's L02-M1). A missing file is a deletion, and the write puts
    the list back with nothing to keep. A file that cannot be read stops the
    save, since whether it holds an edit cannot be known.
    """
    try:
        current = read_bounded(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise RegistryError(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core",
                    "%1: not writing; could not check whether it was changed "
                    "outside the app (%2)",
                ),
                quoted(str(path)),
                quoted_error(exc),
            )
        ) from exc
    if expected is not None and _digest(current) == expected:
        return None
    # A retry of a save that failed after the copy finds the same bytes
    # already kept; a second copy per retry would only fill the disk
    # (LWSM-1560). That copy is the newest, so only it is read, and only at
    # the same size: the copies are kept for good, and reading them all made
    # every such save slower (LWSM-1617). Newest by time, not by name, where
    # "-10" sorts before "-2".
    try:
        copies = [
            (entry.stat(), entry)
            for entry in path.parent.glob(f"{path.name}.edited-*")
            if entry.is_file()
        ]
        if copies:
            info, newest = max(copies, key=lambda pair: pair[0].st_mtime_ns)
            if info.st_size == len(current) and read_bounded(newest) == current:
                log.warning("%s: %s", quoted(str(path)), set_aside_notice(newest))
                return newest
    except OSError:
        pass  # unreadable neighbours: fall through to a fresh copy
    try:
        aside = _unused_name(path, "edited")
        try:
            write_atomically(aside, current, prefix=".projects-edited-")
        except ConfigFileNotDurable as exc:
            # Written, so the save goes on, and said, as `_back_up` does.
            log.warning("the set-aside hand edit may not be durable: %s", exc)
    except (ConfigFileError, OSError) as exc:
        raise RegistryError(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core",
                    "%1: not writing; it was changed outside the app and "
                    "that version could not be kept (%2)",
                ),
                quoted(str(path)),
                quoted_error(exc),
            )
        ) from exc
    log.warning("%s: %s", quoted(str(path)), set_aside_notice(aside))
    return aside


def load_after_save(
    path: Path,
    records: Sequence[ProjectRecord],
    load: LoadResult | RegistryError | None,
) -> LoadResult:
    """The load the NEXT save of `path` must be given, once `records` are on it.

    Built here rather than by the caller, because which fields carry over is a
    fact about this module's file. A window that built its own dropped
    `unknown`, so a key a newer build wrote at the top of the file survived the
    first save of a session and was erased by the second (review-code
    2026-11-04 L02-H1). `raw` is left empty on purpose: the backup is taken
    once per run, from the file as the app started with it (`_back_up`).
    `on_disk` is the digest of what that save wrote, re-encoded here from the
    same records and keys, so the next save can tell a hand edit (LWSM-1434).
    A refused user field stays refused until the user sets it again: the save
    wrote its null, which an export would carry to another machine.
    """
    unknown = load.unknown if isinstance(load, LoadResult) else ()
    refused = _still_refused(load, records)
    return LoadResult(
        records=list(records),
        reasons=[],
        rows_refused=0,
        user_fields_refused=frozenset(field for _path, field in refused),
        refused_values=refused,
        path=path,
        unknown=unknown,
        on_disk=_digest(_encoded(path, records, unknown)),
    )


def _still_refused(
    load: LoadResult | RegistryError | None, records: Sequence[ProjectRecord]
) -> frozenset[tuple[Path, str]]:
    """`load`'s refused values that `records` still hold as the empty default.

    Not `added`: the app stamps it, and gives the user no way to set it.
    """
    if not isinstance(load, LoadResult):
        return frozenset()
    now = {record.path: record for record in records}
    blank = ProjectRecord(path=_BLANK_RECORD_PATH, name="")
    return frozenset(
        (path, field)
        for path, field in load.refused_values
        if field != "added"
        and path in now
        and getattr(now[path], field) == getattr(blank, field)
    )


def backup_path(path: Path) -> Path:
    """`projects.json.bak` beside `path` (LWSM-1039)."""
    return path.with_name(path.name + ".bak")


def _back_up(path: Path, raw: bytes) -> None:
    """Keep the file as it was at startup, before the first save overwrites it.

    Once per run, not per write (user, 2026-10-02): `save_projects` calls this
    only for a load read from disk, and the window's load after a save is
    rebuilt in memory with no bytes. So the backup is the last list the user
    started the app with, which a bad merge or edit in this run cannot reach.

    A backup that cannot be written stops the save. It exists to protect the
    file the save is about to replace, so that file is not replaced without it.
    """
    try:
        write_atomically(backup_path(path), raw, prefix=".projects-bak-")
    except ConfigFileNotDurable as exc:
        # Written, so the save goes on; only its survival of a crash is in
        # doubt. Logged rather than passed over (review-code 2026-10-08 L03-L1).
        log.warning("the project list's backup may not be durable: %s", exc)
    except ConfigFileError as exc:
        raise RegistryError(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core", "%1: not writing; its backup could not be saved (%2)"
                ),
                quoted(str(path)),
                quoted_error(exc),
            )
        ) from exc


def backup_saved_at(path: Path) -> datetime | None:
    """When the backup beside `path` was written, or `None` if there is none."""
    try:
        return datetime.fromtimestamp(backup_path(path).stat().st_mtime, tz=UTC)
    except OSError:
        return None


def restore_backup(path: Path) -> LoadResult:
    """Set the damaged `path` aside and load its backup in its place.

    The damaged file is copied, never deleted (user, 2026-10-02), to
    `projects.json.damaged-<time>`, numbered where that name is taken so an
    earlier one is never overwritten. The backup's bytes are then written to
    `path` and loaded from there, so the result licenses saves to `path` like
    any other load. Raises `RegistryError` when any step fails, with the
    damaged file back where it was: set aside with nothing written in its
    place, the next launch read the missing file as a first run, its save
    wrote a fresh list, and the launch after that replaced the good backup
    with it (review-code 2026-11-04 L02-M1).
    """
    try:
        saved = read_bounded(backup_path(path))
    except OSError as exc:
        raise RegistryError(
            Message(
                QT_TRANSLATE_NOOP("Core", "%1: its backup could not be read (%2)"),
                quoted(str(path)),
                quoted_error(exc),
            )
        ) from exc
    not_durable = False
    set_aside: Path | None = None
    try:
        # Inside the handler: `exists()` raises on Python 3.13 where a name
        # cannot be checked, and this function promises `RegistryError`
        # (review-code 2026-10-08 L03-L2).
        # A symlinked or non-regular `path` is refused here, not renamed away:
        # `exists()` follows the link and the rename would then replace the
        # user's indirection with a regular file (LWSM-1525, LWSM-1007 INV-4).
        refuse_existing_target(path)
        aside = _unused_name(path, "damaged")
        if path.exists():
            # A copy, not a rename: renamed away, a process death before the
            # write below leaves no file at `path`, which the next launch reads
            # as a first run (LWSM-1560).
            # Created private (0600) like every file this module writes, so
            # an undo that renames it back keeps INV-4 (LWSM-1599).
            _copy_private(path, aside)
            set_aside = aside
        write_atomically(path, saved, prefix=".projects-")
    except ConfigFileNotDurable:
        # Written, so the restore goes on, and said (L03-L1).
        not_durable = True
    except (ConfigFileError, OSError) as exc:
        kept: list[str] = []
        if set_aside is not None:
            try:
                # `path` was never moved, so the copy is surplus; if the failed
                # write somehow lost `path`, the copy takes its place.
                if path.exists():
                    set_aside.unlink()
                else:
                    set_aside.rename(path)
            except OSError as back_exc:
                kept = [
                    Message(
                        QT_TRANSLATE_NOOP(
                            "Core", "the damaged file is kept as %1 (%2)"
                        ),
                        quoted(str(set_aside)),
                        quoted_error(back_exc),
                    )
                ]
        failed = Message(
            QT_TRANSLATE_NOOP("Core", "%1: the backup could not be restored (%2)"),
            quoted(str(path)),
            quoted_error(exc),
        )
        raise RegistryError(joined([failed, *kept])) from exc
    try:
        loaded = load_projects(path)
    except RegistryError as exc:
        kept = []
        # The backup read but does not load: undo, as for a failed write, so
        # the damaged file is where it was and the next launch offers the same
        # backup again (LWSM-1525). `os.replace` puts it over the copy just
        # written; a first-run `path` that held nothing is emptied again.
        try:
            if set_aside is not None:
                os.replace(set_aside, path)
            else:
                path.unlink()
        except OSError as back_exc:
            if set_aside is not None:
                kept = [
                    Message(
                        QT_TRANSLATE_NOOP(
                            "Core", "the damaged file is kept as %1 (%2)"
                        ),
                        quoted(str(set_aside)),
                        quoted_error(back_exc),
                    )
                ]
        failed = Message(
            QT_TRANSLATE_NOOP("Core", "%1: the backup could not be restored (%2)"),
            quoted(str(path)),
            quoted_error(exc),
        )
        raise RegistryError(joined([failed, *kept])) from exc
    if not_durable:
        loaded = replace(
            loaded,
            reasons=[
                Message(
                    QT_TRANSLATE_NOOP(
                        "Core",
                        "the restored list was written, but its safety on disk "
                        "could not be confirmed",
                    )
                ),
                *loaded.reasons,
            ],
        )
    return loaded


@dataclass(frozen=True)
class ProjectsFile:
    """Where the registry lives and how it is written, for every writer.

    Split out of `mergetask.RescanContext` (LWSM-1358): Rescan was one of
    five writers that saved through it, alongside hiding a project, choosing
    its browser, and profile import and export, so taking Rescan away would
    have silently taken the other four with it. `save` is injected so a test
    never writes the developer's own registry.
    """

    path: Path
    # Late-bound, so a `monkeypatch` of `save_projects` reaches it (LWSM-1280).
    save: Callable[..., Path | None] = dataclass_field(
        default=lambda *args, **kwargs: save_projects(*args, **kwargs)
    )


# --------------------------------------------------------------------------
# LWSM-1131 — merging a rescan into the stored registry
# --------------------------------------------------------------------------

# The merge lives here rather than in `scanner.py` because it is about records,
# and it reaches the scan through Protocols rather than an import: `scanner.py`
# imports from this module, so importing it back closes a cycle under which the
# package does not import at all. `tests/test_layering.py` asserts the direction
# by AST. Protocols also make the fakes the contract rather than a duck-typing
# workaround the annotation contradicts, which is `ports.SupportsSnapshot`'s
# reasoning applied to a second seam (`testing-overrides.md § T1`).


class DetectedPort(Protocol):
    """`PortFinding`, as the merge reads it: all three fields since LWSM-1385,
    which stores the rule and the source beside the number."""

    # Properties, not attributes, across all three protocols: a protocol
    # attribute is writable and therefore invariant, and the scanner's frozen
    # dataclasses offer read-only fields, so pyright rejects a real
    # `ScanResult` as a `ScanLike` (LWSM-1066). A merge only reads them.
    @property
    def port(self) -> int: ...
    @property
    def rule(self) -> PortRule: ...
    @property
    def source(self) -> str: ...


class ScannedProject(Protocol):
    """`scanner.DetectedProject`, as the merge sees it."""

    @property
    def path(self) -> Path: ...  # RESOLVED, absolute; the identity (ADR-0005)
    @property
    def name(self) -> str: ...
    @property
    def kind(self) -> LauncherKind: ...
    @property
    def argv(self) -> tuple[str, ...]: ...
    @property
    def unit(self) -> str | None: ...
    @property
    def port(self) -> DetectedPort | None: ...  # None means UNKNOWN, never a guess
    @property
    def port_conflicts(self) -> Sequence[DetectedPort]: ...
    @property
    def read_cleanly(self) -> bool: ...  # True: a None port is "declares none"


class ScanLike(Protocol):
    """`scanner.ScanResult`, as the merge sees it."""

    @property
    def projects(self) -> tuple[ScannedProject, ...]: ...
    @property
    def timed_out(self) -> bool: ...  # the budget expired; `projects` is partial
    @property
    def unlistable_roots(self) -> tuple[Path, ...]: ...
    @property
    def units_unavailable(self) -> bool: ...  # rule 0 did not run throughout


NEW = "new"
UNCHANGED = "unchanged"
CHANGED = "changed"
MISSING = "missing"
NOT_REOBSERVED = "not re-observed"
OVERRIDE_DIFFERS = "override differs"
DUPLICATE_IDENTITY = "duplicate identity"
DUPLICATE_PORT = "duplicate port"

# `unchanged` is counted and never rendered — it is the one outcome that is not
# news. The UI owns the wording and the order (`mainwindow.summarise_merge`),
# because these are user-visible strings and this is a core module.
OUTCOMES = (
    NEW,
    UNCHANGED,
    CHANGED,
    MISSING,
    NOT_REOBSERVED,
    OVERRIDE_DIFFERS,
    DUPLICATE_IDENTITY,
    DUPLICATE_PORT,
)

# An `added` that is absent sorts after every present one, and two absent ones
# fall back to file order. Every file in existence today lacks the key, so
# "earliest `added` wins" would otherwise have no meaning on exactly the files
# LWSM-1007's INV-5 requires to load.
_NO_INSTANT = datetime.max.replace(tzinfo=UTC)


@dataclass(frozen=True)
class MergeResult:
    """What one merge did. Deliberately NOT a `LoadResult`.

    Nothing a merge produces is refused at row level, so there is no
    `rows_refused` equivalent and an implementer should not reach for that type.
    `counts` is a field rather than something the caller derives, because the
    only other way to build the summary is to match outcome words inside
    `reasons` — which breaks silently the first time an entry is reworded.
    """

    records: list[ProjectRecord]
    reasons: list[str]
    counts: dict[str, int]
    # The scan's own reasons — folders not added, files not read — carried for
    # the first-run screen (LWSM-1008). `merge()` leaves it empty: the rescan
    # task fills it from the `ScanResult` it already holds.
    skipped: tuple[str, ...] = ()
    # The scan's `units_unavailable`, for the first-run dialog, which ticks no
    # row on a guess. `merge_imported` has no scan and leaves it False.
    units_unavailable: bool = False


def _instant(added: str | None) -> datetime:
    """`added` as a comparable instant, never as text.

    `"2026-08-12T15:03:11+01:00"` sorts *after* `"2026-08-12T14:03:11Z"`
    lexically while denoting the **same** instant, so a string comparison picks
    the wrong duplicate-port winner. Records this app writes are always
    `Z`-spelled, which is exactly why the bug would not appear until someone
    hand-edited one.
    """
    if added is None:
        return _NO_INSTANT
    try:
        parsed = datetime.fromisoformat(added)
    except ValueError:
        return _NO_INSTANT
    # The loader already drops a naive `added`, so this is defence for a record
    # built in memory rather than loaded from a file.
    return _NO_INSTANT if parsed.tzinfo is None else parsed


def _resolve_or_lexical(path: Path) -> tuple[Path, str | None]:
    """`path.resolve()`, falling back to its lexical absolute form.

    Per record and inside a handler: this project has been bitten four times by
    an exception escaping a per-item loop and taking the whole batch with it. It
    is **not** the same call as the `pathlib`-on-3.13 trap — measured, non-strict
    `resolve()` returns normally where `exists()` raises `PermissionError` — so
    this is defence in depth, and no fixture here is known to make it raise.
    """
    try:
        return path.resolve(), None
    except OSError as exc:
        return (
            Path(os.path.abspath(path)),
            f"{quoted(str(path))}: could not be resolved ({exc.strerror or exc})",
        )


def _detected_half_applied(
    record: ProjectRecord, found: ScannedProject, *, units_seen: bool = True
) -> ProjectRecord:
    """`DETECTED_FIELDS - {"path"}`, with `port` qualified by § 4.1.

    The subtraction is the whole of the never-rewrite-a-path rule: `path` is a
    detected field because a scan is what observes it, but the scan's path is
    *resolved* while the stored one is whatever the user wrote. A merge written
    as a set-driven replacement over the whole set — the natural reading of
    "replace the detected half" — rewrites every stored path to its resolved
    form on the first rescan.

    The `port` qualifier is not a detail either: unqualified, this writes `None`
    over a stored `3000` on the first unreadable launcher. From a scan that
    asked systemd, `unit`'s `None` is a real value — it is what every
    non-systemd project has — and treating it as unknown would keep a stale
    unit name forever on a project that stopped being a service, which is this
    rule's own mirror image. Only a scan that could not ask (`units_seen`
    False) makes it unknown; `unit_unknown` says why.

    Derived from the set, not listed by hand (known-issue-044, LWSM-1322):
    listed, a fifth detected field would be classified correctly, keep INV-1
    green, and never be refreshed by a rescan. The port with its provenance
    and its confirmed port, `argv`'s tuple, and the port and launch fields
    (`kind`, `argv`, `unit`) held together when `units_seen` is False, are the
    only per-field knowledge.

    A `None` from a scan that read every file cleanly is the exception: that is
    an observation that the project declares no port, so it clears the stored
    one. Without it a port an older scanner read wrongly outlived the fix to
    that scanner for ever (LWSM-1309).
    """
    changes = {name: getattr(found, name) for name in DETECTED_FIELDS - _NOT_COPIED}
    # A scan that could not ask systemd has not seen the project leave it.
    # Applying its launcher made Start spawn a second copy of a server systemd
    # already runs, which ADR-0003 exists to prevent (review-code 2026-10-08
    # L04-M5), and its port is a file's, never the unit's. So here `unit`'s
    # None is unknown, as `port`'s is for an unclean read, and everything the
    # unit gave stays together.
    unit_unknown = not units_seen and record.unit is not None and found.unit is None
    if unit_unknown:
        changes["port"] = record.port
    elif found.port is not None:
        changes["port"] = found.port.port
        changes["port_from"] = _finding(found.port)
        changes["port_conflicts"] = tuple(_finding(c) for c in found.port_conflicts)
    elif found.read_cleanly:
        changes.update(port=None, port_from=None, port_conflicts=())
    else:
        # The stored port is kept, and its provenance with it, so the pair
        # still describes each other (LWSM-1385 § 4.4, third row).
        changes["port"] = record.port
    # Kept while the declared port is: a changed one means the project's own
    # files now say something else, and the old observation may be why the
    # app still passes the old value as `PORT` (LWSM-1038 § 4.4).
    changes["confirmed_port"] = (
        record.confirmed_port if changes["port"] == record.port else None
    )
    changes["argv"] = tuple(found.argv)
    if unit_unknown:
        changes.update(kind=record.kind, argv=record.argv, unit=record.unit)
    # Kept while the launcher is: a changed one is a different start, so the
    # old time no longer describes it (LWSM-1403 § 4.4). Compared on what is
    # finally applied, so a scan that kept the launch fields keeps the time.
    changes["usual_start_seconds"] = (
        record.usual_start_seconds
        if (changes["argv"], changes["unit"]) == (record.argv, record.unit)
        else None
    )
    return replace(record, **changes)


# Set explicitly above rather than copied: `path` is the identity, `port` is
# qualified by § 4.1, and the scan has no `port_from`, `confirmed_port` or
# `usual_start_seconds` attribute at all, so a generic copy would raise.
_NOT_COPIED = frozenset(
    {
        "path",
        "port",
        "port_from",
        "port_conflicts",
        "confirmed_port",
        "usual_start_seconds",
    }
)


def _finding(found: DetectedPort) -> PortFinding:
    """A registry `PortFinding`, whatever type the scan used, so a fake scan in
    a test cannot leave a foreign type in a record (LWSM-1385 § 4.4). The source
    is cut to the length `_finding_or_reason` takes: a unit's name may be longer."""
    source = found.source
    if len(source) > MAX_DISPLAY_NAME_CHARS:
        source = source[: MAX_DISPLAY_NAME_CHARS - 1] + "…"
    return PortFinding(port=found.port, rule=found.rule, source=source)


def _without_provenance(record: ProjectRecord) -> ProjectRecord:
    """The record as the *changed* / *unchanged* counts compare it: a
    provenance-only difference is still stored, but not counted (§ 4.4)."""
    return replace(record, port_from=None, port_conflicts=())


def _merge_tally() -> tuple[
    dict[str, int], BoundedReasons, Callable[[str], None], Callable[[str, str], None]
]:
    """The outcome counts, the bounded reason list, and its two writers.

    `note` records a reason; `flag(outcome, reason)` counts the outcome and
    records the reason. Shared by `merge()` and `merge_imported()`, which bound
    their reasons alike (LWSM-1007 INV-6, LWSM-1361).
    """
    counts: dict[str, int] = dict.fromkeys(OUTCOMES, 0)
    bounded = BoundedReasons(
        MAX_REASONS, counted("Core", "and %1 more merge note(s), not shown", None, 0)
    )
    note = bounded.note

    def flag(outcome: str, reason: str) -> None:
        counts[outcome] += 1
        note(reason)

    return counts, bounded, note, flag


def merge(
    stored: Sequence[ProjectRecord],
    scan: ScanLike,
    roots: Sequence[Path],
    now: Callable[[], str],
) -> MergeResult:
    """Fold a rescan into the stored registry without discarding user edits.

    `roots` is a parameter because `ScanResult` does not carry it, and the
    *missing* outcome cannot be evaluated without it: inferring roots from the
    projects returned means a root that legitimately contains zero projects
    silently stops marking its records missing. The roots **requested** are used
    rather than the roots actually walked, because a partial scan does not report
    which it reached.

    `now()` must return RFC 3339 with a `Z` suffix and second precision —
    `datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")`. Pinned because
    `Callable[[], str]` admits anything, and the obvious
    `datetime.now().isoformat()` produces a **naive** stamp that the loader then
    drops on the next load: every record this app created would lose its
    timestamp, leaving the duplicate-port tie-break with nothing to compare on
    exactly the records the app made itself.
    """
    counts, bounded, note, flag = _merge_tally()

    resolved_roots: list[Path] = []
    for root in roots:
        resolved, failure = _resolve_or_lexical(Path(root))
        if failure:
            # Excluded from the containment test and reported, rather than
            # silently included as its lexical form — an unresolvable root
            # cannot answer "is this record under it?".
            note(failure)
            continue
        resolved_roots.append(resolved)

    # Resolved before the containment test for the same reason the roots are: a
    # symlinked root would otherwise contain nothing, and here that lands on the
    # permission-denied run, which is the one branch this field exists for.
    unlistable: list[Path] = []
    for root in scan.unlistable_roots:
        resolved, failure = _resolve_or_lexical(Path(root))
        if failure:
            # Reported, as the same failure on a root is above; the lexical
            # form is still the best containment answer (known-issue-056).
            note(failure)
        unlistable.append(resolved)

    owner = _identity_owners(stored, note, flag)

    scanned = {project.path: project for project in scan.projects}
    merged = list(stored)

    # --- the records that merge -------------------------------------------
    for resolved, index in owner.items():
        record = stored[index]
        found = scanned.get(resolved)
        if found is None:
            _note_if_missing(
                record, resolved, scan, resolved_roots, unlistable, flag, note
            )
            continue

        updated = _detected_half_applied(
            record, found, units_seen=not scan.units_unavailable
        )
        if not _saveable(updated):
            # The stored half stays: applying it would fail every later save
            # of the whole list, not only this record's (L03-H1).
            note(
                f"{quoted(record.name)}: detected details not applied, "
                "they cannot be saved (text that is not UTF-8)"
            )
            updated = record
            unapplied = True
        else:
            unapplied = False
        merged[index] = updated

        not_reobserved = (
            record.port is not None and found.port is None and not found.read_cleanly
        )
        changed = _without_provenance(updated) != _without_provenance(record)
        if changed:
            flag(CHANGED, f"{quoted(record.name)}: detected details changed")
        if not_reobserved:
            flag(
                NOT_REOBSERVED,
                f"{quoted(record.name)}: port no longer detected, "
                f"keeping {record.port}",
            )
        # An unapplied record is not "unchanged": the detected halves differ and
        # the note above says so (LWSM-1560).
        if not (changed or not_reobserved or unapplied):
            counts[UNCHANGED] += 1

        # Only `port_override` participates. `launcher_override` replaces the
        # detected launcher at start (`ProjectRecord.effective_argv`) without
        # being compared with it, so a moved launcher flags nothing here. Nor is
        # an override in force on a project tracked by its socket (LWSM-1020).
        if (
            record.port_override is not None
            and record.socket_path is None
            and updated.port != record.port
        ):
            flag(
                OVERRIDE_DIFFERS,
                f"{quoted(record.name)}: detected port moved to "
                f"{updated.port}, override {record.port_override} stays in force",
            )

    # --- the projects that are new ----------------------------------------
    # The deduplicated map, not `scan.projects`: a path the scan listed twice
    # would otherwise be added twice. The scanner dedups today, which made this
    # safe by coincidence rather than by construction (known-issue-056).
    for project in scanned.values():
        if project.path in owner:
            continue
        # The one place a merge writes a user-owned field. Reading INV-1 as
        # covering creation too would forbid giving a new project a name, and an
        # implementer obeying it literally would add unnamed rows with no
        # `added` — leaving the port tie-break nothing to compare on any record
        # the app itself created.
        new = ProjectRecord(
            path=project.path,
            name=project.name,
            port=None if project.port is None else project.port.port,
            port_from=None if project.port is None else _finding(project.port),
            port_conflicts=(
                ()
                if project.port is None
                else tuple(_finding(c) for c in project.port_conflicts)
            ),
            kind=project.kind,
            argv=tuple(project.argv),
            unit=project.unit,
            added=now(),
        )
        if len(merged) >= MAX_RECORDS:
            # The writer refuses past the cap, and the window keeps the merged
            # list in memory even when its save fails, so growing past it
            # failed every later save of the session (LWSM-1525).
            note(
                f"{quoted(project.name)}: not added, the project list is full "
                f"({MAX_RECORDS} projects)"
            )
            continue
        if not _saveable(new):
            # The loader refuses such a row; adding it here instead failed every
            # save of the merged list, on every run while the directory existed
            # (review-code 2026-10-08 L03-H1). A non-UTF-8 directory name is
            # what `os.scandir` hands the scanner as a lone surrogate.
            note(
                f"{quoted(project.name)}: not added, its details cannot be "
                "saved (text that is not UTF-8)"
            )
            continue
        merged.append(new)
        flag(NEW, f"{quoted(project.name)}: new")

    _flag_duplicate_ports(merged, flag)

    return MergeResult(
        records=merged,
        reasons=bounded.close(),
        counts=counts,
        units_unavailable=scan.units_unavailable,
    )


def _identity_owners(
    stored: Sequence[ProjectRecord],
    note: Callable[[str], None],
    flag: Callable[[str, str], None],
) -> dict[Path, int]:
    """Each resolved path's owning index: the first record in FILE ORDER.

    Shared by `merge()` and `merge_imported()` (LWSM-1272). The import once
    kept its own copy, which took the first record and flagged nothing, so a
    stored duplicate silently missed the restore.
    """
    owner: dict[Path, int] = {}
    for index, record in enumerate(stored):
        resolved, failure = _resolve_or_lexical(record.path)
        if failure:
            note(failure)
        if resolved in owner:
            # Kept and written back unchanged, never deleted: the loser holds a
            # user-owned half — notes, an override, an `added` — that no rescan
            # could reconstruct, and ADR-0005 makes removal a user action so an
            # unmounted drive cannot destroy the list.
            flag(
                DUPLICATE_IDENTITY,
                f"{quoted(record.name)}: duplicate identity of "
                f"{quoted(stored[owner[resolved]].name)}",
            )
            continue
        owner[resolved] = index
    return owner


def _note_if_missing(
    record: ProjectRecord,
    resolved: Path,
    scan: ScanLike,
    resolved_roots: Sequence[Path],
    unlistable: Sequence[Path],
    flag: Callable[[str, str], None],
    note: Callable[[str], None],
) -> None:
    """*missing* means absent from a scan that could have seen it.

    ADR-0005 says "absent from disk", which is not what a scan observes — a scan
    observes absence *from its own roots*. A project the user added by hand
    outside every scan root is present on disk and absent from every scan, so
    the literal reading flags it missing on the first rescan and every one after.

    Three conditions suppress the check, and they are the same distinction § 4.1
    draws between an observation of absence and the absence of an observation,
    applied to roots instead of ports: a **timed-out** scan, whose `projects` is
    partial by definition; a root that could not be **listed**, which hid an
    unknown number of projects; and a scan that could not ask **systemd**, for a
    record with a unit, since nothing else may match such a project. An ordinary
    per-entry skip suppresses nothing — the scanner looked at that entry and
    rejected it, which is evidence.
    """
    if scan.timed_out:
        note(
            f"{quoted(record.name)}: the scan timed out, so it was not "
            "checked for being missing"
        )
        return
    if any(resolved.is_relative_to(root) for root in unlistable):
        note(
            f"{quoted(record.name)}: its folder or its scan root could not be "
            "listed or examined, so it was not checked for being missing"
        )
        return
    if not any(resolved.is_relative_to(root) for root in resolved_roots):
        # Out of scope for this scan, not missing from it.
        return
    if scan.units_unavailable and record.unit is not None:
        note(
            f"{quoted(record.name)}: systemd could not be asked, so it was not "
            "checked for being missing"
        )
        return
    flag(MISSING, f"{quoted(record.name)}: no longer found by a scan")


def _claimed(record: ProjectRecord) -> int | str | None:
    """The record's endpoint as `port_claims` compares it: two spellings of one
    socket path are one claim. By the text alone, so a symlink is not followed.
    """
    if record.socket_path is None:
        return record.effective_port
    path = os.path.normpath(record.socket_path)
    # `normpath` keeps exactly two leading slashes, which Linux reads as one.
    return path[1:] if path.startswith("//") else path


def port_claims(
    records: Sequence[ProjectRecord],
) -> list[tuple[ProjectRecord, ProjectRecord, int | str]]:
    """`(loser, winner, endpoint)` for every project whose port, or socket
    path, was claimed first (`_claimed`).

    ADR-0005's tie-break, in ONE place because it now has two callers: the
    merge-time flag below, and the Start-time refusal in `ProjectController`.
    The ADR promises both halves of the same sentence — every later claimant
    is flagged *and* "its Start is refused with that message" — and only the
    flag existed, with no channel to carry it (LWSM-1205).

    Earliest `added` wins, by instant. An absent `added` loses to any record
    that has one, two absent ones are ordered by position in the file, and two
    denoting the **same** instant are ordered by position as well. All three
    fall back to file order for the same reason: position always exists.

    Returned in file order of the endpoint's first claimant, and within one in
    losing order, so the merge report reads the way it always has.
    """
    claimants: dict[int | str, list[int]] = {}
    for index, record in enumerate(records):
        endpoint = _claimed(record)
        if endpoint is not None:
            claimants.setdefault(endpoint, []).append(index)

    claims: list[tuple[ProjectRecord, ProjectRecord, int | str]] = []
    for endpoint, indexes in claimants.items():
        if len(indexes) < 2:
            continue
        ordered = sorted(indexes, key=lambda i: (_instant(records[i].added), i))
        winner = records[ordered[0]]
        for loser in ordered[1:]:
            claims.append((records[loser], winner, endpoint))
    return claims


def _flag_duplicate_ports(
    records: Sequence[ProjectRecord], flag: Callable[[str, str], None]
) -> None:
    """ADR-0005's duplicate-port flag. The rule lives in `port_claims`."""
    for loser, winner, endpoint in port_claims(records):
        claimed = (
            f"socket {quoted(endpoint)}"
            if isinstance(endpoint, str)
            else f"port {endpoint}"
        )
        flag(
            DUPLICATE_PORT,
            f"{quoted(loser.name)}: {claimed} is claimed by {quoted(winner.name)}",
        )


# --------------------------------------------------------------------------
# LWSM-1148 — exporting a profile, and merging one back in
# --------------------------------------------------------------------------

# A profile IS a `projects.json`: same `schema_version`, same writer, same
# parser. That is the whole reason this item needed no new on-disk format and
# no migration — `export_profile` encodes with `_encoded` and reads back
# through `load_projects` unchanged. A second format would have bound another
# item to it and made this spec-first work (`CLAUDE.md` § Review cadence).


def is_the_project_list(path: Path, project_list: Path | None) -> bool:
    """Whether `path` is the project list at `project_list`, or its backup.

    A file the user saves must be neither. Over the list it would skip
    `save_projects`' backup and gate and drop `unknown`; over the `.bak` it would
    replace the one copy a damaged list is restored from (review-code 2026-11-04
    L02-L2).

    Asked with a path, not a load: a list that failed to load has none, and is
    the one most worth keeping (LWSM-1696).
    """
    if project_list is None:
        return False
    return _resolve_or_lexical(path)[0] in {
        _resolve_or_lexical(project_list)[0],
        _resolve_or_lexical(backup_path(project_list))[0],
    }


def export_profile(
    path: Path,
    records: Sequence[ProjectRecord],
    *,
    load: LoadResult | RegistryError,
    extras: tuple[tuple[str, str], ...] = (),
) -> None:
    """Write `records` to a user-chosen path, or raise `RegistryError`.

    `extras` are written as top-level keys beside the projects, as
    `_encoded` writes a load's `unknown`: the preferences and scan folders
    `profile.extras_payload` builds (LWSM-1558).

    A `kind` outside `KINDS_BEFORE_0_8` is written as null. No import applies
    `kind`, so nothing is lost by it.

    The gate is NOT `save_projects`' gate, and the difference is what each
    write would destroy. There, the risk is overwriting a recoverable registry,
    so the question is whether this load may write at all. Here the target is a
    file the user just named, and the risk runs the other way: a profile whose
    whole purpose is to be a known-good configuration must not silently be
    saved missing the rows the load refused. So a row refusal refuses the
    export by naming the count, rather than quietly exporting the survivors.

    `RegistryMissing` is let through, as the registry's gate lets it through.
    On first run there is usually nothing to export, and the empty check that
    opens the body refuses that in the words the user needs.
    """
    if not records:
        raise RegistryError(
            Message(
                QT_TRANSLATE_NOOP("Core", "%1: there are no projects to export"),
                quoted(str(path)),
            )
        )
    if isinstance(load, RegistryError) and not isinstance(load, RegistryMissing):
        raise RegistryError(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core",
                    "%1: not exporting a profile from a registry that could "
                    "not be loaded (%2)",
                ),
                quoted(str(path)),
                quoted_error(load),
            )
        )
    listed_at = load.path if isinstance(load, LoadResult) else None
    if is_the_project_list(path, listed_at):
        raise RegistryError(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core",
                    "%1: not exporting over the project list or its backup; "
                    "choose another file",
                ),
                quoted(str(path)),
            )
        )
    # Only fields an import would apply: `NEVER_IMPORTED_FIELDS` and `unknown`
    # never are, on either branch, so a refusal of one erases nothing anywhere
    # and the reason below would be false (review-code 2026-10-08 L03-M2).
    erasing = (
        load.user_fields_refused - NEVER_IMPORTED_FIELDS - _NOT_RESTORED_BY_IMPORT
        if isinstance(load, LoadResult)
        else frozenset()
    )
    if erasing:
        # A dropped ROW is visibly absent from the profile; a nulled FIELD
        # looks intentional. It re-loads cleanly, so the window's
        # refuse-any-refusal gate passes it, and `user_half_applied` then
        # writes the null over a good stored value on every machine the
        # profile reaches (LWSM-1215).
        #
        # USER fields only. A dropped detected field is harmless here because
        # the next scan re-derives it, which is what
        # `test_a_dropped_field_does_not_block_an_export` pins.
        refused = ", ".join(sorted(erasing))
        # "Set it again" only where there is something to set it with: the app
        # sets neither of these (LWSM-1696).
        if erasing <= {"added", "notes"}:
            raise RegistryError(
                Message(
                    QT_TRANSLATE_NOOP(
                        "Core",
                        "%1: not exporting; the stored value of %2 was refused at "
                        "load, and a profile carrying it would erase a good one "
                        "when imported",
                    ),
                    quoted(str(path)),
                    refused,
                )
            )
        raise RegistryError(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core",
                    "%1: not exporting; the stored value of %2 was refused at "
                    "load, and a profile carrying it would erase a good one "
                    "when imported. Set it again on its project; to leave it "
                    "empty, set it to anything and then clear it",
                ),
                quoted(str(path)),
                refused,
            )
        )
    if isinstance(load, LoadResult) and load.rows_refused:
        raise RegistryError(
            Message(
                counted(
                    "Core",
                    "%1: not exporting; %2 row(s) were refused at load and "
                    "the profile would be incomplete",
                    None,
                    load.rows_refused,
                ),
                quoted(str(path)),
                load.rows_refused,
            )
        )

    readable = [
        replace(record, kind=None)
        if record.kind is not None and record.kind.value not in KINDS_BEFORE_0_8
        else record
        for record in records
    ]
    data = _encoded(path, readable, extras)
    try:
        write_atomically(path, data, prefix=".profile-", sweep_stale=False)
    except ConfigFileNotDurable as exc:
        # Written, and the caller must be able to say so, as `save_projects`
        # does (known-issue-047, L5-L4).
        raise RegistryNotDurable(why(exc)) from exc
    except ConfigFileError as exc:
        # Converted for `save_projects`' reason: this function promises the
        # narrow type, and `except RegistryError` does not catch its base.
        raise RegistryError(why(exc)) from exc


# The one user field `user_half_applied` does not restore; see its docstring.
# `NEVER_IMPORTED_FIELDS` below are excluded by `merge_imported` instead.
_NOT_RESTORED_BY_IMPORT = frozenset({"unknown"})

# The user fields that run something, which an import never takes, on either
# branch: a profile is a file someone can hand you (LWSM-1344 for `actions`,
# LWSM-1369 for the next two; user, 2026-10-01). The health pair joins them
# because it decides what request this app sends to a server (LWSM-1034), and
# the socket path because it decides which server gets it (LWSM-1020).
# Excluded in `merge_imported` rather than in `user_half_applied`, whose other
# caller is the rescan, where these ARE the user's. Each maps to the words the
# import report uses.
NEVER_IMPORTED_FIELDS: frozenset[str] = frozenset(
    {
        "actions",
        "launcher_override",
        "start_at_login",
        "health_check",
        "health_path",
        "socket_path",
    }
)
_NEVER_IMPORTED_WORDS = {
    "actions": "custom actions were",
    "launcher_override": "start command was",
    "start_at_login": "start at login setting was",
    "health_check": "health check setting was",
    "health_path": "health check page was",
    "socket_path": "socket path was",
}


def user_half_applied(record: ProjectRecord, profile: ProjectRecord) -> ProjectRecord:
    """`USER_FIELDS`, taken whole — the mirror of `_detected_half_applied`.

    Driven by the set rather than by a field list, so LWSM-1007's INV-1 keeps
    it complete: a field added to `ProjectRecord` and classified *user* is
    restored here without this function being touched.

    **Taken whole but for one field, which is a qualifier this function did
    not need until LWSM-1218.** `unknown` is classified USER so that a rescan
    PRESERVES it, and preserve-vs-refresh is the only question that
    classification answers. Restoring it from a profile is a different
    question with the opposite answer: a profile exported by a build that
    predates a key carries none of it, so taking it whole would clear what
    this machine is holding — the very deletion the field exists to prevent.
    It is data in transit rather than the user's choice, and the only safe
    direction is to keep what is here.

    Otherwise taken whole, and that is still the deliberate difference from
    its mirror.** `_detected_half_applied` has to qualify
    `port`, because a scan's `None` means *unknown* and would write over a
    stored number. A profile's `None` is not unknown — the profile is a
    complete snapshot of the user half at the moment it was saved, and the
    caller refuses an import whose load reported ANY refusal, so no field of it
    was dropped on the way in. So `added` comes across with the rest: a profile
    that restored nine of ten user fields would be one nobody could reason
    about.

    Nothing here touches `DETECTED_FIELDS`, `path` included. Those describe the
    machine the profile was exported FROM; this machine's own scan owns them,
    and a rescan re-derives them for free.
    """
    return replace(
        record,
        **{
            name: getattr(profile, name)
            for name in USER_FIELDS
            if name not in _NOT_RESTORED_BY_IMPORT
        },
    )


def _detected_half_cleared(record: ProjectRecord) -> ProjectRecord:
    """`record` with every detected field back at its default, except `path`.

    The mirror of `user_half_applied`, for the branch that APPENDS. That
    function's own rule — "those describe the machine the profile was exported
    FROM; this machine's own scan owns them, and a rescan re-derives them for
    free" — was stated for the branch with a counterpart and not applied to
    this one, which took the profile's record whole, `argv` included
    (LWSM-1216). `argv` is the launch command, and a profile is a
    configuration rather than a delivery mechanism for something to run.

    `path` is exempt because it is the identity: DETECTED_FIELDS classifies it
    detected while it is the one field no write may resolve.

    Defaults come from the dataclass rather than being written out here, so
    INV-1 keeps this complete: a field added to `ProjectRecord` and classified
    detected is cleared without this function being touched.
    """
    return replace(record, **_defaults(DETECTED_FIELDS - {"path"}))


def _defaults(names: frozenset[str]) -> dict[str, object]:
    """`ProjectRecord`'s own default for each field in `names`."""
    return {
        entry.name: (
            entry.default_factory()
            # `_NO_DEFAULT`, not `MISSING`: this module defines its own
            # module-level `MISSING = "missing"` as a merge outcome, which
            # shadows the dataclasses sentinel and made this comparison
            # always true.
            if entry.default_factory is not _NO_DEFAULT
            else entry.default
        )
        for entry in dataclass_fields(ProjectRecord)
        if entry.name in names
    }


def merge_imported(
    stored: Sequence[ProjectRecord],
    imported: Sequence[ProjectRecord],
) -> MergeResult:
    """Fold an imported profile into the stored registry.

    The sibling of `merge()`, and the same three rules: identity is the
    *resolved* path so two spellings of one directory are one project, the
    first record in file order owns that identity, and no stored `path` is ever
    rewritten to its resolved form.

    Where it differs is which half moves. A rescan refreshes the detected half
    and preserves the user half; an import does exactly the reverse, because
    the user half is what a profile exists to carry. `unchanged` is counted and
    not news, and a project stored here but absent from the profile is simply
    kept — an import is a merge, never a replacement.
    """
    counts, bounded, note, flag = _merge_tally()

    records = list(stored)

    # First in FILE ORDER owns the identity, by the pass `merge()` uses.
    owner = _identity_owners(records, note, flag)

    claimed_by_profile: set[Path] = set()
    never_imported_defaults = _defaults(NEVER_IMPORTED_FIELDS)
    for record in imported:
        resolved, failure = _resolve_or_lexical(record.path)
        if failure:
            note(failure)

        if resolved in claimed_by_profile:
            # Two records in the profile naming one directory. The loader keeps
            # both — it refuses a row on its own merits and does not compare
            # rows — so the second is flagged here rather than silently
            # overwriting what the first just restored.
            flag(
                DUPLICATE_IDENTITY,
                f"{quoted(record.name)}: a second profile entry for "
                f"{quoted(str(record.path))}; ignored",
            )
            continue
        claimed_by_profile.add(resolved)

        # `NEVER_IMPORTED_FIELDS`: reported where the profile carried a value,
        # because a silent drop reads as a profile that had none.
        for name in sorted(NEVER_IMPORTED_FIELDS):
            if getattr(record, name) != never_imported_defaults[name]:
                note(
                    f"{quoted(record.name)}: the profile's "
                    f"{_NEVER_IMPORTED_WORDS[name]} not imported"
                )

        index = owner.get(resolved)
        if index is None:
            # Not on this machine. Appended with the profile's own `path`, not
            # its resolved form, for the reason a merge never rewrites one.
            if len(records) >= MAX_RECORDS:
                # As in `merge`: the writer refuses past the cap (LWSM-1525).
                note(
                    f"{quoted(record.name)}: not added, the project list is "
                    f"full ({MAX_RECORDS} projects)"
                )
                continue
            owner[resolved] = len(records)
            # The USER half only. The profile's detected fields describe the
            # machine it came from, and this one has never scanned this path
            # (LWSM-1216); a rescan derives them here.
            # Nor its `unknown` keys, which the other branch never restores
            # either: a key this build cannot name would be honoured by the
            # build that can, around `NEVER_IMPORTED_FIELDS` (L03-M1).
            if record.unknown:
                note(
                    f"{quoted(record.name)}: the profile's unrecognised "
                    "fields were not imported"
                )
            records.append(
                replace(
                    _detected_half_cleared(record),
                    unknown=(),
                    **never_imported_defaults,
                )
            )
            flag(NEW, f"{quoted(record.name)}: added from the profile")
            continue

        current = records[index]
        restored = replace(
            user_half_applied(current, record),
            **{name: getattr(current, name) for name in NEVER_IMPORTED_FIELDS},
        )
        if restored.port_override != current.port_override:
            # A project that honours `PORT` was seen on the old override, so
            # its confirmed port goes with it (LWSM-1038 § 4.4).
            restored = replace(restored, confirmed_port=None)
        if restored == current:
            counts[UNCHANGED] += 1
            continue
        records[index] = restored
        changed = sorted(
            name
            for name in USER_FIELDS
            if getattr(current, name) != getattr(restored, name)
        )
        flag(
            CHANGED,
            f"{quoted(current.name)}: restored from the profile "
            f"({quoted(', '.join(changed))})",
        )

    # ADR-0005 flags a duplicate port at merge time, and a restored
    # `port_override` can create one exactly as a rescan can (L5-Q1).
    _flag_duplicate_ports(records, flag)

    return MergeResult(records=records, reasons=bounded.close(), counts=counts)
