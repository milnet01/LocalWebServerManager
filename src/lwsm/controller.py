"""The one object the UI talks to: polls the socket table, holds the statuses.

Core module — QtCore only, never QtWidgets (`docs/standards/coding-overrides.md § O1`),
so the whole poll loop is testable without a display. Contract:
`docs/specs/LWSM-1005-vertical-slice.md § 4.3`.
"""

from __future__ import annotations

import atexit
import contextlib
import logging
import os
import shutil
import sys
import threading
import time
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from concurrent.futures import Future
from dataclasses import dataclass, field, replace
from enum import StrEnum
from functools import partial
from pathlib import Path
from typing import NamedTuple, Protocol

from PySide6.QtCore import (
    QT_TRANSLATE_NOOP,
    QObject,
    QRunnable,
    Qt,
    QThreadPool,
    QTimer,
    Signal,
)

from lwsm import actions, boundedpath, browsers, compose, health, openlink
from lwsm.composewatch import ComposeWatch, Endpoint
from lwsm.configfile import clean_display_text, display_text
from lwsm.configfile import display_message as _cleaned
from lwsm.foreign import (
    HolderIdentity,
    Tree,
    TreeOutcome,
    holder_identity,
    looks_like,
    stop_tree,
)
from lwsm.logbuffer import LogSource
from lwsm.message import Message, counted, joined, why
from lwsm.ports import PortSnapshot, ProbeError, SupportsSnapshot, free_port
from lwsm.registry import (
    OVERRIDE_PORT_RANGE,
    USUAL_START_RANGE,
    PortFinding,
    ProjectRecord,
    port_claims,
)
from lwsm.service import (
    ENDED_STATES,
    UNIT_VERB_TIMEOUT_SECONDS,
    UP_STATES,
    UnitOutcome,
    clear_drop_in,
    describe_holder,
    drive_unit,
    is_user_manager,
    runs_in_unit,
    set_drop_in,
    unit_belongs_to,
    unit_for_pid,
    unit_is_missing,
    unit_state,
)
from lwsm.settings import DEFAULT_POLL_INTERVAL_MS
from lwsm.supervisor import (
    GRACE_SECONDS,
    KILL_TIMEOUT_SECONDS,
    ActionOutcome,
    ActionRun,
    AlreadyRunning,
    ComposeOutcome,
    ManagedProcess,
    PortAlreadyBound,
    SocketAlreadyBound,
    StopOutcome,
    docker_env,
    port_to_pass,
    run_docker,
)
from lwsm.trust import LauncherRefused, LauncherUntrusted, SupervisorError
from lwsm.usage import Usage, UsageSampler

log = logging.getLogger(__name__)


class _UnitTurns:
    """Whose turn it is to drive one unit.

    A start or restart waits for the verbs before it, so that the drop-in it writes
    is not removed by their clean-up. A stop counts from its click, or one still
    queued would run after the start clicked after it. A stop waits for nobody:
    systemd replaces a pending start by it, which ends the start's command too
    (systemctl(1), `--job-mode=`, whose default is `replace`)."""

    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._starting = False
        self._stopping = 0
        self._stops_asked = 0

    def ask(self, verb: str) -> int:
        """Taken at the click: how many stops had been asked for by then. Whoever asks
        for a stop goes through `stopping` later."""
        with self._changed:
            if verb == "stop":
                self._stops_asked += 1
                self._stopping += 1
            return self._stops_asked

    def stopped_since(self, asked: int) -> bool:
        with self._changed:
            return self._stops_asked != asked

    @contextlib.contextmanager
    def starting(self) -> Iterator[None]:
        with self._changed:
            self._changed.wait_for(lambda: not self._starting and not self._stopping)
            self._starting = True
        try:
            yield
        finally:
            with self._changed:
                self._starting = False
                self._changed.notify_all()

    @contextlib.contextmanager
    def stopping(self) -> Iterator[bool]:
        """The stop `ask` counted, now at work. Yields whether a start is too."""
        with self._changed:
            starting = self._starting
        try:
            yield starting
        finally:
            with self._changed:
                self._stopping -= 1
                self._changed.notify_all()

    def outlast_start(self) -> None:
        """For a stop, which holds back any new start: wait for one at work to end,
        which its command's own limit sees to."""
        with self._changed:
            self._changed.wait_for(
                lambda: not self._starting, UNIT_VERB_TIMEOUT_SECONDS
            )


_UNIT_TURNS: dict[str, _UnitTurns] = {}
_UNIT_TURNS_GUARD = threading.Lock()


def _unit_turns(unit: str) -> _UnitTurns:
    with _UNIT_TURNS_GUARD:
        return _UNIT_TURNS.setdefault(unit, _UnitTurns())


def _emit_or_log(report: Callable[[], None], gone: str, unreported: str) -> None:
    """Run a pool task's whole body so nothing can leave `QRunnable.run`.

    PySide6 swallows an exception escaping `run()` and emits nothing (verified
    against the pinned 6.11.1, LWSM-1069), which leaves the controller's
    in-flight mark set for the life of the process. `report` does the work and
    emits the answer; the work's own failures it turns into an answer. What
    reaches here is the emit failing:

    - `RuntimeError`: a task abandoned by `stop()` outlives the QApplication
      that owned every other QObject, so its signaller can be destroyed and
      `emit` raises `Signal source has been deleted`. Nobody is left to tell,
      so it is a debug line (`gone`).
    - Anything else is the residual failure this exists to prevent, and is a
      warning (`unreported`) because the app log sits at INFO (LWSM-1251,
      LWSM-1454).
    """
    try:
        report()
    except RuntimeError:
        log.debug(gone, exc_info=True)
    except BaseException:
        log.warning(unreported, exc_info=True)


# `design.md § State management`: "the snapshot carries its own budget: ≤ 250
# ms". Exceeding it is a performance regression, not a correctness one, so it
# is logged rather than refused — and logged at all because nothing measured it,
# so a regression was unobservable (LWSM-1275). Measured 2026-10-01: ~40 ms
# against 515 processes.
SNAPSHOT_BUDGET_SECONDS = 0.25

# An alias, not a second constant: `settings.py` owns the value so the file's
# default and the code's default cannot drift (LWSM-1018). The name stays
# because two test modules import it, and because "the interval a controller
# polls at" is what a reader of this module is looking for.
POLL_INTERVAL_MS = DEFAULT_POLL_INTERVAL_MS

# How long stop() will wait for an outstanding probe before giving up on it.
# Measured probe time on this machine is 33.4 ms mean over 10 calls, so this is
# roughly 60x headroom. It is a shutdown budget, not a watchdog: nothing here
# times out into a *state* (ADR-0004, "slowness is not failure") — the display
# stays stale, and only the app's ability to quit is bounded.
STOP_WAIT_MS = 2000

# How often a project with its health check on is asked for its page, and how
# many may be asked at once (LWSM-1034 § 4.2, the user 2026-10-07). Its own
# timer and pool: a slow server must never hold the one-second status poll.
HEALTH_INTERVAL_MS = 10_000
HEALTH_THREADS = 4
# How many Opens may ask at once whether their server speaks https (LWSM-1632).
# Not the health pool: Open would wait behind a slow server's check.
SCHEME_THREADS = 4

# How many `systemctl` starts, restarts and questions may be at work at once, and
# how many stops, which must not stand behind slow starts.
SERVICE_THREADS = 8
UNIT_STOP_THREADS = 8
# How many foreign stops may be at work at once, and how long a quit waits for them:
# the grace before SIGKILL and the wait after it, as for a server of our own. The
# user said yes to ending exactly those processes (ADR-0004).
TREE_STOP_THREADS = 8
TREE_STOP_WAIT_MS = int((GRACE_SECONDS + KILL_TIMEOUT_SECONDS + 1) * 1000)
# Enough for every Stop a user could have queued to begin at a quit.
_QUIT_THREADS = 64

# How many Compose projects may start or stop at once (LWSM-1628). Starting all
# at login or stopping all queues the rest.
COMPOSE_THREADS = 4
# How long a login start waits for Docker to say who holds a project's port. A
# reading may time out and be asked again a few times within it.
LOGIN_HOLD_SECONDS = 30
# Where a free-port search begins for a project with no port of its own: the
# usual range for a local web server, clear of the floor's registered services.
_SUGGEST_FROM = 8000

# Pools abandoned by stop() because their probe was still running. The list
# exists because ~QThreadPool calls waitForDone() with NO timeout, so letting
# one be destroyed reintroduces exactly the hang the budget above bounds.
#
# It does not make them immortal, and the comment here used to claim it did.
# CPython releases module globals at interpreter shutdown, which destroys these
# pools, which runs that unbounded wait — so holding them *defers* the hang to
# the last moment of the process rather than removing it. Measured before
# LWSM-1100: stop() returned in 0.10 s and the process took 4.16 s to exit
# behind a 4 s probe. `exit_without_waiting_for_abandoned_pools` is the half
# that actually bounds it; this list only keeps the pool alive until then.
_ABANDONED: list[QThreadPool] = []
# The objects an abandoned pool's worker emits on, each beside its pool.
_ABANDONED_EMITTERS: list[tuple[QThreadPool, tuple[QObject, ...]]] = []


def abandon_pool(pool: QThreadPool, *emitters: QObject) -> None:
    """Give up on a pool whose worker will not finish, without destroying it.

    `~QThreadPool` calls `waitForDone()` with NO timeout, so simply dropping the
    reference reintroduces exactly the hang the caller's budget just declined to
    take. Reparenting to nothing and holding it in `_ABANDONED` defers the
    destructor to interpreter shutdown, where
    `exit_without_waiting_for_abandoned_pools` is the half that actually bounds
    it.

    `emitters` are the objects the abandoned worker still emits on, and they
    need the same reparenting for a different reason (LWSM-1233). A signaller is
    a CHILD of the controller or window that made it, so that owner's destructor
    destroys it — possibly while the pool thread is inside `emit()`. That is a
    C++ use-after-free rather than an exception, so the task's own catch-all
    cannot see it; it covers only a signaller that was already gone before the
    emit began. Parentless, the signaller's lifetime follows the Python
    references to it. The running task holds one, and it must not be the last:
    the task is freed on its pool thread, and freeing a QObject there can
    deadlock (LWSM-1580), so `_ABANDONED_EMITTERS` holds another (LWSM-1637).

    Public because the window's rescan worker is a second pool with the same
    hazard (LWSM-1139), and a second hand-written copy of this dance is what
    `coding.md § 1.3` forbids — one that forgot the `setParent(None)` would
    look identical and hang on exit.
    """
    pool.setParent(None)
    _ABANDONED.append(pool)
    _ABANDONED_EMITTERS.append((pool, emitters))
    for emitter in emitters:
        emitter.setParent(None)


def wait_for_abandoned_pools(timeout_ms: int = STOP_WAIT_MS) -> int:
    """Reap abandoned pools that have gone idle. Returns how many are still live.

    The other half of the bound, for every caller that is **not** ending the
    process. `exit_without_waiting_for_abandoned_pools` is an `os._exit`, so it
    belongs to the entry point alone — which left this suite, and any future
    embedder or reload path, inheriting the unbounded wait in full (LWSM-1117).

    Two things were measured on 2026-08-07 while closing that, and both are
    worse than the report it came from:

    - The wait is not "~3.3 s", it is **unbounded**. A probe that genuinely
      never returns hung the interpreter indefinitely — killed at three minutes,
      main thread on a futex joining the pool thread. The suite escaped only
      because its fake probe happens to carry a 5 s timeout.
    - **Nothing at the Python level avoids it.** Dropping the reference, holding
      it, reparenting it, and invalidating the Shiboken wrapper were each tried
      against a truly stuck probe; all four hung identically. The C++ destructor
      joins the thread regardless, which is why the only bound is declining to
      run it — and why this function reaps rather than cancels. There is no
      Qt-level way to cancel a running `QRunnable`.

    So a caller that cannot exit the process must instead arrive at interpreter
    shutdown holding nothing. Call this once the work that was abandoned has had
    a chance to finish; a non-zero return means it has not, and that this process
    will block on exit.
    """
    for pool in list(_ABANDONED):
        # waitForDone per pool rather than one shared deadline: the budget is a
        # per-probe allowance, and the common case is a single pool.
        if pool.waitForDone(timeout_ms):
            _ABANDONED.remove(pool)
    # An idle pool's tasks are gone, so these go here, on the caller's thread.
    _ABANDONED_EMITTERS[:] = [
        held for held in _ABANDONED_EMITTERS if held[0] in _ABANDONED
    ]
    return len(_ABANDONED)


def _warn_about_unreaped_pools() -> None:
    """Say so, loudly, if a live abandoned pool reaches interpreter shutdown.

    Deliberately **not** a bound — it cannot be one, for the reason
    `wait_for_abandoned_pools` records: at this point the only escape is
    `os._exit`, and a library that ends the process here would be overriding an
    exit code it cannot see, which is precisely the LWSM-1100 failure (a pytest
    run truncated to 40 % and reported green).

    What it buys is diagnosis. Without it the symptom is a process that stops
    dead after its last line with no output at all — three probe cycles and a
    three-minute kill to identify, on 2026-08-07. With it, the reason is on
    stderr before the hang starts.
    """
    live = [pool for pool in _ABANDONED if pool.activeThreadCount()]
    if not live:
        return
    # print, not log: logging handlers may already be closed at this point, and
    # a message that gets swallowed here is the whole problem.
    print(
        f"lwsm: {len(live)} background task(s) never returned and were not reaped; "
        "this process will now block in ~QThreadPool, which has no timeout. "
        "An entry point should call exit_without_waiting_for_abandoned_pools; "
        "any other caller should call wait_for_abandoned_pools.",
        file=sys.stderr,
        flush=True,
    )


atexit.register(_warn_about_unreaped_pools)


def exit_without_waiting_for_abandoned_pools(code: int) -> None:
    """End the process now if `stop()` gave up on a probe. Otherwise return.

    `§ 6` promises that a probe which never returns leaves a **stale display**,
    and `stop()`'s budget delivers that much. What neither delivers is the
    exit: the abandoned pool is destroyed during interpreter shutdown, and
    `~QThreadPool` waits for its thread with no timeout. So the app quits when
    the stuck probe says so, which is the outcome the budget exists to prevent.

    There is no Qt-level way to cancel a running `QRunnable` or to keep a
    `QThreadPool` from waiting in its destructor, so the only thing that bounds
    this is declining to run the destructor at all. Called from `main` rather
    than from a hook inside `stop()`, because ending the process is the entry
    point's decision to make and not a core module's — and because `stop()` is
    called by every test fixture.

    Returns untouched on the ordinary path, where nothing was abandoned.
    """
    # A probe that finished after stop() gave up on it leaves an idle pool,
    # whose destructor returns at once. Only a pool still holding a thread is
    # worth skipping the interpreter's own cleanup for.
    _ABANDONED[:] = [pool for pool in _ABANDONED if pool.activeThreadCount()]
    if not _ABANDONED:
        return
    log.warning(
        "%d background task(s) never returned; exiting without waiting for them",
        len(_ABANDONED),
    )
    # os._exit skips every flush the interpreter would have done, including the
    # one that writes the line above.
    sys.stdout.flush()
    sys.stderr.flush()
    logging.shutdown()
    os._exit(code)


class ProjectStatus(StrEnum):
    RUNNING = "running"
    STOPPED = "stopped"
    # Not a third derived state: it means no observation is available — either
    # there is no port to look at, or no successful poll has completed yet.
    # Calling either "stopped" would assert something nobody looked at (§ O5).
    UNKNOWN = "unknown"
    # Neither of these is derived either: they are the optimistic overlay
    # (`design.md § State management`), which exists so a button feels
    # responsive and is discarded the moment probing disagrees.
    STARTING = "starting"
    STOPPING = "stopping"
    # ADR-0004's other four derived states (LWSM-1011). The values are the
    # ADR's names, which `design-look-and-feel.md` also uses for the tokens.
    RUNNING_WRONG_PORT = "running (wrong port)"
    RUNNING_FOREIGN = "running (foreign)"
    PORT_BLOCKED = "port blocked"
    FAILED = "failed"


# Every state in which a server is answering on the project's behalf: Stop,
# Restart and Open act on these. `RUNNING` is ADR-0004's `running (managed)`.
RUNNING_STATES = frozenset(
    {
        ProjectStatus.RUNNING,
        ProjectStatus.RUNNING_WRONG_PORT,
        ProjectStatus.RUNNING_FOREIGN,
    }
)


# What a Start or a Stop is heading toward. The overlay is discarded when a poll
# reports the state it was waiting for — NOT merely when a poll returns.
#
# The distinction is the whole of "there is no timeout on it: a slow start keeps
# the overlay until a poll disagrees". Clearing `starting` on the first derived
# `stopped` would discard it on the very next tick, since a server that has not
# finished binding reads as stopped — so a slow start would flicker straight back
# to `stopped` and the overlay would protect nothing.
#
# A start settles on any derived state that says it has ended, one way or
# another: a server answering (ours, on the wrong port, or someone else's), a
# blocked port, or a failure. A stop settles once the port is free. `port blocked`
# is not that: the supervisor lets go of its child before it signals it, so a
# server still shutting down reads as a stranger on the port (LWSM-1648). Who
# holds it once the stop has reported is `_over_from`'s to end.
_OVERLAY_SETTLES_ON = {
    ProjectStatus.STARTING: frozenset(
        {
            ProjectStatus.RUNNING,
            ProjectStatus.RUNNING_WRONG_PORT,
            ProjectStatus.RUNNING_FOREIGN,
            ProjectStatus.PORT_BLOCKED,
            ProjectStatus.FAILED,
        }
    ),
    ProjectStatus.STOPPING: frozenset({ProjectStatus.STOPPED}),
}

# What a row reads while its start is under way or has worked: a start that
# outlasted our wait has not failed (LWSM-1667).
_UNDER_WAY = _OVERLAY_SETTLES_ON[ProjectStatus.STARTING] | {ProjectStatus.STARTING}
# A unit's states once a restart has stopped the old server.
_STARTED_STATES = UP_STATES | {"activating"}

# The number of a snapshot that will never be sent: no evidence until it is known
# from when there is some.
_NO_SNAPSHOT_YET = sys.maxsize


# What a Compose project's own containers, serving a browser, make its row read
# (LWSM-1628 § 4.6).
_CONTAINED_STATES = frozenset({ProjectStatus.RUNNING, ProjectStatus.RUNNING_WRONG_PORT})


class SupportsSupervision(Protocol):
    """What `ProjectController` needs from a `Supervisor`.

    Declared so the fakes the tests inject are the contract rather than a
    duck-typing workaround the annotation contradicts — `ports.SupportsSnapshot`
    for the third time.
    """

    def start(
        self,
        project: Path,
        name: str,
        argv: list[str] | tuple[str, ...],
        port: int | None,
        browser: str | None = None,
        *,
        port_chosen: bool = False,
        socket: str | None = None,
    ) -> ManagedProcess: ...

    def check_launcher(
        self,
        resolved_project: Path,
        argv: tuple[str, ...],
        chosen_port: int | None = None,
    ) -> str | None: ...

    def preflight(self, port: int | None, socket: str | None = None) -> None: ...

    def compose_up(
        self,
        project: Path,
        name: str,
        argv: tuple[str, ...],
        port: int | None,
        on_done: Callable[[ComposeOutcome], None],
    ) -> None: ...

    def compose_up_running(self, project: Path) -> bool: ...

    def stop_compose_up(self, project: Path) -> None: ...

    def stop_async(
        self, project: Path, *, runs_containers: Callable[[], bool] | None = None
    ) -> Future[StopOutcome]: ...

    def running(self) -> Collection[Path]: ...

    def owns_pid(self, project: Path, pid: int) -> bool: ...

    def exited(self, project: Path) -> bool: ...

    def is_stopping(self, project: Path) -> bool: ...

    def log_path_for(self, project: Path, name: str) -> Path: ...

    def run_action(
        self,
        project: Path,
        name: str,
        label: str,
        argv: tuple[str, ...],
        port: int | None,
        browser: str | None = None,
        *,
        timeout: float,
        on_done: Callable[[ActionOutcome], None],
    ) -> ActionRun: ...

    @property
    def trust(self) -> SupportsTrust: ...


class SupportsTrust(Protocol):
    def confirm(self, project: Path, fingerprint: str) -> str | None: ...

    def save_again(self, project: Path) -> str | None: ...

    def revoke(self, project: Path) -> str | None: ...

    def confirm_command(self, project: Path, fingerprint: str) -> str | None: ...

    def is_command_confirmed(self, project: Path, fingerprint: str) -> bool: ...


@dataclass(frozen=True)
class HealthAnswer:
    """What a project's site said to its last health check (LWSM-1034 § 4.2).

    In memory only: it describes the server a few seconds ago, and a saved one
    would show a stale answer after a restart.
    """

    code: int | None  # None: no HTTP answer


# One running server: the port it was asked on, and its process's PID and start
# time.
type _Server = tuple[int, int, float]


def _health_page(record: ProjectRecord) -> str:
    """The page a health check asks for; None in the record means `/`."""
    return record.health_path or "/"


def _holder_phrase(holder: int | None) -> str:
    """Who holds a port, in words: the conflict warning's and the lookup's.

    ADR-0002's pre-flight: the holder is named, or reported as not inspectable.
    No PID covers another user's process, a listener on a network address only
    and two listeners on one port, and the refusal cannot tell them apart, so
    it asserts no owner (`design.md`, LWSM-1423). The program path and not
    the command line: a process chooses its own command line, and this is one
    line of text with no dialog around it to keep the two apart (LWSM-1013).
    """
    if holder is None:
        return Message(QT_TRANSLATE_NOOP("Core", "a process that cannot be inspected"))
    exe = describe_holder(holder).exe
    if exe is None:
        # Exited since the snapshot, or its program is unreadable to us.
        return Message(
            QT_TRANSLATE_NOOP("Core", "process %1, whose program could not be read"),
            holder,
        )
    return Message(QT_TRANSLATE_NOOP("Core", "%1 (PID %2)"), display_text(exe), holder)


# The most a row shows of a refusal, or of each thing a translatable one names.
# Longer than a name's bound, because it ends by saying what to do.
MAX_REFUSAL_CHARS = 1000


def _clean_refusal(text: str) -> str:
    text = clean_display_text(text)
    if len(text) <= MAX_REFUSAL_CHARS:
        return text
    return text[: MAX_REFUSAL_CHARS - 3] + "..."


def _reason(exc: Exception) -> str:
    """Why something was refused, cleaned for the row."""
    refused = isinstance(exc, LauncherRefused)
    return _cleaned(why(exc), _clean_refusal if refused else display_text)


def _about(name: str, said: str) -> str:
    """`said`, naming the project it is about."""
    return Message(QT_TRANSLATE_NOOP("Core", "%1: %2"), display_text(name), said)


def _verb_failed(verb: str, name: str, reason: str) -> str:
    """Why a start, restart or stop of `name` came to nothing."""
    values = (display_text(name), reason)
    if verb == "start":
        return Message(QT_TRANSLATE_NOOP("Core", "could not start %1: %2"), *values)
    if verb == "restart":
        return Message(QT_TRANSLATE_NOOP("Core", "could not restart %1: %2"), *values)
    return Message(QT_TRANSLATE_NOOP("Core", "could not stop %1: %2"), *values)


def _port_conflict(name: str, refusal: PortAlreadyBound) -> str:
    """The conflict warning: the pre-flight refusal, naming who is in the way."""
    return Message(
        QT_TRANSLATE_NOOP(
            "Core",
            "%1: port %2 is in use by %3 — free it, or change this project's port",
        ),
        name,
        refusal.port,
        _holder_phrase(refusal.holder),
    )


def _socket_conflict(name: str, refusal: SocketAlreadyBound) -> str:
    """`_port_conflict` for a project on a unix socket (LWSM-1020 § 4.5)."""
    return Message(
        QT_TRANSLATE_NOOP(
            "Core",
            "%1: %2 is in use by %3 — free it, or change this project's socket",
        ),
        name,
        display_text(refusal.path),
        _holder_phrase(refusal.holder),
    )


def _on_socket(record: ProjectRecord | None) -> bool:
    """Whether a message about the project's endpoint calls it a socket, not a port."""
    return record is not None and record.socket_path is not None


def _chosen_port(record: ProjectRecord) -> int | None:
    """The port the user set for `record`, or None. One kept on a socket project
    asks for nothing (LWSM-1020)."""
    return None if record.socket_path is not None else record.port_override


def _start_argv(record: ProjectRecord) -> tuple[str, ...] | str:
    """The argv a start of `record` runs, or why it cannot start (LWSM-1314).

    Shared by `start_project` and `launcher_check`, so a login start is
    vetted against the same command it will run. A stored command that cannot
    be split refuses rather than falling back to the detected launcher.
    """
    name = display_text(record.name)
    try:
        argv = record.effective_argv
    except ValueError as exc:
        return Message(
            QT_TRANSLATE_NOOP(
                "Core",
                "%1 was not started: its start command cannot be used, "
                "because %2 — change it with Start command… in its menu",
            ),
            name,
            why(exc),
        )
    if not argv:
        # An honest refusal rather than a guess. The launcher is a detected
        # field, so the answer is a rescan, and saying so is more use than
        # "failed to start".
        return Message(
            QT_TRANSLATE_NOOP("Core", "%1 has no launcher recorded — run Rescan first"),
            name,
        )
    return argv


