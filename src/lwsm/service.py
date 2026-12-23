"""Service-managed projects — ADR-0003's second column.

A project whose server is a systemd **user** unit is driven with
`systemctl --user`, never by spawning its launcher. ADR-0003 was amended for
exactly this case: systemd already holds an instance, so spawning a second one
would fight it for the port.

Core; of Qt, only `message.py`'s marker, like `ports.py`. Every question that
reaches the system goes through an injected seam, so the tests are the contract
rather than a mock of one (`testing-overrides.md § T1`).

**Nothing here signals a process, and that is the point.** ADR-0003 forbids
signalling a bare PID; a unit name is what makes it unnecessary. `systemctl`
resolves the name itself, inside the caller's own session, so a PID recycled
between the probe and the stop cannot be signalled by mistake — the hazard
`psutil.Process._raise_if_pid_reused` exists to catch on the managed path.

**Stopping a unit does not disable it.** `stop` and `disable` are separate
systemd verbs, so a server stopped from here still starts at the next logon.
That is the behaviour asked for (user decision, 2026-09-06), and it costs
nothing: `disable` simply never appears in `VERBS`.
"""

from __future__ import annotations

import os
import re
import shlex
import stat
import subprocess
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path

from PySide6.QtCore import QT_TRANSLATE_NOOP

from lwsm import boundedpath
from lwsm.applog import get_logger
from lwsm.configfile import (
    MAX_REASON_CHARS,
    ConfigFileError,
    ConfigFileNotDurable,
    display_text,
    write_atomically,
)
from lwsm.message import Message, counted, why
from lwsm.scanner import (
    SystemctlUnits,
    _exec_start_argv,
    bound_inside,
    valid_unit_name,
)

log = get_logger(__name__)

# The only verbs this module will drive. `disable` and `mask` are absent
# deliberately, not by oversight: the user asked to manage servers WITHOUT
# losing their start at logon, and a module that cannot express `disable`
# cannot regress that in a later edit.
VERBS = ("start", "stop", "restart")

# A stop can legitimately take a while — systemd sends SIGTERM and waits out the
# unit's own TimeoutStopSec. This bounds how long the app waits before SAYING it
# does not know, and a timeout is reported rather than retried: re-issuing a
# stop that is already in progress achieves nothing.
UNIT_VERB_TIMEOUT_SECONDS = 15.0

# A process sitting directly under the session manager names no server. Driving
# `user@1000.service` would "stop" the port by tearing down the whole user
# session and logging the user out, and `init.scope` is the same shape. There is
# no legitimate server these could name, so they are refused before any argv is
# built rather than trusted to be unreachable.
SESSION_UNIT = re.compile(r"^(user@\d+\.service|init\.scope)$")


def _drivable(unit: str) -> bool:
    """Whether `unit` is a name this module may drive: a valid unit name that is
    not the session manager's own."""
    return valid_unit_name(unit) and not SESSION_UNIT.match(unit)


@dataclass(frozen=True)
class Holder:
    """Who holds a port: ADR-0004's four disclosure fields, plus the unit.

    ADR-0004 requires that acting on a server this app did not start first shows
    "the holder's executable path, uid, cmdline and start time". Those four are
    the fields; `unit` is the fifth because it is the one that turns a guess
    into an identity, and the one the Stop path drives.

    Every field except `pid` is optional. A process can exit between the socket
    read and this call, and a holder owned by another user answers nothing at
    all without privileges — so a missing field is reported as missing rather
    than filled with a plausible default, which is what the disclosure is for.
    """

    pid: int
    exe: str | None = None
    uid: int | None = None
    cmdline: str = ""
    started: float | None = None
    unit: str | None = None


