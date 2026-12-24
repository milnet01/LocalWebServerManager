"""LWSM-1301 — stopping a server this manager did not start.

ADR-0004 § Consequences is the contract: enumerate the holder's descendants,
name the set, re-enumerate after the user confirms, and signal exactly that set
through `psutil.Process` handles. The fakes below stand in for psutil so every
refusal can be forced; one test runs a real process tree end to end.
"""

from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from pathlib import Path

import psutil
import pytest

from core_translator import core_translated
from lwsm import boundedpath, foreign
from lwsm.foreign import (
    Member,
    Tree,
    TreeRefused,
    enumerate_tree,
    looks_like,
    stop_tree,
)
from lwsm.message import shown, why


class FakeProcess:
    """A `psutil.Process`-shaped double whose every answer can be forced."""

    def __init__(
        self,
        pid: int,
        started: float = 100.0,
        *,
        children: list[FakeProcess] | None = None,
        exe: str = "/usr/bin/node",
        cmdline: tuple[str, ...] = ("node", "serve.mjs"),
        raise_on: dict[str, Exception] | None = None,
        dies_on: str = "terminate",
        cwd: str = "/home/user",
    ) -> None:
        self.pid = pid
        self._started = started
        self._children = children or []
        self._exe = exe
        self._cmdline = list(cmdline)
        self._raise_on = raise_on or {}
        self._dies_on = dies_on
        self._cwd = cwd
        self.running = True
        self.signals: list[str] = []

    def _check(self, name: str) -> None:
        if name in self._raise_on:
            raise self._raise_on[name]

    def children(self, recursive: bool = False) -> list[FakeProcess]:
        self._check("children")
        found: list[FakeProcess] = []
        for child in self._children:
            found.append(child)
            if recursive:
                found.extend(child.children(recursive=True))
        return found

    def create_time(self) -> float:
        self._check("create_time")
        return self._started

    def exe(self) -> str:
        self._check("exe")
        return self._exe

    def cmdline(self) -> list[str]:
        self._check("cmdline")
        return self._cmdline

    def cwd(self) -> str:
        self._check("cwd")
        return self._cwd

    def terminate(self) -> None:
        self._check("terminate")
        self.signals.append("TERM")
        if self._dies_on == "terminate":
            self.running = False

    def kill(self) -> None:
        self._check("kill")
        self.signals.append("KILL")
        if self._dies_on in ("terminate", "kill"):
            self.running = False

    def is_running(self) -> bool:
        return self.running

    def status(self) -> str:
        return psutil.STATUS_SLEEPING


def lookup(*procs: FakeProcess):
    table = {proc.pid: proc for proc in procs}

    def make(pid: int) -> FakeProcess:
        if pid not in table:
            raise psutil.NoSuchProcess(pid)
        return table[pid]

    return make


class Clock:
    """Advances only when slept on, so a grace period costs no real time."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


# --- enumerating the set ------------------------------------------------------


def test_pid_1_is_never_offered_for_a_stop() -> None:
    """LWSM-1610 (review row 06.2). The only refusal was this manager's own
    lineage, unlike `service.SESSION_UNIT`'s for units."""
    with pytest.raises(TreeRefused, match="system"):
        enumerate_tree(1, process=lookup(FakeProcess(1)))


def test_the_users_service_manager_is_never_offered_for_a_stop() -> None:
    """LWSM-1610 (review row 06.2). A port a user `.socket` holds belongs to
    `systemd --user`, whose cgroup leaf is `init.scope`: `unit_for_pid`
    names no unit, so it came down this path, and the set offered was the
    user's whole service tree."""
    manager = "0::/user.slice/user-1000.slice/user@1000.service/init.scope\n"
    app = "0::/user.slice/user-1000.slice/user@1000.service/app.slice/x.scope\n"
    holder = FakeProcess(10, children=[FakeProcess(20)])

    with pytest.raises(TreeRefused, match="system"):
        enumerate_tree(10, process=lookup(holder), read_cgroup=lambda pid: manager)
    tree = enumerate_tree(10, process=lookup(holder), read_cgroup=lambda pid: app)
    assert [member.pid for member in tree.members] == [10, 20]


def test_the_set_is_the_holder_then_every_descendant() -> None:
    grandchild = FakeProcess(30)
    child = FakeProcess(20, children=[grandchild])
    holder = FakeProcess(10, children=[child])

    tree = enumerate_tree(10, process=lookup(holder))

    assert [member.pid for member in tree.members] == [10, 20, 30]
    assert tree.members[0] == Member(
        pid=10, started=100.0, exe="/usr/bin/node", cmdline="node serve.mjs"
    )