@dataclass(frozen=True)
class RowView:
    """Everything one row renders.

    The UI reads this and nothing else, so MainWindow needs no copy of the
    records — `docs/design.md § Components` gives it no state of its own.
    """

    path: Path
    name: str
    # None for a project on a unix socket, as `open_port` is (LWSM-1020).
    effective_port: int | None
    status: ProjectStatus
    # Whether THIS manager spawned the process holding the port. `status` cannot
    # answer it: ADR-0004 classifies from the socket table, so a server someone
    # else started reads `running` exactly like one of ours. Open-in-browser is
    # gated on it (LWSM-1141).
    managed: bool = False
    # Whether that holder runs in the project's own systemd user unit
    # (ADR-0003's `running (managed)` for a service), which this app may have
    # started through systemd. Open reads the link file for it as for
    # `managed` (LWSM-1619). Only on a `running` row.
    own_unit: bool = False
    # The PID holding this project's effective port, when the kernel will name
    # it, or its declared port for a row re-adopted there (LWSM-1451).
    # `managed` says whether that holder is OURS; this says who it is at
    # all, which is what a foreign Stop needs to resolve a unit from and what
    # ADR-0004's disclosure is built out of (LWSM-1012). None when nothing holds
    # the port, or when the holder belongs to another user and cannot be named.
    holder_pid: int | None = None
    # Whether a stop is in flight for this project. Start is gated on it
    # (LWSM-1191): the supervisor refuses a Start issued inside that window, so
    # offering one produces an error from a control that looked available.
    # `status` cannot answer this — a stopping project's entry is popped before
    # the sequence begins, and where its port is unknown the overlay is dropped
    # on the very next poll.
    stopping: bool = False
    # Whether the supervisor holds a child for this project, so Stop and Restart
    # act on our own process rather than on whoever holds the port
    # (`ProjectController.stop_project`). Not `managed`, which is a fact about
    # the socket table and is dropped whenever that table cannot be read; this
    # needs no snapshot (LWSM-1295).
    supervised: bool = False
    # Whether the `starting` this row shows is a Start or Restart through its
    # systemd unit, which holds no child of ours and so ends only on evidence.
    # Stop stays usable on it, so the row always has a way out.
    service_start: bool = False
    # The user's own "do not show me this" flag, stored since LWSM-1007 and
    # read by nothing until LWSM-1185. Carried on the view rather than looked
    # up by the window, so the row has one source for everything it renders.
    hidden: bool = False
    # The desktop entry id of the browser this project's Open uses, or None for
    # the desktop default (LWSM-1187). Carried here for `hidden`'s reason: the
    # row renders it, so the row's one source should hold it. The id is not
    # resolved to a `Browser` here — that needs `browsers.py`'s scan of the
    # desktop, which is the window's to do once rather than the controller's to
    # repeat every poll.
    browser: str | None = None
    # Where the stored port came from, the sources that disagreed with it, and
    # whether the user's override is what the row shows instead (LWSM-1385
    # § 4.5). The row draws its warning and its detail from these three.
    port_from: PortFinding | None = None
    port_conflicts: tuple[PortFinding, ...] = ()
    port_overridden: bool = False
    # The port the project's own files give, which an override hides. The cell
    # shows it whenever the two differ (LWSM-1288).
    detected_port: int | None = None
    # Whether the effective port is the one the project was seen running on,
    # and that port whatever wins (LWSM-1038 § 4.5). True exactly when rung 2
    # of the effective port supplies it, so never beside `port_overridden`.
    port_confirmed: bool = False
    confirmed_port: int | None = None
    # The health check's switch and page, and the last answer to show (LWSM-1034
    # § 4.2). `health` is None whenever there is nothing to show — checking off,
    # no answer yet, or the row not reading `running`.
    health_check: bool = False
    health_path: str = "/"
    health: HealthAnswer | None = None
    # Started by a login launch (LWSM-1027).
    start_at_login: bool = False
    # Seconds since this row began reading `starting`, while it does; None
    # otherwise. ADR-0004 § Slowness is not failure: `starting` has no deadline
    # "and the UI shows the elapsed time" (LWSM-1402).
    starting_for: float | None = None
    # How long this project usually takes to come up, learned from its starts
    # (LWSM-1403); None until one has been seen.
    usual_start_seconds: int | None = None
    # Whether `open_port` is held by our own child's group or containers, so Open
    # has nobody to disclose. As `managed`, and on a `running (wrong port)` row
    # too, whose port is by definition one of ours. Never while nobody can look.
    open_port_is_ours: bool = False
    # Where Open goes (LWSM-1519): the effective port, except on a
    # `running (wrong port)` row, which by definition is not bound there. That
    # row names the one port our group holds where `localhost` reaches it,
    # chosen as `_port_seen_by_our_group` chooses, and None when no single
    # port can be named, so Open guesses nothing.
    open_port: int | None = None
    # The server's CPU and memory, summed over the holder and its descendants
    # (LWSM-1556). None unless the row reads a running state and its holder
    # could be sampled.
    usage: Usage | None = None
    # The record's custom actions as stored, and whether one of its commands
    # is running (LWSM-1029 § 4.5): the row builds its menu entries from the
    # first and disables its commands on the second.
    actions: tuple[str, ...] = ()
    action_running: bool = False
    # The unix socket path that decides this project's state in place of a
    # port, or None for a TCP project (LWSM-1020).
    socket_path: str | None = None
    # Whether Docker runs it: `supervised` is then about its containers, which
    # Stop reaches whatever the port says (LWSM-1628).
    in_docker: bool = False


def _stoppable(row: RowView) -> bool:
    """A row Stop all may stop: a server this app runs (LWSM-1035), as its own Stop
    would. Also one still starting, through its unit too, or whose port another has,
    or that nobody can look at: left alone it could come up after the user was told
    that all had been stopped. Never one that reads `stopped`, such as a Compose
    project with only its database up: the user is shown nothing to stop there."""
    starting = row.status is ProjectStatus.STARTING
    may_run = starting or row.status in (
        *RUNNING_STATES,
        ProjectStatus.FAILED,
        ProjectStatus.UNKNOWN,
    )
    ours = row.managed or row.supervised or (starting and row.service_start)
    return may_run and ours


def _port_seen_by_our_group(record: ProjectRecord, ours: frozenset[int]) -> int | None:
    """Which of the ports our group holds is this project's (LWSM-1038 § 4.3).

    The effective port, else the declared one, else the only port held. Two or
    more unrelated ports are ambiguous and give None: guessing between a dev
    server and its websocket port would store a wrong fact under a word that
    claims certainty.

    None for a project on a unix socket: a TCP port its child holds is the
    wrong-port case, never this project's port (LWSM-1020 § 4.4).
    """
    if record.socket_path is not None:
        return None
    for port in (record.effective_port, record.port):
        if port is not None and port in ours:
            return port
    if len(ours) == 1:
        (only,) = ours
        return only
    return None


@dataclass(frozen=True)
class _Resolved:
    """Who the snapshot's holders are, asked on the pool thread (LWSM-1401).

    `units` maps each holder PID of an effective port to its systemd user unit,
    and `bindings` holds ADR-0003's answer for each (unit, project) pair not
    already known. `looks` holds ADR-0004's "looks like this project" answer
    for each (holder, project) pair `_classify` may ask about, which reads
    `/proc/<pid>/exe`, `cwd` and `cmdline` (LWSM-1450). All ask the OS —
    `/proc` and `systemctl`, up to `ADOPTION_TIMEOUT_SECONDS` — so none may run
    in the classification slot (review-code 2026-10-08 L02-M1).

    `usage` holds each of those holders' CPU and memory (LWSM-1556), read
    from `/proc` here for the same reason.
    """

    units: Mapping[int, str | None] = field(default_factory=dict)
    bindings: Mapping[tuple[str, Path], bool] = field(default_factory=dict)
    looks: Mapping[tuple[int, Path], bool] = field(default_factory=dict)
    usage: Mapping[int, Usage] = field(default_factory=dict)
    # Projects for which `_may_hold_by_compose` is true (LWSM-1633).
    maybe_in_docker: frozenset[Path] = frozenset()


def _held_by(record: ProjectRecord, snapshot: PortSnapshot) -> tuple[bool, int | None]:
    """Whether something holds the record's endpoint, and who, if named.

    A port counts only where `localhost` reaches it; a unix socket has one
    address and no such question (LWSM-1020 § 4.4).
    """
    if record.socket_path is not None:
        held = snapshot.socket_bound(record.socket_path)
        return held, snapshot.socket_holder(record.socket_path) if held else None
    port = record.effective_port
    if port is None:
        return False, None
    held = snapshot.answers_localhost(port)
    return held, snapshot.holder(port) if held else None


def _declared_holder(record: ProjectRecord, snapshot: PortSnapshot) -> int | None:
    """Who holds the record's declared port, where ADR-0004 asks about it.

    Only when the effective port answers nobody and the declared one differs
    and answers localhost: a restarted manager re-adopts a project still on
    its hard-coded port there (ADR-0004; LWSM-1201). Never for a project on a
    unix socket, whose effective port is None.
    """
    port = record.effective_port
    declared = record.port
    if port is None or declared is None or declared == port:
        return None
    if snapshot.answers_localhost(port) or not snapshot.answers_localhost(declared):
        return None
    return snapshot.holder(declared)


def _runs_a_script(record: ProjectRecord) -> bool:
    """Whether a shell script is the project's start command: `./start.sh`, or
    one the user typed, such as `bash up.sh`."""
    try:
        return any(word.endswith(".sh") for word in record.effective_argv[:2])
    except ValueError:
        return False


def _bound_unit(record: ProjectRecord) -> str | None:
    """The unit the scanner bound, where a start goes through it: not once the user
    chose a command of their own, which wins (ADR-0005, LWSM-1641)."""
    return record.unit if record.launcher_override is None else None


def _may_hold_by_compose(record: ProjectRecord, snapshot: PortSnapshot) -> bool:
    """Whether to ask Docker about a project with a start script of its own, which
    may have run `docker compose up` (LWSM-1628 § 4.10).

    Docker's process holds a container's port and cannot be named, so all of this
    is needed: such a script, its port held by nobody that can be named, and a
    Compose file in its folder. The file is looked for last, and not on a folder
    that does not answer.
    """
    if _bound_unit(record) is not None or record.socket_path is not None:
        return False
    if not _runs_a_script(record):
        return False
    held = next(
        (
            port
            for port in (record.effective_port, record.port)
            if port is not None and snapshot.answers_localhost(port)
        ),
        None,
    )
    return (
        held is not None
        and snapshot.holder(held) is None
        and boundedpath.resolve(record.path) is not None
        and bool(compose.compose_files(record.path))
    )


def _resolve_holders(
    records: list[ProjectRecord],
    adopted: Mapping[Path, str],
    known: frozenset[tuple[str, Path]],
    snapshot: PortSnapshot,
    sampler: UsageSampler | None = None,
) -> _Resolved:
    """`_Resolved` for the holders `_classify` will ask about.

    The same holders it reads: the one on each record's endpoint, when it is
    held (`_held_by`), and else the declared port's. An unreadable
    binding is left out rather than stored, so it is asked again on the next
    poll. Contained per record, so one holder that raises costs only its own
    row its answers; a "looks like" left out reads as False. A sampler that
    raises costs every row its usage figure and nothing else.
    """
    units: dict[int, str | None] = {}
    holders: list[int] = []
    bindings: dict[tuple[str, Path], bool] = {}
    looks: dict[tuple[int, Path], bool] = {}
    maybe_in_docker: set[Path] = set()

    def ask_looks(holder: int, project: Path) -> None:
        try:
            looks[(holder, project)] = looks_like(holder, project)
        except Exception:
            log.warning(
                "could not tell whether %s looks like %s",
                holder,
                project,
                exc_info=True,
            )

    for record in records:
        try:
            if _may_hold_by_compose(record, snapshot):
                maybe_in_docker.add(record.path)
        except Exception:
            log.warning("could not look for a Compose file", exc_info=True)
        held, holder = _held_by(record, snapshot)
        if not held:
            declared = _declared_holder(record, snapshot)
            if declared is not None:
                holders.append(declared)
                ask_looks(declared, record.path)
            continue
        if holder is None:
            continue
        holders.append(holder)
        ask_looks(holder, record.path)
        try:
            if holder not in units:
                units[holder] = unit_for_pid(holder)
            unit = units[holder]
            if unit is None or unit in (record.unit, adopted.get(record.path)):
                continue
            key = (unit, record.path)
            if key in known or key in bindings:
                continue
            belongs = unit_belongs_to(unit, record.path)
        except Exception:
            log.warning(
                "could not tell whose unit holds %s", record.endpoint, exc_info=True
            )
            continue
        if belongs is not None:
            bindings[key] = belongs
    usage: dict[int, Usage] = {}
    if sampler is not None:
        try:
            usage = sampler.sample(holders)
        except Exception:
            log.warning("could not sample the servers' CPU and memory", exc_info=True)
    return _Resolved(units, bindings, looks, usage, frozenset(maybe_in_docker))


class _SnapshotSignals(QObject):
    done = Signal(object, object)  # PortSnapshot, _Resolved | None
    failed = Signal(object)


class _SnapshotTask(QRunnable):
    """Takes one snapshot on a pool thread and reports it back by signal.

    The signals live on a composed QObject because QRunnable is not one:
    `issubclass(QRunnable, QObject)` is False under the pinned PySide6 6.11.1,
    and a Signal declared directly on a QRunnable subclass has no `emit`.

    That signaller belongs to the **controller**, not to this task, and is
    reused for every poll. Owning one per task meant it had to outlive `run()`
    for the queued emission to survive — which forced `setAutoDelete(False)`,
    and `QThreadPool.start()` has already transferred ownership to C++, so
    nothing on the Python side could ever free the task afterwards: one task
    and one signaller retained per tick for the life of the process
    (LWSM-1099). A controller-owned signaller lets the pool delete each task
    the moment `run()` returns, which is what `autoDelete` is for.
    """

    def __init__(
        self,
        probe: SupportsSnapshot,
        signals: _SnapshotSignals,
        resolve: Callable[[PortSnapshot], _Resolved] | None = None,
        sockets: Collection[str] = (),
    ) -> None:
        super().__init__()
        self._probe = probe
        self.signals = signals
        self._resolve = resolve
        self._sockets = sockets

    def _resolved(self, snapshot: PortSnapshot) -> _Resolved | None:
        """The holders' units, here on the pool thread rather than in the slot.

        A resolver that fails yields an empty answer, never None: None tells
        the slot to resolve on the GUI thread, which is the thing this exists
        to prevent. With nothing resolved, a holder reads as in no unit.
        """
        if self._resolve is None:
            return None
        try:
            return self._resolve(snapshot)
        except BaseException:
            log.warning("could not resolve the port holders' units", exc_info=True)
            return _Resolved()

    def run(self) -> None:
        _emit_or_log(
            self._report,
            "port probe ended with no live signaller",
            "the port probe ended without reporting",
        )

    def _report(self) -> None:
        # The probe's own failure becomes a `failed` signal, so the emit is the
        # only thing that can still escape.
        try:
            started = time.monotonic()
            snapshot = self._probe.snapshot(self._sockets)
            elapsed = time.monotonic() - started
            if elapsed > SNAPSHOT_BUDGET_SECONDS:
                log.warning(
                    "the port snapshot took %.0f ms, over its %.0f ms budget",
                    elapsed * 1000,
                    SNAPSHOT_BUDGET_SECONDS * 1000,
                )
        except ProbeError as exc:
            self.signals.failed.emit(exc)
        except BaseException as exc:
            # As wide as the language allows rather than as wide as the failures
            # predicted: nothing may leave `run()` (see `_emit_or_log`).
            log.exception("the port probe raised an unexpected exception")
            failure = ProbeError(
                Message(
                    QT_TRANSLATE_NOOP("Core", "the port probe failed: %1: %2"),
                    type(exc).__name__,
                    why(exc),
                )
            )
            failure.__cause__ = exc
            self.signals.failed.emit(failure)
        else:
            self.signals.done.emit(snapshot, self._resolved(snapshot))


@dataclass(frozen=True)
class _Upkeep:
    """What one tick's process work found, delivered to the GUI thread.

    `reaped`: projects whose slot the supervisor released this tick, because
    their whole group exited on its own. `gone`: projects whose launcher
    exited and whose group is gone too — the walk that answers it visits every
    process on the machine (LWSM-1389).
    """

    reaped: frozenset[Path] = frozenset()
    gone: frozenset[Path] = frozenset()


def _do_upkeep(
    supervisor: SupportsSupervision, adopted_logs: tuple[tuple[Path, str], ...]
) -> _Upkeep:
    """The poll's process work, on a pool thread (review-code 2026-10-08
    L01-M1, L01-M2): reap, then rotate, then find the gone groups.

    **Reap** (LWSM-1165): only `start()` inserted and only `stop()` popped, so
    a launcher that died by itself kept its slot for the session — Stop and
    Restart greyed out, every Start raising `AlreadyRunning`.
    `Supervisor.reap_exited` decides what is safe to release. First, so a log
    about to be released is not rotated on the way out.

    **Rotate** (LWSM-1136): `design.md § Observability` caps each log with one
    rotation, and a method with no caller is not a cap. A row reading `running`
    that this session did not start has a log nothing else holds, so it is
    rotated by path (review-code 2026-10-01 L3-M5).

    Every method beyond `SupportsSupervision` is reached through `getattr`: a
    supervision fake need not have it, and requiring it would rewrite every
    fixture to no purpose. Each step is contained, per project where there are
    several, so one unreadable log cannot stop the others being capped.
    """
    reaped: set[Path] = set()
    reap = getattr(supervisor, "reap_exited", None)
    if reap is not None:
        try:
            reaped.update(reap() or ())
        except Exception:
            log.warning("could not release exited projects", exc_info=True)

    try:
        # Read once and contained: a raise after the reap released slots
        # would otherwise replace the whole result and lose it (LWSM-1454).
        running = tuple(supervisor.running())
    except Exception:
        log.warning("could not list the running projects", exc_info=True)
        return _Upkeep(frozenset(reaped))

    rotate = getattr(supervisor, "rotate_if_needed", None)
    if rotate is not None:
        for path in running:
            try:
                rotate(path)
            except Exception:
                log.warning("could not rotate the log for %s", path, exc_info=True)
    rotate_at = getattr(supervisor, "rotate_log_at", None)
    if rotate_at is not None:
        managed = set(running)
        for path, name in adopted_logs:
            if path in managed:
                continue
            try:
                rotate_at(path, name)
            except Exception:
                log.warning("could not rotate the log for %s", path, exc_info=True)

    # ADR-0004's "own child" is the group: a wrapper that forks its server and
    # exits is not gone while the server binds (LWSM-1389). A fake with no
    # `group_alive` lets the launcher's exit decide, as before.
    gone: set[Path] = set()
    group_alive = getattr(supervisor, "group_alive", None)
    for path in running:
        try:
            if not supervisor.exited(path):
                continue
            if group_alive is None or not group_alive(path):
                gone.add(path)
        except Exception:
            log.warning("could not tell whether %s is gone", path, exc_info=True)
    return _Upkeep(frozenset(reaped), frozenset(gone))


class _UpkeepSignals(QObject):
    done = Signal(object, object)  # _Upkeep, whether a snapshot follows


class _UpkeepTask(QRunnable):
    """`_do_upkeep` on its own pool, reporting back by signal.

    Its own one-thread pool rather than the snapshot's, because LWSM-1136 ran
    the rotation BEFORE the poll's in-flight guard: a log cap that lapses
    whenever the socket table is slow is not a cap. And the snapshot is
    started from this task's slot rather than beside it, so a slot the reap
    released is known before the snapshot that would otherwise read it as
    `stopped` (L6-H1).

    Wrapped whole for `_SnapshotTask`'s reason: an exception escaping `run()`
    is swallowed and nothing is emitted, which here would leave the upkeep in
    flight, and so the poll skipped, for the life of the process.
    """

    def __init__(
        self, work: Callable[[], _Upkeep], snapshot_next: bool, signals: _UpkeepSignals
    ) -> None:
        super().__init__()
        self._work = work
        self._snapshot_next = snapshot_next
        self._signals = signals

    def run(self) -> None:
        _emit_or_log(
            self._report,
            "the poll's upkeep ended with no live signaller",
            "the poll's upkeep ended without reporting",
        )

    def _report(self) -> None:
        try:
            upkeep = self._work()
        except BaseException:
            log.warning("the poll's process work failed", exc_info=True)
            upkeep = _Upkeep()
        self._signals.done.emit(upkeep, self._snapshot_next)


class _HealthSignals(QObject):
    # path, endpoint, page, answer, server (`_server_on`), whether it speaks https
    done = Signal(object, object, object, object, object, object)


class _HealthTask(QRunnable):
    """One health check on a pool thread (LWSM-1034 § 4.2).

    `_SnapshotTask`'s two layers, for its reason: PySide6 swallows an exception
    escaping `run()` and emits nothing, which here would leave the project's
    in-flight mark set and it would never be asked again. A defect inside
    `ask` is therefore logged and delivered as "no answer to show".
    """

    def __init__(
        self,
        path: Path,
        endpoint: int | str,
        page: str,
        signals: _HealthSignals,
        *,
        server: _Server | None,
        https: bool | None,
    ) -> None:
        super().__init__()
        self._path = path
        self._endpoint = endpoint
        self._page = page
        self._signals = signals
        self._server = server
        self._https = https

    def run(self) -> None:
        _emit_or_log(
            self._report,
            "health check ended with no live signaller",
            "the health check ended without reporting",
        )

    def _report(self) -> None:
        https: bool | None = None
        answer: HealthAnswer | None = None
        try:
            if isinstance(self._endpoint, str):
                code = health.ask_socket(self._endpoint, self._page)
            else:
                reply = health.ask(self._endpoint, self._page, https=self._https)
                code, https = reply.code, reply.https
            answer = HealthAnswer(code)
        except BaseException:
            log.warning("the health check raised unexpectedly", exc_info=True)
        self._signals.done.emit(
            self._path, self._endpoint, self._page, answer, self._server, https
        )


class _SchemeSignals(QObject):
    # path, port, server (`_server_on`), whether it speaks https or None
    done = Signal(object, object, object, object)


class _SchemeTask(QRunnable):
    """Asks one server whether it speaks https, for Open (LWSM-1632).

    `_HealthTask`'s two layers, for its reason: Open is waiting for the answer,
    so a defect inside `speaks_https` is delivered as no clear answer.
    """

    def __init__(
        self, path: Path, port: int, server: _Server | None, signals: _SchemeSignals
    ) -> None:
        super().__init__()
        self._path = path
        self._port = port
        self._server = server
        self._signals = signals

    def run(self) -> None:
        _emit_or_log(
            self._report,
            "the https question ended with no live signaller",
            "the https question ended without reporting",
        )

    def _report(self) -> None:
        https: bool | None = None
        try:
            https = health.speaks_https(self._port)
        except BaseException:
            log.warning("the https question raised unexpectedly", exc_info=True)
        self._signals.done.emit(self._path, self._port, self._server, https)


class _ActionSignals(QObject):
    """A stop finishing on a worker thread, delivered to the GUI thread.

    `Supervisor.stop_async` returns a `concurrent.futures.Future`, whose
    done-callback runs on the executor's thread. Emitting a Qt signal from a
    `QObject` that lives on the GUI thread is what marshals it back — Qt queues
    a cross-thread emission, which is the same arrangement `_SnapshotSignals`
    uses and the reason a widget is never touched from the worker.
    """

    stopped = Signal(object, object)  # path, StopOutcome | Exception


class _CommandSignals(QObject):
    """A custom command ending on its watcher thread, delivered to the GUI
    thread the way `_ActionSignals` delivers a server's stop (LWSM-1029 § 4.6).
    The two are unrelated: "action" there is Start, Stop and Restart."""

    finished = Signal(object, str, object)  # path, label, ActionOutcome


class _ServiceSignals(QObject):
    """A `systemctl` verb, or a foreign tree stop, finishing on a worker thread,
    delivered to the GUI."""

    # path, UnitOutcome, the action it was for (`_ServiceTask.action`). Also
    # carries a foreign tree stop (`_TreeStopTask`), which has no unit: its
    # `UnitOutcome.unit` is "".
    done = Signal(object, object, object)
    state = Signal(object, object)  # path, ActiveState or None