@dataclass(frozen=True)
class UnitOutcome:
    """What driving one verb did. Never raises to the caller."""

    ok: bool
    verb: str
    unit: str
    reason: str = ""
    # Refused because the unit is not this project's (ADR-0003's binding rule),
    # so the caller forgets it rather than offering it again.
    unbound: bool = False
    # And because systemd no longer knows it, so the project starts without it.
    missing: bool = False
    # systemd itself answered no (non-zero exit), so nothing is in progress. A
    # timeout or a systemctl that never ran is not a rejection (L05-M3).
    rejected: bool = False
    # The runner gave up waiting: systemd may still finish what it was asked, so
    # nothing may be assumed about the outcome either way (LWSM-1528).
    timed_out: bool = False
    # ADR-0003's binding check ran on this unit and passed. Only this adopts
    # a unit read off a port's holder; a check that raised never set it
    # (LWSM-1606).
    bound: bool = False
    # Why the verb was not sent: somebody else holds the project's port or socket.
    conflict: Exception | None = None
    # After a stop that worked: the unit's own `.socket` units that still listen
    # for it, so the next connection starts it again.
    listening: tuple[str, ...] = ()


# A unit under OUR user's service manager, the only kind `--user` drives. Any
# uid matched another user's: `/proc/<pid>/cgroup` is world-readable, and their
# `foo.service` named ours (review-code 2026-10-08 L05-L1).
_USER_MANAGER = re.compile(rf"/user@{os.getuid()}\.service/")


def _read_cgroup(pid: int) -> str:
    return Path(f"/proc/{pid}/cgroup").read_text(encoding="utf-8", errors="replace")


def _units_of(pid: int, read_cgroup: object) -> list[str]:
    """The units of our user's service manager that `pid` runs in, one for each
    line of its cgroup file that names one. Empty where that cannot be read.

    The manager keeps its units in slices, so the unit is the first name below the
    manager's own that is not a slice. Cgroups below that are the unit's: with
    `Delegate=`, or for a container, whose own systemd may name services there that
    ours does not know."""
    reader = read_cgroup if read_cgroup is not None else _read_cgroup
    try:
        raw = reader(pid)  # type: ignore[operator]
    except (OSError, ValueError):
        return []
    if not isinstance(raw, str):
        return []
    units: list[str] = []
    for line in raw.splitlines():
        # A system service is not one `systemctl --user` can drive, and a user unit
        # of the same name is a DIFFERENT unit (review-code 2026-10-01 L3-L5).
        manager = _USER_MANAGER.search(line)
        if manager is None:
            continue
        below = line[manager.end() :].strip().split("/")
        unit = next((name for name in below if not name.endswith(".slice")), None)
        if unit is not None:
            units.append(unit)
    return units


def unit_for_pid(pid: int, *, read_cgroup: object = None) -> str | None:
    """The systemd user unit a process belongs to, or None.

    Read from the process's own cgroup, which is the kernel's answer rather than
    a match. That matters here: `ProjectRecord.unit` is empty for every project
    on the reporting machine, so a registry lookup would have adopted nothing at
    all, while the cgroup names the unit for both servers exactly.

    The **escaped** name is returned on purpose —
    `app-ai\\x2dprompts\\x2dtray@autostart.service` — because that is the only
    form `systemctl` accepts. `scanner._unescape_unit_name` exists for display
    and comparison, never for driving.

    Answers None rather than raising for every failure, including a process that
    has already exited. A holder we cannot name is simply not service-managed,
    which sends the caller down the signalling path with its own disclosure.
    """
    # The deepest line: cgroup v2 writes one `0::/...` line, v1 writes several.
    for unit in reversed(_units_of(pid, read_cgroup)):
        if unit.endswith(".service"):
            return unit if _drivable(unit) else None
    return None


def is_user_manager(pid: int, *, read_cgroup: object = None) -> bool:
    """Whether `pid` is our user's service manager. It holds the port or socket of
    a service that its own `.socket` unit starts, before that service runs. Where
    its descriptors cannot be read, as with systemd 262, nobody names it."""
    return "init.scope" in _units_of(pid, read_cgroup)