def test_identity_is_pid_and_start_time_so_a_reused_pid_differs() -> None:
    """The re-enumeration after the dialog compares identities. A PID reused by
    a later process has a different start time and must not compare equal."""
    before = enumerate_tree(10, process=lookup(FakeProcess(10, started=100.0)))
    after = enumerate_tree(10, process=lookup(FakeProcess(10, started=200.0)))

    assert before.identity() != after.identity()
    assert (
        before.identity()
        == enumerate_tree(10, process=lookup(FakeProcess(10, started=100.0))).identity()
    )


def test_a_holder_that_has_gone_is_refused_with_a_reason() -> None:
    with pytest.raises(TreeRefused, match="already stopped"):
        enumerate_tree(10, process=lookup())


def test_a_tree_that_cannot_be_listed_is_refused() -> None:
    holder = FakeProcess(10, raise_on={"children": psutil.AccessDenied(10)})

    with pytest.raises(TreeRefused, match="cannot be inspected"):
        enumerate_tree(10, process=lookup(holder))


@pytest.mark.parametrize("where", ["children", "create_time"])
def test_a_plain_os_error_from_the_walk_is_refused_not_raised(where) -> None:
    """LWSM-1455. psutil's process walk reads `/proc/*/stat` and, under
    `hidepid`, lets a plain `PermissionError` through rather than an
    `AccessDenied`. The window catches `TreeRefused` alone, so the click
    did nothing and said nothing.

    Dies on catching `psutil.Error` alone."""
    child = FakeProcess(20)
    holder = FakeProcess(10, children=[child])
    target = holder if where == "children" else child
    target._raise_on[where] = PermissionError(13, "Permission denied")

    with pytest.raises(TreeRefused, match="cannot be inspected"):
        enumerate_tree(10, process=lookup(holder))


def test_a_plain_os_error_reading_our_lineage_is_refused(monkeypatch) -> None:
    """LWSM-1455, `_own_lineage`'s half."""

    class Hidden:
        def parents(self) -> list[psutil.Process]:
            raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(foreign.psutil, "Process", Hidden)

    with pytest.raises(TreeRefused, match="this manager's own processes"):
        foreign._own_lineage()


def test_a_member_whose_start_time_is_hidden_refuses_the_whole_set() -> None:
    """Without a start time the member cannot be told from a later process
    reusing its PID, so a partial set is not offered."""
    child = FakeProcess(20, raise_on={"create_time": psutil.AccessDenied(20)})
    holder = FakeProcess(10, children=[child])

    with pytest.raises(TreeRefused, match="process 20 cannot be inspected"):
        enumerate_tree(10, process=lookup(holder))


def test_a_member_that_exits_while_listed_is_left_out() -> None:
    child = FakeProcess(20, raise_on={"create_time": psutil.NoSuchProcess(20)})
    holder = FakeProcess(10, children=[child])

    tree = enumerate_tree(10, process=lookup(holder))

    assert [member.pid for member in tree.members] == [10]


def test_hidden_display_fields_are_shown_as_missing_not_refused() -> None:
    holder = FakeProcess(
        10,
        raise_on={
            "exe": psutil.AccessDenied(10),
            "cmdline": psutil.AccessDenied(10),
        },
    )

    member = enumerate_tree(10, process=lookup(holder)).members[0]

    assert (member.exe, member.cmdline) == (None, "")


def test_a_set_containing_this_manager_is_refused(monkeypatch) -> None:
    """The app launched from the terminal that holds the port would otherwise
    offer to stop itself, or the shell it runs under."""
    monkeypatch.setattr(foreign, "_own_lineage", lambda: frozenset({20}))
    holder = FakeProcess(10, children=[FakeProcess(20)])

    with pytest.raises(TreeRefused, match="this manager"):
        enumerate_tree(10, process=lookup(holder))


def test_own_lineage_holds_this_process_and_its_parent() -> None:
    lineage = foreign._own_lineage()

    assert os.getpid() in lineage
    assert os.getppid() in lineage


def test_an_unreadable_lineage_refuses_the_set(monkeypatch) -> None:
    """L01-L2: when our own parents cannot be read, the guard against stopping
    this manager's own shell cannot be built, so nothing is offered. Shrinking
    the guard to our own PID would fail open."""

    class Hidden:
        def parents(self) -> list[psutil.Process]:
            raise psutil.AccessDenied(os.getpid())

    monkeypatch.setattr(foreign.psutil, "Process", Hidden)

    with pytest.raises(TreeRefused, match="this manager's own processes"):
        foreign._own_lineage()
    with pytest.raises(TreeRefused, match="this manager's own processes"):
        enumerate_tree(10, process=lookup(FakeProcess(10)))