class _ServiceTask(QRunnable):
    """One `systemctl --user` verb, off the GUI thread.

    ADR-0003 keeps a five-second stop grace off the UI thread; this can wait out
    a unit's whole `TimeoutStopSec`, so the same rule applies with more reason.

    The body is wrapped whole because PySide6 SWALLOWS an exception escaping
    `run()` and emits nothing (`CLAUDE.md`) — which here would leave the overlay
    set for the rest of the session, the shape LWSM-1069 records.
    """

    def __init__(
        self,
        path: Path,
        verb: str,
        unit: str,
        signals: _ServiceSignals,
        port: int | None = None,
        bind_to: Path | None = None,
        action: int | None = None,
        quitting: threading.Event | None = None,
        conflict: Exception | None = None,
        begun: threading.Event | None = None,
    ) -> None:
        super().__init__()
        self._path = path
        self._verb = verb
        self._unit = unit
        self._signals = signals
        self._port = port
        self._bind_to = bind_to
        # Reported back, so that a result can be told from a later click's.
        self._action = action
        self._quitting = quitting
        # The stranger the pre-flight named on the project's port or socket.
        self._conflict = conflict
        # Set as its verb is sent, so only where no quit came first.
        self._begun = begun
        self._turns = _unit_turns(unit)
        self._asked = self._turns.ask(verb)
        self._bound = False

    def _drive(self, *, over_a_start: bool = False) -> UnitOutcome:
        """The verb with this app's drop-in around it (LWSM-1028).

        Written before a start or restart, so `PORT` and `LWSM_MANAGED` reach a
        unit systemd starts in its own environment; removed after any successful
        verb, so the unit's next start at logon is its own default (user,
        2026-10-02). After a start that is safe because systemd read the file
        when it started the unit, so the running server keeps its port; and it
        is what keeps a unit still running when the app quits from carrying the
        app's port into its next logon start (LWSM-1387). A verb systemd
        rejected clears it too, since nothing is starting (user, 2026-10-10,
        L05-M3); any other failure keeps it, because a `systemctl start` that
        timed out here may still be starting the unit (user, 2026-10-07). A
        drop-in that cannot be written, or that systemd did not load, stops the
        start, and `set_drop_in` removes what it wrote (LWSM-1449).

        A unit found from the port's holder rather than bound by the scanner is
        checked first (`bind_to`), on this worker because it asks `systemctl`.

        A start or restart also names the project's Open link file in the
        drop-in, as a launcher start names it in the child's environment
        (LWSM-1619, ADR-0006). Its directory is removed once nothing runs to
        write there: after a stop systemd finished, and after a start that
        started nothing.
        """
        if self._bind_to is not None:
            refusal = self._binding_refusal(self._bind_to)
            if refusal is not None:
                return refusal
            self._bound = True
        starting = self._verb in ("start", "restart")
        if self._conflict is not None and unit_state(self._unit) not in UP_STATES:
            # Where the unit is already up, systemd has nothing to start.
            return UnitOutcome(
                ok=False,
                verb=self._verb,
                unit=self._unit,
                reason=why(self._conflict),
                conflict=self._conflict,
            )
        if starting:
            prepared = set_drop_in(
                self._unit, self._port, open_url_file=openlink.prepare(self._path)
            )
            if not prepared.ok:
                openlink.discard(self._path)
                return UnitOutcome(
                    ok=False,
                    verb=self._verb,
                    unit=self._unit,
                    reason=prepared.reason,
                )
        if starting and self._turns.stopped_since(self._asked):
            # A Stop was asked for after it. Told as a start systemd refused.
            outcome = UnitOutcome(
                ok=False,
                verb=self._verb,
                unit=self._unit,
                reason=Message(
                    QT_TRANSLATE_NOOP("Core", "a later Stop took its place")
                ),
                rejected=True,
            )
        elif starting and self._quit_came():
            # Asked again here: a relaunched copy may have swept the drop-in away,
            # and the server would come up without its port.
            outcome = UnitOutcome(
                ok=False,
                verb=self._verb,
                unit=self._unit,
                reason="the app was quit first",
                rejected=True,
            )
        else:
            if self._begun is not None:
                self._begun.set()
            outcome = drive_unit(self._verb, self._unit)
        if over_a_start:
            # Again, for a start sent just after the first; a unit already
            # stopped answers at once. Then the clean-up is after that start's.
            self._turns.outlast_start()
            again = drive_unit(self._verb, self._unit)
            # systemd may have forgotten a unit the first stop ended, and refuse.
            if again.ok or not outcome.ok or unit_state(self._unit) not in ENDED_STATES:
                outcome = again
        if outcome.ok or outcome.rejected:
            cleared = clear_drop_in(self._unit)
            if not cleared.ok:
                # The verb's own outcome is what is reported; the leftover
                # file is logged for whoever reads why the unit still sees
                # LWSM_MANAGED at its next logon start.
                log.warning(
                    "%s of %s ended but its drop-in remains: %s",
                    self._verb,
                    self._unit,
                    cleared.reason,
                )
        # `systemctl stop` returns once the unit has stopped, and a start
        # systemd rejected started nothing. A verb that timed out may still
        # be running, so its server may still use the link.
        if (outcome.ok and not starting) or (outcome.rejected and starting):
            openlink.discard(self._path)
        return outcome

    def _quit_came(self) -> bool:
        return self._quitting is not None and self._quitting.is_set()

    def _binding_refusal(self, project: Path) -> UnitOutcome | None:
        """ADR-0003's binding rule for an adopted unit, or None when it holds."""
        belongs = unit_belongs_to(self._unit, project)
        if belongs:
            return None
        if belongs is False and self._verb == "start" and unit_is_missing(self._unit):
            return UnitOutcome(
                ok=False,
                verb=self._verb,
                unit=self._unit,
                reason="systemd no longer knows it",
                unbound=True,
                missing=True,
            )
        reason = (
            Message(
                QT_TRANSLATE_NOOP(
                    "Core", "could not read %1 to check it belongs to this project"
                ),
                self._unit,
            )
            if belongs is None
            else Message(
                QT_TRANSLATE_NOOP(
                    "Core",
                    "the server runs inside %1, whose unit file, folder "
                    "and command all lie outside this project, so it was left alone",
                ),
                self._unit,
            )
        )
        return UnitOutcome(
            ok=False, verb=self._verb, unit=self._unit, reason=reason, unbound=True
        )

    def run(self) -> None:
        _emit_or_log(
            self._report,
            "service verb ended with no live signaller",
            "a service verb ended without reporting",
        )

    def _report(self) -> None:
        try:
            stopping = self._verb == "stop"
            turn = self._turns.stopping() if stopping else self._turns.starting()
            with turn as over_a_start:
                # A Stop still queued at the quit is carried out; a start that has
                # not begun is not wanted any more.
                if not stopping and self._quit_came():
                    log.info("quit before systemctl %s %s", self._verb, self._unit)
                    return
                outcome = self._drive(over_a_start=bool(over_a_start))
        except BaseException as exc:
            log.warning("systemctl %s %s raised", self._verb, self._unit, exc_info=True)
            outcome = UnitOutcome(
                ok=False, verb=self._verb, unit=self._unit, reason=why(exc)
            )
        if self._bound:
            outcome = replace(outcome, bound=True)
        log.info(
            "systemctl %s %s for %s: %s",
            self._verb,
            self._unit,
            display_text(self._path.name),
            "done" if outcome.ok else f"failed, {display_text(outcome.reason)}",
        )
        self._signals.done.emit(self._path, outcome, self._action)


class _UnitStateTask(QRunnable):
    """One `unit_state`, off the GUI thread (L6-M3).

    Wrapped whole for `_ServiceTask`'s reason; an unreadable state is `None`,
    which the slot treats as no evidence.
    """

    def __init__(self, path: Path, unit: str, signals: _ServiceSignals) -> None:
        super().__init__()
        self._path = path
        self._unit = unit
        self._signals = signals

    def run(self) -> None:
        _emit_or_log(
            self._report,
            "unit state ended with no live signaller",
            # Otherwise `_unit_checks_in_flight` keeps the path unexplained.
            "a unit state check ended without reporting",
        )

    def _report(self) -> None:
        try:
            state = unit_state(self._unit)
        except BaseException:
            log.warning("could not read %s's state", self._unit, exc_info=True)
            state = None
        self._signals.state.emit(self._path, state)


class _TreeStopTask(QRunnable):
    """ADR-0004's foreign stop, off the GUI thread (LWSM-1301).

    It waits out a grace period, so the GUI-thread rule `_ServiceTask` states
    applies. Reports through `_ServiceSignals.done` as a `UnitOutcome` naming
    no unit, so success and failure read as the service path's do. Wrapped
    whole for `_ServiceTask`'s reason.
    """

    def __init__(
        self,
        path: Path,
        tree: Tree,
        signals: _ServiceSignals,
        action: int | None = None,
        *,
        still_held: Callable[[], str | None] = lambda: None,
    ) -> None:
        super().__init__()
        self._path = path
        self._tree = tree
        # What is still held once the set has ended, as a sentence, or None.
        self._still_held = still_held
        self._signals = signals
        self._action = action

    def run(self) -> None:
        _emit_or_log(
            self._report,
            "a foreign stop ended with no live signaller",
            "a foreign stop ended without reporting",
        )

    def _report(self) -> None:
        # The signals themselves are logged as they are sent, by `stop_tree`.
        log.info(
            "stopping what holds the port of %s, not started here",
            display_text(self._path.name),
        )
        try:
            outcome = _tree_outcome(stop_tree(self._tree))
            held = self._still_held() if outcome.ok else None
            if held is not None:
                outcome = replace(outcome, ok=False, reason=held)
        except BaseException as exc:
            log.warning("a foreign stop raised", exc_info=True)
            outcome = UnitOutcome(ok=False, verb="stop", unit="", reason=why(exc))
        self._signals.done.emit(self._path, outcome, self._action)


def _still_held(
    probe: SupportsSnapshot, record: ProjectRecord, declared: bool
) -> str | None:
    """What a finished stop of `record`'s server left held, or None (LWSM-1655).

    A process of the server that is outside the set shown to the user, such as a
    master that starts its workers again, keeps the port. `declared`: the server was
    on the project's declared port, not its effective one. Runs on a worker."""
    path = record.socket_path
    try:
        snapshot = probe.snapshot(() if path is None else (path,))
    except ProbeError as exc:
        # The polls say so. Not that the server is still there.
        log.warning("the port could not be checked after a stop: %s", exc)
        return None
    if path is not None:
        if not snapshot.socket_bound(path):
            return None
        return Message(
            QT_TRANSLATE_NOOP(
                "Core",
                "%1 is still in use, so part of the server may still be running",
            ),
            display_text(path),
        )
    port = record.port if declared else record.effective_port
    if port is None or not snapshot.answers_localhost(port):
        return None
    return Message(
        QT_TRANSLATE_NOOP(
            "Core",
            "port %1 is still in use, so part of the server may still be running",
        ),
        port,
    )


def _tree_outcome(done: TreeOutcome) -> UnitOutcome:
    """What a foreign stop did, in the service path's terms."""
    problems = []
    if done.refused:
        refused = ", ".join(str(pid) for pid in done.refused)
        problems.append(
            Message(
                counted(
                    "Core",
                    "process(es) %1 could not be signalled",
                    None,
                    len(done.refused),
                ),
                refused,
            )
        )
    if done.left:
        left = ", ".join(str(pid) for pid in done.left)
        problems.append(
            Message(
                counted(
                    "Core",
                    "process(es) %1 were still running afterwards",
                    None,
                    len(done.left),
                ),
                left,
            )
        )
    return UnitOutcome(ok=done.ok, verb="stop", unit="", reason=joined(problems))


class _ComposeSignals(QObject):
    """Docker work finishing on a worker thread, delivered to the GUI thread
    (LWSM-1628). `int` is the reading's number, or the Start's or Stop's that
    `ProjectController._compose_actions` holds while it is the latest."""

    # What `compose.read_own` returned, or the exception it raised.
    read = Signal(int, object)
    # path, number, why `up` did not begin or None
    checked = Signal(object, int, object)
    up_ended = Signal(object, int, object)  # path, number, ComposeOutcome
    stopped = Signal(object, int, object)  # path, number, why it failed or None


class _ComposeTask(QRunnable):
    """One piece of Docker work off the GUI thread. `report` emits its result,
    or the exception it raised."""

    def __init__(
        self, work: Callable[[], object], report: Callable[[object], None]
    ) -> None:
        super().__init__()
        self._work = work
        self._emit = report

    def run(self) -> None:
        _emit_or_log(
            self._report,
            "Docker work finished with no live signaller",
            "Docker work finished without reporting",
        )

    def _report(self) -> None:
        try:
            result = self._work()
        except Exception as exc:
            result = exc
        self._emit(result)


def _compose_start(
    supervisor: SupportsSupervision,
    run: compose.Run,
    record: ProjectRecord,
    argv: tuple[str, ...],
    lock: threading.Lock,
    still_wanted: Callable[[], bool],
    on_done: Callable[[ComposeOutcome], None],
    begun: threading.Event,
) -> None:
    """LWSM-1628 §§ 4.7 and 4.8: the checks, then `up`. Runs on a worker.

    `still_wanted` is False once a Stop or the app's close took over, which the
    checks may take long enough to meet. `begun` is set once `up` runs."""
    port = _chosen_port(record)
    with lock:
        if not still_wanted():
            return
        podman = shutil.which("podman", path=docker_env()["PATH"]) is not None
        compose.start_checks(
            run, record.path, display_text(record.name), port=port, podman=podman
        )
        if still_wanted():
            supervisor.compose_up(record.path, record.name, argv, port, on_done)
            begun.set()


def _compose_stop(
    supervisor: SupportsSupervision,
    run: compose.Run,
    record: ProjectRecord,
    lock: threading.Lock,
) -> None:
    """LWSM-1628 § 4.7: our `up` first, then the own containers. On a worker."""
    with lock:
        supervisor.stop_compose_up(record.path)
        compose.stop(run, record.path, display_text(record.name))


def _launched_by(record: ProjectRecord) -> tuple[object, ...]:
    """What a start of `record` runs, for telling that it has changed."""
    return record.argv, record.unit, record.launcher_override


class _PassedPort(NamedTuple):
    """The port a start passed as `PORT`, and why it was that one."""

    port: int
    declared: int | None
    overridden: bool


class _ScriptStopped(NamedTuple):
    """What came of a Stop on a start script. `in_docker`: containers of its
    counted, so `docker stop` was run too, and `error` may be Docker's."""

    in_docker: bool
    outcome: StopOutcome | None
    error: Exception | None = None


def _script_stop(
    supervisor: SupportsSupervision,
    run: compose.Run,
    record: ProjectRecord,
    lock: threading.Lock,
    known: frozenset[str],
) -> Callable[[], _ScriptStopped]:
    """LWSM-1628 § 4.10: end the project's script, then its containers that are still
    up. The script's end begins here; what is returned waits for it, on a worker.

    `known` names the Compose projects whose containers already count. Docker is
    asked for others before the script is told to end, which may end them. With none,
    or no answer, this is the ordinary Stop. The supervisor's own thread asks and
    ends the script, and is given it now, so that a quit waits for it as for any
    other, however many stops are queued here."""
    names = set(known)

    def runs_containers() -> bool:
        ports = (record.effective_port, record.port)
        with contextlib.suppress(compose.DockerError):
            own = compose.read_own(run, (record.path,))[record.path]
            names.update(compose.serving_projects(own, ports))
        return bool(names)

    try:
        ending = supervisor.stop_async(record.path, runs_containers=runs_containers)
    except Exception as exc:
        # As `stop_project` catches: the executor refuses once it is shut down.
        refusal = _ScriptStopped(bool(names), None, exc)
        return lambda: refusal

    def finish() -> _ScriptStopped:
        outcome: StopOutcome | None = None
        with lock:
            try:
                outcome = ending.result()
                if names:
                    compose.stop(run, record.path, display_text(record.name), names)
            except Exception as exc:
                return _ScriptStopped(bool(names), outcome, exc)
        return _ScriptStopped(bool(names), outcome)

    return finish