def runs_in_unit(pid: int, unit: str, *, read_cgroup: object = None) -> bool:
    """Whether `pid` is one of `unit`'s processes, in a cgroup below the unit's
    too, where a container's are."""
    return unit in _units_of(pid, read_cgroup)


# What `unit_belongs_to` reads. `ExecStart` is the anchor an XDG-autostart unit
# actually carries: its `FragmentPath` is generated under /run/user and its
# `WorkingDirectory` is often the home directory (measured 2026-10-02).
ADOPTION_PROPERTIES = ("FragmentPath", "WorkingDirectory", "ExecStart")
ADOPTION_TIMEOUT_SECONDS = 5.0


def unit_belongs_to(
    unit: str, project: Path, *, properties: object = None
) -> bool | None:
    """Whether a unit found holding a project's port is that project's own.

    `unit_for_pid` names the unit the holder runs in, which is not the same
    thing: a server started from a terminal inside an autostarted IDE runs in
    the IDE's unit, and driving that stops the IDE (review-code 2026-10-01
    L3-M4). ADR-0003 binds a unit to a row only when it points inside the
    project — its unit file, its working directory, or an absolute path in its
    command line.

    None means the properties could not be read, or a path in them did not
    answer in time, which proves nothing either way; the caller refuses rather
    than guessing.
    """
    reader = properties if properties is not None else SystemctlUnits().properties
    try:
        props = reader(unit, ADOPTION_PROPERTIES, ADOPTION_TIMEOUT_SECONDS)  # type: ignore[operator]
    except (OSError, ValueError):
        return None
    # Within a time limit: the poll asks this, and the project's folder, or one
    # the unit names, can be on a dead mount.
    try:
        return boundedpath.ask(
            f"{unit} for {project}", partial(_points_inside, props, project)
        )
    except (OSError, ValueError):
        return None


def unit_is_missing(unit: str, *, properties: object = None) -> bool:
    """Whether systemd answers that it knows no such unit: one made for a single
    run, by `systemd-run` or the desktop, goes when it stops. No answer is no."""
    reader = properties if properties is not None else SystemctlUnits().properties
    try:
        props = reader(unit, ("LoadState",), ADOPTION_TIMEOUT_SECONDS)  # type: ignore[operator]
    except (OSError, ValueError):
        return False
    return props.get("LoadState") == "not-found"


def _points_inside(props: Mapping[str, str], project: Path) -> bool:
    """`unit_belongs_to`'s answer, from the properties it read."""
    candidate = project.resolve()
    if any(
        bound_inside(props.get(field, ""), candidate)
        for field in ("FragmentPath", "WorkingDirectory")
    ):
        return True
    argv = _exec_start_argv(props.get("ExecStart", "")) or ""
    # `bound_inside` refuses a relative token, so the interpreter's own
    # arguments (`-u`, `serve.mjs`) contribute nothing — only absolute paths
    # can anchor, which is the evidence a spoofed cwd cannot supply. And only a
    # FILE: an autostarted editor handed the project's directory names a path
    # inside it without being its server. Checked after `bound_inside`, so a
    # relative token is never resolved against our own cwd.
    return any(
        bound_inside(token, candidate) and _is_visible_file(token)
        for token in (raw.strip("'\"") for raw in argv.split())
    ) or any(
        bound_inside(path, candidate) and _is_visible_file(path)
        for folder in {f"{project}/", f"{candidate}/"}
        for path in _paths_from(argv, folder)
    )


def _paths_from(argv: str, folder: str) -> Iterator[str]:
    """Every path `argv` could name that begins with `folder`, spaces included.

    systemctl joins the arguments with spaces and quotes nothing (measured
    2026-12-22, systemd 262), so a path holding a space arrives in pieces, and
    only the disk can say where it ends. A space follows the last one too.
    """
    at = argv.find(folder)
    while at != -1:
        if at == 0 or argv[at - 1] == " ":
            end = argv.find(" ", at + len(folder))
            while end != -1:
                yield argv[at:end]
                end = argv.find(" ", end + 1)
        at = argv.find(folder, at + 1)