# --- stopping exactly that set ------------------------------------------------


def _tree(*procs: FakeProcess) -> Tree:
    return Tree(
        members=tuple(Member(pid=p.pid, started=p._started) for p in procs),
        handles=tuple(procs),  # type: ignore[arg-type]
    )


def test_every_member_is_sent_sigterm_and_a_clean_stop_is_ok() -> None:
    procs = (FakeProcess(10), FakeProcess(20))
    clock = Clock()

    outcome = stop_tree(_tree(*procs), clock=clock, sleep=clock.sleep)

    assert outcome.terminated == (10, 20)
    assert outcome.killed == ()
    assert outcome.ok
    assert [p.signals for p in procs] == [["TERM"], ["TERM"]]


def test_a_member_that_ignores_sigterm_is_killed_after_the_grace() -> None:
    stubborn = FakeProcess(20, dies_on="kill")
    clock = Clock()

    outcome = stop_tree(
        _tree(FakeProcess(10), stubborn), grace=1.0, clock=clock, sleep=clock.sleep
    )

    assert outcome.killed == (20,)
    assert stubborn.signals == ["TERM", "KILL"]
    assert clock.now >= 1.0, "the grace period was waited out"
    assert outcome.ok


def test_a_reused_pid_is_skipped_not_killed() -> None:
    """psutil raises NoSuchProcess when the PID now names another process."""
    reused = FakeProcess(20, raise_on={"terminate": psutil.NoSuchProcess(20)})
    reused.running = False
    clock = Clock()

    outcome = stop_tree(_tree(FakeProcess(10), reused), clock=clock, sleep=clock.sleep)

    assert outcome.terminated == (10,)
    assert reused.signals == []
    assert outcome.ok


def test_a_member_the_kernel_will_not_let_us_signal_is_reported() -> None:
    other_user = FakeProcess(
        20,
        raise_on={
            "terminate": psutil.AccessDenied(20),
            "kill": psutil.AccessDenied(20),
        },
        dies_on="never",
    )
    clock = Clock()

    outcome = stop_tree(
        _tree(FakeProcess(10), other_user), grace=0.5, clock=clock, sleep=clock.sleep
    )

    assert outcome.refused == (20,)
    assert outcome.left == (20,)
    assert not outcome.ok


def test_a_member_surviving_sigkill_is_reported_as_left() -> None:
    unkillable = FakeProcess(20, dies_on="never")
    clock = Clock()

    outcome = stop_tree(_tree(unkillable), grace=0.5, clock=clock, sleep=clock.sleep)

    assert outcome.left == (20,)
    assert not outcome.ok


def test_a_member_that_exits_just_before_sigkill_is_not_left() -> None:
    """L01-L1: it outlived the grace, then exited before SIGKILL reached it, so
    `kill()` raised NoSuchProcess and nothing was killed. It is gone, and the
    stop succeeded; `left` is read afresh, not carried from the grace's end."""

    class ExitsAtKill(FakeProcess):
        def kill(self) -> None:
            self.running = False
            raise psutil.NoSuchProcess(self.pid)

    late = ExitsAtKill(20, dies_on="never")
    clock = Clock()

    outcome = stop_tree(_tree(late), grace=0.5, clock=clock, sleep=clock.sleep)

    assert outcome.killed == ()
    assert outcome.left == ()
    assert outcome.ok


# --- a real tree ----------------------------------------------------------------


def _wait_for(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_a_real_tree_is_stopped_and_a_bystander_is_not(tmp_path: Path) -> None:
    """End to end against the kernel: a shell holding two sleeps is the server,
    and a separate sleep in the same directory is the bystander that shares
    nothing with it but a cwd. Run from `tmp_path`, so the suite's orphan check
    (`conftest._no_orphans_outlive_the_run`) catches anything that leaks."""
    server = subprocess.Popen(
        ["/bin/sh", "-c", "sleep 30 & sleep 30 & wait"],
        cwd=tmp_path,
        start_new_session=True,
    )
    bystander = subprocess.Popen(
        ["/bin/sleep", "30"], cwd=tmp_path, start_new_session=True
    )
    try:
        handle = psutil.Process(server.pid)
        assert _wait_for(lambda: len(handle.children()) == 2), "children never started"

        tree = enumerate_tree(server.pid)
        assert len(tree.members) == 3

        outcome = stop_tree(tree, grace=2.0)

        assert outcome.ok, outcome
        assert server.wait(timeout=5) is not None
        assert all(not psutil.pid_exists(m.pid) or _gone(m.pid) for m in tree.members)
        assert bystander.poll() is None, "a process outside the set was signalled"
    finally:
        for proc in (server, bystander):
            if proc.poll() is None:
                # The group, which `start_new_session` made the shell's own: its
                # sleeps outlive a kill of the shell alone.
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=5)


