"""Stopping a server this manager did not start — ADR-0004's foreign path.

Core; of Qt, only `message.py`'s marker, like `service.py`. LWSM-1301.

A server started by hand in a terminal is no systemd unit, so `service.py` has
no name to drive it by. ADR-0004 § Consequences sets the rule this module
implements: resolve the holder, enumerate its **descendants**, name the whole
set to the user, **re-enumerate after they confirm**, and signal exactly that
set through `psutil.Process` handles.

**A tree, never a group.** A foreign PID is usually not a group leader: its
group is the terminal job that launched it, which may hold the user's shell.
`os.killpg` would reach processes the user never saw named.

**Handles, never bare PIDs** (ADR-0003). A `psutil.Process` remembers its
`create_time`, and psutil 7.2.2's `_send_signal` raises `NoSuchProcess` when
the PID now names a different process. So a PID recycled between the dialog
and the signal is skipped rather than killed.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import psutil
from PySide6.QtCore import QT_TRANSLATE_NOOP

from lwsm import boundedpath
from lwsm.applog import get_logger
from lwsm.message import Message
from lwsm.service import SESSION_UNIT
from lwsm.supervisor import (
    GRACE_SECONDS,
    KILL_TIMEOUT_SECONDS,
    wait_until_gone,
)

log = get_logger(__name__)

# The poll waits while a holder's arguments are resolved, and a command line may name
# thousands of files, each a thread held for good if it is on a dead share.
MAX_ARGUMENTS_ASKED = 16


class TreeRefused(Exception):
    """The holder's tree cannot be offered for stopping; the message says why."""


@dataclass(frozen=True)
class Member:
    """One process in the tree, as the confirmation dialog shows it.

    `pid` and `started` together are the identity: a PID alone can be reused,
    and the re-enumeration after the dialog compares both.
    """

    pid: int
    started: float
    exe: str | None = None
    cmdline: str = ""


@dataclass(frozen=True)
class Tree:
    """The holder and its descendants, holder first."""

    members: tuple[Member, ...]
    handles: tuple[psutil.Process, ...] = field(compare=False, repr=False)

    def identity(self) -> frozenset[tuple[int, float]]:
        return frozenset((member.pid, member.started) for member in self.members)


# ADR-0004's identity for a process: its PID plus its `create_time`. The time
# is None where it cannot be read, which leaves the PID alone to compare.
type HolderIdentity = tuple[int, float | None]


def holder_identity(pid: int) -> HolderIdentity:
    """`pid` and its start time, read now (LWSM-1444).

    A disclosure is modal, and a holder that exits during it can have its PID
    reissued; the start time is what tells the two processes apart, as
    `Tree.identity` does for a foreign set.
    """
    try:
        return (pid, float(psutil.Process(pid).create_time()))
    except (psutil.Error, OSError):
        return (pid, None)


@dataclass(frozen=True)
class TreeOutcome:
    """What one stop did. `left` names what was still running at the end."""

    terminated: tuple[int, ...] = ()
    killed: tuple[int, ...] = ()
    refused: tuple[int, ...] = ()
    left: tuple[int, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.refused and not self.left


def _own_lineage() -> frozenset[int]:
    """This process and its ancestors: never part of a set we signal.

    Raises `TreeRefused` when the ancestors cannot be read: a guard shrunk to
    our own PID would let the set include the shell this manager runs under.
    """
    pids = {os.getpid()}
    try:
        pids.update(parent.pid for parent in psutil.Process().parents())
    except (psutil.Error, OSError) as exc:
        raise TreeRefused(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core", "this manager's own processes cannot be inspected (%1)"
                ),
                exc,
            )
        ) from None
    return frozenset(pids)


def _read_cgroup(pid: int) -> str:
    return Path(f"/proc/{pid}/cgroup").read_text(encoding="utf-8", errors="replace")


def _system_process(pid: int, read_cgroup: Callable[[int], str]) -> bool:
    """PID 1, or the user's own service manager: `service.SESSION_UNIT`'s
    rule for units, applied to a process (LWSM-1610). A cgroup that cannot
    be read is not evidence either way, and the dialog still asks."""
    if pid == 1:
        return True
    try:
        raw = read_cgroup(pid)
    except (OSError, ValueError):
        return False
    return any(
        SESSION_UNIT.match(line.strip().rsplit("/", 1)[-1]) for line in raw.splitlines()
    )