def _is_visible_file(token: str) -> bool:
    """`Path.is_file()`, with a file we cannot see counted as no evidence.

    Python 3.13 re-raises `EACCES` and `ENAMETOOLONG` from it, so a unit naming
    a path under a folder we cannot enter raised out of `unit_belongs_to`, whose
    contract is a verdict or None (review-code 2026-10-08 L05-M2).
    """
    try:
        return Path(token).is_file()
    except (OSError, ValueError):
        return False


def describe_holder(
    pid: int, *, process: object = None, read_cgroup: object = None
) -> Holder:
    """The disclosure ADR-0004 requires, gathered from one process.

    `process` is the `psutil.Process`-shaped seam. Imported inside the function
    so a test can drive the whole module without psutil resolving a real PID,
    and so this module keeps its no-side-effect import.

    Each field is read in its own `try`: a holder owned by another user answers
    some questions and refuses others, and losing the whole disclosure to one
    `AccessDenied` would leave the dialog emptier than the facts warrant.
    """
    import psutil

    handle = process
    if handle is None:
        try:
            handle = psutil.Process(pid)
        except (psutil.Error, OSError):
            return Holder(pid=pid, unit=unit_for_pid(pid, read_cgroup=read_cgroup))

    def ask(name: str, convert: object) -> object:
        try:
            return convert(getattr(handle, name)())  # type: ignore[operator]
        except (psutil.Error, OSError):
            return None

    uids = ask("uids", lambda value: getattr(value, "real", None))
    return Holder(
        pid=pid,
        exe=ask("exe", str),  # type: ignore[arg-type]
        uid=uids,  # type: ignore[arg-type]
        cmdline=ask("cmdline", lambda value: " ".join(value)) or "",  # type: ignore[arg-type]
        started=ask("create_time", float),  # type: ignore[arg-type]
        unit=unit_for_pid(pid, read_cgroup=read_cgroup),
    )


def unit_argv(verb: str, unit: str) -> list[str]:
    """The argv for one verb, built in the order ADR-0003 requires.

    `--` before the unit name, so a name that begins with a dash cannot be read
    as an option — the same separator rule `scanner._show_argv` records, and it
    is built here rather than inline so a caller cannot ship one without it.
    """
    if verb not in VERBS:
        raise ValueError(f"refusing to drive {verb!r}: not one of {VERBS}")
    if not _drivable(unit):
        raise ValueError(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core", "refusing to drive %1: not a drivable unit name"
                ),
                repr(unit),
            )
        )
    return ["systemctl", "--user", verb, "--", unit]


def drive_unit(verb: str, unit: str, *, run: object = None) -> UnitOutcome:
    """Run one `systemctl --user` verb against one unit.

    Reports rather than raises, because the caller is a button: every failure
    mode here is something the user needs told, not an exception to propagate
    through a Qt slot, where PySide6 would swallow it (`CLAUDE.md`).

    An exit status of 0 means systemd accepted the verb, and nothing more. The
    port is re-probed on the next poll and that is what decides the row's state
    — the same rule ADR-0004 already applies to a managed stop.
    """
    try:
        argv = unit_argv(verb, unit)
    except ValueError as exc:
        return UnitOutcome(ok=False, verb=verb, unit=unit, reason=why(exc))

    outcome = _outcome_of_run(argv, verb, unit, run, rejected_on_failure=True)
    if verb == "stop" and outcome.ok:
        outcome = replace(outcome, listening=_listening_sockets(unit, run))
    return outcome