def _gone(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


# --- "looks like this project" (ADR-0004's display heuristic, LWSM-1011) -------

PROJECT = Path("/srv/site")


@pytest.mark.parametrize(
    ("case", "proc", "expected"),
    [
        ("exe inside", FakeProcess(1, exe="/srv/site/bin/server"), True),
        ("cwd inside", FakeProcess(1, cwd="/srv/site/web"), True),
        (
            "script on the command line",
            FakeProcess(
                1, exe="/usr/bin/python3", cmdline=("python3", "/srv/site/tray.py")
            ),
            True,
        ),
        ("unrelated", FakeProcess(1, exe="/usr/bin/nginx", cwd="/"), False),
        ("sibling sharing a prefix", FakeProcess(1, cwd="/srv/site-old"), False),
        (
            "relative argument",
            FakeProcess(1, exe="/usr/bin/node", cmdline=("node", "serve.mjs")),
            False,
        ),
        (
            "nothing readable",
            FakeProcess(
                1,
                raise_on={
                    "exe": psutil.AccessDenied(1),
                    "cwd": psutil.AccessDenied(1),
                    "cmdline": psutil.AccessDenied(1),
                },
            ),
            False,
        ),
    ],
    ids=lambda value: value if isinstance(value, str) else None,
)
def test_looks_like_reads_exe_cwd_and_absolute_arguments(case, proc, expected) -> None:
    assert looks_like(1, PROJECT, process=lookup(proc)) is expected, case


def test_looks_like_a_vanished_holder_is_false() -> None:
    assert looks_like(1, PROJECT, process=lookup()) is False


def test_looks_like_follows_a_symlink_on_either_side(tmp_path) -> None:
    """LWSM-1528. The kernel reports a holder's exe and cwd as real paths, and a
    command-line argument as typed. A project registered through a symlink was
    therefore never matched, and the row read "blocked" instead of "running
    (foreign)". `scanner.bound_inside` resolves both sides; so must this.

    Dies on comparing the spellings alone, on either side.
    """
    real = tmp_path / "real" / "site"
    real.mkdir(parents=True)
    (real / "tray.py").write_text("", encoding="utf-8")
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "real")
    through_link = link / "site"

    by_cwd = FakeProcess(1, cwd=str(real))
    assert looks_like(1, through_link, process=lookup(by_cwd)) is True

    by_argument = FakeProcess(
        1, exe="/usr/bin/python3", cmdline=("python3", str(through_link / "tray.py"))
    )
    assert looks_like(1, real, process=lookup(by_argument)) is True

    elsewhere = FakeProcess(1, cwd=str(tmp_path))
    assert looks_like(1, through_link, process=lookup(elsewhere)) is False


def test_looks_like_gives_up_on_an_argument_on_a_dead_mount(monkeypatch) -> None:
    """LWSM-1589 (review row 06.4). Every absolute argument of a port holder was
    resolved on the poll worker, so a holder naming a path on a hard-mounted
    share whose server is down held the poll for as long as the server stayed
    down, and no row changed state.

    Dies on resolving the argument inline."""
    release = threading.Event()
    real = os.path.realpath

    def blocking(path, *args, **kwargs):
        if os.fspath(path).startswith("/mnt/dead"):
            release.wait(timeout=10)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os.path, "realpath", blocking)
    monkeypatch.setattr(boundedpath, "RESOLVE_SECONDS", 0.1)
    holder = FakeProcess(
        1, exe="/usr/bin/python3", cmdline=("python3", "/mnt/dead/serve.py")
    )
    started = time.monotonic()
    try:
        assert looks_like(1, PROJECT, process=lookup(holder)) is False
        assert time.monotonic() - started < 2
    finally:
        release.set()