def enumerate_tree(
    holder_pid: int,
    *,
    process: Callable[[int], psutil.Process] | None = None,
    read_cgroup: Callable[[int], str] = _read_cgroup,
) -> Tree:
    """The holder and every descendant, read now.

    Raises `TreeRefused` rather than returning a partial set: a member whose
    start time cannot be read cannot be told apart from a later process that
    reuses its PID, and the dialog would show a set it cannot vouch for. Also
    for a set holding this manager, PID 1 or the user's service manager.
    """
    # Resolved here, not as the default: a default binds the function when
    # this module is defined, and a test patching psutil would never reach it.
    make = process if process is not None else psutil.Process
    try:
        holder = make(holder_pid)
        descendants = holder.children(recursive=True)
    except psutil.NoSuchProcess:
        raise TreeRefused(_already_stopped()) from None
    except (psutil.Error, OSError) as exc:
        raise TreeRefused(
            Message(
                QT_TRANSLATE_NOOP("Core", "its processes cannot be inspected (%1)"), exc
            )
        ) from None
    own = _own_lineage()
    members: list[Member] = []
    handles: list[psutil.Process] = []
    for proc in (holder, *descendants):
        # Before the lineage check: PID 1 is in it, and "this manager" would
        # misname it.
        if _system_process(proc.pid, read_cgroup):
            raise TreeRefused(
                Message(
                    QT_TRANSLATE_NOOP(
                        "Core",
                        "process %1 is part of the system or of your login "
                        "session, which this manager never stops",
                    ),
                    proc.pid,
                )
            )
        if proc.pid in own:
            raise TreeRefused(
                Message(
                    QT_TRANSLATE_NOOP("Core", "the set includes this manager itself")
                )
            )
        try:
            started = proc.create_time()
        except psutil.NoSuchProcess:
            continue  # exited while we looked: nothing to name or stop
        except (psutil.Error, OSError) as exc:
            raise TreeRefused(
                Message(
                    QT_TRANSLATE_NOOP("Core", "process %1 cannot be inspected (%2)"),
                    proc.pid,
                    exc,
                )
            ) from None
        members.append(
            Member(
                pid=proc.pid,
                started=started,
                exe=_ask(proc.exe),
                cmdline=" ".join(_ask(proc.cmdline) or ()),
            )
        )
        handles.append(proc)
    if not members:
        raise TreeRefused(_already_stopped())
    return Tree(members=tuple(members), handles=tuple(handles))


def _already_stopped() -> str:
    return Message(QT_TRANSLATE_NOOP("Core", "the server has already stopped"))


def _ask[T](question: Callable[[], T]) -> T | None:
    """A field the disclosure shows but identity does not need: None if hidden."""
    try:
        return question()
    except (psutil.Error, OSError):
        return None


def stop_tree(
    tree: Tree,
    *,
    grace: float = GRACE_SECONDS,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> TreeOutcome:
    """SIGTERM the set, wait `grace`, SIGKILL what is left of it.

    Exactly the confirmed set: nothing is re-enumerated here, because a process
    that joined the tree since the dialog is one the user never saw named.
    One that survives is reported in `left`, not chased.

    The same escalation as `Supervisor._escalate`, which signals a process
    group and re-enumerates it. That difference is intended; a change to the
    sequence or its timing belongs in both.
    """
    terminated: list[int] = []
    refused: list[int] = []
    for proc in tree.handles:
        try:
            proc.terminate()
            terminated.append(proc.pid)
        except psutil.NoSuchProcess:
            pass  # exited, or its PID now names someone else: either way, skip
        except psutil.Error:
            refused.append(proc.pid)
    log.info("asked processes to end: %r, refused by %r", terminated, refused)
    survivors = wait_until_gone(list(tree.handles), grace, clock, sleep)
    killed: list[int] = []
    for proc in survivors:
        try:
            proc.kill()
            killed.append(proc.pid)
        except psutil.NoSuchProcess:
            pass
        except psutil.Error:
            if proc.pid not in refused:
                refused.append(proc.pid)
    # Read afresh even when nothing was killed: a survivor whose kill() raised
    # NoSuchProcess exited in between, and is not left.
    left = wait_until_gone(
        survivors, KILL_TIMEOUT_SECONDS if killed else 0.0, clock, sleep
    )
    log.log(
        logging.WARNING if left else logging.INFO,
        "stopped processes: killed %r, still running %r",
        killed,
        [proc.pid for proc in left],
    )
    return TreeOutcome(
        terminated=tuple(terminated),
        killed=tuple(killed),
        refused=tuple(refused),
        left=tuple(proc.pid for proc in left),
    )


def looks_like(
    pid: int, project: Path, *, process: Callable[[int], psutil.Process] | None = None
) -> bool:
    """ADR-0004's "looks like this project" test, for the state shown on a row.

    True when the holder's executable, its working directory, or an absolute
    path on its command line lies inside the project. The command line is what
    names a project's script when an interpreter is the executable and the
    working directory is home — the shape XDG-autostart units run
    (measured 2026-10-02).

    **A display heuristic with no security value** (ADR-0004): `chdir()` is
    free, so nothing may be gated on this. Unreadable answers False.
    """
    make = process if process is not None else psutil.Process
    try:
        proc = make(pid)
    except psutil.Error:
        return False
    # Both sides resolved, as `scanner.bound_inside` does, so a project
    # registered through a symlink still matches (LWSM-1528). The kernel
    # reports `exe` and `cwd` already resolved, so only the project and the
    # arguments are, each with a time limit: a path on a dead network mount
    # held the poll for as long as the mount stayed down (LWSM-1589).
    root = boundedpath.resolve(project)
    if root is None:
        return False
    # An empty answer is not a path; resolved, it named this app's own folder.
    known = [path for path in (_ask(proc.exe), _ask(proc.cwd)) if path]
    if any(os.path.isabs(path) and _inside(path, root) for path in known):
        return True
    argv = _ask(proc.cmdline) or []
    # From 1: `argv[0]` names the program, which `exe` has already answered.
    paths = [argument for argument in argv[1:] if argument.startswith("/")]
    # Those written as inside the project first, so the limit does not cut them off.
    paths.sort(key=lambda path: not _inside(path, root))
    resolved = boundedpath.resolve_all(paths[:MAX_ARGUMENTS_ASKED])
    return any(_inside(path, root) for path in resolved.values())


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")