def _listening_sockets(unit: str, run: object) -> tuple[str, ...]:
    """The `.socket` units that start `unit` and listen now; none where systemd
    could not be asked."""
    try:
        completed = _run_systemctl(
            [
                "systemctl",
                "--user",
                "show",
                "--property=TriggeredBy",
                "--value",
                "--",
                unit,
            ],
            run,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ()
    names = (getattr(completed, "stdout", "") or "").split()
    return tuple(
        name
        for name in names
        if name.endswith(".socket") and unit_state(name, run=run) == "active"
    )


def _run_systemctl(argv: list[str], run: object) -> object:
    """The one `runner(...)` call every `systemctl` query and verb here shares.

    `run` is the injection seam (`subprocess.run` when `None`). The keyword
    arguments live here once so the copies cannot drift.
    """
    runner = run if run is not None else subprocess.run
    return runner(  # type: ignore[operator]
        argv,
        capture_output=True,
        text=True,
        # "Never raises": strict decoding makes undecodable stderr a
        # `UnicodeDecodeError`, which is a `ValueError` (L3-L4).
        errors="replace",
        timeout=UNIT_VERB_TIMEOUT_SECONDS,
        check=False,
    )


def _outcome_of_run(
    argv: list[str],
    verb: str,
    unit: str,
    run: object,
    *,
    rejected_on_failure: bool,
) -> UnitOutcome:
    """Run `argv` and report it as a `UnitOutcome`; never raises.

    `rejected_on_failure` sets `UnitOutcome.rejected` on a non-zero exit:
    `drive_unit` wants it, the unit-less daemon reload does not.
    """
    try:
        completed = _run_systemctl(argv, run)
    except FileNotFoundError:
        return UnitOutcome(
            ok=False,
            verb=verb,
            unit=unit,
            reason=Message(QT_TRANSLATE_NOOP("Core", "systemctl is not installed")),
        )
    except subprocess.TimeoutExpired:
        # Worded here for every caller: this reason reaches the user (through
        # `set_drop_in` for a reload), and Python's text is not for them
        # (LWSM-1528).
        return UnitOutcome(
            ok=False,
            verb=verb,
            unit=unit,
            reason=Message(
                counted(
                    "Core",
                    "systemctl %1 did not finish within %2 seconds",
                    None,
                    round(UNIT_VERB_TIMEOUT_SECONDS),
                ),
                verb,
                f"{UNIT_VERB_TIMEOUT_SECONDS:.0f}",
            ),
            timed_out=True,
        )
    except OSError as exc:
        return UnitOutcome(ok=False, verb=verb, unit=unit, reason=str(exc))

    if getattr(completed, "returncode", 1) == 0:
        return UnitOutcome(ok=True, verb=verb, unit=unit)
    return UnitOutcome(
        ok=False,
        verb=verb,
        unit=unit,
        reason=_stderr_reason(
            completed, Message(QT_TRANSLATE_NOOP("Core", "systemctl %1 failed"), verb)
        ),
        rejected=rejected_on_failure,
    )


def _stderr_reason(completed: object, fallback: str) -> str:
    """systemd's own message, on one line and trimmed, or `fallback`.

    `configfile.MAX_REASON_CHARS` exists for exactly this shape of foreign text
    reaching a widget; the bound is applied here so no caller can forget it.
    Control and bidi characters become U+FFFD through `display_text`, which
    clips at the same length.
    """
    detail = (getattr(completed, "stderr", "") or "").strip().replace("\n", " ")
    return display_text(detail[:MAX_REASON_CHARS]) or fallback


# --------------------------------------------------------------------------
# The drop-in (ADR-0003 § Service-managed projects, LWSM-1028)
# --------------------------------------------------------------------------

# Owned and namespaced, so this app removes exactly its own override and never a
# drop-in somebody else wrote.
DROP_IN_NAME = "50-lwsm-port.conf"

# `openlink.VARIABLE`, copied so that this module need not import `openlink`;
# a test pins the two equal (LWSM-1619).
OPEN_URL_VARIABLE = "LWSM_OPEN_URL_FILE"


def user_unit_dir() -> Path:
    """`$XDG_CONFIG_HOME/systemd/user`, where systemd reads user drop-ins.

    `~/.config` when the variable is unset or not absolute, which is the rule
    systemd itself applies.
    """
    raw = os.environ.get("XDG_CONFIG_HOME", "")
    base = Path(raw) if raw and Path(raw).is_absolute() else Path.home() / ".config"
    return base / "systemd" / "user"


def drop_in_path(unit: str) -> Path:
    """Where this app's drop-in for `unit` lives. The name is validated first:
    it becomes a directory name, and `valid_unit_name` admits no `/`."""
    if not _drivable(unit):
        raise ValueError(
            Message(
                QT_TRANSLATE_NOOP("Core", "refusing %1: not a drivable unit name"),
                repr(unit),
            )
        )
    try:
        base = user_unit_dir()
    except RuntimeError as exc:
        # `Path.home()` with no HOME and no passwd entry. A ValueError, which
        # both callers turn into an outcome (LWSM-1607).
        raise ValueError(
            Message(
                QT_TRANSLATE_NOOP("Core", "no folder for systemd drop-ins: %1"), exc
            )
        ) from exc
    return base / f"{unit}.d" / DROP_IN_NAME


def drop_in_text(port: int | None, open_url_file: Path | None = None) -> str:
    """The drop-in's body: the two variables `design.md § Data flow` step 2
    says travel here, because systemd starts a unit in its own environment and
    never the caller's. No `PORT` line when the app knows no port.

    `open_url_file` is the Open link file (ADR-0006 § The Open link file),
    named here for the same reason; no line without one, or for a path
    systemd could not read back unchanged.
    """
    lines = ["[Service]"]
    if port is not None:
        lines.append(f"Environment=PORT={port}")
    lines.append("Environment=LWSM_MANAGED=1")
    if open_url_file is not None:
        line = _quoted_environment(OPEN_URL_VARIABLE, str(open_url_file))
        if line is None:
            log.warning(
                "no Open link file for this start: its path cannot go in a unit file"
            )
        else:
            lines.append(line)
    return "\n".join(lines) + "\n"


def _quoted_environment(name: str, value: str) -> str | None:
    """`Environment="NAME=value"`, or None when systemd cannot read `value` back.

    Quoted as systemd.syntax(7) § Quoting reads a double-quoted word, with
    backslash and double quote escaped, and `%` doubled because
    systemd.exec(5) expands specifiers in `Environment=`. A non-printable
    character is refused: systemd rejects one, and a newline would start a
    directive of its own. So is a lone surrogate, which UTF-8 cannot encode.
    """
    if not value.isprintable():
        return None
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return f'Environment="{name}={escaped}"'


def reload_user_manager(*, run: object = None) -> UnitOutcome:
    """`systemctl --user daemon-reload`, so a drop-in change takes effect.

    Not in `VERBS`: it names no unit and changes no unit's state. The tests
    replace this module attribute wholesale (`conftest.py`), so no test run
    reloads the real user manager.
    """
    return _outcome_of_run(
        ["systemctl", "--user", "daemon-reload"],
        "daemon-reload",
        "",
        run,
        rejected_on_failure=False,
    )


def set_drop_in(
    unit: str, port: int | None, open_url_file: Path | None = None
) -> UnitOutcome:
    """Write this app's drop-in for `unit`, reload, and check systemd read it
    — before a start.

    A failure is reported and the caller does not start: a unit started
    without its drop-in runs on its own default port, which is ADR-0002's
    silent no-op. Always written and reloaded, even with the same bytes: those
    may be in place unloaded, from a Start whose reload failed and whose file
    could not then be removed (review-code 2026-10-08 L05-M1). A failed set
    removes the file it wrote, since nothing will start to read it (LWSM-1449).
    """
    try:
        path = drop_in_path(unit)
    except ValueError as exc:
        return UnitOutcome(ok=False, verb="start", unit=unit, reason=why(exc))
    data = drop_in_text(port, open_url_file).encode("utf-8")
    try:
        write_atomically(path, data, prefix=".lwsm-")
    except ConfigFileNotDurable as exc:
        # Written, so the start goes on; only a crash could lose it (LWSM-1415).
        log.warning("port drop-in: %s", exc)
    except ConfigFileError as exc:
        return UnitOutcome(ok=False, verb="start", unit=unit, reason=why(exc))
    reloaded = reload_user_manager()
    if not reloaded.ok:
        _discard(path)
        if reloaded.timed_out:
            # The reload may still have loaded the file just removed, and a
            # manual start would then run on its stale PORT. Reload once more,
            # now that the file is gone (LWSM-1528).
            again = reload_user_manager()
            if not again.ok:
                log.warning(
                    "%s may still have the port setting just removed: %s",
                    unit,
                    again.reason,
                )
        return reloaded
    if drop_in_seen(unit, path) is False:
        # The folder is THIS app's `XDG_CONFIG_HOME`; systemd reads its user
        # manager's, and the two differ when the variable is set only in a
        # shell profile (L05-L3). An unreadable answer proves nothing, so
        # only a definite "not read" refuses.
        _discard(path)
        return UnitOutcome(
            ok=False,
            verb="start",
            unit=unit,
            reason=Message(
                QT_TRANSLATE_NOOP(
                    "Core",
                    "systemd did not read the port setting written to "
                    "%1; XDG_CONFIG_HOME may differ between this app "
                    "and your user's service manager",
                ),
                path.parent,
            ),
        )
    return reloaded


def _discard(path: Path) -> None:
    """Remove a drop-in no start will read (LWSM-1449).

    A failed set starts nothing, so a file left behind would be read at the
    unit's next logon start instead (ADR-0003). No reload here: a reload
    that failed, or a folder systemd does not read, loaded nothing. A reload
    that timed out may have loaded it, which `set_drop_in` answers with a
    second reload. A removal that fails is logged, as
    `clear_drop_in`'s caller does.
    """
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        log.warning("could not remove the unread port drop-in %s: %s", path, exc)


def drop_in_seen(unit: str, path: Path, *, run: object = None) -> bool | None:
    """Whether systemd lists `path` among `unit`'s drop-ins, or None when it
    cannot be asked. A query that changes nothing, like `unit_state`."""
    try:
        completed = _run_systemctl(
            [
                "systemctl",
                "--user",
                "show",
                "--property=DropInPaths",
                "--value",
                "--",
                unit,
            ],
            run,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if getattr(completed, "returncode", 1) != 0:
        return None
    try:
        # Shell-quoted by systemd where a path needs it, and an autostart unit's
        # `\x2d` does (LWSM-1429), so a plain split never matches that path.
        listed = shlex.split(getattr(completed, "stdout", "") or "")
    except ValueError:
        return None
    if str(path) in listed:
        return True
    # systemd spells the path from its own XDG_CONFIG_HOME, which may reach
    # the same folder through a symlink or `..` (LWSM-1461): the same file
    # is read, so compare files, not spellings.
    return any(_same_file(Path(entry), path) for entry in listed)


def _same_file(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def clear_drop_in(unit: str) -> UnitOutcome:
    """Remove this app's drop-in for `unit`, then reload — after a successful
    start, restart or stop (LWSM-1387), or one systemd rejected (L05-M3).

    Removing rather than rewriting returns the unit to exactly its packaged
    default (ADR-0003), so its next start at logon is its own. Nothing to
    remove is success with no reload. Only our own file is touched; the
    `<unit>.d` directory stays, since it may hold someone else's drop-ins.
    """
    try:
        path = drop_in_path(unit)
    except ValueError as exc:
        return UnitOutcome(ok=False, verb="stop", unit=unit, reason=why(exc))
    try:
        path.unlink()
    except FileNotFoundError:
        return UnitOutcome(ok=True, verb="daemon-reload", unit=unit)
    except OSError as exc:
        return UnitOutcome(
            ok=False,
            verb="stop",
            unit=unit,
            reason=Message(
                QT_TRANSLATE_NOOP("Core", "could not remove %1 (%2)"),
                DROP_IN_NAME,
                exc.strerror or exc,
            ),
        )
    reloaded = reload_user_manager()
    if reloaded.timed_out:
        # It may not have run, leaving the removed drop-in loaded; the file is
        # gone either way, so one more reload settles it (LWSM-1528).
        return reload_user_manager()
    return reloaded


def sweep_drop_ins() -> list[str]:
    """Remove this app's drop-in from every unit, then reload once (LWSM-1593).

    Called at start-up, before any verb of this session and only by the copy
    holding the single-instance claim, so no start of this copy is in flight: a
    drop-in found is one a crash, or a quit with a verb still out, left behind.
    A copy that is quitting gives up the claim before its last stop (LWSM-1668),
    so for a moment it may be that copy's; the restart then runs on the unit's
    own port.
    Left, it would hand `PORT` and `LWSM_MANAGED=1` to every later logon
    start of that unit. Only a regular file under our name is removed, as
    `clear_drop_in` removes it. Returns the units cleared.
    """
    try:
        folders = sorted(user_unit_dir().glob(f"*.d/{DROP_IN_NAME}"))
    except (OSError, RuntimeError) as exc:
        # RuntimeError: `Path.home()` with no HOME and no passwd entry.
        log.warning("could not look for leftover drop-ins: %s", exc)
        return []
    cleared: list[str] = []
    for path in folders:
        unit = path.parent.name.removesuffix(".d")
        try:
            if not _drivable(unit) or not stat.S_ISREG(path.lstat().st_mode):
                continue
            path.unlink()
        except OSError as exc:
            log.warning("could not remove the leftover %s: %s", path, exc)
            continue
        cleared.append(unit)
    if cleared:
        log.info("removed leftover drop-ins from %s", ", ".join(cleared))
        reloaded = reload_user_manager()
        if reloaded.timed_out:
            reloaded = reload_user_manager()
        if not reloaded.ok:
            log.warning(
                "systemd may still use the drop-ins just removed: %s", reloaded.reason
            )
    return cleared


# The `ActiveState` values that end a start: the unit is not running and is not
# about to be. `activating` and `reloading` are still on their way, and a slow
# start is not a failure (ADR-0004 § Slowness is not failure).
ENDED_STATES = frozenset({"failed", "inactive"})
# And the ones in which it is up, so that `start` has nothing to do. Not
# `activating`: a unit waiting for its next try, its port taken, reads so too.
UP_STATES = frozenset({"active", "reloading"})


def unit_state(unit: str, *, run: object = None) -> str | None:
    """A unit's `ActiveState` from `systemctl --user show`, or `None`. One not up
    whose start is still queued, behind a slow dependency say, is `activating`.

    The service-side counterpart of `Supervisor.exited()` (L6-M3): a verb's
    exit code says only that systemd accepted it, so a unit that crashes right
    after `start` is visible here and nowhere else. A query, not a verb, so it
    is not in `VERBS` and cannot change anything.

    `None` means unreadable, which is not evidence of anything.
    """
    if not _drivable(unit):
        return None
    try:
        completed = _run_systemctl(
            [
                "systemctl",
                "--user",
                "show",
                "--property=ActiveState,Job",
                "--",
                unit,
            ],
            run,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    lines = (getattr(completed, "stdout", "") or "").splitlines()
    said = dict(line.split("=", 1) for line in lines if "=" in line)
    state = said.get("ActiveState") or None
    if state in ENDED_STATES and said.get("Job"):
        # systemd names the job it still has to run for the unit (seen with
        # systemd 262, 2026-12-23).
        return "activating"
    return state