def test_a_holder_with_many_dead_arguments_does_not_hold_the_poll(dead_mount) -> None:
    """Each was asked in turn with a time limit of its own, so a command line of
    them held the poll for minutes and used up the questions of every project.

    Dies on asking one after the other, on asking about them all, and on cutting
    off the project's own file."""
    dead = [f"{dead_mount.path}/{n}" for n in range(boundedpath.MAX_STUCK + 1)]
    holder = FakeProcess(
        1, exe="/usr/bin/python3", cmdline=("python3", *dead, str(PROJECT / "a.py"))
    )
    started = time.monotonic()
    assert looks_like(1, PROJECT, process=lookup(holder)) is True

    holder = FakeProcess(1, exe="/usr/bin/python3", cmdline=("python3", *dead))
    for _poll in range(4):
        assert looks_like(1, PROJECT, process=lookup(holder)) is False
    assert time.monotonic() - started < 12 * boundedpath.RESOLVE_SECONDS
    assert len(boundedpath._stuck) < boundedpath.MAX_STUCK / 2
    assert dead_mount.held == []


def test_holder_identity_hides_a_vanished_process_but_not_a_bug(monkeypatch) -> None:
    """LWSM-1528. A process that is gone or unreadable gives `None` for its
    start time; a `TypeError` is a defect and must not become the same blank.

    Dies on `except Exception`."""

    def gone(pid):
        raise psutil.NoSuchProcess(pid)

    def broken(pid):
        raise TypeError("a bug")

    monkeypatch.setattr(foreign.psutil, "Process", gone)
    assert foreign.holder_identity(7) == (7, None)
    monkeypatch.setattr(foreign.psutil, "Process", broken)
    with pytest.raises(TypeError):
        foreign.holder_identity(7)


def test_a_bare_oserror_on_a_disclosed_field_hides_it_not_the_tree() -> None:
    """The contract is `TreeRefused`, never a raw `OSError`: `service.describe_holder`
    treats `(psutil.Error, OSError)` alike, and `_ask` must too.

    Dies on catching only `psutil.Error` in `_ask`.
    """
    holder = FakeProcess(
        10, raise_on={"exe": OSError("gone"), "cmdline": OSError("gone")}
    )

    tree = enumerate_tree(10, process=lookup(holder))

    assert tree.members[0].exe is None
    assert tree.members[0].cmdline == ""
    assert looks_like(10, PROJECT, process=lookup(holder)) is False


def test_the_signals_sent_to_a_stranger_are_in_the_log(caplog) -> None:
    """design.md § Observability: the app's log holds every signal. The ones sent to
    processes this app did not start were the ones missing (LWSM-1635)."""
    tree = _tree(FakeProcess(10), FakeProcess(20, dies_on="kill"))
    clock = Clock()
    with caplog.at_level("INFO", logger="lwsm.foreign"):
        stop_tree(tree, grace=1.0, clock=clock, sleep=clock.sleep)
    assert [one.getMessage() for one in caplog.records] == [
        "asked processes to end: [10, 20], refused by []",
        "stopped processes: killed [20], still running []",
    ]

    caplog.clear()
    stop_tree(
        _tree(FakeProcess(30, dies_on="never")),
        grace=0.5,
        clock=clock,
        sleep=clock.sleep,
    )
    assert caplog.records[-1].levelname == "WARNING"
    assert caplog.records[-1].getMessage().endswith("still running [30]")


@pytest.mark.gui
@pytest.mark.parametrize(
    ("pid", "holder", "said"),
    [
        (10, None, "the server has already stopped"),
        (
            10,
            FakeProcess(10, raise_on={"children": PermissionError(13, "denied")}),
            "its processes cannot be inspected ([Errno 13] denied)",
        ),
        (
            10,
            FakeProcess(10, raise_on={"create_time": PermissionError(13, "denied")}),
            "process 10 cannot be inspected ([Errno 13] denied)",
        ),
        (
            1,
            FakeProcess(1),
            "process 1 is part of the system or of your login session, "
            "which this manager never stops",
        ),
        (os.getpid(), FakeProcess(os.getpid()), "the set includes this manager itself"),
    ],
    # Fixed: an id made from our own PID differs between pytest's workers.
    ids=["gone", "unlisted", "unread", "system", "own"],
)
def test_a_refused_tree_is_told_in_the_users_language(qapp, pid, holder, said) -> None:
    """LWSM-1478."""
    with pytest.raises(TreeRefused) as refused:
        enumerate_tree(
            pid,
            process=lookup(*([] if holder is None else [holder])),
            read_cgroup=lambda _pid: "",
        )

    assert str(refused.value) == said
    with core_translated():
        assert shown(why(refused.value)) == f"<{said}>"