class ProjectController(QObject):
    projects_changed = Signal()
    # A message the window puts in its banner beside the row it names, for
    # anything that went wrong or needs the user's eye: a Start or Stop that
    # could not be attempted (no launcher, a bound port, a refused launcher), a
    # systemd or foreign stop that failed, a stop that left its port bound, a
    # service that did not stay up, and a poll that cannot read the whole
    # socket table (path None) and its recovery. (path, message). The PATH is
    # what lets the window put the message beside
    # the row that raised it rather than in a corner — `design.md
    # § Accessibility`: "a message in a far-off status bar is invisible to
    # someone whose lens is on a button" (LWSM-1032). Carried on the signal
    # rather than recovered from the text, which would be string-matching a
    # project name back out of a sentence. `object`, because a `str` argument
    # delivers a `Message` as plain English.
    action_failed = Signal(object, object)
    # An action that COMPLETED, carrying the verb rather than a sentence: the
    # window composes the wording, so the string stays translatable and this
    # stays a fact — the same split `confirmation_required` already uses.
    #
    # Needed because a successful action is not always visible (LWSM-1302). A
    # Stop or a Start changes the row's state and that stands in as feedback; a
    # RESTART is `running` before and after, so without this the user is told
    # nothing at all.
    action_done = Signal(object, str)  # path, verb
    # A launcher that has never been confirmed (ADR-0003 § Trust). Carries the
    # `LauncherUntrusted` refusal, which holds the resolved path, the exact argv
    # and the fingerprint — "not security theatre only if it shows what will
    # actually run".
    confirmation_required = Signal(object, object)  # path, LauncherUntrusted
    # A start refused because its port is taken, after `action_failed` has
    # carried the warning. The window offers "Change port…" beside it
    # (LWSM-1014); a separate signal so that is not read back out of the text.
    port_taken = Signal(object)  # path
    # A poll recorded a port some project was seen running on (LWSM-1038), or
    # how long a start took (LWSM-1403). The window saves on it, rather than
    # on `projects_changed`, which fires on every status change.
    confirmed_ports_changed = Signal()
    # The projects the last session left running that the first poll found
    # stopped, in list order (LWSM-1035). Emitted once, and only when there is
    # at least one; the window asks before anything starts.
    restore_offered = Signal(object)  # tuple[Path, ...]
    # The projects a login launch meant to start and `start_project` refused at
    # once, by name, in list order (LWSM-1027). A start that begins and fails
    # later shows only on its row. Each row already carries its reason through
    # `action_failed`; this is the one notice a hidden window can still give.
    login_start_missed = Signal(object)  # tuple[str, ...]
    # The projects whose child this app held exited on its own since the last
    # snapshot and left nothing running in its place: ADR-0004's `failed` from
    # a reap, by name, in list order (LWSM-1555). A Stop never reaches the
    # reap, so a stop the user asked for is never in it.
    stopped_on_its_own = Signal(object)  # tuple[str, ...]
    # A custom command not confirmed in this app (LWSM-1029 § 4.7). Nothing
    # ran; the window asks, and on Run calls `confirm_command` then
    # `run_action` again.
    command_confirmation_required = Signal(object, int, str)  # path, index, fingerprint
    # A custom command ended; the window composes the sentence.
    command_finished = Signal(object, str, object)  # path, label, ActionOutcome

    # `ask_https`'s answer: whether the server speaks https, or None.
    scheme_found = Signal(object, int, object)  # path, port, bool | None

    def __init__(
        self,
        records: list[ProjectRecord],
        probe: SupportsSnapshot,
        supervisor: SupportsSupervision | None = None,
        parent: QObject | None = None,
        *,
        clock: Callable[[], float] | None = None,
        usage_sampler: UsageSampler | None = None,
        docker: compose.Run | None = None,
    ) -> None:
        super().__init__(parent)
        self._records = records
        # Every docker command of this controller's goes through it.
        self._docker: compose.Run = docker or run_docker
        # Kept for the controller's life: a CPU rate is measured between two
        # samples of the same process object (LWSM-1556).
        self._usage_sampler = usage_sampler or UsageSampler()
        # Each holder PID's CPU and memory from the last poll, by PID.
        self._usage: Mapping[int, Usage] = {}
        # When each row began reading `starting`, by this clock (LWSM-1402).
        self._clock = clock or time.monotonic
        self._starting_since: dict[Path, float] = {}
        # The rows whose `_starting_since` entry began under a `starting`
        # overlay of a Start of ours, so their time is worth learning (LWSM-1403
        # § 4.3).
        self._timed_starts: set[Path] = set()
        self._probe = probe
        # Optional so every pre-LWSM-1010 caller still builds: a controller with
        # no supervisor polls and renders exactly as before, and its Start
        # reports rather than pretending.
        self._supervisor = supervisor
        # The resolved folder of each record it was needed for (`_records_of`).
        self._resolved: dict[Path, Path] = {}
        # The desktop's browsers, as the window scanned them once at start-up
        # (`set_browsers`). A start hands the project its chosen one as
        # `BROWSER` (LWSM-1586); empty means no project gets one.
        self._browsers: tuple[browsers.Browser, ...] = ()
        # The optimistic overlay: a label per project, on the controller rather
        # than in a widget, so it cannot become the second store `design.md §
        # State management` forbids. Per project, not one slot: a second Start
        # replaced the first's `starting`, and a start through a unit has no
        # child of ours to derive it back (LWSM-1590).
        self._overlays: dict[Path, ProjectStatus] = {}
        # An action, and the snapshots that are evidence about it (design.md
        # § State management). Snapshots are counted as they are sent, and actions
        # as an overlay is set. `_evidence_from` is the first snapshot that can end
        # a project's overlay by what it shows; and `_over_from` the first one sent
        # after its command was over, which ends it whatever it shows
        # (`_command_is_over`).
        self._snapshots_sent = 0
        self._actions_begun = 0
        self._latest_action: dict[Path, int] = {}
        self._evidence_from: dict[Path, int] = {}
        self._over_from: dict[Path, int] = {}
        # Each project's port or socket as the last snapshot was sent. One set
        # since was not looked for.
        self._asked_about: dict[Path, int | str | None] = {}
        # Projects whose `starting` is driven through a unit.
        self._service_starts: set[Path] = set()
        # The upkeep passes dispatched so far, and the count when each overlay
        # was set. A pass's reap is about the child that was there when it was
        # dispatched, so it is not taken for an overlay set while that pass
        # was out: the Start has spawned a new child since (LWSM-1590).
        self._upkeep_count = 0
        self._overlay_upkeep: dict[Path, int] = {}
        # Projects the poll reaped since the last snapshot. The reap drops the
        # supervisor's entry, after which `exited()` answers False, so this is
        # the only place the settle can still learn the child died (L6-H1).
        self._reaped: set[Path] = set()
        # Those reaped while a snapshot was out, which may still show the child
        # alive: `_reaped` from when the next one is sent.
        self._reaped_since: set[Path] = set()
        self._action_signals = _ActionSignals(self)
        # Queued, never auto: a future that is already done runs its callback
        # INLINE on the GUI thread, and an auto connection then called
        # `_on_stopped` inside `stop_project` — so a restart's start ran
        # re-entrantly within its own stop (known-issue-056, LWSM-1323).
        self._action_signals.stopped.connect(
            self._on_stopped, Qt.ConnectionType.QueuedConnection
        )
        # Paths whose stop is the first half of a restart.
        self._restarting: set[Path] = set()
        # Restarts whose question about the launcher is out, each with the holder
        # the window disclosed before it, and whether it is of this app's own server.
        self._restart_asked: dict[Path, tuple[HolderIdentity | None, bool]] = {}
        # The start each path's worker last got from `start_project`, set once it
        # has truly begun; and those that are a restart's, until the next action.
        self._last_start: dict[Path, threading.Event] = {}
        self._restart_starts: dict[Path, threading.Event] = {}
        # Projects with a custom command running: one at a time each
        # (LWSM-1029 § 3). Queued for `_action_signals`' reason.
        self._action_running: set[Path] = set()
        self._command_signals = _CommandSignals(self)
        self._command_signals.finished.connect(
            self._on_command_finished, Qt.ConnectionType.QueuedConnection
        )
        # What `offer_restore` was handed, until the first poll answers it.
        self._restore_pending: frozenset[Path] = frozenset()
        # Set by `request_login_starts`, until the first poll answers it.
        self._login_pending = False
        # What the login starts missed, kept for a tray that appears later.
        self.login_missed: tuple[str, ...] = ()
        # Recomputed from each snapshot by `_managed_paths`. Empty until the
        # first poll completes, which is the honest answer: nothing has looked
        # at the socket table yet, so nothing is known to be ours.
        self._managed: set[Path] = set()
        # port holder PIDs from the same snapshot, so a foreign server can be
        # named. Cleared with `_managed` when a probe fails, for its reason.
        self._holders: dict[Path, int] = {}
        # The port each project was last started on here, for `_on_withdrawn_port`.
        # In memory only: a server adopted after a relaunch has no entry, so its
        # port is learned as any other.
        self._started_on: dict[Path, _PassedPort] = {}
        # Each `running (wrong port)` row's `RowView.open_port`, rebuilt from
        # the same snapshot as the statuses on every tick.
        self._open_ports: dict[Path, int] = {}
        # The last snapshot itself, for `port_lookup` (LWSM-1041). Cleared when
        # a probe fails, so the lookup never answers from a table it has lost
        # sight of.
        self._snapshot: PortSnapshot | None = None
        # Units this session has adopted, remembered so Start works after a
        # Stop: once the unit is stopped nothing holds its port, so the holder
        # PID that named it is gone. In memory only — a restart of the app with
        # the server already stopped falls back to the project's own launcher,
        # which is the honest limit of adopting from a live process.
        self._adopted_units: dict[Path, str] = {}
        # A unit read off the holder whose verb, and so ADR-0003's binding
        # check, is still on the worker. Driven and stopped like an adopted
        # one, but not the project's own to the classifier until the check
        # passes (LWSM-1453): a stranger's unit is neither driven nor
        # remembered.
        self._pending_units: dict[Path, str] = {}
        # ADR-0003's binding answer per (unit, project), for the classifier.
        self._unit_binding: dict[tuple[str, Path], bool] = {}
        self._statuses: dict[Path, ProjectStatus] = {
            record.path: ProjectStatus.UNKNOWN for record in records
        }
        self._timer = QTimer(self)
        self._timer.setInterval(POLL_INTERVAL_MS)
        self._timer.timeout.connect(self.poll_once)
        # One signaller for the controller's whole life, connected once. Both
        # connections are queued: it is created here, on the owning thread,
        # and every emit happens on a pool thread.
        self._signals = _SnapshotSignals(self)
        self._signals.done.connect(self._on_snapshot)
        self._signals.failed.connect(self._on_probe_error)
        # The poll's process work, off this thread (LWSM-1401): `_UpkeepTask`.
        self._upkeep_signals = _UpkeepSignals(self)
        self._upkeep_signals.done.connect(self._on_upkeep)
        self._upkeep_pool = QThreadPool(self)
        self._upkeep_pool.setMaxThreadCount(1)
        self._upkeep_in_flight = False
        # From the last upkeep: projects whose launcher and group are both gone.
        self._gone: frozenset[Path] = frozenset()
        # From the last snapshot: the unit each effective port's holder is in.
        self._units: Mapping[int, str | None] = {}
        # And whether each holder looks like the project it holds a port of.
        self._looks: Mapping[tuple[int, Path], bool] = {}
        # Not the task itself: with autoDelete on, the pool frees it as soon as
        # `run()` returns, so a reference held here would outlive the C++ object.
        self._in_flight = False
        self._emitted_once = False
        # Set by stop(), and the only thing that actually closes INV-16. See
        # stop() for why cutting the connections cannot.
        self._stopped = False
        # Repeated-failure suppression, see _on_probe_error.
        self._last_error: str | None = None
        self._repeated_errors = 0
        # The last error applying a snapshot, reported once (LWSM-1605).
        self._apply_error: str | None = None
        # A private pool, not QThreadPool.globalInstance(): shutdown must wait
        # for this controller's own probe and nothing else. One thread, because
        # a tick that arrives while its predecessor is in flight is skipped
        # rather than queued, so a second is never needed.
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        # Its own pool, never the snapshot pool: that one is capped at a single
        # thread so polls cannot overlap, and a stop waiting out a unit's
        # shutdown would hold the poll for the whole of it.
        self._service_signals = _ServiceSignals(self)
        self._service_signals.done.connect(self._on_service_done)
        self._service_signals.state.connect(self._on_unit_state)
        # The units a successful start or restart handed to systemd, watched
        # while their rows read `starting`: the exit code said only that
        # systemd accepted the verb (L6-M3). One check out per project.
        self._watched_units: dict[Path, str] = {}
        # Each with the action it was asked for.
        self._unit_checks_in_flight: dict[Path, int | None] = {}
        self._service_pool = QThreadPool(self)
        self._service_pool.setMaxThreadCount(SERVICE_THREADS)
        self._unit_stop_pool = QThreadPool(self)
        self._unit_stop_pool.setMaxThreadCount(UNIT_STOP_THREADS)
        # What the workers can see of a quit.
        self._quitting = threading.Event()
        # Foreign stops, apart from the units': a quit waits longer for them, and
        # none may wait behind a `systemctl stop`.
        self._tree_pool = QThreadPool(self)
        self._tree_pool.setMaxThreadCount(TREE_STOP_THREADS)
        # LWSM-1034: the last answer per project, keyed by the endpoint and page it
        # was asked for so a stale one is never shown, and the projects whose
        # check is still out. Its own timer and pool (see HEALTH_THREADS).
        self._health: dict[Path, tuple[int | str, str, HealthAnswer]] = {}
        self._health_in_flight: set[Path] = set()
        self._health_signals = _HealthSignals(self)
        self._health_signals.done.connect(self._on_health)
        self._health_timer = QTimer(self)
        self._health_timer.setInterval(HEALTH_INTERVAL_MS)
        self._health_timer.timeout.connect(self.check_health_once)
        self._health_pool = QThreadPool(self)
        self._health_pool.setMaxThreadCount(HEALTH_THREADS)
        # Whether each project's server speaks https, and the server that said so
        # (LWSM-1632). In memory only: the next server on the port is asked again.
        self._https: dict[Path, tuple[_Server, bool]] = {}
        self._scheme_signals = _SchemeSignals(self)
        self._scheme_signals.done.connect(self._on_scheme)
        self._scheme_pool = QThreadPool(self)
        self._scheme_pool.setMaxThreadCount(SCHEME_THREADS)
        # Docker Compose projects (LWSM-1628). When to ask Docker, and what it
        # last said; and the answer that came, until the next snapshot is sent:
        # one taken before it could show a port the answer says was let go.
        self._compose = ComposeWatch(self._clock)
        self._compose_answer: tuple[int, object] | None = None
        # The same, once the snapshot it is read with has been sent.
        self._compose_ready: tuple[int, object] | None = None
        # Projects with a start script that the last poll found may be Docker's
        # (`_may_hold_by_compose`, LWSM-1633).
        self._maybe_in_docker: frozenset[Path] = frozenset()
        # For each of those with containers that count, the Compose projects they
        # are of (`_claimed`).
        self._script_containers: dict[Path, frozenset[str]] = {}
        # Why the last reading failed, so that a cause is logged once.
        self._compose_error: str | None = None
        # Each project's latest Start or Stop, by number. What an earlier one
        # reports is dropped, and a Start no longer the latest begins no `up`.
        self._compose_actions: dict[Path, int] = {}
        self._compose_count = 0
        # A Start's worker and a Stop's never overlap for one project.
        self._compose_locks: dict[Path, threading.Lock] = {}
        # Overlays a docker command answers for, and projects being stopped so.
        self._compose_overlays: set[Path] = set()
        self._compose_stopping: set[Path] = set()
        # Projects whose last `up` failed: their log file says why.
        self._compose_failed: set[Path] = set()
        # Starts whose `up` has ended and whose outcome no reading has shown yet;
        # those that came to nothing, until the rows have been drawn; and the
        # projects whose containers have since ended without a Stop.
        self._compose_ending: set[Path] = set()
        self._compose_down: list[Path] = []
        self._compose_gone: set[Path] = set()
        # Projects Docker has containers of, whether or not they count, at the
        # last reading; and those whose start the last poll found not settled.
        self._compose_found: frozenset[Path] = frozenset()
        self._unsettled: set[Path] = set()
        # How often each project was seen to begin running (`LogSource.run`).
        self._compose_runs: dict[Path, int] = {}
        # Login starts waiting for Docker to say who holds a port, and until when.
        self._login_held: set[Path] = set()
        self._login_held_until = 0.0
        # Login starts whose checks are still out, and the names that failed
        # them: one notice names them all.
        self._compose_logins: dict[Path, int] = {}
        self._compose_login_missed: list[str] = []
        self._compose_signals = _ComposeSignals(self)
        # Queued, for `_action_signals`' reason.
        queued = Qt.ConnectionType.QueuedConnection
        self._compose_signals.read.connect(self._on_compose_read, queued)
        self._compose_signals.checked.connect(self._on_compose_checked, queued)
        self._compose_signals.up_ended.connect(self._on_compose_up_ended, queued)
        self._compose_signals.stopped.connect(self._on_compose_stopped, queued)
        self._docker_pool = QThreadPool(self)
        self._docker_pool.setMaxThreadCount(1)
        # Never the reading's: a Stop may take a minute.
        self._compose_pool = QThreadPool(self)
        self._compose_pool.setMaxThreadCount(COMPOSE_THREADS)

    def rows(self) -> list[RowView]:
        """File order, so rows do not jump between polls."""
        supervised = self._supervised()
        now = self._clock()
        return [self._row_view(record, supervised, now) for record in self._records]

    def row(self, path: Path) -> RowView | None:
        """The one row `rows()` would report for `path`, without building the
        rest — what a button handler asks for on every click."""
        record = self._record(path)
        if record is None:
            return None
        return self._row_view(record, self._supervised(), self._clock())

    def _supervised(self) -> set[Path]:
        supervisor = self._supervisor
        if supervisor is None:
            return set()
        return self._running() | {
            path
            for path in self._compose.paths()
            if self._compose.up(path) or supervisor.compose_up_running(path)
        }

    def _running(self) -> set[Path]:
        """The projects the supervisor holds a child for, as the records name them."""
        if self._supervisor is None:
            return set()
        return self._records_of(self._supervisor.running())

    def _records_of(self, keys: Iterable[Path]) -> set[Path]:
        """The paths of the records that the supervisor's `keys` are about.

        It names a project by its resolved folder, and a record keeps the path as
        it was given, which may go through a link. Nothing it names is compared
        with a record's path but here. Resolved only where some key is no record's
        path, and kept until the records change.
        """
        found = set(keys)
        named = {record.path for record in self._records}
        others = found - named
        found &= named
        if others:
            for path in named - found:
                if path not in self._resolved:
                    folder = boundedpath.resolve(path)
                    if folder is None:
                        continue
                    self._resolved[path] = Path(folder)
                if self._resolved[path] in others:
                    found.add(path)
        return found

    def _held_as(self, path: Path) -> Path:
        """What to ask the supervisor about `path` by: the folder it holds the
        project's child under, which a link may have been led away from since."""
        return self._resolved.get(path, path)

    def _row_view(
        self, record: ProjectRecord, supervised: set[Path], now: float
    ) -> RowView:
        supervisor = self._supervisor
        status = self._status_of(record.path)
        wrong_port = status is ProjectStatus.RUNNING_WRONG_PORT
        held = self._open_ports.get(record.path) if wrong_port else None
        return RowView(
            path=record.path,
            name=record.name,
            effective_port=record.effective_port,
            status=status,
            open_port=held if wrong_port else record.effective_port,
            open_port_is_ours=record.path in self._managed
            or (held is not None and self._snapshot is not None),
            starting_for=(
                now - self._starting_since[record.path]
                if record.path in self._starting_since
                else None
            ),
            usual_start_seconds=record.usual_start_seconds,
            managed=record.path in self._managed,
            own_unit=status is ProjectStatus.RUNNING and self._held_by_own_unit(record),
            holder_pid=self._holders.get(record.path),
            usage=self._usage_of(record.path, status),
            # Asked at render time, unlike `managed`. That one has to come
            # from the poll's own snapshot (LWSM-1167) because it is a fact
            # about the socket table; this is the supervisor's own
            # bookkeeping, and the only useful answer is the current one.
            stopping=record.path in self._compose_stopping
            or (
                supervisor is not None
                and supervisor.is_stopping(self._held_as(record.path))
            ),
            # Render time too, for the same reason: bookkeeping, not the
            # socket table.
            supervised=record.path in supervised,
            service_start=(
                record.path in self._service_starts
                and self._overlays.get(record.path) is ProjectStatus.STARTING
            ),
            hidden=record.hidden,
            browser=record.browser,
            port_from=record.port_from,
            port_conflicts=record.port_conflicts,
            port_overridden=record.port_override is not None,
            detected_port=record.port,
            port_confirmed=(
                record.port_override is None and record.confirmed_port is not None
            ),
            confirmed_port=record.confirmed_port,
            health_check=record.health_check,
            health_path=_health_page(record),
            health=self._health_shown(record),
            start_at_login=record.start_at_login,
            actions=record.actions,
            action_running=record.path in self._action_running,
            socket_path=record.socket_path,
            in_docker=record.path in self._compose.paths(),
        )

    def _usage_of(self, path: Path, status: ProjectStatus) -> Usage | None:
        """The row's figure, only while it reads a running state (LWSM-1556).

        `status` is `_status_of`'s, so a `starting` or `stopping` overlay shows
        none, and a `port blocked` row, whose holder is not its server, none. Nor
        does a `running (wrong port)` row where a stranger has the port it asked for.
        """
        holder = self._holders.get(path)
        if holder is None or status not in RUNNING_STATES:
            return None
        if status is ProjectStatus.RUNNING_WRONG_PORT and path not in self._managed:
            return None
        return self._usage.get(holder)

    def _health_shown(self, record: ProjectRecord) -> HealthAnswer | None:
        """The stored answer, if it is for this endpoint and page and the row reads
        `running` (LWSM-1034 § 4.2) — so not under a `starting` or `stopping`
        overlay, which `_status_of` returns."""
        stored = self._health.get(record.path)
        if stored is None or self._status_of(record.path) is not ProjectStatus.RUNNING:
            return None
        endpoint, page, answer = stored
        if endpoint != record.endpoint or page != _health_page(record):
            return None
        return answer

    def check_health_once(self) -> None:
        """Ask each project that wants it, once (LWSM-1034 § 4.2, INV-5).

        On the DERIVED status, not the overlay: a `stopping` row whose server
        still answers is still asked. A project whose last check is still out is
        skipped, not queued, as `poll_once` skips a tick.
        """
        if self._stopped:
            return
        for record in self._records:
            endpoint = record.endpoint
            if (
                not record.health_check
                or endpoint is None
                or self._statuses.get(record.path) is not ProjectStatus.RUNNING
                or record.path in self._health_in_flight
            ):
                continue
            on_port = isinstance(endpoint, int)
            self._health_in_flight.add(record.path)
            self._health_pool.start(
                _HealthTask(
                    record.path,
                    endpoint,
                    _health_page(record),
                    self._health_signals,
                    server=self._server_on(record.path, endpoint) if on_port else None,
                    https=self.known_https(record.path, endpoint) if on_port else None,
                )
            )

    def _on_health(
        self,
        path: Path,
        endpoint: object,
        page: object,
        answer: object,
        server: _Server | None,
        https: bool | None,
    ) -> None:
        """Store an answer only if it still describes the project (INV-6)."""
        if self._stopped:
            return
        self._health_in_flight.discard(path)
        self._remember_https(path, server, https)
        before = self._health.get(path)
        record = self._record(path)
        if (
            isinstance(answer, HealthAnswer)
            and isinstance(endpoint, int | str)
            and isinstance(page, str)
            and record is not None
            and record.health_check
            and self._statuses.get(path) is ProjectStatus.RUNNING
            and record.endpoint == endpoint
            and _health_page(record) == page
        ):
            self._health[path] = (endpoint, page, answer)
        else:
            self._health.pop(path, None)
        if self._health.get(path) != before:
            self.projects_changed.emit()

    def _server_on(self, path: Path, port: int) -> _Server | None:
        """The server on `port`, so that another one there is told apart.

        None when it cannot be named: another user's process, a container, or a
        `running (wrong port)` row, whose `_holders` entry is not `open_port`'s.
        Nothing is remembered about such a server, since nothing would show that
        it had been replaced.
        """
        if self._statuses.get(path) not in (
            ProjectStatus.RUNNING,
            ProjectStatus.RUNNING_FOREIGN,
        ):
            return None
        holder = self.holder_identity(path)
        if holder is None or holder[1] is None:
            return None
        return (port, holder[0], holder[1])

    def known_https(self, path: Path, port: int) -> bool | None:
        """Whether the server on `port` now speaks https; None when that server
        has not been asked, or gave no clear answer (LWSM-1632)."""
        known = self._https.get(path)
        if known is None or known[0] != self._server_on(path, port):
            return None
        return known[1]

    def _remember_https(
        self, path: Path, server: _Server | None, https: bool | None
    ) -> None:
        if server is None or https is None or self._record(path) is None:
            self._https.pop(path, None)
        else:
            self._https[path] = (server, https)

    def ask_https(self, path: Path, port: int) -> None:
        """Ask the server on `port` whether it speaks https, off the GUI thread;
        `scheme_found` carries the answer. Open's question only: a server is sent
        no request the user did not ask for (LWSM-1034 § 2)."""
        if self._stopped:
            return
        self._scheme_pool.start(
            _SchemeTask(path, port, self._server_on(path, port), self._scheme_signals)
        )

    def _on_scheme(
        self, path: Path, port: int, server: _Server | None, https: bool | None
    ) -> None:
        if self._stopped:
            return
        self._remember_https(path, server, https)
        self.scheme_found.emit(path, port, https)

    def _spawning_paths(self) -> set[Path]:
        """The projects we hold a live child for.

        ADR-0004's `starting` row is "live child, effective port held by
        nobody, child holds no port", so this is the half of it the socket
        table cannot answer. It exists because the optimistic overlay is ONE
        slot — `design.md § State management` says so deliberately — and
        starting a second project therefore takes the first one's label away
        while its child is still binding. With nothing derived underneath, the
        first project fell back to `stopped` and offered a Start that could
        only be refused (LWSM-1202).

        A second overlay slot would have fixed the symptom by contradicting
        that contract. This is the state the ADR already asks to be derived.

        `exited()` rather than `running()` alone: an entry survives the child
        that died, and a project whose child is gone is not starting.
        """
        if self._supervisor is None:
            return set()
        return {path for path in self._running() if not self._child_gone(path)}

    def _child_gone(self, path: Path) -> bool:
        """Our child for `path` is gone: its launcher exited and, where the
        supervisor can say, its process group with it (LWSM-1389).

        ADR-0004's "own child" is the group, so a wrapper that forks its
        server and exits is not gone while the server binds.

        The group walk visits every process on the machine, so it runs in the
        poll's upkeep and this reads its answer (review-code 2026-10-08
        L01-M2). `exited()` is still asked here, and it is cheap: a new child
        started on the same path since the upkeep ran is alive, and is not
        gone whatever that answer says.
        """
        supervisor = self._supervisor
        if supervisor is None or not supervisor.exited(self._held_as(path)):
            return False
        return path in self._gone

    def _managed_paths(self, holders: dict[Path, int]) -> set[Path]:
        """The projects whose EFFECTIVE PORT is held by our own child's group.

        **Not `set(supervisor.running())`, which was the whole defect.** That
        says we hold an ENTRY for the project -- never who holds the port, and
        since LWSM-1165 not even that our child is the one listening. ADR-0004
        defines `running (managed)` as "effective port held by that child's
        group", and Open-in-browser is gated on it, so a stranger sitting on the
        registered port used to enable Open with this app's credibility behind
        it. Reproduced end to end 2026-08-24 (LWSM-1167).

        Identity is the recorded child PID plus its `create_time`, never the
        holder's working directory: ADR-0004 says the "looks like this project"
        test "is a display heuristic with no security value, and nothing may be
        gated on it", because `chdir()` is free. `owns_pid` carries both halves.

        A port whose holder the kernel will not name -- another user's, without
        root -- is absent from `holders` and is therefore not ours. That is the
        safe direction and it is the reason `holders` is allowed to be partial.

        Derived from `_holder_pids`' answer rather than re-reading the
        snapshot. A port several of our group's processes share has no holder:
        the poll adds those projects itself (LWSM-1694).
        """
        supervisor = self._supervisor
        if supervisor is None:
            return set()
        return {
            path
            for path, pid in holders.items()
            if supervisor.owns_pid(self._held_as(path), pid)
        }

    def _holder_pids(
        self, snapshot: PortSnapshot, statuses: Mapping[Path, ProjectStatus]
    ) -> dict[Path, int]:
        """Who holds each project's effective port, or its unix socket, ours or not.

        Or its declared port, for a row `_classify` re-adopted there as
        `running (foreign)`: ADR-0004 enables that row's Stop, and without its
        holder the tree stop and the unit lookup had no PID (LWSM-1451). Never
        for another status, so `_managed_paths` still reads the effective port
        alone.

        Separate from `_managed_paths` because it answers a different question:
        that one asks whether the holder is OUR child, and returns nothing at
        all for a stranger — which is exactly the case a foreign Stop needs.

        Partial for the same reason `PortSnapshot.holders` is, and safely so: a
        holder the kernel will not name simply cannot be adopted, so the row
        keeps the refusal it has today rather than acting on a guess.
        """
        holders: dict[Path, int] = {}
        for record in self._records:
            _held, holder = _held_by(record, snapshot)
            if holder is None and (
                statuses.get(record.path) is ProjectStatus.RUNNING_FOREIGN
            ):
                holder = _declared_holder(record, snapshot)
            if holder is not None:
                holders[record.path] = holder
        return holders

    def port_lookup(self, port: int) -> str:
        """What is using `port`, answered from the poll's last snapshot.

        LWSM-1041: the question the project started from, for any port, not
        only a project's. No socket-table read of its own; the one OS read is
        `describe_holder`'s, made only when the user asks.
        """
        if self._snapshot is None:
            if self._last_error is not None:
                return Message(
                    QT_TRANSLATE_NOOP("Core", "Port status cannot be read right now.")
                )
            return Message(
                QT_TRANSLATE_NOOP(
                    "Core", "Port status has not been read yet. Try again in a moment."
                )
            )
        if not self._snapshot.is_bound(port):
            return Message(
                QT_TRANSLATE_NOOP("Core", "Nothing is listening on port %1."), port
            )
        if not self._snapshot.answers_localhost(port):
            # `holders` covers only the addresses `localhost` reaches, so a
            # holder here is not looked for. Saying "another user's" would be
            # inventing an owner, which design.md forbids.
            return Message(
                QT_TRANSLATE_NOOP(
                    "Core",
                    "Port %1 is in use on a network address other than "
                    "localhost, by a process this app does not identify.",
                ),
                port,
            )
        holder = self._snapshot.holder(port)
        phrase = _holder_phrase(holder)
        for record in self._records:
            # A holder is recorded for every row. Only one of these states says it
            # is the project's own server (ADR-0004).
            if (
                holder is not None
                and self._holders.get(record.path) == holder
                and self._statuses.get(record.path)
                in (ProjectStatus.RUNNING, ProjectStatus.RUNNING_FOREIGN)
            ):
                return Message(
                    QT_TRANSLATE_NOOP(
                        "Core", "Port %1 is in use by %2, the server of %3."
                    ),
                    port,
                    phrase,
                    display_text(record.name),
                )
        return Message(
            QT_TRANSLATE_NOOP("Core", "Port %1 is in use by %2."), port, phrase
        )

    def suggested_port(self, path: Path) -> int | None:
        """A port to offer this project, or None if none can be vouched for.

        LWSM-1037: free in the poll's last snapshot, and no project's effective
        port, since the table cannot see a project that has not started. None
        with no snapshot: a port never seen free is not called free (`§ O5`).
        The answer can be stale by one poll; the start's pre-flight still checks.
        """
        if self._snapshot is None:
            return None
        record = self._record(path)
        if record is None:
            return None
        current = record.effective_port
        return free_port(
            self._snapshot,
            {r.effective_port for r in self._records if r.effective_port is not None},
            _SUGGEST_FROM if current is None else current,
            *OVERRIDE_PORT_RANGE,
        )

    def _claim_refusal(self, record: ProjectRecord) -> str | None:
        """Why `record` may not start because another record claims its port.

        ADR-0005: "every later claimant is marked *port claimed by <other
        project>* and its Start is refused with that message until the user
        re-ports one of them. No silent winner, and no state where two rows
        both claim to own one port."

        Checked here and not in the supervisor, whose pre-flight asks a
        different question: it probes the live socket, so it fires only when
        the other project is already running — which is precisely not the
        state this rule is about. Two projects configured on one port, neither
        running, is the case the ADR describes, and the records are the only
        evidence for it (LWSM-1205).
        """
        claimant = self._port_claimed_by(record)
        if claimant is None:
            return None
        values = (
            display_text(record.name),
            display_text(str(record.endpoint)),
            display_text(claimant.name),
        )
        if _on_socket(record):
            return Message(
                QT_TRANSLATE_NOOP(
                    "Core",
                    "%1: socket %2 is claimed by %3 — change one of their "
                    "sockets first",
                ),
                *values,
            )
        return Message(
            QT_TRANSLATE_NOOP(
                "Core",
                "%1: port %2 is claimed by %3 — change one of their ports first",
            ),
            *values,
        )

    def _port_claimed_by(self, record: ProjectRecord) -> ProjectRecord | None:
        """The project that registered this record's port or socket first, if any.

        The rule itself is `registry.port_claims`, which the merge-time flag
        also uses — one copy of ADR-0005's tie-break, so the message the user
        is refused with and the message the merge report shows cannot come to
        disagree about who won.
        """
        for loser, winner, _endpoint in port_claims(self._records):
            if loser.path == record.path:
                return winner
        return None

    def _status_of(self, path: Path) -> ProjectStatus:
        """The derived status, unless the overlay covers this project."""
        overlay = self._overlays.get(path)
        return overlay if overlay is not None else self._statuses[path]

    # -- the buttons -----------------------------------------------------

    def start_project(self, path: Path, *, unattended: bool = False) -> bool:
        """Spawn, and show `starting` immediately. True when a start began.

        The overlay is set only on a spawn that actually happened: marking a
        project `starting` and then reporting a refusal would leave the row
        claiming a transition nothing began, which the poll could not correct
        because `starting` is not a state probing can disagree with.

        `unattended` is a login start (LWSM-1027): a launcher the user has not
        confirmed is refused on the row rather than asked about, since nobody
        is there to answer and the window must not jump up at login.
        """
        record = self._record(path)
        if record is None or self._supervisor is None:
            self.action_failed.emit(
                path,
                Message(
                    QT_TRANSLATE_NOOP(
                        "Core", "cannot start %1: nothing to start it with"
                    ),
                    self._name_of(path),
                ),
            )
            return False
        claimed = self._claim_refusal(record)
        if claimed is not None:
            self.action_failed.emit(path, claimed)
            return False
        # A record the scanner bound to a unit is service-managed even before
        # this session has seen it running (LWSM-1028): its `argv` is empty by
        # design, so without this it would read as having no launcher.
        unit = self._start_unit(record)
        # ADR-0003's amendment: a project systemd already owns is started
        # through systemd. Spawning its launcher here would put a second
        # server on the port that systemd knows nothing about, which is
        # what that amendment was written to prevent — and it is checked
        # before `argv`, because such a project need not have a launcher
        # recorded at all. The user's own command runs all the same.
        argv = _start_argv(record) if unit is None else ()
        if isinstance(argv, str):
            self.action_failed.emit(path, argv)
            return False
        chosen = browsers.by_id(self._browsers, record.browser)
        override = _chosen_port(record)
        conflict: SupervisorError | None = None
        in_docker = unit is None and self._is_compose(record)
        try:
            if unit is not None:
                conflict = self._unit_conflict(record, unit)
            elif in_docker:
                self._start_compose(record, argv, unattended=unattended)
            else:
                self._supervisor.start(
                    record.path,
                    record.name,
                    argv,
                    record.effective_port,
                    browser=(
                        None if chosen is None else browsers.browser_variable(chosen)
                    ),
                    port_chosen=override is not None,
                    socket=record.socket_path,
                )
        except LauncherUntrusted as refusal:
            self._ask_about_launcher(record, refusal, unattended=unattended)
            return False
        except PortAlreadyBound as refusal:
            if in_docker and self._compose_error is not None:
                said = _port_conflict(display_text(record.name), refusal)
                # The holder may be the project's own server, which Docker did not
                # say. So no `port_taken`: another port would start a second one.
                self.action_failed.emit(
                    path,
                    Message(
                        QT_TRANSLATE_NOOP("Core", "%1 %2"), self._compose_error, said
                    ),
                )
                return False
            self._say_conflict(record, refusal)
            return False
        except SocketAlreadyBound as refusal:
            self._say_conflict(record, refusal)
            return False
        except SupervisorError as exc:
            self.action_failed.emit(path, _about(record.name, _reason(exc)))
            return False
        except OSError as exc:
            # The log file could not be opened. Distinct from SupervisorError
            # because it is about this machine rather than about the project.
            self.action_failed.emit(path, _about(record.name, _cleaned(why(exc))))
            return False
        except Exception as exc:
            # Anything else would escape a slot Qt invoked, a click or a
            # restart's `_on_stopped`, which PySide6 swallows: the user would
            # be told nothing (LWSM-1454).
            log.warning("starting %s raised", path, exc_info=True)
            self.action_failed.emit(path, _about(record.name, _cleaned(why(exc))))
            return False
        # Resolved again: the child is held under the folder a link names now.
        self._resolved.pop(path, None)
        if unit is not None:
            self._set_overlay(path, ProjectStatus.STARTING, service=True, timed=True)
            self._run_service_verb(
                path, "start", unit, adopted=unit != record.unit, conflict=conflict
            )
            return True
        if record.effective_port is None:
            self._started_on.pop(path, None)
        else:
            self._started_on[path] = _PassedPort(
                record.effective_port, record.port, override is not None
            )
        # A Compose start may download for minutes, so its time teaches nothing,
        # and its Stop is needed from the first moment.
        self._set_overlay(
            path,
            ProjectStatus.STARTING,
            service=in_docker,
            timed=not in_docker,
            in_docker=in_docker,
        )
        return True

    def _say_conflict(self, record: ProjectRecord, refusal: Exception) -> None:
        """Tell the user who is on `record`'s port or socket, and offer another port."""
        name = display_text(record.name)
        if isinstance(refusal, SocketAlreadyBound):
            # No `port_taken`: its handler offers *Change port…*.
            self.action_failed.emit(record.path, _socket_conflict(name, refusal))
        elif isinstance(refusal, PortAlreadyBound):
            self.action_failed.emit(record.path, _port_conflict(name, refusal))
            self.port_taken.emit(record.path)

    def _unit_conflict(
        self, record: ProjectRecord, unit: str
    ) -> SupervisorError | None:
        """The pre-flight for a start through `unit`: what is in its way, or None
        where systemd is to decide.

        Only a process that is named and is not the unit's own. The user's service
        manager holds the port of a service its `.socket` unit starts, and a holder
        nobody can name may be that service."""
        if self._supervisor is None:
            return None
        try:
            self._supervisor.preflight(record.effective_port, record.socket_path)
        except (PortAlreadyBound, SocketAlreadyBound) as refusal:
            holder = refusal.holder
            if holder is None or is_user_manager(holder):
                return None
            return None if runs_in_unit(holder, unit) else refusal
        except Exception:
            log.info("could not look at %s's port first", unit, exc_info=True)
        return None

    def _ask_about_launcher(
        self, record: ProjectRecord, refusal: LauncherUntrusted, *, unattended: bool
    ) -> None:
        """A start met a launcher nobody confirmed. Not a failure: the window
        shows what would run and calls back in. A login start has nobody to ask."""
        if unattended:
            self.action_failed.emit(
                record.path,
                Message(
                    QT_TRANSLATE_NOOP(
                        "Core",
                        "%1 was not started at login: its launcher is new or has "
                        "changed — press Start to see it",
                    ),
                    display_text(record.name),
                ),
            )
            return
        self._restart_asked.pop(record.path, None)
        self.confirmation_required.emit(record.path, refusal)

    def stop_project(
        self, path: Path, *, disclosed_holder: HolderIdentity | None = None
    ) -> None:
        """Signal the group, and show `stopping` immediately.

        The stop itself runs on a worker: a five-second grace period on the UI
        thread would freeze the window (ADR-0003).

        `disclosed_holder` is the holder the window's disclosure showed, by PID
        and start time; a foreign stop is refused when the port's holder is no
        longer that one.
        """
        record = self._record(path)
        if record is None or self._supervisor is None:
            # A restart that reaches no stop must not stay pending, or some
            # later ordinary Stop turns into a restart (known-issue-056,
            # LWSM-1323). Same on the foreign branch below.
            self._restarting.discard(path)
            self.action_failed.emit(
                path,
                Message(
                    QT_TRANSLATE_NOOP(
                        "Core", "cannot stop %1: nothing is supervising it"
                    ),
                    self._name_of(path),
                ),
            )
            return
        if self._stops_in_docker(record):
            self._stop_compose(record)
            return
        if path not in self._running():
            self._restarting.discard(path)
            if self.holder_changed(path, disclosed_holder):
                return
            # A `running (foreign)` project — this manager did not spawn it, so
            # there is no handle to signal through, and ADR-0003 forbids
            # signalling a bare PID. Its systemd unit is an identity rather than
            # a handle, and driving that breaks no rule (LWSM-1012).
            self._stop_foreign(path, record)
            return
        self._set_overlay(path, ProjectStatus.STOPPING)
        try:
            future = self._supervisor.stop_async(self._held_as(path))
            future.add_done_callback(lambda done: self._report_stop(path, done))
        except Exception as exc:
            # `submit` raises once the executor is shut down, and PySide6 drops
            # what escapes a slot: the row would read `stopping` for the
            # session and a restart's entry would turn a later Stop into a
            # restart. `start_project`'s catch-all, for the other button
            # (LWSM-1454, LWSM-1527).
            log.warning("stopping %s raised", path, exc_info=True)
            self._restarting.discard(path)
            self._clear_overlay(path)
            self.action_failed.emit(path, _about(record.name, _cleaned(why(exc))))

    def stop_foreign_tree(
        self, path: Path, tree: Tree, *, disclosed_holder: HolderIdentity | None = None
    ) -> None:
        """Signal a set the user confirmed: ADR-0004's foreign stop (LWSM-1301).

        The window enumerated the set, showed it, and enumerated it again after
        the yes. This re-checks only that the port's holder is still the one
        shown, then stops exactly that set on a worker.
        """
        record = self._record(path)
        if record is None:
            self.action_failed.emit(
                path,
                Message(
                    QT_TRANSLATE_NOOP("Core", "cannot stop %1: it is no longer listed"),
                    display_text(path.name),
                ),
            )
            return
        if self.holder_changed(path, disclosed_holder):
            return
        declared = (
            self._snapshot is not None
            and _declared_holder(record, self._snapshot) is not None
        )
        self._set_overlay(path, ProjectStatus.STOPPING)
        self._tree_pool.start(
            _TreeStopTask(
                path,
                tree,
                self._service_signals,
                self._latest_action.get(path),
                still_held=partial(_still_held, self._probe, record, declared),
            )
        )

    def restart_project(
        self, path: Path, *, disclosed_holder: HolderIdentity | None = None
    ) -> None:
        """Stop then start, with the same pre-flight check (ADR-0003).

        Sequenced through the stop's completion rather than run back to back:
        starting before the old process has released the port is exactly what
        the pre-flight check would then refuse. What that start is sure to be
        refused for, or asked about, comes first, while the server still runs.
        """
        record = self._record(path)
        claimed = None if record is None else self._claim_refusal(record)
        if claimed is not None:
            self.action_failed.emit(path, claimed)
            return
        if self._supervisor is not None and (
            path in self._running()
            or (record is not None and self._stops_in_docker(record))
        ):
            if self._start_is_held_up(path, None, ours=True):
                return
            self._restarting.add(path)
            self.stop_project(path)
            return
        if self.holder_changed(path, disclosed_holder):
            return
        unit = self._holder_unit(path)
        if (
            unit is not None
            and record is not None
            and record.launcher_override is not None
        ):
            # The service runs, and the user's own command is to run instead.
            if self._start_is_held_up(path, disclosed_holder):
                return
            self._restarting.add(path)
            self._stop_foreign(path, record)
            return
        if unit is not None:
            # One verb, not a stop chained into a start: ADR-0003's table gives
            # service-managed restart its own row, and systemd sequences the
            # two itself — which is the thing the managed path has to hand-roll
            # because a spawn before the port is released would be refused.
            self._pending_units[path] = unit
            # Not timed (LWSM-1403 § 4.3): the time would hold the stop too.
            self._set_overlay(path, ProjectStatus.STARTING, service=True)
            # systemd stops the old server itself, so until the verb has ended no
            # snapshot can tell it from the new one.
            self._evidence_from[path] = _NO_SNAPSHOT_YET
            self._run_service_verb(path, "restart", unit, adopted=True)
            self._restart_starts[path] = self._last_start[path]
            return
        self.start_project(path)

    def _start_is_held_up(
        self,
        path: Path,
        disclosed_holder: HolderIdentity | None,
        *,
        ours: bool = False,
    ) -> bool:
        """Whether a Restart may not stop anything yet: its start would be refused,
        which is said, or its launcher is new or has changed, which is asked. A yes
        comes back through `confirm_and_start`, which is told `disclosed_holder` and
        `ours`, whether the server to stop is this app's own."""
        check = self.launcher_check(path)
        if isinstance(check, LauncherUntrusted):
            self._restart_asked[path] = (disclosed_holder, ours)
            self.confirmation_required.emit(path, check)
        elif check is not None:
            self.action_failed.emit(path, check)
        return check is not None

    def _start_half(self, path: Path) -> bool:
        """The start of a Restart whose stop has ended. True when one began, as
        `start_project` says it. A worker may still have checks to do, or another
        verb to wait for, and a quit may come first (LWSM-1657)."""
        self._last_start.pop(path, None)
        if not self.start_project(path):
            return False
        on_a_worker = self._last_start.get(path)
        if on_a_worker is not None:
            self._restart_starts[path] = on_a_worker
        return True

    def offer_restore(self, paths: Iterable[Path]) -> None:
        """Offer, after the first poll, to start what the last session left running.

        `paths` are the servers the record kept through the last quit and
        adoption could not take back (LWSM-1035). Offered are those the first
        poll reads `stopped`: one still answering on its port, ours or not,
        needs no start, and one in another state would only be refused. One with
        no port never reads `stopped`, so it is offered unless something says
        it runs (LWSM-1675).
        """
        self._restore_pending = frozenset(paths)

    def _restorable(
        self, statuses: dict[Path, ProjectStatus], starting: tuple[Path, ...]
    ) -> tuple[Path, ...]:
        pending = self._records_of(self._restore_pending)
        ours = self._supervised()
        return tuple(
            record.path
            for record in self._records
            if record.path in pending
            and record.path not in starting
            and (
                statuses.get(record.path) is ProjectStatus.STOPPED
                or (
                    record.endpoint is None
                    and statuses.get(record.path) is ProjectStatus.UNKNOWN
                    and record.path not in ours
                )
            )
        )

    def request_login_starts(self) -> None:
        """Start, after the first poll, each project marked start-at-login.

        Called for a login launch only (LWSM-1027). Only what the first poll
        reads `stopped` is started: one already answering on its port, ours or
        not, needs no start. A project with no port never reads `stopped`, so it is
        started unless this app holds its server. A service whose `.socket` unit
        listens for it reads `port blocked`, and is started too. Each start is
        unattended, so nothing is asked.
        """
        self._login_pending = True

    def _start_at_login(self, statuses: dict[Path, ProjectStatus]) -> tuple[Path, ...]:
        """Start what `request_login_starts` promised; return what was tried.

        What was tried leaves the restore offer, started or not: a login start
        that failed has its reason on its row, and asking again would put a
        second question over it.

        A Compose project whose port is held is held back until Docker has said
        by whom: `_start_held_logins`.
        """
        self._login_held = {
            record.path
            for record in self._records
            if record.start_at_login and self._compose.undecided(record.path)
        }
        self._login_held_until = self._clock() + LOGIN_HOLD_SECONDS
        ours = self._supervised()
        tried = [
            record
            for record in self._records
            if record.start_at_login
            and (
                statuses.get(record.path) is ProjectStatus.STOPPED
                or (record.endpoint is None and record.path not in ours)
                or (
                    statuses.get(record.path) is ProjectStatus.PORT_BLOCKED
                    and self._systemd_decides(record)
                )
            )
            and record.path not in self._login_held
        ]
        tried_paths = {record.path for record in tried}
        missed = [
            record.name
            for record in tried
            if not self.start_project(record.path, unattended=True)
        ]
        # A stranger has the port, so its start would only be refused.
        missed += [
            record.name
            for record in self._records
            if record.start_at_login
            and statuses.get(record.path) is ProjectStatus.PORT_BLOCKED
            and record.path not in tried_paths
            and record.path not in self._login_held
        ]
        self._say_login_missed(missed)
        return tuple(record.path for record in tried)

    def _systemd_decides(self, record: ProjectRecord) -> bool:
        """Whether a start of `record` goes to systemd, with no stranger named on
        its port or socket (`_unit_conflict`)."""
        unit = self._start_unit(record)
        return unit is not None and self._unit_conflict(record, unit) is None

    def _start_held_logins(self, statuses: dict[Path, ProjectStatus]) -> None:
        """Start each held login start its state is now known for, and give up on
        the rest at the limit (LWSM-1628 § 4.9). One the user has since started or
        stopped is let go of."""
        late = self._clock() >= self._login_held_until
        missed: list[str] = []
        for record in list(self._records):
            path = record.path
            if path not in self._login_held:
                continue
            undecided = self._compose.undecided(path)
            if undecided and not late:
                continue
            self._login_held.discard(path)
            if path in self._compose_actions or not record.start_at_login:
                continue
            status = statuses.get(path)
            if (
                undecided
                or status is ProjectStatus.PORT_BLOCKED
                or (
                    status is ProjectStatus.STOPPED
                    and not self.start_project(path, unattended=True)
                )
            ):
                missed.append(record.name)
        self._login_held &= {record.path for record in self._records}
        self._say_login_missed(missed)

    def _say_login_missed(self, names: Iterable[str]) -> None:
        """With those already named: the new notice replaces that one."""
        missed = tuple(names)
        if missed:
            self.login_missed += missed
            self.login_start_missed.emit(self.login_missed)

    def launcher_check(self, path: Path) -> LauncherUntrusted | str | None:
        """What must be settled before a login start of `path` can run unasked.

        None: nothing — the launcher is confirmed, or systemd starts the
        project. A `LauncherUntrusted`: the question to ask now, while the user
        is here (LWSM-1027). A string: why a login start would be refused, to
        show — `start_project`'s refusals that do not depend on what is running
        at the time, so a tick never promises a start that cannot happen.
        """
        record = self._record(path)
        if record is None or self._supervisor is None:
            return Message(
                QT_TRANSLATE_NOOP("Core", "cannot start %1: nothing to start it with"),
                self._name_of(path),
            )
        claimed = self._claim_refusal(record)
        if claimed is not None:
            return claimed
        if self._start_unit(record) is not None:
            return None
        argv = _start_argv(record)
        if isinstance(argv, str):
            return argv
        try:
            self._supervisor.check_launcher(
                boundedpath.resolve_folder(record.path), argv, _chosen_port(record)
            )
        except LauncherUntrusted as refusal:
            return refusal
        except (LauncherRefused, OSError) as exc:
            return _about(record.name, _reason(exc))
        except Exception as exc:
            # The caller is a menu slot, where PySide6 would swallow it and
            # leave the box ticked with nothing said (`start_project`'s
            # LWSM-1454 reason).
            log.warning("checking the launcher of %s raised", path, exc_info=True)
            return _about(record.name, _cleaned(why(exc)))
        return None

    def confirm_trust(self, path: Path, fingerprint: str) -> str | None:
        """The user has seen the resolved path and argv, and said yes.

        Returns why the yes was not saved, or None."""
        if self._supervisor is None:
            return None
        return self._supervisor.trust.confirm(path, fingerprint)

    def why_login_yes_is_unsaved(self, path: Path) -> str | None:
        """Why the yes that a login start of `path` needs is still not saved,
        after one more try, or None. systemd starts a unit without one."""
        record = self._record(path)
        if self._supervisor is None or record is None or self._start_unit(record):
            return None
        return self._supervisor.trust.save_again(path)

    def stop_all_split(self) -> tuple[list[RowView], list[RowView]]:
        """What Stop all would stop, and what it would leave running.

        It stops what a row's own Stop stops without asking: a server this app
        runs, whether or not it has come up (`_stoppable`). Any other running
        server keeps its row's guarded Stop (ADR-0004), so it is left, and
        named, rather than stopped in a batch.
        """
        rows = self.rows()
        return [row for row in rows if _stoppable(row)], [
            row for row in rows if row.status in RUNNING_STATES and not _stoppable(row)
        ]

    def stop_all(self, paths: Iterable[Path]) -> None:
        """Stop each of `paths`, which the user said yes to, where it is still the
        project's own server: its unit may have come up since. One left up is told."""
        for path in paths:
            row = self.row(path)
            if row is not None and (_stoppable(row) or self._own_unit_may_run(row)):
                self.stop_project(path)
            elif row is None or row.status not in (
                ProjectStatus.STOPPED,
                ProjectStatus.STOPPING,
                ProjectStatus.FAILED,
            ):
                name = path.name if row is None else row.name
                self.action_failed.emit(
                    path,
                    Message(
                        QT_TRANSLATE_NOOP(
                            "Core",
                            "%1 was not stopped: it changed after Stop all asked",
                        ),
                        display_text(name),
                    ),
                )

    def _own_unit_may_run(self, row: RowView) -> bool:
        """Whether the project's own unit runs, or may: no stranger is named on a
        port that is held, or nobody can look."""
        if row.own_unit:
            return True
        record = self._record(row.path)
        unit = self._holder_unit(row.path)
        return (
            row.status in (ProjectStatus.UNKNOWN, ProjectStatus.PORT_BLOCKED)
            and record is not None
            and unit is not None
            and unit in (self._adopted_unit(row.path), record.unit)
        )

    def confirm_and_start(self, path: Path, fingerprint: str) -> str | None:
        """The user has seen the resolved path and argv, and said yes.

        A yes that could not be saved still starts the project. Returns why it
        was not saved, or None (LWSM-1605), and leaves the row alone: a start
        that works clears it, and one that fails puts its own reason there.
        Where a Restart asked, it goes on from its stop.
        """
        if self._supervisor is None:
            return None
        problem = self.confirm_trust(path, fingerprint)
        if path in self._restart_asked:
            holder, ours = self._restart_asked.pop(path)
            record = self._record(path)
            if (
                not ours
                or path in self._running()
                or (record is not None and self._stops_in_docker(record))
            ):
                self.restart_project(path, disclosed_holder=holder)
            elif self._holders.get(path) is not None:
                # Ours has ended, and nobody was shown who holds its port now.
                self._say_holder_changed(path)
            else:
                # Ours has ended, so nothing is left to stop. A Restart would go
                # to the project's service, which nobody was shown.
                self.start_project(path)
        else:
            self.start_project(path)
        return problem

    def run_action(self, path: Path, index: int) -> bool:
        """Run the project's custom command at `index` (LWSM-1029 § 4.6).

        `index` counts every stored element, `Broken` ones included. True
        when the command started. An unconfirmed command emits
        `command_confirmation_required` and starts nothing.
        """
        record = self._record(path)
        if record is None or self._supervisor is None:
            self.action_failed.emit(
                path,
                Message(
                    QT_TRANSLATE_NOOP("Core", "cannot run a command for %1"),
                    self._name_of(path),
                ),
            )
            return False
        name = display_text(record.name)
        action = actions.at(record.actions, index)
        if not isinstance(action, actions.RunCommand):
            self.action_failed.emit(
                path,
                Message(
                    QT_TRANSLATE_NOOP("Core", "%1: that menu entry is not a command"),
                    name,
                ),
            )
            return False
        if path in self._action_running:
            self.action_failed.emit(
                path,
                Message(
                    QT_TRANSLATE_NOOP("Core", "%1 is already running a command"), name
                ),
            )
            return False
        try:
            # Asked first: it gives up sooner, and its reason names the folder.
            boundedpath.resolve_folder(record.path)
            fingerprint = boundedpath.ask_files(
                record.path,
                action.argv,
                partial(actions.command_fingerprint, record.path, action.argv),
            )
        except (LauncherRefused, OSError) as exc:
            self.action_failed.emit(path, _about(name, _reason(exc)))
            return False
        if not self._supervisor.trust.is_command_confirmed(record.path, fingerprint):
            self.command_confirmation_required.emit(path, index, fingerprint)
            return False
        chosen = browsers.by_id(self._browsers, record.browser)
        label = action.label
        signals = self._command_signals

        def done(outcome: ActionOutcome) -> None:
            _emit_or_log(
                lambda: signals.finished.emit(path, label, outcome),
                "a command ended after the window closed",
                "reporting a finished command failed",
            )

        try:
            self._supervisor.run_action(
                record.path,
                record.name,
                label,
                action.argv,
                record.effective_port,
                None if chosen is None else browsers.browser_variable(chosen),
                timeout=actions.ACTION_TIMEOUT_SECONDS,
                on_done=done,
            )
        except (SupervisorError, OSError) as exc:
            self.action_failed.emit(
                path,
                Message(
                    QT_TRANSLATE_NOOP("Core", "%1: %2 failed to start: %3"),
                    name,
                    display_text(label),
                    _cleaned(why(exc)),
                ),
            )
            return False
        self._action_running.add(path)
        self.projects_changed.emit()
        return True

    def confirm_command(self, path: Path, fingerprint: str) -> str | None:
        """The user has seen the command and said Run. Returns why the yes was
        not saved, or None, as `confirm_trust` does."""
        if self._supervisor is None:
            return None
        return self._supervisor.trust.confirm_command(path, fingerprint)

    def _on_command_finished(self, path: Path, label: str, outcome: object) -> None:
        self._action_running.discard(path)
        self.projects_changed.emit()
        self.command_finished.emit(path, label, outcome)

    def forget_trust(self, path: Path) -> str | None:
        """The user withdrew their "yes, run it", so the next Start, and each
        custom command, asks again (LWSM-1319). Idempotent, like `TrustStore.revoke`.

        Returns `revoke`'s reason when the withdrawal was not saved, so the
        window does not promise a lasting change (LWSM-1474). With no
        supervisor there is no trust store in reach, and `trust.json` is left
        as it was, so that is a reason too. Raises `revoke`'s
        `TrustNotWithdrawn`."""
        if self._supervisor is None:
            return Message(
                QT_TRANSLATE_NOOP(
                    "Core", "no trust store is open, so nothing was withdrawn"
                )
            )
        return self._supervisor.trust.revoke(path)

    def log_source(self, path: Path) -> LogSource | None:
        """Where the log panel reads this project's output from (LWSM-1015).

        ADR-0003's logs row: a server of ours writes our log file; a project
        run by its own systemd user unit writes that unit's journal. A child
        of ours wins even when the project also has a unit, because the
        output of THIS server is in the file. The unit is the project's own
        only — the one the holder is in when ADR-0003's check passed, one
        adopted this session, or the one the scanner bound — never just any
        unit the holder sits in: a terminal's unit holds every server started
        from it (`_is_project_unit`).

        A `running (foreign)` server writes neither, so the source says its
        output is unavailable (design.md § Observability); the file is still
        named, since it holds this app's earlier output for the project.
        """
        record = self._record(path)
        if record is None:
            return None
        supervisor = self._supervisor
        ours = path in self._supervised()
        if not ours:
            unit = self._log_unit(record)
            if unit is not None:
                return LogSource(unit=unit)
        file = (
            None
            if supervisor is None
            else supervisor.log_path_for(self._held_as(path), record.name)
        )
        if supervisor is not None and self._is_compose(record):
            containers = self._compose.containers(path)
            starting = supervisor.compose_up_running(path)
            if containers and not starting and path not in self._compose_failed:
                return LogSource(
                    compose_project=containers[0].project,
                    run=self._compose_runs.get(path, 0),
                )
        foreign = not ours and self._status_of(path) is ProjectStatus.RUNNING_FOREIGN
        return LogSource(file=file, output_unavailable=foreign)

    def _log_unit(self, record: ProjectRecord) -> str | None:
        holder = self._holders.get(record.path)
        if holder is not None:
            # A NAMED holder decides, as in `_holder_unit`: one outside the
            # project's own unit is something else, so a stopped bound unit's
            # journal is not its output (LWSM-1527).
            unit = self._units.get(holder)
            return unit if self._is_project_unit(record, unit) else None
        if record.launcher_override is not None:
            return None
        return self._adopted_units.get(record.path) or record.unit

    def holder_identity(self, path: Path) -> HolderIdentity | None:
        """The holder of the project's port or socket as a disclosure is about
        to show it: PID and start time, or None when nothing holds it
        (LWSM-1444)."""
        pid = self._holders.get(path)
        return None if pid is None else holder_identity(pid)

    def holder_changed(self, path: Path, disclosed: HolderIdentity | None) -> bool:
        """Refuse a foreign action whose holder changed after it was disclosed.

        Public because the window calls it for an action it takes itself:
        Open (LWSM-1445).

        The window's disclosure is modal, and polls go on underneath it. If the
        port or socket is now held by a different process, the user said yes to a server
        that is no longer there, and ADR-0004 asks again rather than acting on
        the new one (L6-L5). `None` means nothing was disclosed.

        A different process is a different PID, or the same PID with another
        start time: one reissued during the wait (LWSM-1444). A disclosure
        whose start time could not be read compares the PID alone.
        """
        if disclosed is None:
            return False
        record = self._record(path)
        name = self._name_of(path)
        on_socket = _on_socket(record)
        pid, started = disclosed
        if self._holders.get(path) == pid and (
            started is None or holder_identity(pid) == disclosed
        ):
            return False
        if self._last_error is not None or self._sockets_unread(record):
            # `_holders` is empty because nobody could look: the holder is
            # unknown, not changed (review-code 2026-10-08 L02-L3). Still
            # refused, since nothing can confirm it is the one disclosed.
            self.action_failed.emit(
                path,
                Message(
                    QT_TRANSLATE_NOOP(
                        "Core",
                        "the socket table cannot be read right now, so the server "
                        "holding %1's socket could not be checked again — nothing "
                        "was done; try again",
                    ),
                    name,
                )
                if on_socket
                else Message(
                    QT_TRANSLATE_NOOP(
                        "Core",
                        "the port table cannot be read right now, so the server "
                        "holding %1's port could not be checked again — nothing "
                        "was done; try again",
                    ),
                    name,
                ),
            )
            return True
        self._say_holder_changed(path)
        return True

    def _say_holder_changed(self, path: Path) -> None:
        name = self._name_of(path)
        self.action_failed.emit(
            path,
            Message(
                QT_TRANSLATE_NOOP(
                    "Core",
                    "the server holding %1's socket changed while you were "
                    "deciding — nothing was done; try again",
                ),
                name,
            )
            if _on_socket(self._record(path))
            else Message(
                QT_TRANSLATE_NOOP(
                    "Core",
                    "the server holding %1's port changed while you were "
                    "deciding — nothing was done; try again",
                ),
                name,
            ),
        )

    def _holder_unit(self, path: Path) -> str | None:
        """The systemd unit holding this project's port, if any.

        Resolved from the live holder PID first, then from what this session has
        already adopted — in that order, because a unit that has been restarted
        since has a new PID and the live answer is the current one. Last, the
        unit the scanner bound: a holder the kernel will not name must not make
        a bound project unstoppable (ADR-0003 review loop 2).

        A NAMED holder in no unit stops here with None. The bound unit's own
        process would sit in that unit's cgroup, so this holder is something
        else, and driving the bound unit would leave the port held. Not so the
        user's service manager, which listens for a unit's own `.socket` unit.
        """
        pid = self._holders.get(path)
        if pid is not None and not is_user_manager(pid):
            return unit_for_pid(pid)
        adopted = self._adopted_unit(path)
        if adopted is not None:
            return adopted
        record = self._record(path)
        return None if record is None else record.unit

    def _adopted_unit(self, path: Path) -> str | None:
        """The unit adopted for `path`, or one whose check is still out.

        For driving it: a Start or Stop issued meanwhile goes to the same
        unit. The classifier reads `_adopted_units` alone (LWSM-1453).
        """
        return self._adopted_units.get(path) or self._pending_units.get(path)

    def _start_unit(self, record: ProjectRecord) -> str | None:
        """The unit a start of `record` goes through, or None where the app runs a
        command itself: always so once the user chose one (LWSM-1641)."""
        if record.launcher_override is not None:
            return None
        return self._adopted_unit(record.path) or _bound_unit(record)

    def _stop_foreign(self, path: Path, record: ProjectRecord) -> None:
        """Stop a server this manager did not start.

        Nothing is signalled here. The holder's unit is resolved from its own
        cgroup and `systemctl` is asked to stop it BY NAME, so a PID recycled
        between the poll and the click cannot be signalled by mistake — which is
        the hazard ADR-0003's bare-PID ban is about.

        A holder with no unit is refused with a reason rather than signalled.
        Signalling a process set this app did not create is LWSM-1012's other
        half and needs the enumeration-and-confirm ADR-0004 describes.
        """
        unit = self._holder_unit(path)
        if unit is None:
            # Nothing is stopped, so no Restart goes on from here.
            self._restarting.discard(path)
        if unit is None and path in self._managed | self._reaped | self._reaped_since:
            # Our own child, gone since the last poll.
            self.action_failed.emit(
                path,
                Message(
                    QT_TRANSLATE_NOOP("Core", "%1 had already stopped"),
                    display_text(record.name),
                ),
            )
            return
        if unit is None:
            self.action_failed.emit(
                path,
                Message(
                    QT_TRANSLATE_NOOP(
                        "Core",
                        "%1 was not started by this manager and is not a systemd "
                        "user service, so it cannot be stopped from here",
                    ),
                    display_text(record.name),
                ),
            )
            return
        # Held before the verb runs, not after: once the unit stops, nothing
        # holds its port and the PID that named it is gone, so a Start
        # afterwards would have nothing left to resolve. Pending until the
        # binding check passes (LWSM-1453).
        self._pending_units[path] = unit
        self._set_overlay(path, ProjectStatus.STOPPING)
        # Until the verb has ended a free port is no sign of it: a server that
        # never came up has held none.
        self._evidence_from[path] = _NO_SNAPSHOT_YET
        self._run_service_verb(path, "stop", unit, adopted=True)

    def _run_service_verb(
        self,
        path: Path,
        verb: str,
        unit: str,
        *,
        adopted: bool = False,
        conflict: Exception | None = None,
    ) -> None:
        """`adopted` marks a unit read off the port's holder rather than bound
        by the scanner, which must pass ADR-0003's binding rule before it is
        driven (review-code 2026-10-01 L3-M4)."""
        record = self._record(path)
        # As a launched server is given it (ADR-0002): nothing below 1024.
        port = port_to_pass(None if record is None else record.effective_port)
        begun = None if verb == "stop" else threading.Event()
        if begun is not None:
            self._last_start[path] = begun
        pool = self._unit_stop_pool if verb == "stop" else self._service_pool
        pool.start(
            _ServiceTask(
                path,
                verb,
                unit,
                self._service_signals,
                port,
                bind_to=path if adopted else None,
                action=self._latest_action.get(path),
                quitting=self._quitting,
                conflict=conflict,
                begun=begun,
            )
        )

    def _on_service_done(
        self, path: Path, outcome: object, action: int | None = None
    ) -> None:
        """Report a failure; let the next poll decide what the row now says.

        Takes a `systemctl` verb's outcome and a foreign tree stop's alike; the
        latter names no unit (`unit == ""`).

        Nothing here sets a status. An exit code of 0 means systemd accepted the
        verb and no more, so the socket table stays the authority — ADR-0004's
        rule, and the same one the managed stop already follows.

        The emit is unconditional and in a `finally` for `_on_stopped`'s reason:
        the overlay this cleared is not something `_maybe_emit` can see, so
        without it the row keeps a transition that has already finished.

        `action` is the click the outcome answers. After a later one it says
        nothing the row should show, and only what it proved of the unit is kept.
        """
        if self._stopped:
            return
        superseded = action is not None and action != self._latest_action.get(path)
        try:
            # The later click may be driving that unit, its own check still out.
            pending = self._pending_units.get(path)
            restarting = not superseded and path in self._restarting
            if not superseded:
                self._restarting.discard(path)
                self._pending_units.pop(path, None)
            if (
                pending is not None
                and isinstance(outcome, UnitOutcome)
                and outcome.bound
                and outcome.unit == pending
            ):
                # The check passed, whatever the verb did after it: the unit
                # is the project's own from here (LWSM-1453). A check that
                # raised proves nothing and adopts nothing (LWSM-1606).
                self._adopted_units[path] = pending
            if superseded:
                if isinstance(outcome, UnitOutcome) and not outcome.ok:
                    log.warning(
                        "an earlier %s of %s failed: %s",
                        outcome.verb,
                        path,
                        display_text(outcome.reason),
                    )
            elif (
                isinstance(outcome, UnitOutcome)
                and outcome.timed_out
                and outcome.verb != "stop"
                and path in self._statuses  # a Rescan may have dropped it
                and self._status_of(path) in _UNDER_WAY
            ):
                # We stopped waiting; systemd did not stop starting it. Its state
                # settles the row, as after a start it accepted: slowness is not
                # failure (ADR-0004, LWSM-1667).
                log.info("%s of %s outlasted our wait", outcome.verb, path)
                # Not `_watch_unit`: a restart may still be stopping the old
                # server, which `_on_unit_state` waits out.
                self._watched_units[path] = outcome.unit
            elif isinstance(outcome, UnitOutcome) and not outcome.ok:
                if outcome.unbound and self._adopted_units.get(path) == outcome.unit:
                    # Forgotten, or the next Start drives the refused unit.
                    del self._adopted_units[path]
                self._clear_overlay(path)
                # A Restart that did not begin is not one a quit cut off.
                self._restart_starts.pop(path, None)
                record = self._record(path)
                if outcome.missing:
                    # Forgotten above, so this start goes another way.
                    self.start_project(path)
                elif outcome.conflict is not None and record is not None:
                    self._say_conflict(record, outcome.conflict)
                else:
                    self.action_failed.emit(
                        path,
                        _verb_failed(
                            outcome.verb,
                            self._name_of(path),
                            _cleaned(outcome.reason),
                        ),
                    )
            elif isinstance(outcome, UnitOutcome):
                # Exclusive with the failure above: one click must not put a
                # success and a failure on screen together, since the user would
                # believe whichever arrived last.
                if outcome.listening:
                    name = self._name_of(path)
                    sockets = display_text(", ".join(outcome.listening))
                    self.action_failed.emit(
                        path,
                        Message(
                            QT_TRANSLATE_NOOP(
                                "Core",
                                "%1 has stopped, but its start command was not run: "
                                "%2 still listens for its service, so the next "
                                "connection starts the service again",
                            ),
                            name,
                            sockets,
                        )
                        if restarting
                        else Message(
                            QT_TRANSLATE_NOOP(
                                "Core",
                                "%1 has stopped, but %2 still listens for it, so "
                                "the next connection starts it again",
                            ),
                            name,
                            sockets,
                        ),
                    )
                elif restarting:
                    if self._start_half(path):
                        return
                else:
                    self.action_done.emit(path, outcome.verb)
                pending_status = self._overlays.get(path)
                if outcome.verb == "stop":
                    self._command_is_over(path, ProjectStatus.STOPPING)
                elif pending_status is ProjectStatus.STARTING:
                    self._watch_unit(path, outcome)
        finally:
            self.projects_changed.emit()

    def _watch_unit(self, path: Path, outcome: UnitOutcome) -> None:
        """Let the unit's own state settle a `starting` row."""
        self._watched_units[path] = outcome.unit
        if outcome.verb == "restart":
            self._evidence_from[path] = self._snapshots_sent + 1

    def _report_stop(self, path: Path, done: Future[StopOutcome]) -> None:
        """Runs on the WORKER thread. Emits, and does nothing else.

        Anything raising here would be swallowed by `concurrent.futures`, which
        logs it and moves on — so the emission is the whole body, and the work
        happens in the slot on the GUI thread.
        """
        try:
            outcome: object = done.result()
        except BaseException as exc:
            # As wide as the language allows, and for `_SnapshotTask.run`'s
            # reason: an exception escaping a future's done-callback is logged
            # by `concurrent.futures` and dropped, so the overlay would stay set
            # and the row would read `stopping` for the life of the session.
            outcome = exc
        _emit_or_log(
            lambda: self._action_signals.stopped.emit(path, outcome),
            # The controller was torn down while the stop was in flight.
            "a stop finished with no live signaller",
            "a stop finished without reporting",
        )

    def _on_stopped(self, path: Path, outcome: object) -> None:
        """Handle the outcome, then re-render whatever the answer was.

        The emit is unconditional and in a `finally` because the supervisor's
        stop reservation — which `RowView.stopping` reads and Start is gated on
        (LWSM-1191) — is released before the future resolves, and nothing else
        observes it: `_maybe_emit` compares statuses only, and a port-less
        project's status never changes. Without this the Start button would
        stay disabled until some unrelated change re-rendered the row, which is
        LWSM-1133's defect reached by another route. Measured: the test for the
        gate timed out waiting for this signal.
        """
        if self._stopped:
            return
        try:
            self._apply_stop_outcome(path, outcome)
        finally:
            self.projects_changed.emit()

    def _command_is_over(self, path: Path, pending: ProjectStatus) -> None:
        """A stop has reported, so the next snapshot ends its `stopping`.

        Whatever it shows: something else may have taken the port already, and then
        no poll reads `stopped`. Where the table cannot be read there is no next
        snapshot, and the row falls back to its held status, which says nothing
        was observed (LWSM-1372). A Compose command waits for its reading
        instead (`_compose_overlay_ends`), a start's as well, and only the rule
        for an unreadable table is for it.
        """
        if self._overlays.get(path) is not pending:
            return
        self._over_from[path] = self._snapshots_sent + 1
        if self._last_error is not None:
            self._clear_overlay(path)

    def _apply_stop_outcome(self, path: Path, outcome: object) -> None:
        pending_restart = path in self._restarting
        self._restarting.discard(path)
        if isinstance(outcome, BaseException):
            self._clear_overlay(path)
            self.action_failed.emit(
                path,
                _verb_failed("stop", self._name_of(path), _cleaned(why(outcome))),
            )
            return
        if isinstance(outcome, StopOutcome):
            if outcome.warning:
                # A bound port after a stop is a warning, never a second signal.
                self.action_failed.emit(
                    path, _cleaned(outcome.warning, clean_display_text)
                )
            if outcome.port_still_bound:
                # Terminal (LWSM-1134): our child is gone and the port is
                # still held, so every poll from here reports `running` and
                # `STOPPING`'s target is unreachable. WHOSE the holder is goes
                # unasked — nothing checks, and it may be a straggler of our
                # own (LWSM-1225). What makes this terminal is that the port is
                # held, not who holds it.
                # Keyed on `port_still_bound`, NOT on `warning` — a warning is
                # also emitted when the probe could not be read, and there the
                # port's state is unknown rather than held, so nothing terminal
                # has been observed and the ordinary settle must still apply.
                self._clear_overlay(path)
        # Straight into the start, which re-runs the pre-flight check. A refused
        # one leaves a stop like any other.
        if pending_restart and self._start_half(path):
            return
        # Not cleared at once: the process is gone, but the port is what the row
        # reports, and only a poll can say it has been released.
        self._command_is_over(path, ProjectStatus.STOPPING)

    def _record(self, path: Path) -> ProjectRecord | None:
        return next((record for record in self._records if record.path == path), None)

    def _name_of(self, path: Path) -> str:
        """The project's name as its row shows it; its folder's where none is listed."""
        record = self._record(path)
        return display_text(path.name if record is None else record.name)

    def _set_overlay(
        self,
        path: Path,
        status: ProjectStatus,
        *,
        service: bool = False,
        timed: bool = False,
        in_docker: bool = False,
    ) -> None:
        """`service` marks a `starting` with no child of ours: a unit's, or a
        Compose project's. `timed` marks a Start whose time to come up is learned
        (LWSM-1403). `in_docker`: a docker command answers for it (LWSM-1628)."""
        # A reap before this is about the previous child, not the one this
        # action is about to spawn.
        self._reaped.discard(path)
        self._reaped_since.discard(path)
        self._actions_begun += 1
        self._latest_action[path] = self._actions_begun
        self._evidence_from[path] = self._snapshots_sent + 1
        self._over_from.pop(path, None)
        self._restart_starts.pop(path, None)
        # The unit an earlier start is watched by reads `inactive` until systemd
        # gets to this one.
        self._watched_units.pop(path, None)
        self._overlays[path] = status
        self._overlay_upkeep[path] = self._upkeep_count
        if service:
            self._service_starts.add(path)
        else:
            self._service_starts.discard(path)
        if in_docker:
            self._compose_overlays.add(path)
        else:
            self._compose_overlays.discard(path)
        self._track_starting(timed=path if timed else None)
        self.projects_changed.emit()

    def _clear_overlay(self, path: Path) -> None:
        if path in self._overlays:
            self._drop_overlay(path)
            self._track_starting()
            self.projects_changed.emit()

    def _drop_overlay(self, path: Path) -> None:
        """End one project's overlay, with no signal: the caller emits."""
        self._overlays.pop(path, None)
        self._service_starts.discard(path)
        self._compose_overlays.discard(path)
        self._overlay_upkeep.pop(path, None)
        self._evidence_from.pop(path, None)
        self._over_from.pop(path, None)

    def _track_starting(self, *, timed: Path | None = None) -> dict[Path, float]:
        """Start the clock for a row that now reads `starting`, and drop it for
        one that no longer does (LWSM-1402).

        Keyed on the row, not the overlay: a row moves between the overlay's
        `starting` and the derived one, and its count must carry on from its
        own start (LWSM-1202).

        `timed` is the row a Start of ours just marked `starting`; its clock is
        timed only if it starts here. Returns how long each dropped timed row
        was starting, for the poll to learn from (LWSM-1403 § 4.3).
        """
        starting = {
            path
            for path in self._statuses
            if self._status_of(path) is ProjectStatus.STARTING
        }
        starting.update(
            path
            for path, status in self._overlays.items()
            if status is ProjectStatus.STARTING
        )
        now = self._clock()
        ended: dict[Path, float] = {}
        for path in set(self._starting_since) - starting:
            began = self._starting_since.pop(path)
            if path in self._timed_starts:
                self._timed_starts.discard(path)
                ended[path] = now - began
        for path in starting - set(self._starting_since):
            self._starting_since[path] = now
            if path == timed:
                self._timed_starts.add(path)
        return ended

    def _learn_start_times(
        self, ended: dict[Path, float], statuses: dict[Path, ProjectStatus]
    ) -> bool:
        """Fold each timed start that came up into its record's usual time.

        Only `RUNNING`: a server that reads `running (foreign)` was not this
        start's, and any other end taught nothing (LWSM-1403 § 4.3). The new
        value is the measurement, or its mean with the old one rounded up, so
        one unusually slow start moves it halfway. True when a record changed.
        """
        low, high = USUAL_START_RANGE
        records = list(self._records)
        for index, record in enumerate(records):
            elapsed = ended.get(record.path)
            if (
                elapsed is None
                or statuses.get(record.path) is not ProjectStatus.RUNNING
            ):
                continue
            measured = max(low, round(elapsed))
            if measured > high:
                continue
            old = record.usual_start_seconds
            usual = measured if old is None else (old + measured + 1) // 2
            if usual != old:
                records[index] = replace(record, usual_start_seconds=usual)
        if records == self._records:
            return False
        self._records = records
        return True

    def records(self) -> list[ProjectRecord]:
        """The records themselves, for a caller that merges rather than renders.

        `rows()` is what the UI reads; this is what LWSM-1131's rescan hands to
        `registry.merge`. Kept separate so the window still holds no state of
        its own — it asks the controller rather than keeping a second copy that
        could disagree (`design.md § Components`).
        """
        return list(self._records)

    def forget_unit_bindings(self) -> None:
        """Drop ADR-0003's kept answers, so the next poll asks `systemctl` again.

        Kept between polls so a tick does not ask every second, and dropped on
        Rescan, where the user asks the app to look again: a unit file edited
        since is then checked afresh (LWSM-1501).
        """
        self._unit_binding.clear()

    def set_records(self, records: list[ProjectRecord]) -> None:
        """Replace the project list, keeping every status still true.

        Resetting to `UNKNOWN` across the board would blank the window for up to
        a poll interval after a rescan that changed one row — and `UNKNOWN`
        means *nobody looked*, which would be false of every record that was
        already being polled (`§ O5`). It is true of a record whose port or
        socket moved, so that one alone goes back to `UNKNOWN`.
        """
        before = {record.path: record.endpoint for record in self._records}
        launched_by = {record.path: _launched_by(record) for record in self._records}
        # A record whose endpoint moved keeps nothing found on the old one: its
        # status, ownership and holder were all read off one it no longer
        # uses (review-code 2026-10-08 L02-L4). The next poll reads the new one.
        moved = {
            record.path
            for record in records
            if record.path in before and before[record.path] != record.endpoint
        }
        self._records = records
        # A link led elsewhere is followed from the next Start: what runs is still
        # held under the folder it named before.
        supervisor = self._supervisor
        running = () if supervisor is None else supervisor.running()
        self._resolved = {
            path: folder
            for path, folder in self._resolved.items()
            if folder in running
            or (supervisor is not None and supervisor.is_stopping(folder))
        }
        self._statuses = {
            record.path: (
                ProjectStatus.UNKNOWN
                if record.path in moved
                else self._statuses.get(record.path, ProjectStatus.UNKNOWN)
            )
            for record in records
        }
        self._managed -= moved
        for path in moved:
            self._holders.pop(path, None)
        # A start at work on a command that has changed since teaches no time for
        # the new one (LWSM-1403 § 4.4).
        self._timed_starts -= {
            record.path
            for record in records
            if launched_by.get(record.path) != _launched_by(record)
        }
        # A record that left, turned its check off, or moved its endpoint or page
        # keeps no answer (LWSM-1034 § 4.2). `rows` would hide it anyway; this
        # stops it lingering in memory.
        current = {record.path: record for record in records}
        for path, (endpoint, page, _answer) in list(self._health.items()):
            kept = current.get(path)
            if (
                kept is None
                or not kept.health_check
                or kept.endpoint != endpoint
                or _health_page(kept) != page
            ):
                del self._health[path]
        self._https = {p: known for p, known in self._https.items() if p in current}
        self.projects_changed.emit()

    @property
    def poll_interval_ms(self) -> int:
        """The poll cadence in force now, whatever `settings.json` says."""
        return self._timer.interval()

    def set_browsers(self, found: tuple[browsers.Browser, ...]) -> None:
        """The browsers a start may hand a project as `BROWSER` (LWSM-1586).

        Given, not scanned: the window already reads every desktop entry once,
        and a second walk would double that cost at start-up.
        """
        self._browsers = found

    def set_poll_interval_ms(self, interval_ms: int) -> None:
        """Change the poll cadence, taking effect without a restart (LWSM-1018).

        `QTimer.setInterval` is honoured on a running timer, so there is no
        stop/start dance and no lost tick. It is deliberately NOT clamped here:
        `settings._bounded_int_or_reason` refuses a value outside the range
        before it is ever stored, and a second, silent clamp at the point of
        use would turn a rejected setting into one that appears to work.
        """
        self._timer.setInterval(interval_ms)

    def start_polling(self) -> None:
        # A stopped controller stays stopped: `poll_once` returns at once on
        # `_stopped`, so restarting the timer would tick forever and observe
        # nothing, silently (known-issue-009, LWSM-1323). Refused aloud; a
        # caller that needs polling again builds a new controller.
        if self._stopped:
            raise RuntimeError("a stopped ProjectController cannot poll again")
        # Poll immediately rather than leaving the window blank for a second.
        self.poll_once()
        self._timer.start()
        self._health_timer.start()

    def begin_quit(self) -> None:
        """Timer off, delivery refused, every queued Stop begun, and no wait.

        Apart from `stop()`, which waits, so that `main` can let a relaunch in
        between the two. Idempotent.

        `_stopped` is what closes INV-16, and it is checked in the slots rather
        than enforced by disconnecting here. Cutting the connections only
        helps while the emit has not yet happened: Qt dispatches a
        `QMetaCallEvent` that has already been **posted** regardless of any
        later disconnect, so a probe finishing just before `stop()` still
        delivered on the next spin (LWSM-1098). The earlier disconnect closed
        the window it was measured against and no other.
        """
        self._stopped = True
        self._timer.stop()
        self._health_timer.stop()
        # `_report_stop` emits on this from the supervisor's executor, which
        # nothing here waits for; as a child it would be destroyed under that
        # thread with the controller (LWSM-1233's hazard, LWSM-1527). Parentless,
        # the Python reference the callback holds keeps it alive.
        self._action_signals.setParent(None)
        # The watcher of a Compose `up` emits on this one the same way. And no
        # Start still at its checks may begin one now.
        self._compose_signals.setParent(None)
        self._compose_actions.clear()
        # Otherwise a suppressed run's count dies with the process.
        self._flush_repeated_error()
        self._in_flight = False
        # Every queued Stop begins now, and no Start: once begun, systemd or Docker
        # carries it out whether or not this app is still there.
        self._quitting.set()
        self._unit_stop_pool.setMaxThreadCount(_QUIT_THREADS)
        self._tree_pool.setMaxThreadCount(_QUIT_THREADS)
        self._compose_pool.setMaxThreadCount(_QUIT_THREADS)

    def stop(self) -> None:
        """`begin_quit`, then a bounded wait for the tasks still at work.

        Without the wait a pool thread emits into a controller being torn
        down — the flake `docs/standards/testing-overrides.md § T5` exists to prevent.
        Idempotent: `main` calls it, and so does every test fixture.
        """
        self.begin_quit()
        self._pool = self._join_or_abandon(
            self._pool, self._signals, "a port probe was", 1
        )
        self._tree_pool = self._join_or_abandon(
            self._tree_pool,
            self._service_signals,
            "a foreign stop was",
            TREE_STOP_THREADS,
            TREE_STOP_WAIT_MS,
        )
        # These need it more: a `systemctl stop` waits out the unit's own
        # shutdown, so its pool is the one most likely to still be busy at
        # teardown.
        self._unit_stop_pool = self._join_or_abandon(
            self._unit_stop_pool,
            self._service_signals,
            "a systemctl stop was",
            UNIT_STOP_THREADS,
        )
        self._service_pool = self._join_or_abandon(
            self._service_pool,
            self._service_signals,
            "a systemctl verb was",
            SERVICE_THREADS,
        )
        # The health pool (LWSM-1034 INV-7): one call is bounded by
        # `health.HEALTH_TIMEOUT_SECONDS` per socket operation, not overall, so
        # a server trickling its reply could otherwise hold the quit.
        self._health_pool = self._join_or_abandon(
            self._health_pool,
            self._health_signals,
            "a health check was",
            HEALTH_THREADS,
        )
        self._scheme_pool = self._join_or_abandon(
            self._scheme_pool,
            self._scheme_signals,
            "an https question was",
            SCHEME_THREADS,
        )
        # The upkeep pool (LWSM-1401): a group walk or a log copy on a slow
        # disk must not hold the quit either.
        self._upkeep_in_flight = False
        self._upkeep_pool = self._join_or_abandon(
            self._upkeep_pool,
            self._upkeep_signals,
            "the poll's process work was",
            1,
        )
        # A `docker stop` given up here is not ended: it is a process of its own,
        # and finishes unless the desktop ends everything the app left behind.
        self._docker_pool = self._join_or_abandon(
            self._docker_pool, self._compose_signals, "a reading of Docker was", 1
        )
        self._compose_pool = self._join_or_abandon(
            self._compose_pool,
            self._compose_signals,
            "a Docker start or stop was",
            COMPOSE_THREADS,
        )

    def _join_or_abandon(
        self,
        pool: QThreadPool,
        signals: QObject,
        what: str,
        threads: int,
        wait_ms: int | None = None,
    ) -> QThreadPool:
        """Wait `wait_ms`, or `STOP_WAIT_MS`, for `pool`; if its worker is still
        busy, abandon it and return a fresh one, else return `pool` itself.

        An unbounded wait would make a task that never returns into an app that
        cannot be quit, which `§ 6` does not promise — it promises only a stale
        display. Logging and returning would leave the pool parented, and
        `~QThreadPool` then runs the unbounded join anyway (LWSM-1139). Every
        pool `stop()` waits on goes through here, so none can miss a step.
        """
        wait_ms = STOP_WAIT_MS if wait_ms is None else wait_ms
        if pool.waitForDone(wait_ms):
            return pool
        log.warning(
            "%s still running after %d ms; abandoning it so the app can quit",
            what,
            wait_ms,
        )
        abandon_pool(pool, signals)
        fresh = QThreadPool(self)
        fresh.setMaxThreadCount(threads)
        return fresh

    def close_supervisor(self) -> None:
        """Release the supervisor's descriptors and threads, if there is one.

        Separate from `stop()` because it is a different subject: `stop()` is
        about this controller's poll, and this is about children that
        deliberately **outlive** the window (ADR-0003). Idempotent.
        """
        if self._supervisor is not None:
            close = getattr(self._supervisor, "close", None)
            if close is not None:
                close()

    def freeze_started_record(self) -> None:
        """Stop the supervisor writing `started.json`, if there is one (LWSM-1447).

        Optional on the supervisor, as `close` is, so test doubles need not grow
        it. A Restart still in its stop half never gets its start half now, nor does
        one whose start had not truly begun, so the record keeps its project for the
        next launch to offer (LWSM-1642, LWSM-1657).
        """
        cut_off = self._restarting | {
            path for path, begun in self._restart_starts.items() if not begun.is_set()
        }
        if self._supervisor is not None:
            freeze = getattr(self._supervisor, "freeze_started_record", None)
            if freeze is not None:
                freeze(
                    [
                        (
                            self._held_as(record.path),
                            record.name,
                            record.effective_port,
                        )
                        for record in self._records
                        if record.path in cut_off
                    ]
                )

    def poll_once(self) -> None:
        if self._stopped:
            # A stray tick after stop() would re-arm delivery into a controller
            # the app has already torn down (LWSM-1111).
            return
        self._check_watched_unit()
        supervisor = self._supervisor
        if supervisor is None:
            # Nothing to reap or rotate, so straight to the snapshot.
            if self._in_flight:
                # design.md § Data flow: "the poll skips a tick rather than
                # queueing". Queueing is how a briefly-slow socket table
                # becomes a permanently-lagging one.
                return
            self._start_snapshot()
            return
        if self._upkeep_in_flight:
            # Skipped rather than queued, for the snapshot's reason.
            return
        # The upkeep runs whether or not a snapshot is out (LWSM-1136: a log
        # cap that lapses when the socket table is slow is not a cap). Only a
        # tick that finds no snapshot out reserves the next one, which
        # `_on_upkeep` starts once the reap is known.
        snapshot_next = not self._in_flight
        self._in_flight = True
        self._upkeep_in_flight = True
        self._upkeep_count += 1
        self._upkeep_pool.start(
            _UpkeepTask(
                partial(_do_upkeep, supervisor, self._adopted_logs()),
                snapshot_next,
                self._upkeep_signals,
            )
        )

    def _start_snapshot(self) -> None:
        """Take one snapshot on the pool, resolving its holders there too."""
        self._in_flight = True
        self._snapshot_is_sent()
        if self._compose_answer is not None:
            self._compose_ready, self._compose_answer = self._compose_answer, None
        resolve = partial(
            _resolve_holders,
            list(self._records),
            dict(self._adopted_units),
            frozenset(self._unit_binding),
            sampler=self._usage_sampler,
        )
        # Only the paths some project has: with none, the poll reads the TCP
        # table alone (LWSM-1020 § 4.3).
        sockets = tuple(
            record.socket_path
            for record in self._records
            if record.socket_path is not None
        )
        self._pool.start(_SnapshotTask(self._probe, self._signals, resolve, sockets))

    def _snapshot_is_sent(self) -> None:
        self._snapshots_sent += 1
        self._reaped |= self._reaped_since
        self._reaped_since.clear()
        self._asked_about = {one.path: one.endpoint for one in self._records}

    def _adopted_logs(self) -> tuple[tuple[Path, str], ...]:
        """The rows the last poll saw running, for rotation by path.

        Only those, so an ordinary tick costs nothing for the stopped majority.
        Not the ones this session is running, whose logs it holds; `_do_upkeep`
        drops one that began since.
        """
        running = self._running()
        return tuple(
            (self._held_as(record.path), record.name)
            for record in self._records
            if record.path not in running
            and (
                self._statuses.get(record.path) in RUNNING_STATES
                or self._compose_writes_log(record)
            )
        )

    def _on_upkeep(self, upkeep: object, snapshot_next: object) -> None:
        self._upkeep_in_flight = False
        if self._stopped:
            return
        try:
            self._apply_upkeep(upkeep)
        except Exception:
            # Only the snapshot started below clears `_in_flight`, so a raise
            # here used to stop every later snapshot (LWSM-1605).
            log.exception("the poll's process work could not be applied")
        if snapshot_next:
            self._start_snapshot()

    def _apply_upkeep(self, upkeep: object) -> None:
        if isinstance(upkeep, _Upkeep):
            # Kept until the next snapshot reads it: the reap dropped the
            # supervisor's entry, after which `exited()` answers False, so
            # this is the only place the settle can still learn the child
            # died (L6-H1).
            # Not for an overlay set while this pass was out (LWSM-1590).
            self._reaped_since.update(
                path
                for path in self._records_of(upkeep.reaped)
                if self._overlay_upkeep.get(path) != self._upkeep_count
            )
            self._gone = frozenset(self._records_of(upkeep.gone))
            self._settle_start_unobserved()

    def _settle_start_unobserved(self) -> None:
        """End a `starting` overlay whose child died, while no poll can read
        the port table (LWSM-1452).

        `_settle_overlay` runs from a snapshot only, so during an outage the
        overlay stood, its timer rising, after the child it waits for had
        exited. The reap or the gone group is ADR-0004's evidence for
        `failed`, and it needs no socket table: the start side of
        `_apply_stop_outcome`'s LWSM-1372 rule. With the table readable the
        next snapshot settles it as before.
        """
        if self._last_error is None:
            return
        for path, pending in list(self._overlays.items()):
            if pending is ProjectStatus.STARTING and (
                path in self._reaped
                or path in self._reaped_since
                or self._child_gone(path)
            ):
                self._clear_overlay(path)

    def _check_watched_unit(self) -> None:
        """Ask systemd about a unit whose start is still showing `starting`.

        Only while that overlay stands, so an ordinary tick costs nothing and
        a settled start stops being asked about. Skipped rather than queued
        while a check is out, for the poll's own reason.
        """
        for path, unit in list(self._watched_units.items()):
            if self._overlays.get(path) is not ProjectStatus.STARTING:
                del self._watched_units[path]
                continue
            if path in self._unit_checks_in_flight:
                continue
            self._unit_checks_in_flight[path] = self._latest_action.get(path)
            self._service_pool.start(_UnitStateTask(path, unit, self._service_signals))

    def _on_unit_state(self, path: Path, state: object) -> None:
        """Settle a service start on the unit's own evidence that it ended.

        ADR-0004's `failed` needs evidence, not a timer, and a unit in
        `failed` or `inactive` is that evidence. Anything else, including an
        unreadable state, leaves the overlay to the poll, except where no poll
        can see the server: then it ends once the unit is up, or cannot be read.
        """
        asked_for = self._unit_checks_in_flight.pop(path, None)
        if self._stopped:
            return
        if asked_for != self._latest_action.get(path):
            return  # asked about an earlier start
        if (
            state in _STARTED_STATES
            and path in self._watched_units
            and self._evidence_from.get(path) == _NO_SNAPSHOT_YET
        ):
            # A restart that outlasted our wait is past stopping the old server.
            self._evidence_from[path] = self._snapshots_sent + 1
        if state not in ENDED_STATES:
            if (
                (state is None or state in UP_STATES)
                and path in self._watched_units
                and self._overlays.get(path) is ProjectStatus.STARTING
                and self._no_poll_can_see(self._record(path))
            ):
                self._clear_overlay(path)
            return
        if self._watched_units.pop(path, None) is None:
            return
        if self._overlays.get(path) is not ProjectStatus.STARTING:
            return
        self._clear_overlay(path)
        # The server has stopped, so its Open link is spent (LWSM-1619).
        openlink.discard(path)
        name = self._name_of(path)
        self.action_failed.emit(
            path,
            Message(
                QT_TRANSLATE_NOOP("Core", "%1 did not stay up: its service is failed"),
                name,
            )
            if state == "failed"
            else Message(
                QT_TRANSLATE_NOOP(
                    "Core", "%1 did not stay up: its service is inactive"
                ),
                name,
            ),
        )

    def _on_snapshot(
        self, snapshot: PortSnapshot, resolved: _Resolved | None = None
    ) -> None:
        """Apply one snapshot, and report a failure to do so once.

        PySide6 swallows an exception escaping a slot, so one raise in the
        classification froze every status with nothing said, every tick
        (LWSM-1605). Reported like a probe error: once per message, and its
        end too. A failure before the classification leaves the statuses as
        they were.
        """
        if self._stopped:
            return
        self._in_flight = False
        try:
            self._apply_snapshot(snapshot, resolved)
        except Exception as exc:
            message = display_text(f"{type(exc).__name__}: {exc}")
            if message != self._apply_error:
                log.exception("statuses could not be updated from the port table")
                self._apply_error = message
                self.action_failed.emit(
                    None,
                    Message(
                        QT_TRANSLATE_NOOP("Core", "statuses could not be updated: %1"),
                        message,
                    ),
                )
            return
        if self._apply_error is not None:
            self._apply_error = None
            self.action_failed.emit(
                None, Message(QT_TRANSLATE_NOOP("Core", "statuses are updating again"))
            )

    def _apply_snapshot(
        self, snapshot: PortSnapshot, resolved: _Resolved | None
    ) -> None:
        if resolved is None:
            # Only a direct caller — a test handing in a snapshot. The poll's
            # own snapshot arrives resolved on the pool thread (LWSM-1401).
            self._snapshot_is_sent()
            resolved = self._resolve_here(snapshot)
        self._units = resolved.units
        self._looks = resolved.looks
        self._maybe_in_docker = resolved.maybe_in_docker
        previous_usage, self._usage = self._usage, resolved.usage
        self._unit_binding.update(resolved.bindings)
        # A success ends any suppressed run, so a failure that recurs after a
        # recovery is logged again rather than folded into the old count.
        #
        # And it is told to the user, because a warning that appears and never
        # clears is its own defect — the message banner would otherwise keep
        # saying the table is unreadable long after it was readable again
        # (LWSM-1203). Read BEFORE the flush, which clears it.
        if self._last_error is not None:
            self.action_failed.emit(
                None,
                Message(QT_TRANSLATE_NOOP("Core", "port status is readable again")),
            )
        self._flush_repeated_error()
        previous = self._statuses
        in_docker = self._observe_compose(snapshot)
        spawning = self._spawning_paths()
        self._unsettled.clear()
        records = list(self._records)
        statuses: dict[Path, ProjectStatus] = {}
        open_ports: dict[Path, int] = {}
        # Managed with no holder to name: several of our group's share the port.
        sharing: set[Path] = set()
        for index, record in enumerate(records):
            if record.endpoint != self._asked_about.get(record.path):
                # Added, or given another port or socket, since it was sent.
                statuses[record.path] = ProjectStatus.UNKNOWN
                continue
            if record.path in self._reaped_since:
                # Its child ended after it was sent: the next one judges that.
                statuses[record.path] = previous.get(record.path, ProjectStatus.UNKNOWN)
                continue
            path_in_docker = record.path in in_docker
            ours = self._our_ports(record.path, snapshot)
            if path_in_docker:
                ours |= self._container_ports(record.path, snapshot)
            # LWSM-1038 § 4.3 step 1, BEFORE classifying: a project with no
            # port of its own gets one here, and so reads `running (managed)`
            # in the same poll rather than `unknown`.
            # Never from a Compose row on its way down, or not read since a port
            # changed hands: what it still holds says nothing of the project.
            teaches = not (
                path_in_docker
                and (
                    self._compose.undecided(record.path)
                    or record.path in self._compose_stopping
                )
            )
            seen = _port_seen_by_our_group(record, ours) if teaches else None
            if (
                seen is not None
                and seen != record.confirmed_port
                and not self._on_withdrawn_port(record, seen)
            ):
                record = records[index] = replace(record, confirmed_port=seen)
            status = (
                self._classify_compose(record, snapshot, ours)
                if path_in_docker and self._is_compose(record)
                else self._classify_process(
                    record, snapshot, record.path in spawning, ours
                )
            )
            if path_in_docker:
                status = self._once_settled(record.path, snapshot, status)
            if status is ProjectStatus.RUNNING_WRONG_PORT:
                bound = _port_seen_by_our_group(record, ours)
                if bound is not None:
                    open_ports[record.path] = bound
            # Step 2: a server we did not start, that is the project's own unit
            # or looks like the project. Only the two ports `_classify` probes.
            # It never decides whether a holder is ours (INV-11). A project on a
            # unix socket was seen on that and teaches no port (LWSM-1020).
            if (
                not ours
                and teaches
                and record.socket_path is None
                and status in (ProjectStatus.RUNNING, ProjectStatus.RUNNING_FOREIGN)
            ):
                port = record.effective_port
                seen = (
                    port
                    if port is not None and snapshot.answers_localhost(port)
                    else record.port
                )
                if seen is not None and seen != record.confirmed_port:
                    record = records[index] = replace(record, confirmed_port=seen)
            if record.effective_port in ours and (
                record.effective_port in snapshot.shared
            ):
                sharing.add(record.path)
            statuses[record.path] = status
        confirmed = records != self._records
        if confirmed:
            self._records = records
        self._statuses = statuses
        self._open_ports = open_ports
        # An answer belongs to a server that is running; once a poll says the
        # project is not, it is dropped (LWSM-1034 § 4.2). The status change
        # itself is what makes this tick emit.
        for path in [
            p for p in self._health if statuses.get(p) is not ProjectStatus.RUNNING
        ]:
            del self._health[path]
        # Derived from the SAME snapshot as the statuses, in the same tick.
        # Asking the supervisor separately at render time is what LWSM-1167 was
        # -- the answer has to come from the socket table, and this is the only
        # scope that holds one.
        self._holders = self._holder_pids(snapshot, statuses)
        contained = {
            path
            for path in in_docker
            if statuses[path] in _CONTAINED_STATES and self._compose.up(path)
        }
        for path in contained:
            # Docker's own forwarder, where it is named at all: not the server.
            self._holders.pop(path, None)
        self._managed = self._managed_paths(self._holders) | sharing | contained
        self._snapshot = snapshot
        self._count_compose_runs(in_docker, previous)
        self._judge_compose_starts()
        settled = self._settle_overlay()
        learned = self._learn_start_times(self._track_starting(), statuses)
        # After the classification and the settle, which both read `_reaped`.
        stopped = tuple(
            record.name
            for record in self._records
            if record.path in self._compose_gone
            or (
                record.path in self._reaped
                and statuses.get(record.path) is ProjectStatus.FAILED
                and not self._compose.undecided(record.path)
            )
        )
        # Kept while Docker has not said whether the script left a server, and where
        # this snapshot could say nothing of the row.
        unread = {
            record.path
            for record in self._records
            if record.endpoint is not None
            and statuses.get(record.path) is ProjectStatus.UNKNOWN
        }
        self._reaped = {
            p
            for p in self._reaped
            if self._compose.undecided(p) or p in self._unsettled or p in unread
        }
        self._compose_gone.clear()
        if stopped:
            self.stopped_on_its_own.emit(stopped)
        if confirmed or learned:
            self.confirmed_ports_changed.emit()
        starting: tuple[Path, ...] = ()
        if self._login_pending:
            # Like the restore offer below, answered once by the first poll.
            self._login_pending = False
            starting = self._start_at_login(statuses)
        elif self._login_held:
            self._start_held_logins(statuses)
        if self._restore_pending:
            # The first poll answers the offer, whatever it finds.
            restorable = self._restorable(statuses, starting)
            self._restore_pending = frozenset()
            if restorable:
                self.restore_offered.emit(restorable)
        if settled:
            # Probing always wins, so a settled overlay is a visible change even
            # when the derived map happens to match the previous one.
            self.projects_changed.emit()
            self._say_compose_down()
            return
        self._maybe_emit(previous, previous_usage != self._usage)
        self._say_compose_down()

    def _settle_overlay(self) -> bool:
        """Discard the overlay once a poll reports the state it was heading for.

        Not "once a poll returns": a server that has not finished binding reads
        as `stopped`, so clearing on any derived state would drop a `starting`
        overlay on the very next tick and the button would flicker straight
        back. There is no timeout here either — nothing may time out into a
        wrong state (ADR-0004 § Slowness is not failure).

        The overlay is also dropped when its project has left the list, which a
        rescan can do: an overlay keyed on a path nothing renders would sit
        there for the life of the session.
        """
        settled = False
        for path, pending in list(self._overlays.items()):
            if self._overlay_ends(path, pending):
                self._drop_overlay(path)
                settled = True
        return settled

    def _sockets_unread(self, record: ProjectRecord | None) -> bool:
        """Whether this is a socket project the last poll could not look at."""
        return (
            record is not None
            and record.socket_path is not None
            and self._snapshot is not None
            and self._snapshot.socket_unread(record.socket_path)
        )

    def _no_poll_can_see(self, record: ProjectRecord | None) -> bool:
        """Whether no poll can say that this project's server is up: it has no
        port or socket, or its socket could not be looked at."""
        return record is not None and (
            record.endpoint is None or self._sockets_unread(record)
        )

    def _overlay_ends(self, path: Path, pending: ProjectStatus) -> bool:
        """Whether the last poll ended this project's overlay (`_settle_overlay`)."""
        if path not in self._statuses:
            return True
        if path in self._compose_overlays:
            return self._compose_overlay_ends(path, pending)
        if self._compose.undecided(path):
            return False  # the row reads an earlier state until Docker answers
        if (
            self._evidence_from.get(path) == _NO_SNAPSHOT_YET
            and path not in self._over_from
        ):
            return False  # its command is still at work
        record = self._record(path)
        if path in self._service_starts and self._no_poll_can_see(record):
            # systemd can say what no poll can: `_on_unit_state` ends it.
            return False
        if record is not None and record.endpoint is None:
            # Nothing to wait for, so the overlay ends here (LWSM-1133).
            # `port is None` means *unknown, never a guess*, so `_classify`
            # returns UNKNOWN and neither of the two targets above is
            # reachable — the overlay could never settle and the row read
            # `starting` for the life of the session with every button dead.
            #
            # This is NOT a timeout, which ADR-0004 § Slowness is not failure
            # forbids: nothing is being waited out. The overlay covers the gap
            # between the button and the port appearing, and a project with no
            # port has no such gap — the honest answer, `unknown`, is already
            # available. So it settles on an observation like every other
            # case: the observation that there is nothing to observe.
            return True
        if self._sockets_unread(record):
            # The same for a socket project whose sockets cannot be read.
            return True
        if (
            pending is ProjectStatus.STARTING
            and self._supervisor is not None
            and (path in self._reaped or self._child_gone(path))
        ):
            # ADR-0004's own definition of `failed`: the child exited without
            # ever binding (LWSM-1134). The derived status stays `stopped`,
            # which is not `STARTING`'s target, so the overlay would sit there
            # for the life of the session. A project the supervisor no longer
            # holds a live child for cannot still be starting — and this is
            # terminal evidence rather than a timer, so ADR-0004 § Slowness is
            # not failure is untouched: a slow start still has a live child.
            return True
        if self._snapshots_sent >= self._over_from.get(path, _NO_SNAPSHOT_YET):
            return True
        return (
            self._snapshots_sent >= self._evidence_from.get(path, 0)
            and self._statuses[path] in _OVERLAY_SETTLES_ON[pending]
        )

    # -- Docker Compose projects (LWSM-1628) -------------------------------

    def _is_compose(self, record: ProjectRecord) -> bool:
        """Whether Docker runs this project: `docker compose up` is its command,
        and neither systemd nor a child of ours has it (§ 4.4)."""
        path = record.path
        if (
            self._supervisor is None
            or self._start_unit(record) is not None
            or path in self._running()
        ):
            return False
        try:
            return compose.is_compose_up(record.effective_argv)
        except ValueError:
            return False

    def _stops_in_docker(self, record: ProjectRecord) -> bool:
        """Whether Stop has something of this project's own to stop in Docker:
        an own container up, our `up`, or a Start still at its checks. For a
        script, also while Docker has not said whether it started one."""
        path = record.path
        if not self._is_compose(record):
            return self._compose.up(path) or (
                path in self._supervised()
                and (path in self._script_containers or self._compose.undecided(path))
            )
        return path in self._supervised() or path in self._compose_overlays

    def _compose_writes_log(self, record: ProjectRecord) -> bool:
        """Whether our `up` is writing the project's log file now."""
        return (
            self._supervisor is not None
            and self._is_compose(record)
            and self._supervisor.compose_up_running(record.path)
        )

    def _next_compose_action(self, path: Path) -> tuple[int, threading.Lock]:
        self._compose_count += 1
        self._compose_actions[path] = self._compose_count
        self._compose_ending.discard(path)
        self._compose.began(path)
        lock = self._compose_locks.setdefault(path, threading.Lock())
        return self._compose_count, lock

    def _start_compose(
        self, record: ProjectRecord, argv: tuple[str, ...], *, unattended: bool
    ) -> None:
        """The pre-flight and the gate, then the rest of a Start on a worker.
        Raises what `Supervisor.start` does for those two."""
        supervisor = self._supervisor
        if supervisor is None:
            return
        path = record.path
        pending = self._overlays.get(path) is ProjectStatus.STARTING
        if pending or supervisor.compose_up_running(path):
            # A second would take the first one's place, and its result.
            raise AlreadyRunning(
                Message(QT_TRANSLATE_NOOP("Core", "it is already being started"))
            )
        supervisor.preflight(record.effective_port, record.socket_path)
        supervisor.check_launcher(boundedpath.resolve_folder(path), argv)
        number, lock = self._next_compose_action(path)
        self._compose_failed.discard(path)
        if unattended:
            self._compose_logins[path] = number
        # What the worker holds. Never this controller: a worker letting go of
        # it last would destroy a QObject on its own thread.
        signals = self._compose_signals
        latest = self._compose_actions
        begun = self._last_start[path] = threading.Event()
        self._compose_pool.start(
            _ComposeTask(
                partial(
                    _compose_start,
                    supervisor,
                    self._docker,
                    record,
                    argv,
                    lock,
                    lambda: latest.get(path) == number,
                    lambda outcome: _emit_or_log(
                        lambda: signals.up_ended.emit(path, number, outcome),
                        "a Compose start ended with no live signaller",
                        "a Compose start ended without reporting",
                    ),
                    begun,
                ),
                lambda why: signals.checked.emit(path, number, why),
            )
        )

    def _stop_compose(self, record: ProjectRecord) -> None:
        supervisor = self._supervisor
        if supervisor is None:
            return
        path = record.path
        self._compose_stopping.add(path)
        number, lock = self._next_compose_action(path)
        self._set_overlay(path, ProjectStatus.STOPPING, in_docker=True)
        signals = self._compose_signals
        stop: Callable[[], object]
        if self._is_compose(record):
            stop = partial(_compose_stop, supervisor, self._docker, record, lock)
        else:
            known = self._script_containers.get(path, frozenset())
            held = replace(record, path=self._held_as(path))
            stop = _script_stop(supervisor, self._docker, held, lock, known)
        self._compose_pool.start(
            _ComposeTask(
                stop,
                lambda why: signals.stopped.emit(path, number, why),
            )
        )

    def _on_compose_checked(self, path: Path, number: int, why: object) -> None:
        """A Start's checks are done: `up` has begun, or `why` says why not."""
        if self._stopped:
            return
        at_login = self._compose_logins.get(path) == number
        record = self._record(path)
        if at_login:
            del self._compose_logins[path]
            if why is not None and record is not None:
                self._compose_login_missed.append(record.name)
        if why is not None and self._compose_actions.get(path) == number:
            self._restart_starts.pop(path, None)
            self._clear_overlay(path)
            if isinstance(why, LauncherUntrusted) and record is not None:
                self._ask_about_launcher(record, why, unattended=at_login)
            else:
                self._say_docker_problem(path, why)
        if not self._compose_logins:
            missed, self._compose_login_missed = self._compose_login_missed, []
            self._say_login_missed(missed)

    def _on_compose_up_ended(self, path: Path, number: int, outcome: object) -> None:
        """`up` has ended. What came of it is for a reading taken from now on."""
        if self._stopped or self._compose_actions.get(path) != number:
            return
        self._compose.ended(path, start=True)
        self._compose_ending.add(path)
        if isinstance(outcome, ComposeOutcome) and outcome.exit_code != 0:
            self._compose_failed.add(path)
        self._command_is_over(path, ProjectStatus.STARTING)
        self.projects_changed.emit()
        self._ask_docker()

    def _on_compose_stopped(self, path: Path, number: int, why: object) -> None:
        if self._stopped or self._compose_actions.get(path) != number:
            return
        self._compose_stopping.discard(path)
        warning = None
        if isinstance(why, _ScriptStopped):
            if not why.in_docker:
                # An ordinary Stop after all, whose overlay any poll may end.
                self._compose_overlays.discard(path)
                self._on_stopped(path, why.error or why.outcome)
                return
            warning = None if why.outcome is None else why.outcome.warning
            why = why.error
        restarting = path in self._restarting
        self._restarting.discard(path)
        self._compose.ended(path, start=False)
        try:
            if why is None:
                self._script_containers.pop(path, None)
                if warning is not None:
                    self.action_failed.emit(path, _cleaned(warning, clean_display_text))
            if why is not None:
                self._clear_overlay(path)
                self._say_docker_problem(path, why, warning)
            elif not (restarting and self._start_half(path)):
                self._command_is_over(path, ProjectStatus.STOPPING)
        finally:
            self._ask_docker()
            self.projects_changed.emit()

    def _say_docker_problem(
        self, path: Path, problem: object, warning: str | None = None
    ) -> None:
        """`warning` is told first: a row shows only its latest message."""
        said = why(problem) if isinstance(problem, BaseException) else str(problem)
        said = _cleaned(said, clean_display_text)
        if not isinstance(problem, compose.DockerError):
            # That one is a whole sentence; any other names no project.
            said = _about(self._name_of(path), said)
        if warning is not None:
            said = Message(
                QT_TRANSLATE_NOOP("Core", "%1. %2"),
                _cleaned(warning, clean_display_text),
                said,
            )
        self.action_failed.emit(path, said)

    def _judge_compose_starts(self) -> None:
        """Note each Start that came to nothing, once a reading taken after its
        `up` ended is in. Containers that are up are no failure, whatever they
        publish."""
        for path in list(self._compose_ending):
            if (
                not self._compose.seen_since_ended(path)
                or self._compose.undecided(path)
                or path in self._unsettled
            ):
                continue
            self._compose_ending.discard(path)
            if (
                path in self._compose_failed
                or not self._compose.up(path)
                or self._statuses.get(path) is ProjectStatus.FAILED
            ):
                self._compose_down.append(path)

    def _count_compose_runs(
        self, in_docker: Collection[Path], previous: Mapping[Path, ProjectStatus]
    ) -> None:
        """Count each project that began to run at this poll. A failed Start's own
        log then no longer says what the project does."""
        for path in in_docker:
            if (
                self._statuses.get(path) in _CONTAINED_STATES
                and previous.get(path) not in _CONTAINED_STATES
            ):
                self._compose_runs[path] = self._compose_runs.get(path, 0) + 1
                if path not in self._compose_ending:
                    self._compose_failed.discard(path)

    def _say_compose_down(self) -> None:
        """Name each Start that ended with no server up, once its row shows what
        it came to: a row's message goes when its state changes."""
        down, self._compose_down = self._compose_down, []
        for path in down:
            if self._compose_error is not None and path not in self._compose_failed:
                # `up` worked and the reading after it failed, so nobody saw the
                # server end and its log has no reason.
                self.action_failed.emit(path, self._compose_error)
                continue
            self.action_failed.emit(
                path,
                Message(
                    QT_TRANSLATE_NOOP("Core", "%1 did not stay up: its log says why"),
                    self._name_of(path),
                ),
            )

    def _observe_compose(self, snapshot: PortSnapshot) -> frozenset[Path]:
        """Tell the watch what this poll found, and ask Docker if that is due.
        Returns the Compose projects, and those with a start script whose server
        is or may be a container of theirs."""
        self._apply_compose_answer()
        held: dict[Path, frozenset[Endpoint]] = {}
        scripts: set[Path] = set()
        for record in self._records:
            if not self._is_compose(record):
                if not self._script_in_docker(record):
                    continue
                scripts.add(record.path)
            if record.socket_path is not None:
                bound = snapshot.socket_bound(record.socket_path)
                held[record.path] = frozenset({record.socket_path} if bound else ())
                continue
            held[record.path] = frozenset(
                port
                for port in (record.effective_port, record.port)
                if port is not None and snapshot.is_bound(port)
            )
        for path in set(self._script_containers) - set(held):
            del self._script_containers[path]
        self._compose.observe(held, scripts - self._running())
        self._ask_docker()
        return frozenset(held)

    def _script_in_docker(self, record: ProjectRecord) -> bool:
        """Whether Docker is asked about this project's start script: its server
        may be a container, was one at the last reading, or is being stopped."""
        path = record.path
        return (
            self._supervisor is not None
            and self._start_unit(record) is None
            and _runs_a_script(record)
            and (
                path in self._maybe_in_docker
                or path in self._script_containers
                or self._compose.up(path)
                or path in self._compose_stopping
            )
        )

    def _claimed(
        self, path: Path, containers: tuple[compose.Container, ...]
    ) -> tuple[compose.Container, ...]:
        """The own containers that count for `path`: all of a Compose project's.
        A start script's from when one serves on the project's port, with those of
        its Compose project, until none of them is up: a database alone may be the
        user's own, and one left behind by its web server is the script's."""
        record = self._record(path)
        if record is None or self._is_compose(record):
            return containers
        names = self._script_containers.pop(path, frozenset())
        names |= compose.serving_projects(
            containers, (record.effective_port, record.port)
        )
        counted = tuple(one for one in containers if one.project in names)
        if not any(one.up for one in counted):
            return ()
        self._script_containers[path] = names
        return counted

    def _ask_docker(self) -> None:
        """Send a reading to the pool, if one is due."""
        number = None if self._stopped else self._compose.next_reading()
        if number is None:
            return
        signals = self._compose_signals
        self._docker_pool.start(
            _ComposeTask(
                partial(compose.read_own, self._docker, tuple(self._compose.paths())),
                lambda result: signals.read.emit(number, result),
            )
        )

    def _on_compose_read(self, number: int, result: object) -> None:
        """Keep the answer for the next snapshot, and take that at once."""
        if self._stopped:
            return
        failed = isinstance(result, BaseException)
        said = _cleaned(why(result)) if failed else None
        if said != self._compose_error:
            self._compose_error = said
            if said is None:
                log.info("Docker answers again")
            else:
                log.warning("the Compose projects could not be read: %s", said)
        if isinstance(result, compose.DockerError) and result.timed_out:
            # A start script none of whose containers ever counted is any other
            # script until Docker says more.
            self._compose.timed_out(
                [
                    record.path
                    for record in self._records
                    if _runs_a_script(record)
                    and record.path not in self._script_containers
                ]
            )
            return
        self._compose_answer = (number, result)
        self.poll_once()

    def _apply_compose_answer(self) -> None:
        if self._compose_ready is None:
            return
        (number, result), self._compose_ready = self._compose_ready, None
        self._compose_found = frozenset(
            path
            for path, found in (result if isinstance(result, dict) else {}).items()
            if found
        )
        if not isinstance(result, dict):
            # Any failure but a timeout: no containers are known (§ 4.5), which is
            # not that they ended.
            self._compose.answer(number, dict.fromkeys(self._compose.paths(), ()))
            return
        claimed = {path: self._claimed(path, found) for path, found in result.items()}
        for path in self._compose.answer(number, claimed):
            if (
                self._compose.started(path)
                and self._compose.seen_since_ended(path)
                and path not in self._compose_ending
            ):
                self._compose_gone.add(path)

    def _once_settled(
        self, path: Path, snapshot: PortSnapshot, status: ProjectStatus
    ) -> ProjectStatus:
        """`status`, or `starting` for a few seconds more where a start may only
        look as if it came to nothing (LWSM-1628 § 4.6).

        A container that exits at once is caught alive with its port let go
        already. And Docker takes the port before it calls the container up, while
        the ones from last time still read `exited`."""
        doubtful = (status is ProjectStatus.FAILED and path in self._compose_found) or (
            status is ProjectStatus.RUNNING_WRONG_PORT
            and self._compose.up(path)
            and not any(
                snapshot.is_bound(port)
                for port in compose.web_ports(self._compose.containers(path))
            )
        )
        was = self._overlays.get(path) or self._statuses.get(path)
        if doubtful and was is ProjectStatus.STARTING and self._compose.settling(path):
            self._unsettled.add(path)
            return ProjectStatus.STARTING
        if status is not ProjectStatus.STARTING:
            self._compose.settled(path)
        return status

    def _container_ports(self, path: Path, snapshot: PortSnapshot) -> frozenset[int]:
        """`_our_ports` for a Compose project: what its containers publish for a
        browser, where `localhost` reaches it."""
        return frozenset(
            port
            for port in compose.web_ports(self._compose.containers(path))
            if snapshot.answers_localhost(port)
        )

    def _classify_process(
        self,
        record: ProjectRecord,
        snapshot: PortSnapshot,
        spawning: bool,
        ours: frozenset[int],
    ) -> ProjectStatus:
        """`_classify`, except for a project whose start script has containers that
        count (LWSM-1628 § 4.10). `ours` then holds the ports of both."""
        path = record.path
        if self._compose.undecided(path):
            previous = self._statuses.get(path, ProjectStatus.UNKNOWN)
            if spawning or previous is not ProjectStatus.UNKNOWN:
                return previous
        elif self._compose.up(path):
            # Seen to serve in this session, which stands for a Start.
            return self._state_in_docker(record, snapshot, ours, started=True)
        return self._classify(record, snapshot, spawning, ours)

    def _classify_compose(
        self, record: ProjectRecord, snapshot: PortSnapshot, ours: frozenset[int]
    ) -> ProjectStatus:
        """LWSM-1628 § 4.6: `_state_in_docker`, except that a project whose `up`
        still works is starting for as long as it does not run."""
        started = self._compose.started(record.path)
        state = self._state_in_docker(record, snapshot, ours, started=started)
        if (
            state not in _CONTAINED_STATES
            and self._supervisor is not None
            and self._supervisor.compose_up_running(record.path)
        ):
            return ProjectStatus.STARTING
        return state

    def _state_in_docker(
        self,
        record: ProjectRecord,
        snapshot: PortSnapshot,
        ours: frozenset[int],
        *,
        started: bool,
    ) -> ProjectStatus:
        """§ 4.6's table, the own containers standing for the child. `started`: the
        app's last action on the project was a Start."""
        path = record.path
        if self._compose.undecided(path):
            return self._statuses.get(path, ProjectStatus.UNKNOWN)
        containers = self._compose.containers(path)
        if record.socket_path is not None:
            if snapshot.socket_unread(record.socket_path):
                return ProjectStatus.UNKNOWN
            # Docker does not say which container serves on a socket.
            if snapshot.socket_bound(record.socket_path) and any(
                one.up and not compose.is_backing_image(one.image) for one in containers
            ):
                return ProjectStatus.RUNNING
        elif record.effective_port in ours:
            return ProjectStatus.RUNNING
        if ours or compose.web_ports(containers):
            return ProjectStatus.RUNNING_WRONG_PORT
        if compose.failing(containers, started=started):
            return ProjectStatus.FAILED
        if started and self._compose.up(path):
            # Up since our Start, and nothing published to find a server by.
            return ProjectStatus.UNKNOWN
        return self._classify(record, snapshot)

    def _compose_overlay_ends(self, path: Path, pending: ProjectStatus) -> bool:
        """Whether a Start or Stop in Docker is over: a reading sent after its
        command ended is in, or for a Start, one sent after the click shows the
        server. Nothing earlier counts, however late it came."""
        if path not in self._compose.paths():
            return True  # its command is no longer `docker compose up`
        if self._compose.undecided(path):
            return False  # the row reads an earlier state until it is
        if self._compose.seen_since_ended(path):
            return True
        return (
            pending is ProjectStatus.STARTING
            and self._statuses[path] in _CONTAINED_STATES
            and self._compose.seen_since_began(path)
        )

    def _on_probe_error(self, exc: ProbeError) -> None:
        if self._stopped:
            return
        self._in_flight = False
        # An unreadable socket table is not evidence that anything stopped, so
        # every status keeps its previous value (INV-4b).
        #
        # Logged on the FIRST failure and then only when the message changes
        # (LWSM-1079). The poll is 1000 ms, so a permanently unreadable socket
        # table — a hardened kernel, a persistent AccessDenied — wrote roughly
        # 86,400 lines a day into a handler that rotates at 1 MiB keeping 5,
        # scrubbing away the history the user is told to consult. Suppressed by
        # message rather than by count, because a *different* failure is news.
        # Cleaned once, for the log line and the banner alike: the text is an
        # arbitrary exception's.
        message = _cleaned(why(exc))
        if message == self._last_error:
            self._repeated_errors += 1
        else:
            self._flush_repeated_error()
            log.warning("port probe failed, holding previous statuses: %s", message)
            self._last_error = message
            # `design.md`: "Every failure has a visible home... Nothing is
            # swallowed." The rows keep their last values, which are plausible
            # and no longer true, so the one thing the user must be told is
            # that we have stopped looking (LWSM-1203).
            #
            # No path: an unreadable socket table is a fact about the whole
            # table, and `_report_failure` already routes a path-less message
            # to the message banner instead of to a row.
            #
            # Behind the same suppression as the log line, and for the same
            # reason: at one poll a second, reporting every failure would be a
            # message banner nobody can read rather than a warning.
            self.action_failed.emit(
                None,
                Message(
                    QT_TRANSLATE_NOOP("Core", "port status unavailable: %1"), message
                ),
            )
        # Handed `self._statuses`, the same object it compares against, so the
        # change branch is false every time — deliberately. Nothing derived HAS
        # changed, which is the point of INV-4b. What this call is here for is
        # the FIRST-poll branch, which emits unconditionally so a window whose
        # very first poll fails does not sit at its blank initial state for
        # ever.
        #
        # That was read as the whole of it (LWSM-1203): because this could
        # never report a change, a failure after the first poll reached nobody
        # at all. The news is the failure itself, and it is reported above.
        # `managed` goes, where the statuses stay. Not a contradiction with
        # INV-4b: a status is what we last OBSERVED, while `managed` is a claim
        # we are making about ownership right now — and having lost sight of
        # the socket table we cannot make it. Holding it lets a stranger take
        # the port during the outage with Open still offering to visit it,
        # which is the localhost-credibility shape ADR-0004 was written to
        # close, reached through staleness rather than `chdir()`. Its safe
        # direction is "a holder we cannot name is not ours" (LWSM-1231).
        #
        # The emit is not optional: `_maybe_emit` compares statuses alone, so
        # it cannot see this change and the buttons would keep the enablement
        # the last good poll gave them.
        self._snapshot = None
        # A start is timed by the poll that sees it up. The first one after the
        # outage would count the outage too.
        self._timed_starts.clear()
        for path, since in list(self._over_from.items()):
            if self._snapshots_sent >= since:
                # Its command was over before the outage, and no poll can say so
                # now (`_command_is_over` has the outage that came first).
                self._clear_overlay(path)
        if self._managed or self._holders:
            self._managed = set()
            self._holders = {}
            self.projects_changed.emit()
        self._maybe_emit(self._statuses)

    def _flush_repeated_error(self) -> None:
        """Report and clear the suppressed count, so silence and suppression
        are never indistinguishable in the log."""
        if self._repeated_errors:
            log.warning(
                "the previous port probe failure repeated %d more times",
                self._repeated_errors,
            )
        self._repeated_errors = 0
        self._last_error = None

    def _maybe_emit(
        self, previous: dict[Path, ProjectStatus], usage_changed: bool = False
    ) -> None:
        # The first completed poll emits unconditionally. Deriving it from map
        # inequality would fail with zero records, where the map is empty
        # before and after and the empty window would never be rendered.
        if not self._emitted_once:
            self._emitted_once = True
            self.projects_changed.emit()
            return
        # Or while a row is starting: its elapsed time changes every tick
        # while its status does not, and the window renders on this signal
        # alone (LWSM-1402). A running server's CPU and memory figure likewise
        # (LWSM-1556).
        if previous != self._statuses or self._starting_since or usage_changed:
            self.projects_changed.emit()

    def _classify(
        self,
        record: ProjectRecord,
        snapshot: PortSnapshot,
        spawning: bool = False,
        our_ports: frozenset[int] = frozenset(),
    ) -> ProjectStatus:
        """ADR-0004's table, one row per branch, from one snapshot (LWSM-1011).

        `spawning` is "own child live"; `our_ports` the ports our child's group
        holds; `self._reaped` the projects whose child exited on its own this
        tick, which `stop()` never puts there, so a reaped project is the
        table's "stop was not requested" row and reads `failed` for exactly one
        classification.

        "Answers localhost", not "is bound": Open goes to
        `localhost:<port>`, so a listener on a LAN address is not this
        project running (LWSM-1232). The declared port is probed too whenever
        it differs from the effective one (ADR-0004; LWSM-1201).

        A holder in the project's own systemd user unit is `running
        (managed)`: ADR-0003 says systemd's instance is the managed one.
        "Looks like" is a display heuristic and gates nothing (ADR-0004).

        A project on a unix socket reads the same table with the socket in
        place of the port, and has no declared port to probe (LWSM-1020).
        """
        if record.socket_path is not None and snapshot.socket_unread(
            record.socket_path
        ):
            # Nobody could look, which is not evidence it stopped.
            return ProjectStatus.UNKNOWN
        if record.endpoint is None:
            if any(self._on_withdrawn_port(record, held) for held in our_ports):
                # Still up where the user last asked for it, so it must keep
                # its Stop and Open; no port is known to call right.
                return ProjectStatus.RUNNING_WRONG_PORT
            return ProjectStatus.UNKNOWN
        path = record.path
        held, holder = _held_by(record, snapshot)
        if holder is not None and self._owns(path, holder):
            return ProjectStatus.RUNNING
        if record.effective_port in our_ports and (
            record.effective_port in snapshot.shared
        ):
            # Every process on it is our group's, though none stands for the rest.
            return ProjectStatus.RUNNING
        if our_ports or self._bound_off_localhost(path, snapshot):
            # Our group holds a port, and not this one: bound, but not where
            # asked (ADR-0002), whoever has the effective port. Or it holds one
            # only on an address `localhost` does not reach, which Open cannot
            # use either; without this it read `starting` for ever (LWSM-1500).
            return ProjectStatus.RUNNING_WRONG_PORT
        if spawning:
            if not held:
                # No deadline (ADR-0004 § Slowness is not failure).
                return ProjectStatus.STARTING
            if holder is not None and self._looks.get((holder, path), False):
                return ProjectStatus.RUNNING_FOREIGN
            return ProjectStatus.FAILED  # port taken after the pre-flight
        # Our child exited on its own this tick. That is `failed` for one
        # poll unless something that looks like the project now holds the
        # port: a project that respawns itself detached and exits 0 has not
        # failed (LWSM-1054; ADR-0004: a clean exit is not evidence).
        exited = path in self._reaped
        if not held:
            # ADR-0004: a restarted manager re-adopts a project still on its
            # hard-coded port as `running (foreign)` on that port.
            other = _declared_holder(record, snapshot)
            if other is not None and self._looks.get((other, path), False):
                return ProjectStatus.RUNNING_FOREIGN
            return ProjectStatus.FAILED if exited else ProjectStatus.STOPPED
        if holder is None:
            # Unnamed (ADR-0004).
            return ProjectStatus.FAILED if exited else ProjectStatus.PORT_BLOCKED
        # The project's own unit first: it is evidence, where "looks like"
        # is only a heuristic (ADR-0004's service row).
        if self._is_project_unit(record, self._units.get(holder)):
            return ProjectStatus.RUNNING
        if self._looks.get((holder, path), False):
            return ProjectStatus.RUNNING_FOREIGN
        # Something unrelated is in the way.
        return ProjectStatus.FAILED if exited else ProjectStatus.PORT_BLOCKED

    def _on_withdrawn_port(self, record: ProjectRecord, port: int) -> bool:
        """Whether our server holds `port` only because it was started on it for a
        reason since gone: an override the user cleared or changed (LWSM-1629), or
        a declared port the project's files have changed (LWSM-1635).

        That port is the app's own request and says nothing about the project.
        Learned as the confirmed port, it was asked for again at every later
        start, ahead of the declared one.
        """
        passed = self._started_on.get(record.path)
        return (
            passed is not None
            and port == passed.port
            and port not in (record.port_override, record.port)
            and (passed.overridden or passed.declared != record.port)
        )

    def _held_by_own_unit(self, record: ProjectRecord) -> bool:
        """Whether the holder of the project's port runs in its own unit."""
        holder = self._holders.get(record.path)
        return holder is not None and self._is_project_unit(
            record, self._units.get(holder)
        )

    def _is_project_unit(self, record: ProjectRecord, unit: str | None) -> bool:
        """Whether `unit` is this project's own: bound by the scanner, adopted
        this session, or passing ADR-0003's rule for adopted units.

        Membership of any unit is not enough: terminals run as user services
        here (measured 2026-10-02), so a server started in one sits in the
        terminal's unit. ADR-0003's check asks `systemctl`, so it is asked on
        the pool thread by `_resolve_holders` and its answer kept per unit and
        project; this only reads it (review-code 2026-10-08 L02-M1). An
        unreadable answer is not kept, so it reads as not the project's own
        and is asked again on the next poll.
        """
        if unit is None:
            return False
        if unit == record.unit or unit == self._adopted_units.get(record.path):
            return True
        return self._unit_binding.get((unit, record.path), False)

    def _resolve_here(self, snapshot: PortSnapshot) -> _Resolved:
        """`_resolve_holders` on the calling thread, for a direct caller."""
        return _resolve_holders(
            list(self._records),
            dict(self._adopted_units),
            frozenset(self._unit_binding),
            snapshot,
            self._usage_sampler,
        )

    def _owns(self, path: Path, pid: int) -> bool:
        return self._supervisor is not None and self._supervisor.owns_pid(
            self._held_as(path), pid
        )

    def _our_ports(self, path: Path, snapshot: PortSnapshot) -> frozenset[int]:
        """The ports our child's group holds for `path`, from the snapshot.

        Only asked for a project we hold an entry for, so an ordinary tick
        costs one `owns_pid` per held port per supervised project. A port
        several processes share is ours only when every one of them is
        (LWSM-1694).
        """
        if self._supervisor is None or path not in self._running():
            return frozenset()
        listening = {port: {pid} for port, pid in snapshot.holders.items()}
        return frozenset(
            port
            for port, pids in (listening | dict(snapshot.shared)).items()
            if snapshot.answers_localhost(port)
            and all(self._supervisor.owns_pid(self._held_as(path), pid) for pid in pids)
        )

    def _bound_off_localhost(self, path: Path, snapshot: PortSnapshot) -> bool:
        """Whether our child's group listens on an address `localhost` misses.

        Kept apart from `_our_ports`, whose answer also teaches the confirmed
        port (LWSM-1038): a port Open cannot reach must not be learned as one.
        """
        supervisor = self._supervisor
        if supervisor is None or path not in self._running():
            return False
        return any(
            supervisor.owns_pid(self._held_as(path), pid)
            for pids in snapshot.elsewhere.values()
            for pid in pids
        )
