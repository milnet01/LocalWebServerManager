"""Spawning and reaping the servers this manager starts.

Core module — of Qt, only `message.py`'s marker (`docs/standards/coding-overrides.md
§ O1`), like `ports.py`. Stop needs a worker thread and a plain `ThreadPoolExecutor`
is enough for one; making this a `QObject` would tie the one module that spawns
processes for a living to an event loop.

Contract: [`ADR-0003`](../../docs/decisions/0003-launch-via-project-scripts.md),
`docs/design.md § Observability` for the log files, and ADR-0006 for
`LWSM_MANAGED`. Two security rules live here: process handles are signalled,
never bare PIDs (LWSM-1047), and the child environment is an allowlist
(LWSM-1048). The third, that a discovered launcher is untrusted until
confirmed (LWSM-1046), is `trust.py`'s; `start()` calls its gate.

**What this module does NOT do.** It does not show the confirmation dialog
(LWSM-1010 owns the UI), does not drive systemd units (LWSM-1028), does not
tail the log into a `LogBuffer` (`logbuffer.py`, LWSM-1015), and does not write a
confirmation into the registry — `stores.TrustStore` keeps its own small
file, `trust.json`, beside `settings.json` (LWSM-1046). Each of those is a named
item, not an oversight.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import psutil
from PySide6.QtCore import QT_TRANSLATE_NOOP

from lwsm import boundedpath, compose, openlink
from lwsm.applog import (
    default_state_dir,
    get_logger,
    open_private_regular,
    prepare_state_dir,
)
from lwsm.configfile import display_text
from lwsm.message import Message, counted, joined, why
from lwsm.ports import ProbeError, SupportsSnapshot
from lwsm.settings import DEFAULT_LOG_MAX_MIB
from lwsm.stores import StartedEntry, StartedStore, TrustStore
from lwsm.trust import (
    LauncherRefused,
    LauncherUntrusted,
    SupervisorError,
    bounded_regular_bytes,
    check_read_files,
    checked_compose_files,
    command_on_port,
    compose_fingerprint,
    is_script_run,
    launcher_confirmation,
    launcher_path,
    no_script_reason,
    refuse_two_readings,
    unknown_shape,
    unreadable_launcher,
    validate_launcher,
)

log = get_logger(__name__)

# ADR-0003 § Decision, verbatim. An allowlist is a list somebody maintains, so
# the names live here where a reviewer can read them rather than being derived
# from a "looks harmless" predicate — the predicate is what lets the next
# credential-carrying variable through.
ENV_ALLOWLIST = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "SHELL",
        "LANG",
        "TERM",
        "TZ",
        "XDG_RUNTIME_DIR",
        "XDG_SESSION_TYPE",
        "DISPLAY",
        "XAUTHORITY",
        "WAYLAND_DISPLAY",
        "DBUS_SESSION_BUS_ADDRESS",
    }
)

# `LC_*` is a family, not a name: `LC_ALL`, `LC_TIME`, `LC_NUMERIC` and six more
# all change how a server formats output. A prefix rather than nine entries.
ENV_ALLOW_PREFIXES = ("LC_",)

# How long the once-per-supervisor check that the user manager can run a scope
# may take. It runs on the first start, on the thread that asked for it.
SCOPE_PROBE_TIMEOUT_SECONDS = 2.0
# The systemd that brought `--expand-environment`; an older one refuses the
# option, and expands nothing in a scope (systemd's NEWS, 254 and 258).
EXPAND_OPTION_SINCE = 254

# ADR-0003 § Decision: five seconds between SIGTERM and SIGKILL.
GRACE_SECONDS = 5.0

# How many servers may be stopped at once. A quit waits for them all, so each needs
# its grace at once; a thread is only made for a stop there is.
STOP_THREADS = 64

# How long to wait for a process to die once it has been SIGKILLed. Uncatchable,
# so this is a bound on the kernel finishing the job, not on the process
# co-operating.
KILL_TIMEOUT_SECONDS = 2.0

# The wait loops poll rather than block, so a stop can be observed and bounded.
POLL_INTERVAL_SECONDS = 0.02

# `docs/design.md § Observability`: 5 MB with one rotation.
# The DEFAULT cap, aliased from `settings.py` so the settings file's default
# and this one cannot drift (LWSM-1018). The cap actually enforced is
# `Supervisor.max_log_bytes`, which starts here and follows the user's choice.
MAX_LOG_BYTES = DEFAULT_LOG_MAX_MIB * 1024 * 1024
ROTATION_SUFFIX = ".1"


_COPY_CHUNK_BYTES = 1 << 20

# A project name reaches a filename here, and it is hand-edited or scanned text.
_UNSAFE_IN_FILENAME = re.compile(r"[^A-Za-z0-9._-]")
MAX_LOG_NAME_CHARS = 64


class PortAlreadyBound(SupervisorError):
    """The pre-flight check found something already listening on the port.

    Step 1 of every start (`docs/design.md`), and of every restart, since
    ADR-0003 defines restart as "stop then start *with the same pre-flight
    check*". The controller turns it into the conflict warning (LWSM-1013).

    `holder` is the PID the same snapshot names on the port, or None when it
    names none: another user's process (ADR-0004), a listener on a network
    address only, or two listeners on one port.
    """

    def __init__(self, port: int, holder: int | None = None):
        super().__init__(
            Message(QT_TRANSLATE_NOOP("Core", "port %1 is already bound"), port)
        )
        self.port = port
        self.holder = holder


class SocketAlreadyBound(SupervisorError):
    """`PortAlreadyBound`'s twin for a project on a unix socket (LWSM-1020).

    Raised only for a socket something is listening on: a stale socket file
    is left alone, for the server to replace or to fail on.
    """

    def __init__(self, path: str, holder: int | None = None):
        super().__init__(
            Message(QT_TRANSLATE_NOOP("Core", "socket %1 is already in use"), path)
        )
        self.path = path
        self.holder = holder


class AlreadyRunning(SupervisorError):
    """This supervisor already has a child for that project.

    Not a case ADR-0003 discusses, because the UI disables Start while a
    project is running. Refused here anyway: the alternative is that a
    double-click orphans the first child, whose PID we would then have
    forgotten while it still holds the port.
    """


@dataclass(frozen=True)
class StopOutcome:
    """What one stop sequence did, in the order it did it."""

    terminated: tuple[int, ...] = ()
    killed: tuple[int, ...] = ()
    exit_code: int | None = None
    port_still_bound: bool = False
    warning: str | None = None


@dataclass
class ManagedProcess:
    """One child this supervisor spawned, and the handles that identify it.

    `popen` is None for a server adopted after a relaunch (LWSM-1428): it is
    no longer this process's child, so there is nothing to wait on.
    """

    project: Path
    name: str
    popen: subprocess.Popen[bytes] | None
    handle: psutil.Process
    log_path: Path
    log_fd: int
    port: int | None
    # Adopted entries only: the boot-clock moment the group was last seen
    # occupied by a process we can vouch for (LWSM-1494, `_vouched`).
    vouched_at: float | None = None
    # The unix socket it was started for, in place of a port (LWSM-1020).
    socket: str | None = None

    @property
    def pid(self) -> int:
        """Also the process-group id: `start_new_session=True` guarantees it."""
        return self.handle.pid


# --------------------------------------------------------------------------
# The child environment (LWSM-1048)
# --------------------------------------------------------------------------


def absolute_path_entries(path: str) -> str:
    """`path` with only its absolute entries, or the system default when none.

    An empty entry, `.` or `node_modules/.bin` is read against the current
    directory, so a bare program name could run a file there that nothing
    checked. Used for each child's PATH and, once at launch, the app's own
    (LWSM-1609).
    """
    absolute = [entry for entry in path.split(os.pathsep) if os.path.isabs(entry)]
    return os.pathsep.join(absolute) if absolute else os.defpath


# The range ADR-0002 allows on `PORT`.
PORT_RANGE = (1024, 65535)


def port_to_pass(port: int | None) -> int | None:
    """`port`, or None where it is not one a child may be given.

    The one rule for `PORT` and for the port argument alike. A port below 1024
    is not passed: ADR-0002 bounds `PORT` to 1024-65535 and an adopted
    launcher exits on anything else, while a project may declare 80 or 443.
    Unset, the launcher keeps its own behaviour, ADR-0002 rule 3 (LWSM-1627).
    """
    if port is None or not PORT_RANGE[0] <= port <= PORT_RANGE[1]:
        return None
    return port


def build_child_env(
    port: int | None,
    base: Mapping[str, str] | None = None,
    browser: str | None = None,
    open_url_file: Path | None = None,
) -> dict[str, str]:
    """The environment a launched project gets: the allowlist and nothing else.

    `os.environ` passed through would hand every scanned project — including a
    hostile one — `SSH_AUTH_SOCK`, API keys and cloud credentials, readable
    afterwards from `/proc/<pid>/environ` by any other local process.

    `PORT` is set only when there is one. Exporting an empty `PORT` is not the
    same as not exporting it: a launcher reading `${PORT:-3000}` would get the
    empty string instead of its own default, which is precisely the silent
    misconfiguration ADR-0002 case 3 exists to prevent.

    `BROWSER` is the browser the user chose for this project, where there is
    one (LWSM-1586): a project that opens its own page — one holding a one-use
    secret, say, which this app's Open cannot reach — opens it there. The
    user's own `BROWSER` is not on the allowlist, so with no choice there is
    none, as before.

    `LWSM_OPEN_URL_FILE` names the file a token-guarded app keeps a fresh
    link in for Open, where `openlink.prepare` made one (LWSM-1587, ADR-0006).

    Which ports are passed at all is `port_to_pass`'s rule.
    """
    source = os.environ if base is None else base
    env = {
        key: value
        for key, value in source.items()
        if key in ENV_ALLOWLIST or key.startswith(ENV_ALLOW_PREFIXES)
    }
    # A launcher and everything it runs resolve commands against PATH. Where
    # the manager itself was started without one, the child gets the system
    # default rather than none (known-issue-056, LWSM-1321).
    #
    # Only ABSOLUTE entries survive. `Popen` resolves a bare `argv[0]` against
    # this PATH after changing into the project, so an empty entry, `.` or
    # `node_modules/.bin` would make `npm`, `python3` or `node` name a file
    # inside the project that the trust gate never read (review-code
    # 2026-10-01).
    env["PATH"] = absolute_path_entries(env.get("PATH", ""))
    if (passed := port_to_pass(port)) is not None:
        env["PORT"] = str(passed)
    if browser is not None:
        env["BROWSER"] = browser
    if open_url_file is not None:
        env[openlink.VARIABLE] = str(open_url_file)
    # ADR-0006: a presentation hint with no security value. It is unauthenticated
    # and trivially forged, so nothing may be granted or skipped on the strength
    # of it — this is the only place this project sets it.
    env["LWSM_MANAGED"] = "1"
    return env


# Which Docker the user's own `docker` asks. Beyond the allowlist, and only for
# a docker command: a different answer here would show another Docker's
# containers (LWSM-1628 § 4.7).
DOCKER_VARIABLES = ("DOCKER_HOST", "DOCKER_CONTEXT")
# Docker's settings folder, which its plugins are run from. Passed only as an
# absolute path: a relative one would be looked for in the project's folder.
DOCKER_FOLDER = "DOCKER_CONFIG"


def docker_env(port: int | None = None) -> dict[str, str]:
    """The environment of every docker command this app runs."""
    env = build_child_env(port)
    env.update(
        {name: os.environ[name] for name in DOCKER_VARIABLES if name in os.environ}
    )
    folder = os.environ.get(DOCKER_FOLDER, "")
    if os.path.isabs(folder):
        env[DOCKER_FOLDER] = folder
    return env


def run_docker(
    argv: tuple[str, ...],
    *,
    timeout: float,
    cwd: Path = Path("/"),
    port: int | None = None,
) -> compose.Completed:
    """The real `compose.Run`."""
    return compose.capture(argv, env=docker_env(port), timeout=timeout, cwd=cwd)


def _raise_if_unrunnable(program: str, project: Path, env: dict[str, str]) -> None:
    """Raise the `OSError` `Popen` would for `program`, found as exec finds it.

    Under a scope `Popen` runs `systemd-run`, so a launcher that is missing
    or not executable failed only inside the scope, after `start` had
    returned and recorded it (LWSM-1607). An unrecognised binary format is
    still found only there: telling it needs the exec itself.
    """
    if "/" in program:
        found: str | None = str(project / program)
    else:
        found = shutil.which(program, mode=os.F_OK, path=env.get("PATH", os.defpath))
    if found is None or not os.path.exists(found):
        raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), program)
    if not os.access(found, os.X_OK) or os.path.isdir(found):
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), program)


def scope_prefix(
    env: Mapping[str, str], *, run: object = None, which: object = None
) -> tuple[str, ...]:
    """The argv prefix that puts a server in its own systemd scope, or `()`.

    ADR-0003 leaves servers running when the manager exits, and inside this
    process that holds. What broke it is outside (LWSM-1420): Plasma runs a
    desktop launch as a transient `app-…@<uuid>.service` with
    `KillMode=control-group`, so when `lwsm` exits systemd kills everything
    left in its cgroup, and `start_new_session=True` changes the session, not
    the cgroup. `systemd-run --scope` moves the server into a scope of its own
    and then execs it in place, so the PID `Popen` holds, the process group
    and the psutil handle are all still the server's.

    `--expand-environment=no`, because `systemd-run` otherwise replaces a
    `${NAME}` in the command, and what runs is no longer what was confirmed
    (on by default for a scope since systemd 258).

    Checked by running `true` the same way, rather than assumed from
    `systemd-run` existing: with no user manager to talk to it fails before
    the exec, and every start would then fail with it. `()` means a plain
    launch, which is what this did before and still right where no unit
    exists to kill the server. A failed check logs its cause at WARNING
    (LWSM-1446): a server launched plainly under Plasma dies on Quit, and
    the log is the only place the user can learn why.
    """
    # Looked up on the CHILD's PATH, which holds only absolute entries, and
    # refused unless absolute: `Popen(cwd=project)` resolves a relative answer
    # inside each project, which is the hole `build_child_env` closes for
    # `argv[0]` (LWSM-1440).
    if which is not None:
        executable = which("systemd-run")  # type: ignore[operator]
    else:
        executable = shutil.which("systemd-run", path=env.get("PATH", os.defpath))
    if not executable or not os.path.isabs(executable):
        log.info("no absolute systemd-run on PATH; launching without a scope")
        return ()
    runner = run if run is not None else subprocess.run
    options = (executable, "--user", "--scope", "--quiet", "--collect")
    prefix = (*options, "--expand-environment=no", "--")
    answer = _scope_answer(prefix, env, runner)
    if type(answer) is int and answer != 0:
        # Left out only where the version is known to expand nothing: without
        # it a newer one would run a command other than the confirmed one.
        version = _systemd_version(executable, env, runner)
        if version is not None and version < EXPAND_OPTION_SINCE:
            prefix = (*options, "--")
            answer = _scope_answer(prefix, env, runner)
    if answer == 0:
        return prefix
    log.warning(
        "launching without a systemd scope: the check %s",
        f"exited with status {answer}" if type(answer) is int else f"failed: {answer}",
    )
    return ()


def _scope_answer(
    prefix: tuple[str, ...], env: Mapping[str, str], runner: object
) -> int | Exception:
    """`true`'s exit status when run under `prefix`, or why it was not run."""
    try:
        completed = runner(  # type: ignore[operator]
            [*prefix, "true"],
            env=dict(env),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=SCOPE_PROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return exc
    return getattr(completed, "returncode", 1)


def _systemd_version(
    executable: str, env: Mapping[str, str], runner: object
) -> int | None:
    """The number in `systemd-run --version`'s first line, or None."""
    try:
        completed = runner(  # type: ignore[operator]
            [executable, "--version"],
            env=dict(env),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=SCOPE_PROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    found = re.match(rb"systemd (\d+)", getattr(completed, "stdout", None) or b"")
    return None if found is None else int(found[1])


# --------------------------------------------------------------------------
# Liveness, without reaping anything
# --------------------------------------------------------------------------


def _alive(proc: psutil.Process) -> bool:
    """Running and not a zombie.

    The zombie clause is the point. Our own child stays a zombie between exiting
    and being reaped, and during that window its PID is still reserved — which
    is exactly what makes it safe to keep using as a process-group id. Treating
    a zombie as alive would make the stop sequence wait out its whole grace
    period on a process that is already gone.

    `foreign.py` asks this, through `wait_until_gone`, about processes that are
    not our children. A zombie there is someone else's to reap, and just as gone.
    """
    try:
        return proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE
    except psutil.AccessDenied:
        # Running, but its status cannot be read (hidepid, an LSM). Counting it
        # as dead let the stop loop give up early on a process that is still
        # there; counting it as alive costs at most the rest of the wait
        # (known-issue-056, LWSM-1321).
        return True
    except psutil.Error:
        return False
    except OSError as exc:
        # `Process.status()` reads /proc; hidepid, an LSM or a vanished entry
        # raise plain OSError, which psutil.Error does not cover (the shape
        # `ports.py` documents for `net_connections`). Only a vanished entry
        # means gone; an unreadable one is the `AccessDenied` case above.
        return exc.errno not in (errno.ENOENT, errno.ESRCH)


def wait_until_gone(
    procs: list[psutil.Process],
    timeout: float,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
    on_wait: Callable[[], None] | None = None,
) -> list[psutil.Process]:
    """Poll until nothing in `procs` is alive or `timeout` elapses; return
    the survivors. `on_wait`, where given, runs before each look.

    The one polling loop for the managed stop and `foreign.py`'s stop.
    Polling rather than `psutil.wait_procs`, which *reaps* a process that is
    our own child — and reaping the managed child before the sequence ends
    is the thing ADR-0003 forbids.
    """
    deadline = clock() + timeout
    while True:
        if on_wait is not None:
            on_wait()
        survivors = [proc for proc in procs if _alive(proc)]
        if not survivors or clock() >= deadline:
            return survivors
        sleep(POLL_INTERVAL_SECONDS)


# psutil reads a start time in clock ticks (1/100 s on Linux), rounded down,
# so a process started up to one tick after a moment can read as started at it.
START_TIME_RESOLUTION_SECONDS = 0.01


def _boot_clock() -> float:
    """Seconds since boot, suspend included: the clock a start time is read on."""
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def _started_since_boot(proc: psutil.Process) -> float:
    """`proc`'s start on `_boot_clock`, which no clock step moves.

    psutil adds `/proc/stat`'s boot time to the kernel's ticks since boot, and
    taking the boot time away again undoes that. Rounded to the tick, so the
    same process gives the same value whatever the boot time read (LWSM-1448).
    A clock step landing between the two reads is not covered.
    """
    return round(proc.create_time() - psutil.boot_time(), 2)


def _boot_id() -> str | None:
    """This boot's id, or None where the kernel does not say (LWSM-1448)."""
    try:
        with open("/proc/sys/kernel/random/boot_id", encoding="ascii") as f:
            return f.read().strip() or None
    except (OSError, ValueError):
        return None


def _identity_refusal(entry: StartedEntry, handle: psutil.Process) -> str:
    """Why `handle` is not the process `entry` recorded, or "" if it is.

    Off the wall clock where the entry allows (LWSM-1448): psutil's
    `create_time` moves with a clock step, so comparing it read our own server
    as a reused PID. An entry from before `since_boot` still compares it, and a
    mismatch there is a reused PID or a clock stepped between sessions.
    """
    if entry.since_boot is None:
        if handle.create_time() != entry.create_time:
            return "pid %d has another create_time, so it is not the one started"
        return ""
    if entry.boot_id != _boot_id():
        return "the machine has restarted since pid %d was started"
    if _started_since_boot(handle) != entry.since_boot:
        return "pid %d started at another time, so it is not the one started"
    return ""


# --------------------------------------------------------------------------
# The supervisor
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class ActionOutcome:
    """How one custom command ended (LWSM-1029 § 4.6).

    `exit_code` is None when the command was stopped and its status could
    not be collected. `timed_out`: stopped at its time limit. `closed`:
    stopped because the app is closing.
    """

    exit_code: int | None
    timed_out: bool = False
    closed: bool = False


@dataclass
class ActionRun:
    """One custom command running for a project. Never in `_Registry.processes`,
    so it is never the project's server for Stop, status or `started.json`
    (LWSM-1029 INV-7)."""

    managed: ManagedProcess
    # `managed.popen` with its type narrowed: a command is always our child.
    popen: subprocess.Popen[bytes]
    label: str
    timeout: float
    on_done: Callable[[ActionOutcome], None]
    cancel: threading.Event = field(default_factory=threading.Event)
    watcher: threading.Thread | None = None


@dataclass(frozen=True)
class ComposeOutcome:
    """How a Compose project's `up` ended. `stopped`: a Stop ended it."""

    exit_code: int | None
    stopped: bool = False


@dataclass
class ComposeUp:
    """A `docker compose up --detach` at work for a project (LWSM-1628 § 4.7).

    Like `ActionRun`, not the project's server and in no record. Unlike it, it
    has no time limit, since it may download for minutes, and the app's close
    leaves it running."""

    managed: ManagedProcess
    popen: subprocess.Popen[bytes]
    on_done: Callable[[ComposeOutcome], None]
    # Wakes the watcher: to end the command, or with `leave` to let go of it.
    wake: threading.Event = field(default_factory=threading.Event)
    leave: bool = False
    watcher: threading.Thread | None = None


@dataclass
class _Registry:
    processes: dict[Path, ManagedProcess] = field(default_factory=dict)
    # Projects whose start has been reserved but whose entry is not in
    # `processes` yet. `start()` releases the lock for the port pre-flight, the
    # trust gate, the log open and the spawn, so `processes` alone cannot answer
    # "is one already on its way?" (LWSM-1137).
    starting: set[Path] = field(default_factory=set)
    # The mirror of `starting`, for the other end (LWSM-1168). `stop()` pops the
    # entry out of `processes` under the lock and then runs the whole grace,
    # kill and reap window with the lock released, so `processes` alone cannot
    # answer "is one already on its way OUT?" either.
    stopping: set[Path] = field(default_factory=set)
    # Processes still in a project's group after its stop's SIGKILL wait
    # (known-issue-040, LWSM-1321). A process in uninterruptible sleep outlives
    # SIGKILL for as long as its I/O takes, and forgetting it let the next
    # `start()` spawn a second server beside one that could still hold the
    # port. `start()` refuses while any is alive and drops them once none is.
    stragglers: dict[Path, list[psutil.Process]] = field(default_factory=dict)
    # Projects with a `stop_async` not yet finished, queued or running. A
    # quit forgets their started entries before it freezes the record, since
    # a queued stop removes its entry only once a worker runs it (LWSM-1508).
    stops_queued: set[Path] = field(default_factory=set)
    lock: threading.Lock = field(default_factory=threading.Lock)


class Supervisor:
    """Starts, stops and owns the lifetime of every server this manager spawns."""

    def __init__(
        self,
        probe: SupportsSnapshot,
        log_dir: Path | None = None,
        trust: TrustStore | None = None,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
        started: StartedStore | None = None,
    ) -> None:
        self._probe = probe
        # What this manager started, so a relaunch can take it back (LWSM-1428).
        self.started = started if started is not None else StartedStore()
        # The entries `adopt()` refused: servers the last session started and
        # left running that are not running as started now, which a relaunch
        # may offer to start again (LWSM-1035).
        self.not_adopted: tuple[StartedEntry, ...] = ()
        self._log_dir = Path(log_dir) if log_dir is not None else None
        # Public and mutable, like `trust` beside it: the settings dialog
        # changes it while servers are running, and `rotate_if_needed` reads it
        # once per poll, so a new cap applies on the next tick with no restart
        # (LWSM-1018).
        self.max_log_bytes = MAX_LOG_BYTES
        self.trust = trust if trust is not None else TrustStore()
        self._clock = clock or time.monotonic
        self._sleep = sleep or time.sleep
        self._registry = _Registry()
        # `scope_prefix`'s answer once it succeeds. A failure is not kept: it
        # is asked again at the next start (LWSM-1446, ADR-0003).
        self._scope: tuple[str, ...] | None = None
        self._stoppers = ThreadPoolExecutor(
            max_workers=STOP_THREADS, thread_name_prefix="lwsm-stop"
        )
        # Custom commands running, one per project (LWSM-1029 § 4.6), under
        # their own lock: nothing here is a server.
        self._actions: dict[Path, ActionRun] = {}
        self._actions_lock = threading.Lock()
        # Compose `up` commands at work, one per project, under the same lock.
        self._ups: dict[Path, ComposeUp] = {}
        self._closing = False

    # -- logging ---------------------------------------------------------

    @property
    def log_dir(self) -> Path:
        """`$XDG_STATE_HOME/localwebservermanager/logs` unless one was injected."""
        if self._log_dir is not None:
            return self._log_dir
        return default_state_dir() / "logs"

    def log_path_for(self, project: Path, name: str) -> Path:
        """`<name>-<hash>.log`, where the hash is of the resolved project path.

        `docs/design.md § Observability` writes this as `<project>.log`. The
        hash is added because the name is scanned or hand-edited text and this
        is a *filename*: two projects called `web` in different scan roots would
        otherwise share one log, and a name containing `/` or `..` would choose
        where the log goes. Sanitising alone fixes the second and not the first.

        Where the path does not answer in time it is hashed as given, which is
        the same file unless it goes through a link.
        """
        slug = _UNSAFE_IN_FILENAME.sub("-", name)[:MAX_LOG_NAME_CHARS] or "project"
        digest = hashlib.sha256(
            (boundedpath.resolve(project) or str(project)).encode(
                "utf-8", "surrogateescape"
            )
        ).hexdigest()[:8]
        return self.log_dir / f"{slug}-{digest}.log"

    def _open_log(self, path: Path) -> int:
        """A private regular file, appended to, never followed.

        `applog.py`'s discipline, reused rather than restated: a symlink planted
        at this path would append a hostile project's stdout into any file this
        user owns, a hard link would do the same undetected, and `O_WRONLY` on a
        FIFO blocks until a reader appears — which would hang Start with no
        error and no log line.

        `O_RDWR` rather than `O_WRONLY` because `rotate_if_needed` copies the
        file out through this same descriptor rather than reopening the path,
        and `pread` on a write-only descriptor is `EBADF`. The child inherits it
        as stdout and can therefore read back its own log, which is not a leak —
        it is the project's own output, in the project's own file.
        """
        prepare_state_dir(path.parent)
        return open_private_regular(path, os.O_RDWR | os.O_CREAT | os.O_APPEND)

    def rotate_if_needed(self, project: Path) -> bool:
        """One rotation at `max_log_bytes`, keeping the inode.

        Copy-then-truncate rather than rename, because the child holds a
        *duplicate* of this descriptor: renaming the file would leave it writing
        into an unlinked inode, so its output would exist nowhere a reader can
        reach. The cost is a write racing the copy, which is lost — a bounded
        and stated loss, against silently losing everything after the rotation.
        """
        # Everything below works through a DUPLICATE of the log descriptor,
        # taken while the lock proves the entry is still held. `_get` releases
        # the lock the moment it returns, and the `fstat`, `pread` and
        # `ftruncate` then run on the poll thread while a `stop()` on a worker
        # may pop the same entry and have `_reap` close `managed.log_fd`. The
        # kernel reissues a freed number to the very next `open` -- the backup
        # opened a few lines down is itself a candidate -- so the truncate
        # would blank whatever now holds it (LWSM-1169, reproduced). A
        # duplicate names the same open file and is ours alone to close.
        key = self._key(project)
        with self._registry.lock:
            managed = self._registry.processes.get(key)
            if managed is None:
                return False
            fd = os.dup(managed.log_fd)

        try:
            return self._rotate_through(fd, managed.log_path, managed.name)
        finally:
            os.close(fd)

    def rotate_log_at(self, project: Path, name: str) -> bool:
        """`rotate_if_needed` for a log this session holds no descriptor for.

        Servers outlive the manager (ADR-0003), so after a Quit, or for one
        re-adopted after a relaunch, nothing here held its log and it grew
        without the cap `design.md § Observability` promises (review-code
        2026-10-01 L3-M5). Opened by path with `_open_log`'s discipline; the
        child's `O_APPEND` makes truncating under it safe. A project this
        session is running is skipped, since `rotate_if_needed` owns it. So is one
        whose folder does not answer in time: the poll waits for this.
        """
        folder = boundedpath.resolve(project)
        if folder is None:
            return False
        resolved = Path(folder)
        with self._registry.lock:
            if resolved in self._registry.processes:
                return False
        log_path = self.log_path_for(resolved, name)
        try:
            fd = open_private_regular(log_path, os.O_RDWR)
        except FileNotFoundError:
            return False
        try:
            return self._rotate_through(fd, log_path, name)
        finally:
            os.close(fd)

    def _rotate_through(self, fd: int, log_path: Path, name: str) -> bool:
        """The copy-then-truncate itself, through a descriptor the caller owns."""
        size = os.fstat(fd).st_size
        if size <= self.max_log_bytes:
            return False

        backup = log_path.with_name(log_path.name + ROTATION_SUFFIX)
        # The copy goes to a NEW file that replaces the backup only once it is
        # complete (review-code 2026-10-08 L01-L3). Emptying the backup in
        # place first lost the previous rotation whenever the copy failed --
        # a full disk, every tick. `mkstemp` creates exclusively and private,
        # so nothing planted can be opened in its place, and the rename
        # replaces whatever sits at the backup's name without following or
        # emptying it: a FIFO, a symlink or a hard link there is unlinked,
        # never written through (what LWSM-1229 guarded by refusing them).
        out, tmp_name = tempfile.mkstemp(
            dir=log_path.parent, prefix=backup.name + ".", suffix=".tmp"
        )
        try:
            # Only the newest `max_log_bytes` (L01-M1): a log nothing capped --
            # a server left running while the manager was closed -- can be
            # gigabytes, and copying all of it needs that much disk again and
            # leaves a backup far over the cap.
            offset = max(0, size - self.max_log_bytes)
            while offset < size:
                # Read through our own descriptor, never by reopening the
                # path: reopening is a second chance for a symlink to be
                # swapped in between the check and the copy.
                chunk = os.pread(fd, _COPY_CHUNK_BYTES, offset)
                if not chunk:
                    break
                offset += len(chunk)
                # Until every byte is taken (LWSM-1274): a regular file may
                # accept fewer than offered, and the original is emptied
                # below, so a dropped remainder would be gone for good.
                pending = memoryview(chunk)
                while pending:
                    written = os.write(out, pending)
                    if written == 0:
                        # Never spin the poll thread on a write that takes
                        # nothing; refuse and leave the original alone.
                        raise OSError(errno.ENOSPC, "rotation copy made no progress")
                    pending = pending[written:]
        except BaseException:
            os.close(out)
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
            raise
        os.close(out)
        try:
            os.replace(tmp_name, backup)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
            raise
        os.ftruncate(fd, 0)
        log.info("rotated the log for %s at %d bytes", display_text(name), size)
        return True

    # -- starting --------------------------------------------------------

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
    ) -> ManagedProcess:
        """Spawn `argv` in its own session, with the port pre-flight first.

        `browser` is the child's `BROWSER` value, or `None` for none
        (`build_child_env`).

        `port_chosen` says the user set `port`, rather than the app having
        detected or observed it. Only then is it also put in the command of
        a server that ignores `PORT` (`trust.command_on_port`): a guess may be
        wrong, and passing one would move a server that works.

        `socket` is the unix socket path the project listens on, passed with
        `port` None. It gets the pre-flight the port would, and the child is
        told nothing about it (LWSM-1020). Where the unix sockets cannot be read
        the start goes ahead: the probe has logged that, and a server that finds
        its socket taken says so in its own log.

        Raises `PortAlreadyBound`, `SocketAlreadyBound`, `LauncherRefused`,
        `LauncherUntrusted`, `AlreadyRunning`, or `OSError` if the project's folder
        does not answer in time, the log cannot be opened or the launcher
        cannot be executed: a missing or non-executable file, checked first
        under a systemd scope, or an unrecognised binary format, which under a
        scope shows only as an exit. A `ProbeError` from
        the pre-flight propagates unchanged: a socket table we could not read is
        not evidence the port is free, and it is not evidence it is taken either
        — the caller decides, and the app log already carries the reason.
        """
        resolved_project = boundedpath.resolve_folder(project)
        argv = tuple(argv)
        if not argv:
            raise SupervisorError("cannot start a project with an empty argv")

        # Reserved under the lock, not merely checked. Everything below runs
        # with the lock released, so a bare membership test is a check-then-act
        # (LWSM-1137): two starts both pass it, both spawn, and the second
        # insert overwrites the first `ManagedProcess` — leaking its log
        # descriptor and forgetting the PID that still holds the port, which is
        # verbatim the hazard `AlreadyRunning`'s own docstring names.
        with self._registry.lock:
            if (
                resolved_project in self._registry.processes
                or resolved_project in self._registry.starting
            ):
                raise AlreadyRunning(
                    Message(
                        QT_TRANSLATE_NOOP(
                            "Core", "%1 is already running under this manager"
                        ),
                        name,
                    )
                )
            if resolved_project in self._registry.stopping:
                # Reproduced 2026-08-25: without this a Start arriving inside
                # the grace window spawns a SECOND child, the in-flight stop
                # then kills the old group while the new child holds the port,
                # and `_port_after_stop` reports the manager's own server as
                # one it did not start.
                raise AlreadyRunning(
                    Message(QT_TRANSLATE_NOOP("Core", "%1 is still stopping"), name)
                )
            left = [
                proc
                for proc in self._registry.stragglers.pop(resolved_project, [])
                if _alive(proc)
            ]
            if left:
                self._registry.stragglers[resolved_project] = left
                pids = ", ".join(str(proc.pid) for proc in left)
                raise AlreadyRunning(
                    Message(
                        counted(
                            "Core",
                            "%1: %2 process(es) survived the last stop and "
                            "are still running: %3",
                            None,
                            len(left),
                        ),
                        name,
                        len(left),
                        pids,
                    )
                )
            self._registry.starting.add(resolved_project)

        try:
            self.preflight(port, socket)
            if compose.is_compose_up(argv):
                # Run as written it would read files the gate never saw, and
                # its end would read as the server's: `compose_up` runs it.
                raise SupervisorError("a Compose project is not run as a process")
            chosen = port_to_pass(port) if port_chosen else None
            script = self.check_launcher(resolved_project, argv, chosen)
            # Applied after the gate, which vets and fingerprints `argv` alone.
            if chosen is not None:
                argv = command_on_port(argv, script, chosen)

            log_path = self.log_path_for(resolved_project, name)
            fd = self._open_log(log_path)
            try:
                managed = self._spawn(
                    resolved_project, name, argv, port, log_path, fd, browser, socket
                )
            except BaseException:
                os.close(fd)
                openlink.discard(resolved_project)
                raise

            # Recorded before it is published: a Stop finds the entry only
            # through `processes`, so whoever pops it finds the record too.
            # The other way round, a Stop in the gap removed nothing and the
            # record was then written for a stopped server (LWSM-1611). Never
            # let it raise here: an unpublished child is one nothing can stop,
            # and the record is best-effort (LWSM-1428 § 6).
            try:
                self._record(managed)
            except Exception:
                log.exception("could not record %s", display_text(name))
            with self._registry.lock:
                self._registry.processes[resolved_project] = managed
        finally:
            # The reservation ends when the entry lands in `processes` or when
            # the start fails — never later. A refused start that kept it would
            # lock the project out for the rest of the session.
            with self._registry.lock:
                self._registry.starting.discard(resolved_project)

        log.info(
            "started %s as pid %d (argv %r, port %s, socket %s)",
            display_text(name),
            managed.pid,
            argv,
            port,
            None if socket is None else display_text(socket),
        )
        return managed

    def preflight(self, port: int | None, socket: str | None = None) -> None:
        """Step 1 of every start, and of every restart (ADR-0003): nothing may
        be listening there. Raises `PortAlreadyBound` or `SocketAlreadyBound`."""
        if port is not None:
            snapshot = self._probe.snapshot()
            if snapshot.is_bound(port):
                raise PortAlreadyBound(port, snapshot.holder(port))
        if socket is not None:
            snapshot = self._probe.snapshot((socket,))
            if snapshot.socket_bound(socket):
                raise SocketAlreadyBound(socket, snapshot.socket_holder(socket))

    def check_launcher(
        self,
        resolved_project: Path,
        argv: tuple[str, ...],
        chosen_port: int | None = None,
    ) -> str | None:
        """Every launcher check `start` makes, and nothing else: no port
        pre-flight, no reservation, no spawn. Returns the text of the script
        an `npm run` argv names, as fingerprinted, and None for any other.

        `chosen_port`, the port the user set, decides nothing here: it is for
        the question `LauncherUntrusted` carries, which names it where it
        changes the command that will run.

        Raises `LauncherRefused` for a launcher this manager will never run,
        and `LauncherUntrusted` for one the user has not confirmed, or whose
        content changed since (ADR-0003). Ticking start-at-login asks it, so
        login itself never has to (LWSM-1027).
        """
        if compose.is_compose_up(argv):
            self._checked_compose_command(resolved_project, argv)
            return None
        # What a script runner reads beside the script changes what runs
        # (LWSM-1363), also for `bun app.ts`, whose file is the launcher,
        # and so does a file that a program written with a path is given
        # (LWSM-1664).
        check_read_files(resolved_project, argv)
        refuse_two_readings(resolved_project, argv)
        launcher = launcher_path(resolved_project, argv)
        if launcher is not None:
            launcher = validate_launcher(resolved_project, launcher)
            # Unreadable is refused, as for npm below: a file we may run
            # but not read fingerprinted as its argv alone, so one
            # confirmation outlived every later rewrite (LWSM-1509).
            if bounded_regular_bytes(launcher) is None:
                raise LauncherRefused(unreadable_launcher(launcher))
        elif is_script_run(argv):
            # The untrusted content of this shape is `package.json`, so it
            # meets the same refusals a launcher file does: rewritable by
            # another account, owned by one, or outside the project
            # (review-code 2026-10-01). The return is discarded — `launcher`
            # stays None, which is what tells the dialog no file was named.
            validate_launcher(resolved_project, resolved_project / "package.json")
        else:
            # Neither a file we can check nor the one shape whose content
            # lives in `package.json`. `bash -x start.sh` and
            # `env node serve.mjs` reach `validate_launcher` nowhere, so
            # the containment, ownership and writability refusals never
            # run and the confirmation binds to argv alone — while the
            # script they name is as untrusted as one named directly.
            # Refusing beats guessing which argument is the file: that is
            # path arithmetic, which `launcher_path`'s docstring records
            # costing three launcher kinds once already (LWSM-1228).
            raise LauncherRefused(unknown_shape(argv))
        # One read for both, so what the dialog shows is exactly what the
        # confirmation binds to (LWSM-1604).
        fingerprint, npm_shown = launcher_confirmation(resolved_project, argv)
        # Unreadable `npm` material is refused, never offered: as a
        # fingerprint it was a constant, so one confirmation covered
        # whatever the manifest said afterwards (LWSM-1364). Every reading
        # shows at least the named script, so empty means none.
        if launcher is None and not npm_shown:
            raise LauncherRefused(no_script_reason(argv))
        script = None
        if launcher is None:
            # The first of that name: the `.npmrc` lines come after the scripts.
            script = next(text for label, text in npm_shown if label == argv[2])
        if not self.trust.is_confirmed(resolved_project, fingerprint):
            named = port_to_pass(chosen_port)
            if named is not None and command_on_port(argv, script, named) == argv:
                named = None
            raise LauncherUntrusted(
                launcher,
                argv,
                fingerprint,
                npm_shown,
                named,
                changed=self.trust.was_confirmed(resolved_project),
            )
        return script

    def _checked_compose_command(
        self, project: Path, argv: tuple[str, ...]
    ) -> tuple[str, ...]:
        """`check_launcher` for a Compose project: every file Compose is given.
        Returns the command the confirmation covers, which is the one to run
        (LWSM-1628 § 4.4)."""
        names = checked_compose_files(project)
        command = compose.command_on(
            tuple(name for name in names if name != compose.ENV_FILE), argv
        )
        fingerprint = compose_fingerprint(project, command)
        if not self.trust.is_confirmed(project, fingerprint):
            raise LauncherUntrusted(
                (project / names[0]).resolve(),
                command,
                fingerprint,
                compose_files=names,
                changed=self.trust.was_confirmed(project),
            )
        return command

    def _spawn(
        self,
        project: Path,
        name: str,
        argv: tuple[str, ...],
        port: int | None,
        log_path: Path,
        fd: int,
        browser: str | None = None,
        socket: str | None = None,
    ) -> ManagedProcess:
        env = build_child_env(
            port, browser=browser, open_url_file=openlink.prepare(project)
        )
        popen, handle = self._launch(project, argv, env, fd)
        return ManagedProcess(
            project=project,
            name=name,
            popen=popen,
            handle=handle,
            log_path=log_path,
            log_fd=fd,
            port=port,
            socket=socket,
        )

    def _launch(
        self, project: Path, argv: tuple[str, ...], env: dict[str, str], fd: int
    ) -> tuple[subprocess.Popen[bytes], psutil.Process]:
        """Run `argv` in the project so that it outlives this app: its own
        session, its own systemd scope where there is one, its output in `fd`."""
        scope = self._scope
        if scope is None:
            # Only a success is remembered: a check that failed once (the user
            # manager not answering yet, say) would otherwise leave every later
            # server in the session unscoped (LWSM-1446).
            scope = scope_prefix(env)
            if scope:
                self._scope = scope
                log.info("launching servers in their own systemd scopes")
        if scope:
            _raise_if_unrunnable(argv[0], project, env)
        return self._start_session(project, (*scope, *argv), env, fd)

    @staticmethod
    def _start_session(
        project: Path, argv: tuple[str, ...], env: dict[str, str], fd: int
    ) -> tuple[subprocess.Popen[bytes], psutil.Process]:
        """Run `argv` in the project as the leader of its own session, its
        output in `fd`. The caller's trust gate is the check on `argv`."""
        popen = subprocess.Popen(  # noqa: S603 - the caller's trust gate is the check
            argv,
            cwd=str(project),
            env=env,
            # A file, not a pipe (ADR-0003): a child holding a pipe dies of
            # SIGPIPE the moment it writes after this manager exits, which would
            # make "children are left running" false in practice.
            stdout=fd,
            stderr=subprocess.STDOUT,
            # Merged output only. A launcher that reads stdin would otherwise
            # block forever on a descriptor nobody is ever going to write to.
            stdin=subprocess.DEVNULL,
            # The whole point: a new session and process group whose id equals
            # the child's PID, so the tree can be signalled and this manager can
            # never signal its own group.
            start_new_session=True,
            close_fds=True,
        )
        # Captured now, while the process is certainly alive, so psutil holds its
        # creation time. That is what makes `_raise_if_pid_reused` able to fire
        # later — a handle built from a scanned PID has nothing to compare.
        try:
            handle = psutil.Process(popen.pid)
        except BaseException:
            # A child with no handle is registered nowhere and nothing could
            # stop it (L3-L3). Its group was created a line ago and is
            # entirely ours, and `popen` is the live handle to its leader, so
            # this is not the bare-PID signal ADR-0003 forbids.
            with contextlib.suppress(OSError):
                os.killpg(popen.pid, signal.SIGKILL)
            try:
                popen.wait(timeout=KILL_TIMEOUT_SECONDS)
            except subprocess.TimeoutExpired:
                # Stuck past SIGKILL (LWSM-1524), as `_reap` finds one: an
                # unbounded wait here would hold this start for good.
                threading.Thread(
                    target=popen.wait, name="lwsm-late-reap", daemon=True
                ).start()
            raise
        return popen, handle

    def _start_logged(
        self,
        project: Path,
        name: str,
        what: str,
        port: int | None,
        launch: Callable[[int], tuple[subprocess.Popen[bytes], psutil.Process]],
    ) -> tuple[ManagedProcess, subprocess.Popen[bytes]]:
        """Start a command that is not the project's server, its output in the
        project's log between marker lines naming `what`.

        `launch` is given the log's descriptor. Where it fails, the log says why
        and is closed. The second value is the first's `popen`, never None.
        """
        log_path = self.log_path_for(project, name)
        fd = self._open_log(log_path)
        try:
            _write_marker(fd, what, "started")
            popen, handle = launch(fd)
        except BaseException as exc:
            _write_marker(fd, what, f"failed to start ({exc})")
            _close_quietly(fd)
            raise
        managed = ManagedProcess(
            project=project,
            name=name,
            popen=popen,
            handle=handle,
            log_path=log_path,
            log_fd=fd,
            port=port,
        )
        return managed, popen

    # -- Docker Compose (LWSM-1628) ----------------------------------------

    def compose_up(
        self,
        project: Path,
        name: str,
        argv: tuple[str, ...],
        port: int | None,
        on_done: Callable[[ComposeOutcome], None],
    ) -> None:
        """Run the project's `docker compose up`, its output in the project's log.

        Asks the trust gate itself, since the caller's checks take time and the
        files may have changed since. `port` is the port the user set, or None.
        A watcher thread calls `on_done`. Blocks for as long as a spawn takes,
        so it is called on a worker, one call at a time for a project. `project` is
        what the two questions about it below name it by, wherever a link leads then.

        Raises what `check_launcher` does, `AlreadyRunning`, and `OSError` as
        `start` does. Once closing, the command is left to run and `on_done` is
        not called.
        """
        given = Path(project)
        resolved = boundedpath.resolve_folder(given)
        if not compose.is_compose_up(argv):
            raise SupervisorError("not a Compose project's command")
        with self._actions_lock:
            folders = {run.managed.project for run in self._ups.values()}
            if given in self._ups or resolved in folders:
                raise AlreadyRunning(
                    Message(
                        QT_TRANSLATE_NOOP("Core", "%1 is already being started"), name
                    )
                )
        command = self._checked_compose_command(resolved, argv)
        managed, popen = self._start_logged(
            resolved,
            name,
            "docker compose up",
            port,
            lambda fd: self._launch(resolved, command, docker_env(port), fd),
        )
        run = ComposeUp(managed=managed, popen=popen, on_done=on_done)
        run.watcher = threading.Thread(
            target=self._watch_compose_up,
            args=(given, run),
            name="lwsm-compose",
            daemon=True,
        )
        with self._actions_lock:
            # Closing while the spawn ran: let go of it as `close` would.
            run.leave = self._closing
            self._ups[given] = run
            run.watcher.start()
        log.info(
            "starting %s as pid %d (argv %r)", display_text(name), popen.pid, command
        )

    def compose_up_running(self, project: Path) -> bool:
        """Whether `compose_up`'s command is still at work for `project`."""
        with self._actions_lock:
            return Path(project) in self._ups

    def stop_compose_up(self, project: Path) -> None:
        """End the project's `up`, if one is at work, and wait until it is gone.

        Through its watcher, which alone signals and reaps it. Docker's own
        processes are not in its group and are never signalled."""
        with self._actions_lock:
            run = self._ups.get(Path(project))
        if run is None or run.watcher is None:
            return
        run.wake.set()
        # `close`'s bound for a command's watcher, for its reasons.
        run.watcher.join(timeout=GRACE_SECONDS + 2 * KILL_TIMEOUT_SECONDS + 1)

    def _watch_compose_up(self, given: Path, run: ComposeUp) -> None:
        """Wait for `up` to end, or end it when a Stop asks, then report."""
        managed = run.managed
        exit_code: int | None = None
        stopped = False
        left: list[int] = []
        try:
            while not run.leave and (exit_code := run.popen.poll()) is None:
                if run.wake.wait(POLL_INTERVAL_SECONDS * 5) and not run.leave:
                    stopped = True
                    left = self._stop_action_group(managed, GRACE_SECONDS)
                    try:
                        exit_code = run.popen.wait(timeout=KILL_TIMEOUT_SECONDS)
                    except subprocess.TimeoutExpired:
                        threading.Thread(
                            target=run.popen.wait, name="lwsm-late-reap", daemon=True
                        ).start()
                    break
            if not run.leave:
                ending = (
                    "stopped" + _still_running(left)
                    if stopped
                    else f"finished (exit {exit_code})"
                )
                _write_marker(managed.log_fd, "docker compose up", ending)
        except Exception:
            log.warning(
                "watching the start of %s failed",
                display_text(managed.name),
                exc_info=True,
            )
        finally:
            with self._actions_lock:
                self._ups.pop(given, None)
            _close_quietly(managed.log_fd)
        if run.leave:
            return
        try:
            run.on_done(ComposeOutcome(exit_code, stopped=stopped))
        except Exception:
            log.warning(
                "reporting the start of %s failed",
                display_text(managed.name),
                exc_info=True,
            )

    # -- custom commands (LWSM-1029) --------------------------------------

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
    ) -> ActionRun:
        """Run one custom command in the project, its output in the project's log.

        `_spawn`'s settings without its systemd scope: the scope exists so a
        server outlives the app (LWSM-1420), and a command is a task asked for
        now, stopped when the app closes. A watcher thread stops the group
        after `timeout` seconds and calls `on_done` from that thread.

        The caller has already settled trust (`actions.command_fingerprint`).
        Raises `AlreadyRunning` while this project has a command running,
        `SupervisorError` once closing, and `OSError` when the log cannot be
        opened or `argv[0]` cannot be executed.
        """
        resolved = boundedpath.resolve_folder(project)
        argv = tuple(argv)
        if not argv:
            raise SupervisorError("cannot run an empty command")
        # Held across the spawn: two clicks must not both pass the check, and
        # the spawn is quick.
        with self._actions_lock:
            if self._closing:
                raise SupervisorError(
                    Message(QT_TRANSLATE_NOOP("Core", "the app is closing"))
                )
            if resolved in self._actions:
                raise AlreadyRunning(
                    Message(
                        QT_TRANSLATE_NOOP("Core", "%1 is already running a command"),
                        name,
                    )
                )
            managed, popen = self._start_logged(
                resolved,
                name,
                label,
                port,
                lambda fd: self._start_session(
                    resolved, argv, build_child_env(port, browser=browser), fd
                ),
            )
            run = ActionRun(
                managed=managed,
                popen=popen,
                label=label,
                timeout=timeout,
                on_done=on_done,
            )
            self._actions[resolved] = run
            run.watcher = threading.Thread(
                target=self._watch_action, args=(run,), name="lwsm-action", daemon=True
            )
            run.watcher.start()
        log.info(
            "running %s for %s as pid %d (argv %r)",
            display_text(label),
            display_text(name),
            popen.pid,
            argv,
        )
        return run

    def action_running(self, project: Path) -> bool:
        """Whether a custom command is running for `project`."""
        key = self._key(project)
        with self._actions_lock:
            return key in self._actions

    def _watch_action(self, run: ActionRun) -> None:
        """Wait for the command, stop it at its limit or on close, then report."""
        managed = run.managed
        popen = run.popen
        deadline = self._clock() + run.timeout
        timed_out = closed = False
        exit_code: int | None = None
        left: list[int] = []
        try:
            while True:
                exit_code = popen.poll()
                if exit_code is not None:
                    break
                remaining = deadline - self._clock()
                if remaining <= 0:
                    timed_out = True
                    break
                # `cancel` wakes this wait at once; the bound only sets how
                # soon an exit is noticed, so it can be coarser than a server's.
                if run.cancel.wait(min(remaining, POLL_INTERVAL_SECONDS * 5)):
                    closed = True
                    break
            if timed_out or closed:
                # Quit waits on this, so closing gets the short wait; a
                # timeout has no one waiting and gets a server's grace.
                left = self._stop_action_group(
                    managed, GRACE_SECONDS if timed_out else KILL_TIMEOUT_SECONDS
                )
                try:
                    exit_code = popen.wait(timeout=KILL_TIMEOUT_SECONDS)
                except subprocess.TimeoutExpired:
                    threading.Thread(
                        target=popen.wait, name="lwsm-late-reap", daemon=True
                    ).start()
                    exit_code = None
            if timed_out:
                ending = f"stopped after {run.timeout:g} s" + _still_running(left)
            elif closed:
                ending = "stopped: the app is closing" + _still_running(left)
            else:
                ending = f"finished (exit {exit_code})"
            _write_marker(managed.log_fd, run.label, ending)
        except Exception:
            log.warning("watching %s failed", display_text(run.label), exc_info=True)
            # Unwatched, it would outlive its limit and the app's close.
            try:
                self._stop_action_group(managed, KILL_TIMEOUT_SECONDS)
            except Exception:
                log.warning(
                    "stopping %s failed", display_text(run.label), exc_info=True
                )
        finally:
            _close_quietly(managed.log_fd)
            with self._actions_lock:
                self._actions.pop(managed.project, None)
        try:
            run.on_done(ActionOutcome(exit_code, timed_out=timed_out, closed=closed))
        except Exception:
            log.warning("reporting %s failed", display_text(run.label), exc_info=True)

    def _stop_action_group(self, managed: ManagedProcess, grace: float) -> list[int]:
        """SIGTERM the command's group, wait `grace`, SIGKILL what is left. Returns
        the pids still running after that, for the project's log.

        `stop`'s signals without its bookkeeping: a command has no port, no
        `started.json` entry, and a survivor must not block the project's
        Start the way `_Registry.stragglers` does.
        """
        name = display_text(managed.name)
        asked = self._group_members(managed)
        for proc in asked:
            with contextlib.suppress(psutil.Error):
                proc.terminate()
        log.info(
            "asked a command of %s to end: pids %r", name, [one.pid for one in asked]
        )
        self._wait_for(self._group_members(managed), grace, None)
        survivors = self._group_members(managed)
        if not survivors:
            return []
        for proc in survivors:
            with contextlib.suppress(psutil.Error):
                proc.kill()
        log.info(
            "killed a command of %s: pids %r", name, [one.pid for one in survivors]
        )
        left = [
            one.pid for one in self._wait_for(survivors, KILL_TIMEOUT_SECONDS, None)
        ]
        if left:
            log.warning("a command of %s is still running: pids %r", name, left)
        return left

    # -- across a relaunch (LWSM-1428) -----------------------------------

    def _record(self, managed: ManagedProcess) -> None:
        """Write a started child to the record a later session adopts from."""
        try:
            created = managed.handle.create_time()
        except psutil.Error:
            # Exited already: there is nothing a later session could adopt.
            return
        try:
            since_boot = _started_since_boot(managed.handle)
        except psutil.Error:
            return
        except (OSError, RuntimeError) as exc:
            # `psutil.boot_time()` raises RuntimeError when /proc/stat has no
            # `btime` line. The server is running and registered, so a failed
            # Start would lie; record it by `create_time` alone, as an entry
            # from before LWSM-1448 is (LWSM-1524).
            log.warning(
                "no boot-relative start time for %s: %s",
                display_text(managed.name),
                exc,
            )
            since_boot = None
        boot_id = _boot_id() if since_boot is not None else None
        self.started.add(
            StartedEntry(
                managed.project,
                managed.name,
                managed.pid,
                created,
                managed.port,
                since_boot if boot_id is not None else None,
                boot_id,
                managed.socket,
            )
        )

    def adopt(self) -> frozenset[Path]:
        """Take back the servers an earlier session started; run once, at launch.

        An entry is ours only if its PID still names the process it named, by
        `create_time`, and that process still leads the group it was started
        in (LWSM-1428 § 4.3). Anything else is dropped and stays foreign, the
        safe direction. Returns the projects taken back; the dropped entries
        are kept in `not_adopted`.
        """
        taken: set[Path] = set()
        dropped: list[StartedEntry] = []
        for entry in self.started.entries():
            managed = self._adoptable(entry)
            if managed is None:
                dropped.append(entry)
                continue
            with self._registry.lock:
                # A start or stop in flight owns the key as `processes` does:
                # a start would overwrite this entry at its insert and leak the
                # descriptor opened here (LWSM-1442).
                reserved = (
                    entry.project in self._registry.starting
                    or entry.project in self._registry.stopping
                )
                held = (
                    None
                    if reserved
                    else self._registry.processes.setdefault(entry.project, managed)
                )
            if held is not managed:
                # Started, starting or stopping this session already, so the
                # record is that start's.
                _close_quietly(managed.log_fd)
                continue
            taken.add(entry.project)
            log.info(
                "adopted %s, pid %d, from an earlier session",
                display_text(entry.name),
                entry.pid,
            )
        self.started.remove(*(entry.project for entry in dropped))
        for entry in dropped:
            # Its server is gone, so its link directory is stale (LWSM-1587).
            openlink.discard(entry.project)
        self.not_adopted = tuple(dropped)
        return frozenset(taken)

    def _adoptable(self, entry: StartedEntry) -> ManagedProcess | None:
        # Each refusal says which check failed (LWSM-1443).
        # Read before the checks: the leader passing them proves the group
        # occupied at this moment (`_vouched`).
        checked_at = _boot_clock()
        try:
            handle = psutil.Process(entry.pid)
            why = _identity_refusal(entry, handle)
            if not why and os.getpgid(entry.pid) != entry.pid:
                why = "pid %d no longer leads its own process group"
        except RuntimeError as exc:
            # `psutil.boot_time()`, as `_record` says.
            log.warning(
                "not adopting %s: its start time cannot be compared: %s",
                display_text(entry.name),
                exc,
            )
            return None
        except (psutil.Error, OSError):
            log.info(
                "not adopting %s: pid %d no longer runs",
                display_text(entry.name),
                entry.pid,
            )
            return None
        if why:
            log.info("not adopting %s: " + why, display_text(entry.name), entry.pid)
            return None
        log_path = self.log_path_for(entry.project, entry.name)
        try:
            fd = self._open_log(log_path)
        except OSError as exc:
            # `start()` refuses on the same failure, so a log this session
            # cannot open is a server it could not have started either.
            log.warning(
                "not adopting %s: its log cannot be opened: %s",
                display_text(entry.name),
                exc,
            )
            return None
        return ManagedProcess(
            project=entry.project,
            name=entry.name,
            popen=None,
            handle=handle,
            log_path=log_path,
            log_fd=fd,
            port=entry.port,
            vouched_at=checked_at,
            socket=entry.socket,
        )

    # -- stopping --------------------------------------------------------

    def stop(
        self,
        project: Path,
        grace: float = GRACE_SECONDS,
        _on_wait: Callable[[], None] | None = None,
        *,
        check_port: bool = True,
    ) -> StopOutcome:
        """SIGTERM the group, wait `grace`, SIGKILL what is left, then reap.

        `check_port` False leaves the port out of the outcome, for a caller that
        has yet to stop the containers which may hold it (LWSM-1633).

        Every signal goes through a `psutil.Process` handle, never
        `os.killpg(pid, ...)`: psutil's `_send_signal` calls
        `_raise_if_pid_reused()` and raises `NoSuchProcess` where the bare call
        would signal whatever now holds that number. The managed child is not
        reaped until the very end, so its PID cannot be recycled while it is
        still in use as the group id.

        `_on_wait` is a test seam and nothing else: it fires once per turn of
        the wait loop, which is where "did we reap too early?" is observable.
        """
        # Popped here, under the lock, rather than at the end in `_reap`. Two
        # overlapping stops for one project would otherwise both retrieve the
        # same `ManagedProcess` and both reach `_close_quietly(managed.log_fd)`,
        # and the second `os.close` operates on an integer the kernel is free to
        # have reissued — to another project's log, or to the rotation backup
        # (LWSM-1138). Whoever pops owns the sequence; a later caller finds
        # nothing and returns an empty outcome, which is what makes stop()
        # idempotent.
        #
        # Popping is not the same as RESERVING, and only the pop was here
        # (LWSM-1168). Everything below runs with the lock released, so between
        # these two lines and the return the project sits in neither map and a
        # concurrent `start()` passes its pre-flight. The key is therefore held
        # in `stopping` for the whole sequence — `start()`'s reservation read
        # backwards, and discarded in a `finally` for its reason: a stop that
        # raised would otherwise leave the project unstartable for the session.
        #
        # It gates `start()` alone. A second `stop()` still finds nothing and
        # returns an empty outcome, which is what makes stop() idempotent.
        key = self._key(project)
        with self._registry.lock:
            managed = self._registry.processes.pop(key, None)
            if managed is not None:
                self._registry.stopping.add(key)
        if managed is None:
            log.info("nothing to stop for %s", display_text(key.name))
            return StopOutcome()

        try:
            try:
                members = self._group_members(managed)
                # Only once the stop will go ahead, and inside the `try` whose
                # `finally` releases `stopping`: removed before the enumeration,
                # a failure there put the entry back with its record already
                # gone, and the next launch showed the live server as foreign
                # (LWSM-1438).
                self.started.remove(key)
            except Exception:
                # Nothing has been signalled yet and the entry was popped
                # above. Put it back, or the child is forgotten and its log
                # descriptor leaks (LWSM-1274). Any error, not only the
                # self-group `SupervisorError`: an `OSError` from enumerating
                # the group lost the child the same way (review-code
                # 2026-10-01 L3-L2). Only HERE — after the first signal the
                # child may be dead and reaped, and putting it back would lock
                # the project out of `start()`.
                with self._registry.lock:
                    self._registry.processes[key] = managed
                raise
            return self._stop_sequence(
                key, managed, members, grace, _on_wait, check_port
            )
        finally:
            with self._registry.lock:
                self._registry.stopping.discard(key)

    def _stop_sequence(
        self,
        key: Path,
        managed: ManagedProcess,
        members: list[psutil.Process],
        grace: float,
        _on_wait: Callable[[], None] | None,
        check_port: bool,
    ) -> StopOutcome:
        """The signal, wait, escalate and reap half, with the key reserved.

        `members` is the group as enumerated before the first signal.
        """
        # Pids we were not allowed to signal. `design.md`: "nothing is reported
        # as success that was not verified" — and a `psutil.Error` here was
        # logged at INFO and dropped, so a member the kernel refused left
        # `StopOutcome` looking exactly like a clean stop (LWSM-1224).
        #
        # `NoSuchProcess` is deliberately NOT collected: a member that exited
        # between the enumeration and the signal is the ordinary case and is
        # the outcome we wanted anyway. Reporting it would make every stop
        # noisy, which is how a warning stops being read.
        unsignalled: list[int] = []
        terminated: list[int] = []
        for proc in members:
            try:
                proc.terminate()
                terminated.append(proc.pid)
            except psutil.NoSuchProcess:
                pass
            except psutil.Error as exc:
                log.info("could not signal pid %d: %s", proc.pid, exc)
                unsignalled.append(proc.pid)

        try:
            killed, stragglers = self._escalate(
                key, managed, members, grace, _on_wait, unsignalled
            )
        except BaseException:
            # The entry was popped before the first signal and is not put back
            # (`stop()` says why), so nothing else will ever reap this child or
            # close its log: do both on the way out (review-code 2026-10-08
            # L01-L4).
            #
            # And keep whatever we signalled that is still alive as a
            # straggler, while `stopping` still holds the key: with the entry
            # popped and its record gone, `start()` otherwise passed its
            # pre-flight and spawned beside a group still running (LWSM-1441).
            left = [proc for proc in members if _alive(proc)]
            if left:
                with self._registry.lock:
                    self._registry.stragglers[key] = left
            self._reap(managed)
            raise

        exit_code = self._reap(managed)
        bound, warning = False, None
        # Once the app is closing nobody is left to be told, and it waits for this.
        if check_port and not self._closing:
            bound, warning = self._port_after_stop(managed)
        shown = display_text(managed.name)
        warnings = [] if warning is None else [warning]
        if unsignalled:
            refused = ", ".join(str(pid) for pid in sorted(set(unsignalled)))
            warnings.append(
                Message(
                    counted(
                        "Core",
                        "%1 stopped, but %2 process(es) could not be signalled: %3",
                        None,
                        len(set(unsignalled)),
                    ),
                    shown,
                    len(set(unsignalled)),
                    refused,
                )
            )
        if stragglers:
            warnings.append(
                Message(
                    counted(
                        "Core",
                        "%1 stopped, but %2 process(es) in its group were still "
                        "running afterwards: %3",
                        None,
                        len(stragglers),
                    ),
                    shown,
                    len(stragglers),
                    stragglers,
                )
            )
        log.info(
            "stopped %s: terminated %r, killed %r, exit %s",
            shown,
            terminated,
            killed,
            exit_code,
        )
        return StopOutcome(
            terminated=tuple(terminated),
            killed=tuple(killed),
            exit_code=exit_code,
            port_still_bound=bound,
            warning=joined(warnings) or None,
        )

    def _escalate(
        self,
        key: Path,
        managed: ManagedProcess,
        members: list[psutil.Process],
        grace: float,
        _on_wait: Callable[[], None] | None,
        unsignalled: list[int],
    ) -> tuple[list[int], list[int]]:
        """Wait out the grace, SIGKILL what is left, and record stragglers.

        Returns the pids killed and the pids still in the group afterwards.
        Appends to `unsignalled` what the kernel would not let us kill.

        `foreign.stop_tree` runs the same escalation over a fixed set of
        processes; a change to the sequence or its timing belongs in both.

        A grace beyond the usual one ends with `close`, which waits for every
        stop: a quit then takes no longer than it does for any other server.
        """
        survivors = self._wait_for(members, min(grace, GRACE_SECONDS), _on_wait)
        deadline = self._clock() + grace - GRACE_SECONDS
        while survivors and not self._closing and self._clock() < deadline:
            survivors = self._wait_for(survivors, POLL_INTERVAL_SECONDS, _on_wait)

        # Re-enumerated rather than reusing what `_wait_for` returned. A
        # process that joined the group since the SIGTERM went out — a trap
        # handler that respawns, a watcher, a cluster replacing a worker — is
        # in no list here, so it was signalled by neither phase, survived
        # holding the port, and the outcome came back clean (LWSM-1204).
        # ADR-0003 calls stopping the whole tree "the single most important
        # correctness property of the Stop button", and its own
        # killpg-per-phase prescription does not have this hole.
        #
        # This asks the same question `_group_members` answered before the
        # first signal, so it also still contains everything that ignored the
        # SIGTERM: it is a superset of the survivors, not a different set.
        survivors = self._group_members(managed)

        killed: list[int] = []
        for proc in survivors:
            try:
                proc.kill()
                killed.append(proc.pid)
            except psutil.NoSuchProcess:
                # It died during the grace period, which is the success this
                # phase exists to bring about.
                pass
            except psutil.Error as exc:
                log.info("could not kill pid %d: %s", proc.pid, exc)
                unsignalled.append(proc.pid)
        if killed:
            self._wait_for(survivors, KILL_TIMEOUT_SECONDS, None)

        # And once more, because a process forked during the KILL wait is the
        # same hole one phase along. Nothing is signalled for these: they are
        # reported, the way a still-bound port is (`_port_after_stop`), so a
        # stop that could not finish the job says so instead of claiming it.
        left = self._group_members(managed)
        stragglers = [proc.pid for proc in left]
        if left:
            # Recorded while `stop()` still holds the key in `stopping`, so no
            # `start()` can slip between the two.
            with self._registry.lock:
                self._registry.stragglers[key] = left

        return killed, stragglers

    def stop_async(
        self,
        project: Path,
        grace: float | None = None,
        _on_wait: Callable[[], None] | None = None,
        *,
        runs_containers: Callable[[], bool] | None = None,
    ) -> Future[StopOutcome]:
        """`stop` on a worker thread. A 5-second wait on the UI thread freezes it.

        `grace` None is the usual one. `runs_containers` is asked on the worker
        first: True says the group may be running `docker compose up`, which then
        gets as long as `docker stop` does, and whose containers may hold the port
        after it. Not asked once the app is closing (LWSM-1628 § 4.10).
        """
        key = self._key(project)
        with self._registry.lock:
            self._registry.stops_queued.add(key)

        def finished(_: object = None) -> None:
            with self._registry.lock:
                self._registry.stops_queued.discard(key)

        def stop() -> StopOutcome:
            if runs_containers is not None and not self._closing and runs_containers():
                return self.stop(
                    key, compose.COMPOSE_STOP_TIMEOUT, _on_wait, check_port=False
                )
            return self.stop(key, GRACE_SECONDS if grace is None else grace, _on_wait)

        try:
            future = self._stoppers.submit(stop)
        except Exception:
            finished()
            raise
        future.add_done_callback(finished)
        return future

    def owns_pid(self, project: Path, pid: int) -> bool:
        """Whether `pid` sits in the process group of our child for `project`.

        The GROUP, not the pid, and for `_group_members`' reason inverted: a
        launcher that double-forks leaves the actual server reparented to init,
        so the process holding the port is usually a grandchild. Comparing
        against the child's own pid would report every wrapper-script project as
        not ours. `start_new_session=True` guarantees the whole tree shares the
        child's pid as its group id, and it is the same group `stop()` signals,
        so the two cannot disagree about what counts as ours.

        `os.getpgid` rather than `_group_members`, which walks every process on
        the machine: this is asked once per project per poll and the question is
        about ONE pid.

        **`is_running()` is not belt-and-braces, it is the PID-reuse guard.** A
        dead child's pid is free to be reallocated as some unrelated process's group
        id, at which point a bare `getpgid` comparison would call a stranger
        ours. The handle captured at spawn carries the `create_time` that tells
        them apart -- ADR-0004: "for a *managed* server, identity is the
        recorded child PID **plus its `create_time`**, never the working
        directory".

        Deliberately NOT gated on `exited()`. That reports the LAUNCHER is gone,
        and LWSM-1165 keeps the registry entry while the group lives precisely
        because a `start.sh` that forks and exits leaves the server running --
        so gating here would report exactly that project as not ours.
        """
        managed = self._get(project)
        if managed is None:
            return False
        # The PID-reuse guard is `is_running()`, which checks `create_time` and
        # counts a ZOMBIE as running. That is the point: a wrapper launcher
        # that exited stays an unreaped zombie while the server it left lives,
        # and an unreaped pid cannot be reused, so the group is still ours
        # (review-code 2026-10-01). `_alive` here called that server a
        # stranger's. The dead launcher's OWN pid holds nothing, so it alone
        # still needs `_alive`.
        #
        # Not for an ADOPTED leader (`popen is None`, LWSM-1437): its new
        # parent reaps it the moment it exits, so `is_running()` turns False
        # while the server it left still runs in the group. There the guard is
        # the kernel's: a PID in use as a process-group id is not reissued
        # while any member lives (LWSM-1428 § 4.4). That guard ends with the
        # group, and `reap_exited` drops the entry only on its next tick, so
        # once the leader is gone the group is walked and vouched for
        # (`_vouched`, LWSM-1494) rather than judged by its id.
        if managed.popen is None and not self._leader_alive(managed):
            return any(proc.pid == pid for proc in self._group_members(managed))
        if managed.popen is not None:
            try:
                if not managed.handle.is_running():
                    return False
            except psutil.Error:
                return False
        if pid == managed.pid and not _alive(managed.handle):
            return False
        try:
            return os.getpgid(pid) == managed.pid
        except OSError:
            # ProcessLookupError for a holder that exited between the snapshot
            # and this call, which is the ordinary race and not ours by
            # definition. Widened to OSError because a hardened kernel can
            # refuse the query, and a refusal is not evidence of ownership.
            return False

    def _group_members(self, managed: ManagedProcess) -> list[psutil.Process]:
        """Every live process in the child's process group.

        The group, not the descendants: a launcher that double-forks leaves a
        server reparented to init, which `Process.children()` can no longer see
        while `start_new_session=True` guarantees it is still in this group.
        That is the wrapper-script case LWSM-1009's acceptance names.
        """
        pgid = managed.pid
        checked_at = _boot_clock()
        if pgid == os.getpgrp():
            # Unreachable while start_new_session=True holds, and checked anyway:
            # if it ever stopped holding, this function would signal the manager.
            raise SupervisorError(
                f"refusing to signal process group {pgid}, which is our own"
            )

        # Filtered on the pid before a `Process` is built: `process_iter`
        # constructs (and re-validates) one for every process on the machine,
        # and this runs on every upkeep tick for a wrapper-style launcher.
        members: list[psutil.Process] = []
        seen_leader = False
        #
        # The cheap answer is about a bare PID, so it is asked again once a
        # handle exists, and `is_running()` then confirms the PID still names
        # that handle's process. Asked only in the other order, a PID reused
        # between the two calls got a handle to a process outside the group,
        # which was then signalled (LWSM-1439).
        for pid in psutil.pids():
            try:
                if os.getpgid(pid) != pgid:
                    continue
                if pid == managed.pid:
                    seen_leader = True
                    members.append(managed.handle)
                    continue
                proc = psutil.Process(pid)
                if os.getpgid(pid) == pgid and proc.is_running():
                    members.append(proc)
            except (OSError, psutil.Error):
                continue
        if not seen_leader:
            members.append(managed.handle)
        alive = [proc for proc in members if _alive(proc)]
        if managed.popen is None and not self._vouched(managed, alive, checked_at):
            return []
        return alive

    def _leader_alive(self, managed: ManagedProcess) -> bool:
        """`_alive` on the leader, and for an adopted one, a fresh vouch: while
        it lives, its PID, which is the group id, cannot be reissued."""
        checked_at = _boot_clock()
        alive = _alive(managed.handle)
        if alive and managed.popen is None:
            managed.vouched_at = checked_at
        return alive

    def _vouched(
        self, managed: ManagedProcess, alive: list[psutil.Process], checked_at: float
    ) -> bool:
        """Whether an adopted group is still the one adopted (LWSM-1494).

        An adopted leader is not our child, so nothing holds its PID once the
        whole group has exited, and the kernel may then reissue that id to an
        unrelated group. The id alone cannot tell the two apart. A member that
        started before `vouched_at`, the last moment the group was seen
        occupied, can: it has lived through the whole gap, so the group never
        emptied and every process in it is ours. With none, the group is
        treated as ended. That can disown a server whose every older process
        exited within one tick, leaving only a newer one: the safe direction.

        A live leader vouches by itself, as in `_leader_alive`: its PID is the
        group id. And its start time cannot be compared: psutil caches it on
        this long-lived handle, while `_started_since_boot` takes away a fresh
        boot time, so a backward clock step made the leader read as newer and
        a one-process group was stopped by signalling nothing (LWSM-1513).
        """
        if any(proc is managed.handle for proc in alive):
            managed.vouched_at = checked_at
            return True
        vouched = managed.vouched_at
        if vouched is not None:
            for proc in alive:
                try:
                    started = _started_since_boot(proc)
                except (psutil.Error, OSError, RuntimeError):
                    # The boot time may be what cannot be read, as in `_record`.
                    continue
                if started <= vouched - START_TIME_RESOLUTION_SECONDS:
                    managed.vouched_at = checked_at
                    return True
        return False

    def _wait_for(
        self,
        procs: list[psutil.Process],
        timeout: float,
        _on_wait: Callable[[], None] | None,
    ) -> list[psutil.Process]:
        """`wait_until_gone` on this supervisor's clock, read at each call so
        a test's replacement reaches it."""
        return wait_until_gone(procs, timeout, self._clock, self._sleep, _on_wait)

    def _reap(self, managed: ManagedProcess) -> int | None:
        """Collect the child's exit status, last, and release its log and link file.

        An adopted server has no `Popen` and is reaped by its new parent, so
        there is no status to collect (LWSM-1428 § 4.4).
        """
        if managed.popen is None:
            openlink.discard(managed.project)
            _close_quietly(managed.log_fd)
            return None
        try:
            exit_code = managed.popen.wait(timeout=KILL_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            # Handed to a daemon thread rather than abandoned (LWSM-1274): the
            # entry is already popped, so nothing else will ever wait on this
            # child, and a process stuck past SIGKILL still exits eventually.
            # Without the thread it then stays a zombie for the session.
            log.warning(
                "%s did not exit after SIGKILL; reaping it when it does",
                display_text(managed.name),
            )
            threading.Thread(
                target=managed.popen.wait, name="lwsm-late-reap", daemon=True
            ).start()
            exit_code = None
        # No registry pop here: both callers took the entry first — `stop()`
        # before it signalled anything (LWSM-1138), `reap_exited` before it
        # reaped (LWSM-1165) — so this descriptor is one nothing else can still
        # reach and closing it cannot be done twice.
        # Its link is dead with it (LWSM-1587, ADR-0006 § The Open link file).
        openlink.discard(managed.project)
        _close_quietly(managed.log_fd)
        return exit_code

    def _port_after_stop(self, managed: ManagedProcess) -> tuple[bool, str | None]:
        """A bound port after a stop is a warning, never a second signal.

        ADR-0003: the `or` this replaces fired exactly when our child was
        already gone and something *else* held the port — the everyday
        `running (wrong port)` case — and then signalled a number the kernel was
        free to have reissued.
        """
        if managed.socket is not None:
            return self._socket_after_stop(managed.name, managed.socket)
        if managed.port is None:
            return False, None
        try:
            bound = self._probe.snapshot().is_bound(managed.port)
        except ProbeError as exc:
            return False, Message(
                QT_TRANSLATE_NOOP("Core", "could not check port %1 after stopping: %2"),
                managed.port,
                why(exc),
            )
        if not bound:
            return False, None
        # Says WHAT was observed, never whose the holder is. Nothing here asks
        # the kernel who owns the socket, and since LWSM-1204 the honest answer
        # may be a straggler of our own that the sweep reported a line earlier
        # (LWSM-1225). `design.md` asks for the port to be reported as held by
        # a process the user cannot inspect, rather than for an owner to be
        # invented.
        return True, Message(
            QT_TRANSLATE_NOOP(
                "Core",
                "%1 stopped, but port %2 is still bound; "
                "nothing was signalled for whatever holds it",
            ),
            display_text(managed.name),
            managed.port,
        )

    def _socket_after_stop(self, name: str, socket: str) -> tuple[bool, str | None]:
        """`_port_after_stop` for a server started on a unix socket."""
        shown = display_text(socket)
        try:
            snapshot = self._probe.snapshot((socket,))
        except ProbeError as exc:
            return False, Message(
                QT_TRANSLATE_NOOP("Core", "could not check %1 after stopping: %2"),
                shown,
                why(exc),
            )
        if snapshot.socket_unread(socket):
            return False, Message(
                QT_TRANSLATE_NOOP("Core", "could not check %1 after stopping"), shown
            )
        if not snapshot.socket_bound(socket):
            return False, None
        return True, Message(
            QT_TRANSLATE_NOOP("Core", "%1 stopped, but %2 is still in use"),
            display_text(name),
            shown,
        )

    def reap_exited(self) -> dict[Path, int | None]:
        """Drop every entry whose process group is entirely gone (LWSM-1165).

        Only `start()` inserted and only `stop()` popped, so a launcher that
        died by itself — a missing dependency, a bad `scripts.dev`, an ordinary
        crash — kept its slot for the life of the session. The port was free,
        so the UI showed STOPPED and disabled Stop and Restart, while every
        Start raised `AlreadyRunning`: no route back. Its log descriptor was
        never closed either. LWSM-1134 fixed the overlay symptom and left this.

        **The launcher being gone is not enough, and that is the whole shape of
        this method.** A `start.sh` that spawns a server and exits leaves the
        server alive in the same process group — the double-forking wrapper
        `_group_members` exists for. `stop()` signals the group *through this
        entry*, so dropping it there would orphan a running server behind a
        greyed-out Stop button, which is worse than the defect. The cheap
        `_alive` check only selects a candidate; the group decides.

        Cheap first for a real reason: `_group_members` walks every process on
        the machine, and this runs once a poll. On an ordinary tick the launcher
        is alive and nothing past the first check happens.

        Popping under the lock and by IDENTITY, for `stop()`'s reason: whoever
        pops owns the sequence, so a project a concurrent `stop()` already took
        is left entirely alone rather than reaped twice (LWSM-1138).
        """
        collected: dict[Path, int | None] = {}
        for project, managed in self._entries().items():
            if self._leader_alive(managed):
                continue
            if self._group_members(managed):
                continue
            with self._registry.lock:
                if self._registry.processes.get(project) is not managed:
                    continue
                # The record goes while the slot is still held: a `start()` for
                # this project cannot register, so cannot have its fresh record
                # deleted from under it (review-code 2026-11-15, 05.2).
                self.started.remove(project)
                del self._registry.processes[project]
                # Held as `stop()` holds it: the reap removes the project's link
                # directory, and a start let in before that would lose its own.
                self._registry.stopping.add(project)
            try:
                collected[project] = self._reap(managed)
            finally:
                with self._registry.lock:
                    self._registry.stopping.discard(project)
            log.info(
                "%s exited on its own (exit %s); releasing its slot",
                display_text(managed.name),
                collected[project],
            )
        return collected

    # -- lifetime --------------------------------------------------------

    def _key(self, project: Path) -> Path:
        """The folder a child for `project` is held under: `project` itself where it
        is one, since a link there may lead elsewhere by now, else what it resolves
        to. Resolved outside every lock and within a time limit: the window asks for
        each row it draws, and a dead network mount may never answer. Where it does
        not, nothing is held under the path as given."""
        given = Path(project)
        with self._registry.lock:
            if given in self._registry.processes or given in self._registry.stopping:
                return given
        folder = boundedpath.resolve(given)
        return given if folder is None else Path(folder)

    def _get(self, project: Path) -> ManagedProcess | None:
        key = self._key(project)
        with self._registry.lock:
            return self._registry.processes.get(key)

    def running(self) -> frozenset[Path]:
        """The projects this manager holds a child for.

        Paths only. The entries hold a live log descriptor and a `Popen`, and a
        caller closing the one or waiting on the other would break the stop
        sequence's ownership of both (known-issue-056, LWSM-1321).
        """
        with self._registry.lock:
            return frozenset(self._registry.processes)

    def _entries(self) -> dict[Path, ManagedProcess]:
        with self._registry.lock:
            return dict(self._registry.processes)

    def is_stopping(self, project: Path) -> bool:
        """Whether a stop is in flight for this project (LWSM-1191).

        `stop()` holds the key from before it signals anything until the
        sequence returns, which is the window in which `start()` refuses. The
        UI needs the same fact to stop OFFERING a Start it knows will be
        refused, and asking here is what keeps the two answers one answer —
        the alternative was inferring it from the derived status, which cannot
        see a reservation at all.

        Neither `running()` nor `exited()` answers it: the entry is popped
        before the sequence begins, so a stopping project is in neither map.

        `project` is the folder as `running()` named it. The window asks for every
        row it draws, so a link is not followed here: a dead mount may never answer.
        """
        with self._registry.lock:
            return Path(project) in self._registry.stopping

    def exited(self, project: Path) -> bool:
        """Whether a child we spawned is gone — asked WITHOUT reaping it.

        `Popen.poll()` would answer this in one line and must not be used: it
        reaps, which frees the PID that `start_new_session=True` made the
        process-group id, and ADR-0003 forbids reaping until the stop sequence
        ends for exactly that reason. `_alive` is the non-reaping form already
        used by the stop sequence — a zombie counts as exited here while
        remaining unreaped, which is the state that keeps the PID reserved.

        False for a project this manager never started: there is nothing of
        ours to have exited, and `running()` is the question about that.

        `running()` cannot answer this, and that is still true: an entry is
        removed by whoever pops it — `stop()`, or `reap_exited` on the next poll
        — so between a child exiting and the tick that notices, it is still in
        the map. This is the question that closes that window, and it is what
        let a failed start sit at `starting` for the life of the session
        (LWSM-1134). The docstring said the removal happened in `_reap` until
        LWSM-1165; the pop has been in `stop()` since LWSM-1138.
        """
        managed = self._get(project)
        if managed is None:
            return False
        return not _alive(managed.handle)

    def group_alive(self, project: Path) -> bool:
        """Whether anything of our child's process group still runs (LWSM-1389).

        ADR-0004's "own child" is the group: a `start.sh` that forks its
        server and exits has `exited()`, while the server it left is still
        binding. The launcher is asked first because the group walk visits
        every process on the machine, and that cost is paid only once the
        launcher is gone.
        """
        managed = self._get(project)
        if managed is None:
            return False
        return self._leader_alive(managed) or bool(self._group_members(managed))

    def freeze_started_record(
        self, restarting: Iterable[tuple[Path, str, int | None]] = ()
    ) -> None:
        """Stop writing `started.json`, before a quit lets a relaunch in.

        `main` calls it before releasing the single-instance socket, and
        `close` waits for the queued stops after (LWSM-1447): see
        `StartedStore.freeze`. The queued stops' entries are forgotten first
        (LWSM-1508). If one of those stops then fails, its server reads
        `running (foreign)` next launch: the safe direction.

        `restarting` names each project, with its display name and port, whose
        Restart the quit cut off before its start half (LWSM-1642). Its entry
        names no process: a relaunch must not adopt the server this copy is still
        stopping, only offer to start the project. No process has a
        `create_time` of 0, so `adopt` always refuses it into `not_adopted`.
        """
        with self._registry.lock:
            queued = set(self._registry.stops_queued)
        self.started.freeze(
            forget=queued,
            offer=[
                StartedEntry(project, name, os.getpid(), 0.0, port)
                for project, name, port in restarting
            ],
        )

    def close(self) -> None:
        """Release our descriptors and threads, and **leave the servers running**.

        ADR-0003: children outlive the manager by design, and ADR-0004 lets a
        later session re-adopt them by probing. Stopping them here would make
        Quit a destructive action nobody asked for.

        Custom commands are the exception, and are stopped first: a command
        is a task asked for now, not a service (LWSM-1029 § 4.6). A Compose
        `up` is not: it is a server on its way, and is let go of (LWSM-1628).
        """
        with self._actions_lock:
            self._closing = True
            runs = list(self._actions.values())
            ups = list(self._ups.values())
            for up in ups:
                up.leave = True
                up.wake.set()
        for up in ups:
            if up.watcher is not None:
                up.watcher.join(timeout=KILL_TIMEOUT_SECONDS)
        for run in runs:
            run.cancel.set()
        for run in runs:
            if run.watcher is not None:
                # A watcher's last steps: the group's stop, then the leader's
                # reap, each at most KILL_TIMEOUT_SECONDS, with one more as
                # margin; a run already past its limit may hold GRACE_SECONDS.
                run.watcher.join(
                    timeout=max(GRACE_SECONDS, KILL_TIMEOUT_SECONDS)
                    + 2 * KILL_TIMEOUT_SECONDS
                    + 1
                )
        self._stoppers.shutdown(wait=True)
        with self._registry.lock:
            managed_list = list(self._registry.processes.values())
            self._registry.processes.clear()
        for managed in managed_list:
            # Reap the ones that have already exited so the status is collected
            # rather than left to the interpreter's exit-time warning; a still
            # running one is deliberately left alone.
            if managed.popen is not None:
                managed.popen.poll()
            _close_quietly(managed.log_fd)


def _still_running(left: list[int]) -> str:
    """What a marker adds where a stop left processes of `left` running."""
    if not left:
        return ""
    return f"; still running: pid {', '.join(str(pid) for pid in left)}"


def _write_marker(fd: int, label: str, what: str) -> None:
    """One line of the app's own in a project's log, around a custom command."""
    with contextlib.suppress(OSError):
        os.write(fd, f"--- {label}: {what} ---\n".encode("utf-8", "replace"))


def _close_quietly(fd: int) -> None:
    try:
        os.close(fd)
    except OSError as exc:
        # A double close is this module's recurring descriptor hazard
        # (LWSM-1138/1169); say so rather than swallow it.
        log.debug(
            "closing descriptor %d failed: %s",
            fd,
            errno.errorcode.get(exc.errno or 0, exc),
        )
