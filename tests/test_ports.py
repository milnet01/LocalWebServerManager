"""LWSM-1005 INV-9, INV-3b — the probe reports what is actually listening.

Ports come from binding 0 and asking the socket, never a literal
(`docs/standards/testing-overrides.md § T3`), and every socket is closed in teardown
(`§ T5`).
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import psutil
import pytest

from core_translator import core_translated
from lwsm import foreign, sockdiag
from lwsm import ports as ports_module
from lwsm.message import shown, why
from lwsm.ports import PortProbe, PortSnapshot, ProbeError, free_port


@pytest.fixture
def listening_socket() -> Iterator[tuple[socket.socket, int]]:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    try:
        yield sock, sock.getsockname()[1]
    finally:
        sock.close()


@pytest.mark.integration
def test_snapshot_follows_a_real_socket(
    listening_socket: tuple[socket.socket, int],
) -> None:
    sock, port = listening_socket
    probe = PortProbe()

    assert probe.snapshot().is_bound(port), "a listening socket must be seen"

    sock.close()
    assert not probe.snapshot().is_bound(port), "a closed socket must not be seen"


@pytest.mark.integration
def test_a_connected_socket_is_not_listening(
    listening_socket: tuple[socket.socket, int],
) -> None:
    """The status filter is what stops an outbound connection's ephemeral port
    reading as a running server."""
    server, port = listening_socket
    client = socket.create_connection(("127.0.0.1", port))
    accepted, _ = server.accept()
    try:
        ephemeral = client.getsockname()[1]
        assert not PortProbe().snapshot().is_bound(ephemeral)
    finally:
        accepted.close()
        client.close()


def test_one_net_connections_call_per_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def counted(**kwargs: object) -> list:
        calls.append(kwargs)
        return []

    monkeypatch.setattr(psutil, "net_connections", counted)
    PortProbe().snapshot()

    assert len(calls) == 1, "one read per snapshot, never one per address family"


class FakeConn:
    """One row of what `psutil.net_connections` returns."""

    def __init__(self, status, laddr, pid=None) -> None:
        self.fd = -1
        self.status = status
        self.laddr = laddr
        self.pid = pid


# The IPv4 wildcard, named once. Ruff's S104 fires on the literal, which is
# right where something BINDS to it and wrong here: these fixtures describe
# what psutil REPORTED, and nothing in this file opens a socket.
WILDCARD_V4 = "0.0.0.0"  # noqa: S104


class FakeAddr:
    def __init__(self, port: int, ip: str = "127.0.0.1") -> None:
        self.port = port
        self.ip = ip


def test_only_listening_sockets_with_an_address_are_counted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both of `snapshot()`'s filters were untested (LWSM-1111).

    Dropping `and conn.laddr` passed the **entire** suite; dropping the
    `CONN_LISTEN` filter passed everything except one `integration` test — so
    under `--fast`, which is what runs before most pushes, neither was covered
    at all. One fake connection list closes both, with no socket bound.
    """
    monkeypatch.setattr(
        psutil,
        "net_connections",
        lambda **_: [
            FakeConn(psutil.CONN_LISTEN, FakeAddr(5005)),
            # Established, not listening: a browser talking to someone else's
            # server must not make that port read as one of ours.
            FakeConn(psutil.CONN_ESTABLISHED, FakeAddr(6006)),
            # Listening but with no local address — the field is typed as
            # possibly empty, and `.port` on it would take the poll down.
            FakeConn(psutil.CONN_LISTEN, None),
        ],
    )

    snapshot = PortProbe().snapshot()

    assert snapshot.listening == frozenset({5005})


def test_malformed_psutil_output_is_still_a_probe_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """§ 4.2 promises ONE exception type out of this method.

    The comprehension sat outside the `try`, so a row whose `laddr` is not an
    address raised a bare `AttributeError` from `snapshot()` rather than a
    `ProbeError` (LWSM-1111). `_SnapshotTask.run()`'s catch-all mitigated it;
    the contract is still the contract.
    """
    monkeypatch.setattr(
        psutil,
        "net_connections",
        lambda **_: [FakeConn(psutil.CONN_LISTEN, "not-an-address")],
    )

    with pytest.raises(ProbeError):
        PortProbe().snapshot()


def test_psutil_error_becomes_a_probe_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def denied(**_: object) -> list:
        # AccessDenied subclasses psutil.Error, so it needs no separate clause.
        raise psutil.AccessDenied()

    monkeypatch.setattr(psutil, "net_connections", denied)
    with pytest.raises(ProbeError):
        PortProbe().snapshot()


# LWSM-1069: psutil.Error is NOT the whole surface. psutil's own
# _pslinux.process_inet parses /proc/net/tcp unguarded, so a malformed line
# raises a bare RuntimeError; hidepid, an LSM or a /proc-less container raise
# OSError. Neither subclasses psutil.Error, so both used to escape snapshot()
# as themselves and reach a poll loop that catches only ProbeError.
@pytest.mark.parametrize(
    "raised",
    [
        RuntimeError("malformed /proc/net/tcp line"),
        OSError("/proc is not mounted"),
        ValueError("invalid literal for int()"),
    ],
    ids=["runtime", "os", "value"],
)
def test_any_read_failure_becomes_a_probe_error(
    monkeypatch: pytest.MonkeyPatch, raised: Exception
) -> None:
    assert not isinstance(raised, psutil.Error), "the point is that it is not one"

    def exploding(**_: object) -> list:
        raise raised

    monkeypatch.setattr(psutil, "net_connections", exploding)
    with pytest.raises(ProbeError) as caught:
        PortProbe().snapshot()

    # The original survives as the cause, so the app log can name what really
    # went wrong rather than only that the read failed.
    assert caught.value.__cause__ is raised


# --- LWSM-1167: the snapshot names who holds each port ------------------------


@pytest.mark.integration
def test_the_real_socket_table_names_our_own_pid_for_a_port_we_bind(
    listening_socket: tuple[socket.socket, int],
) -> None:
    """The holder plumbing, against the kernel rather than against a fake.

    Every other holder test here builds `PortSnapshot` from fake connection
    rows, so the whole mechanism could be wired end to end through fakes and
    still be wrong about what `psutil.net_connections` actually returns for a
    real socket. This is the one test that would notice, and LWSM-1167's own
    bullet asks for it by name.
    """
    _sock, port = listening_socket

    snapshot = PortProbe().snapshot()

    assert snapshot.is_bound(port)
    assert snapshot.holder(port) == os.getpid()


def test_a_listening_socket_with_no_pid_is_bound_but_has_no_holder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """psutil reports no pid for another user's socket unless we are root.

    The gap must stay a gap. Reporting the port as bound while admitting we
    cannot name its holder is what lets the managed test refuse it; inventing a
    holder, or dropping the port from `listening`, would each be a claim the
    kernel did not make.
    """
    monkeypatch.setattr(
        psutil,
        "net_connections",
        lambda **_: [FakeConn(psutil.CONN_LISTEN, FakeAddr(5005), pid=None)],
    )

    snapshot = PortProbe().snapshot()

    assert snapshot.is_bound(5005)
    assert snapshot.holder(5005) is None


def test_a_dual_stack_pair_reports_the_one_process_that_holds_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A port normally carries two listening sockets, IPv4 and IPv6.

    They belong to ONE process, so the two rows carry one pid and the answer
    cannot depend on the order psutil returns them in -- which is not a
    documented order.
    """
    monkeypatch.setattr(
        psutil,
        "net_connections",
        lambda **_: [
            FakeConn(psutil.CONN_LISTEN, FakeAddr(5005, WILDCARD_V4), pid=111),
            FakeConn(psutil.CONN_LISTEN, FakeAddr(5005, "::"), pid=111),
        ],
    )

    assert PortProbe().snapshot().holder(5005) == 111


def test_two_processes_on_one_port_leave_it_without_a_holder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """This replaces a test that pinned first-one-wins across two pids.

    That test's docstring described the dual-stack pair above, and its fixture
    gave the two rows DIFFERENT pids -- which is a different situation and one
    the kernel does allow, on two loopback addresses. First-one-wins there
    makes the answer depend on psutil's return order, which is exactly the
    order-dependence the docstring said it was preventing (LWSM-1232).

    None is the safe direction ADR-0004 already takes for a holder the kernel
    will not name: we cannot say which of the two `localhost` reaches, so we
    do not say.
    """
    monkeypatch.setattr(
        psutil,
        "net_connections",
        lambda **_: [
            FakeConn(psutil.CONN_LISTEN, FakeAddr(5005, "127.0.0.1"), pid=111),
            FakeConn(psutil.CONN_LISTEN, FakeAddr(5005, "::1"), pid=222),
        ],
    )

    snapshot = PortProbe().snapshot()
    assert snapshot.is_bound(5005)
    assert snapshot.holder(5005) is None


def test_a_listener_the_kernel_will_not_name_beside_ours_leaves_no_holder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LWSM-1366. psutil reports `pid=None` for another account's socket, and
    only named sockets were counted. Ours on 127.0.0.1 plus a stranger's on
    ::1 therefore read as ours alone: the row showed managed and Open went to
    `localhost`, which many browsers try on ::1 first. An unnamed listener is
    a second claimant, so this is LWSM-1232's two-holders case.
    """
    monkeypatch.setattr(
        psutil,
        "net_connections",
        lambda **_: [
            FakeConn(psutil.CONN_LISTEN, FakeAddr(5005, "127.0.0.1"), pid=111),
            FakeConn(psutil.CONN_LISTEN, FakeAddr(5005, "::1"), pid=None),
        ],
    )

    snapshot = PortProbe().snapshot()
    assert snapshot.is_bound(5005)
    assert snapshot.holder(5005) is None


def test_an_unnamed_listener_off_localhost_does_not_hide_ours(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The LWSM-1366 rule counts only listeners `localhost` reaches: a stranger
    on a LAN address does not answer `http://localhost:5005/`, so it is no
    rival for the answer.
    """
    monkeypatch.setattr(
        psutil,
        "net_connections",
        lambda **_: [
            FakeConn(psutil.CONN_LISTEN, FakeAddr(5005, "127.0.0.1"), pid=111),
            FakeConn(psutil.CONN_LISTEN, FakeAddr(5005, "192.168.1.5"), pid=None),
        ],
    )

    assert PortProbe().snapshot().holder(5005) == 111


def test_a_listener_on_a_lan_address_is_bound_but_does_not_answer_localhost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two questions, and one answer served both wrongly (LWSM-1232).

    A process on 192.168.1.5:5005 does not answer `http://localhost:5005/`,
    so an unrelated project reading `running` from it offers an Open that
    reaches nothing. But the port IS taken as far as binding goes, so the
    supervisor's pre-flight must still see it -- which is why `listening`
    keeps every address and the localhost question is asked separately.
    """
    monkeypatch.setattr(
        psutil,
        "net_connections",
        lambda **_: [
            FakeConn(psutil.CONN_LISTEN, FakeAddr(5005, "192.168.1.5"), pid=111),
        ],
    )

    snapshot = PortProbe().snapshot()
    assert snapshot.is_bound(5005), "the port cannot be bound again"
    assert not snapshot.answers_localhost(5005)
    assert snapshot.holder(5005) is None, "not reachable, so not ours"


def test_a_listener_off_localhost_is_named_apart_from_the_holders(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LWSM-1500: the controller tells our own child has bound only off
    localhost from `elsewhere`. A loopback listener is not in it, and an
    unnamed one adds no pid."""
    monkeypatch.setattr(
        psutil,
        "net_connections",
        lambda **_: [
            FakeConn(psutil.CONN_LISTEN, FakeAddr(5005, "192.168.1.5"), pid=111),
            FakeConn(psutil.CONN_LISTEN, FakeAddr(5006, "127.0.0.1"), pid=222),
            FakeConn(psutil.CONN_LISTEN, FakeAddr(5007, "10.0.0.2"), pid=None),
        ],
    )

    assert PortProbe().snapshot().elsewhere == {5005: frozenset({111})}


@pytest.mark.parametrize("ip", ["127.0.1.9", "127.0.0.2"])
def test_the_rest_of_127_8_does_not_answer_localhost(
    monkeypatch: pytest.MonkeyPatch, ip: str
) -> None:
    """review-code 2026-10-08 L02-M2. `localhost` resolves to 127.0.0.1 and
    ::1, so a socket on 127.0.0.2 never receives a connection sent to it; the
    whole 127/8 block counted, the row read `running`, and Open targeted a
    URL that reached nothing -- LWSM-1232's defect by another address.

    Dies on `is_loopback`.
    """
    monkeypatch.setattr(
        psutil,
        "net_connections",
        lambda **_: [FakeConn(psutil.CONN_LISTEN, FakeAddr(5005, ip), pid=111)],
    )

    snapshot = PortProbe().snapshot()
    assert snapshot.is_bound(5005)
    assert not snapshot.answers_localhost(5005)


@pytest.mark.parametrize(
    "ip", ["127.0.0.1", "::ffff:127.0.0.1", WILDCARD_V4, "::", "::1"]
)
def test_a_loopback_or_wildcard_listener_answers_localhost(
    monkeypatch: pytest.MonkeyPatch, ip: str
) -> None:
    """Every address `localhost` can arrive on: the two loopback addresses it
    resolves to, the v4-mapped form of one, and both wildcards. One fixture
    per member, because the code branches on a closed set. Until
    review-code 2026-10-08 L02-M2 this listed 127.0.1.9 here."""
    monkeypatch.setattr(
        psutil,
        "net_connections",
        lambda **_: [FakeConn(psutil.CONN_LISTEN, FakeAddr(5005, ip), pid=111)],
    )

    assert PortProbe().snapshot().answers_localhost(5005)


def test_a_snapshot_carrying_no_addresses_answers_the_old_way() -> None:
    """`local` defaults to None, which means "this snapshot was built without
    address information" -- every test fake that predates LWSM-1232. It answers
    from `listening`, so a fake stays as expressive as it was."""
    from lwsm.ports import PortSnapshot

    assert PortSnapshot(frozenset({5005})).answers_localhost(5005)
    assert not PortSnapshot(frozenset({5005})).answers_localhost(6006)


def test_a_holder_is_not_reported_for_a_port_nobody_holds() -> None:
    from lwsm.ports import PortSnapshot

    assert PortSnapshot(frozenset({5005})).holder(5005) is None


def test_a_pre_fork_server_is_held_by_its_master(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """review-code 2026-10-01 L3-M3: where each process of a server has a socket of
    its own on the port, psutil lists several pids, and `len(pids) == 1` made its
    holder None — the row read as not managed. Several pids in ONE process group,
    one of them the parent of the rest, are one server: its master holds the port.
    """
    master = subprocess.Popen(["sh", "-c", "sleep 30 & wait"], start_new_session=True)
    try:
        deadline = time.monotonic() + 5
        while not psutil.Process(master.pid).children():
            assert time.monotonic() < deadline, "the worker never started"
            time.sleep(0.01)
        (worker,) = psutil.Process(master.pid).children()
        monkeypatch.setattr(
            psutil,
            "net_connections",
            lambda **_: [
                FakeConn(psutil.CONN_LISTEN, FakeAddr(5005, "127.0.0.1"), pid=pid)
                for pid in (worker.pid, master.pid)
            ],
        )

        assert PortProbe().snapshot().holder(5005) == master.pid
    finally:
        os.killpg(master.pid, signal.SIGKILL)
        master.wait()


def test_workers_whose_parent_does_not_listen_are_named_without_a_holder(
    tmp_path: Path,
) -> None:
    """LWSM-1694. Bun's cluster: each worker has a socket of its own on the port and
    the parent has none, so no process stands for the rest. No holder is named, as
    before, but who they are is said, so the controller can tell they are ours."""
    serve = (
        "import signal, socket, sys; s = socket.socket(); "
        "s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1); "
        "s.bind(('127.0.0.1', int(sys.argv[1]))); s.listen(); "
        "print('up', flush=True); signal.pause()"
    )
    # Bound and not listening, so the number stays free for the workers alone.
    kept = socket.socket()
    kept.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    kept.bind(("127.0.0.1", 0))
    port = kept.getsockname()[1]
    shell = subprocess.Popen(
        ["/bin/sh", "-c", '"$0" -c "$1" "$2" & "$0" -c "$1" "$2" & wait']
        + [sys.executable, serve, str(port)],
        cwd=tmp_path,
        stdout=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        assert [shell.stdout.readline() for _ in range(2)] == ["up\n"] * 2
        workers = {one.pid for one in psutil.Process(shell.pid).children()}

        snapshot = PortProbe().snapshot()

        assert snapshot.holder(port) is None
        assert snapshot.shared[port] == workers
        assert len(workers) == 2
    finally:
        os.killpg(shell.pid, signal.SIGKILL)
        shell.wait()
        shell.stdout.close()
        kept.close()


def test_an_unnamed_listener_leaves_a_shared_port_unsaid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LWSM-1694, and LWSM-1366's direction: two of ours beside a listener the
    kernel will not name must not read as ours alone."""
    monkeypatch.setattr(
        psutil,
        "net_connections",
        lambda **_: [
            FakeConn(psutil.CONN_LISTEN, FakeAddr(5005), pid=pid)
            for pid in (111, 222, None)
        ],
    )

    snapshot = PortProbe().snapshot()

    assert snapshot.holder(5005) is None
    assert snapshot.shared == {}


def test_a_descriptor_that_is_no_socket_any_more_names_no_other_process() -> None:
    """LWSM-1672. The number psutil read may since name `/dev/null`, which the shell
    that started the server has open too: the shell was called the port's holder."""
    shell = subprocess.Popen(
        ["sh", "-c", "sleep 30 & wait"],
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 5
        while not psutil.Process(shell.pid).children():
            assert time.monotonic() < deadline, "the server never started"
            time.sleep(0.01)
        (server,) = psutil.Process(shell.pid).children()

        assert ports_module._first_holder(server.pid, 1) == server.pid
    finally:
        os.killpg(shell.pid, signal.SIGKILL)
        shell.wait()


def test_a_listener_that_left_the_group_is_not_attributed_to_its_parent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The other half of L3-M3: a child that called `setsid` is a separate
    server however it was born, so one parent among the pids is not enough."""
    parent = subprocess.Popen(
        ["sh", "-c", "setsid sleep 30 & wait"], start_new_session=True
    )
    try:
        deadline = time.monotonic() + 5
        while not psutil.Process(parent.pid).children():
            assert time.monotonic() < deadline, "the child never started"
            time.sleep(0.01)
        (child,) = psutil.Process(parent.pid).children()
        while os.getpgid(child.pid) == parent.pid:
            assert time.monotonic() < deadline, "the child never left the group"
            time.sleep(0.01)
        monkeypatch.setattr(
            psutil,
            "net_connections",
            lambda **_: [
                FakeConn(psutil.CONN_LISTEN, FakeAddr(5005, "127.0.0.1"), pid=pid)
                for pid in (child.pid, parent.pid)
            ],
        )

        assert PortProbe().snapshot().holder(5005) is None
    finally:
        child.kill()
        os.killpg(parent.pid, signal.SIGKILL)
        parent.wait()


# A master that starts a worker again whenever one ends, as gunicorn does. `between`
# puts a process that let go of the socket between them; `apart` gives each worker
# a group of its own.
PRE_FORK = """
import os, socket, sys
between, apart = "between" in sys.argv, "apart" in sys.argv
listener = socket.create_server(("127.0.0.1", 0))
def work():
    import signal
    signal.pause()
def start():
    if os.fork():
        return
    if apart:
        os.setsid()
    if between:
        child = os.fork()
        if child:
            listener.close()
            os.waitpid(child, 0)
            os._exit(0)
    print(os.getpid(), flush=True)
    work()
print(listener.getsockname()[1], flush=True)
start(); start()
while True:
    os.wait()
    start()
"""


@pytest.fixture
def pre_fork(tmp_path: Path) -> Iterator:
    """Starts `PRE_FORK`: its master, its port and the two workers' pids."""
    started: list[tuple[subprocess.Popen, list[psutil.Process]]] = []

    def start(*how: str) -> tuple[subprocess.Popen, int, set[int]]:
        master = subprocess.Popen(
            [sys.executable, "-c", PRE_FORK, *how],
            cwd=tmp_path,
            stdout=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        started.append((master, []))
        port, *workers = (int(master.stdout.readline()) for _ in range(3))
        return master, port, set(workers)

    yield start
    for master, _ in started:
        # The master first, or it starts another.
        below = (
            psutil.Process(master.pid).children(recursive=True)
            if (master.poll() is None)
            else []
        )
        master.kill()
        master.wait()
        for one in below:
            with contextlib.suppress(psutil.NoSuchProcess):
                one.kill()
        master.stdout.close()


@pytest.mark.parametrize("how", [(), ("between",)], ids=["directly", "between"])
def test_a_shared_socket_is_held_by_the_master_not_the_worker_psutil_names(
    pre_fork, how
) -> None:
    """LWSM-1655: psutil names one process for a socket several share, the last it
    read. Stopping that worker succeeded, and its master started another.

    Dies on taking psutil's process, and on stopping at the first that let go."""
    master, port, workers = pre_fork(*how)
    named = {
        one.pid
        for one in psutil.net_connections(kind="tcp")
        if one.laddr and one.laddr.port == port
    }
    if not named <= workers:
        pytest.skip("pids wrapped round, so psutil read the master last")

    holder = PortProbe().snapshot().holder(port)
    assert holder == master.pid
    assert foreign.stop_tree(foreign.enumerate_tree(holder), grace=5.0).ok

    assert not PortProbe().snapshot().is_bound(port)


def test_a_worker_in_a_group_of_its_own_is_not_traded_for_its_parent(
    pre_fork,
) -> None:
    """The group is what tells a server's master from whatever started it, so the
    process psutil names stands: a named holder is not lost either."""
    _master, port, workers = pre_fork("apart")

    assert PortProbe().snapshot().holder(port) in workers


def test_a_parent_that_does_not_hold_the_socket_is_not_the_holder(
    tmp_path: Path,
) -> None:
    """A server and the shell that started it, in one group, as in a terminal's
    script. Dies on climbing by the group alone."""
    serve = (
        "import socket, signal; s = socket.create_server(('127.0.0.1', 0)); "
        "print(s.getsockname()[1], flush=True); signal.pause()"
    )
    shell = subprocess.Popen(
        ["/bin/sh", "-c", '"$0" -c "$1" & wait', sys.executable, serve],
        cwd=tmp_path,
        stdout=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        port = int(shell.stdout.readline())
        (server,) = psutil.Process(shell.pid).children()
        assert PortProbe().snapshot().holder(port) == server.pid
    finally:
        os.killpg(shell.pid, signal.SIGKILL)
        shell.wait()
        shell.stdout.close()


# --- LWSM-1037: suggesting a free port ------------------------------------------


@pytest.mark.parametrize(
    ("listening", "avoid", "start", "expected"),
    [
        (set(), set(), 3001, 3001),
        ({3001, 3002}, set(), 3001, 3003),
        (set(), {3001}, 3001, 3002),
        ({3001}, {3002}, 3001, 3003),
        # 5060 and 5061 are free, but a browser refuses to open them.
        (set(), set(), 5060, 5062),
        # Nothing above `start` is free, so the search comes back round.
        ({1100}, {1101}, 1100, 1024),
        # A declared port under the floor, or a start past the ceiling.
        (set(), set(), 81, 1024),
        (set(), set(), 65536, 65535),
    ],
    ids=[
        "the start itself",
        "past what is listening",
        "past what a project claims",
        "past both",
        "past what a browser refuses",
        "wraps round to the floor",
        "a start under the floor",
        "a start past the ceiling",
    ],
)
def test_free_port_takes_the_first_port_nothing_claims(
    listening: set[int], avoid: set[int], start: int, expected: int
) -> None:
    high = 1101 if start == 1100 else 65535
    snapshot = PortSnapshot(frozenset(listening))

    assert free_port(snapshot, avoid, start, 1024, high) == expected


def test_free_port_counts_a_listener_on_any_address_as_taken() -> None:
    """A LAN-only listener still takes the port from a server binding them all."""
    snapshot = PortSnapshot(frozenset({3001}), {}, local=frozenset())

    assert free_port(snapshot, set(), 3001, 1024, 65535) == 3002


def test_free_port_is_none_when_every_port_is_claimed() -> None:
    snapshot = PortSnapshot(frozenset({2000}))

    assert free_port(snapshot, {2001}, 2000, 2000, 2001) is None


def test_free_port_is_none_for_an_empty_range() -> None:
    """LWSM-1528. `low > high` is no range; the clamp used to return `high`,
    a port outside `low`..`high` that the docstring promises never to offer."""
    snapshot = PortSnapshot(frozenset())

    assert free_port(snapshot, set(), 3000, 4000, 3000) is None


# --- LWSM-1020: a project on a unix socket ------------------------------------


@pytest.fixture
def socket_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A short folder: a unix socket's path holds at most 107 bytes, and
    `tmp_path` spends 30 of them on the test's own name."""
    return tmp_path_factory.mktemp("s")


@pytest.fixture
def unix_sockets() -> Iterator[list[socket.socket]]:
    """Every socket a test makes, closed in teardown (§ T5)."""
    made: list[socket.socket] = []
    yield made
    for sock in made:
        sock.close()


def bound_unix(made: list[socket.socket], path: str) -> socket.socket:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    made.append(sock)
    sock.bind(path)
    return sock


@pytest.mark.integration
def test_a_listening_unix_socket_is_bound_and_named(socket_dir, unix_sockets) -> None:
    """INV-1 of LWSM-1020. Dies on taking every bound socket as a listening
    one, or on reading a name up to its first space or newline."""
    odd_dir = socket_dir / "a b\nc"
    odd_dir.mkdir()
    live, quiet, odd = (
        str(socket_dir / "live.sock"),
        str(socket_dir / "quiet.sock"),
        str(odd_dir / "app.sock"),
    )
    listener = bound_unix(unix_sockets, live)
    listener.listen(1)
    bound_unix(unix_sockets, quiet)
    bound_unix(unix_sockets, odd).listen(1)
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    unix_sockets.append(client)
    client.connect(live)
    accepted, _ = listener.accept()
    unix_sockets.append(accepted)
    asked = (live, quiet, odd)

    snapshot = PortProbe().snapshot(asked)

    assert snapshot.sockets_read
    assert snapshot.socket_bound(live)
    assert snapshot.socket_holder(live) == os.getpid()
    assert not snapshot.socket_bound(quiet), "bound, and nothing accepts on it"
    assert snapshot.socket_holder(quiet) is None
    assert snapshot.socket_bound(odd)
    assert snapshot.socket_holder(odd) == os.getpid()

    # The accepted connection stays open, and carries the listener's file.
    listener.close()
    after = PortProbe().snapshot(asked)
    assert not after.socket_bound(live), "a closed listener still reads bound"
    assert after.socket_holder(live) is None


@pytest.mark.integration
def test_a_socket_is_found_however_its_server_spelt_the_path(
    socket_dir, unix_sockets, monkeypatch
) -> None:
    """INV-2 of LWSM-1020: by its file. One server binds a relative name and
    then changes directory; one binds through a symlink; the user types a
    third spelling. The other `app.sock` listens for nobody."""
    here, other = socket_dir / "here", socket_dir / "other"
    here.mkdir()
    other.mkdir()
    (socket_dir / "link").symlink_to(here)
    script = (
        "import os, socket, sys, time\n"
        "os.chdir(sys.argv[1])\n"
        "sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)\n"
        "sock.bind('app.sock')\n"
        "sock.listen(1)\n"
        "os.chdir('/')\n"
        "print('ready', flush=True)\n"
        "time.sleep(60)\n"
    )
    child = subprocess.Popen(
        [sys.executable, "-c", script, str(here)], stdout=subprocess.PIPE, text=True
    )
    try:
        assert child.stdout is not None
        assert child.stdout.readline() == "ready\n"
        monkeypatch.chdir(other)
        bound_unix(unix_sockets, "app.sock")
        bound_unix(unix_sockets, str(socket_dir / "link" / "two.sock")).listen(1)
        relative, linked, quiet = (
            str(here / "app.sock"),
            str(here / "two.sock"),
            str(other / "app.sock"),
        )
        typed = (
            f"/{socket_dir}/link/app.sock",
            f"{socket_dir}/./other/../here/app.sock",
        )

        snapshot = PortProbe().snapshot((relative, linked, quiet, *typed))

        for path in (relative, *typed):
            assert snapshot.socket_bound(path), path
            assert snapshot.socket_holder(path) == child.pid
        assert snapshot.socket_bound(linked)
        assert snapshot.socket_holder(linked) == os.getpid()
        assert not snapshot.socket_bound(quiet)
    finally:
        child.kill()
        child.wait(timeout=5)
        if child.stdout is not None:
            child.stdout.close()


@pytest.mark.integration
def test_a_listener_whose_file_is_gone_is_not_bound(socket_dir, unix_sockets) -> None:
    """INV-3 of LWSM-1020. A server whose file was deleted answers nobody."""
    path = str(socket_dir / "gone.sock")
    bound_unix(unix_sockets, path).listen(1)
    assert PortProbe().snapshot((path,)).socket_bound(path)

    os.unlink(path)
    assert not PortProbe().snapshot((path,)).socket_bound(path)
    Path(path).write_text("a plain file")
    assert not PortProbe().snapshot((path,)).socket_bound(path)


def listening_child(path: str) -> subprocess.Popen[str]:
    """A process of its own listening at `path`, already up."""
    script = (
        "import socket, sys, time\n"
        "sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)\n"
        "sock.bind(sys.argv[1])\n"
        "sock.listen(1)\n"
        "print('ready', flush=True)\n"
        "time.sleep(60)\n"
    )
    # Its own process group: in ours it would pass for one server's worker.
    child = subprocess.Popen(
        [sys.executable, "-c", script, path],
        stdout=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    assert child.stdout is not None
    assert child.stdout.readline() == "ready\n"
    return child


@pytest.mark.integration
@pytest.mark.parametrize("case", ["replaced", "same text"])
def test_a_second_listener_does_not_hide_the_holder(
    socket_dir, unix_sockets, case
) -> None:
    """INV-3 of LWSM-1020. An old server still up after a new one replaced its
    file, and a listener on another file whose name reads like the asked path:
    each shares the path's text and not its file. Dies on matching by name,
    where the pair left the project's own server with no holder."""
    folder = socket_dir / "run"
    folder.mkdir()
    asked = str(folder / "site.sock")
    if case == "replaced":
        second = asked
    else:
        # `link/..` is `deep` on disk and `socket_dir` in the text alone.
        (socket_dir / "deep" / "er").mkdir(parents=True)
        (socket_dir / "deep" / "run").mkdir()
        (socket_dir / "link").symlink_to(socket_dir / "deep" / "er")
        second = f"{socket_dir}/link/../run/site.sock"
        assert os.path.normpath(second) == asked
    child = listening_child(second)
    try:
        if case == "replaced":
            os.unlink(asked)
        else:
            assert not PortProbe().snapshot((asked,)).socket_bound(asked)
        bound_unix(unix_sockets, asked).listen(1)

        snapshot = PortProbe().snapshot((asked,))

        assert snapshot.socket_bound(asked)
        assert snapshot.socket_holder(asked) == os.getpid()
    finally:
        child.kill()
        child.wait(timeout=5)
        if child.stdout is not None:
            child.stdout.close()


# A network namespace of its own, so no other program's read of this machine's
# sockets meets the forged name. Where the kernel refuses one, as a CI runner's
# may, the name exists in the shared one for the moment the two reads take.
FORGE_A_TABLE_ROW = """
import json, os, socket, sys
from lwsm.ports import PortProbe
path = sys.argv[1]
try:
    os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNET)
except OSError:
    pass
stale = socket.socket(socket.AF_UNIX)
stale.bind(path)
stale.close()
mine, _peer = socket.socketpair()
forged = socket.socket(socket.AF_UNIX)
inode = os.fstat(mine.fileno()).st_ino
forged.bind(f"\\0x\\n0 0 0 10000 0001 0 {inode} {path}".encode())
with open("/proc/net/unix") as table:
    listed = any(line.split()[-1:] == [path] for line in table)
snapshot = PortProbe().snapshot((path,))
print(json.dumps([
    listed, snapshot.sockets_read, snapshot.socket_bound(path),
    snapshot.socket_holder(path),
]))
"""


@pytest.mark.integration
def test_a_forged_row_of_the_kernels_table_names_nobody(socket_dir) -> None:
    """INV-3 of LWSM-1020. A name holding a newline writes a whole row of
    `/proc/net/unix`, for any path and any process's socket, and any account
    can bind one. The file is there and stale, as after a server that died.
    Dies on reading that table: an unrelated process was the named holder,
    which a foreign Stop is offered for."""
    done = subprocess.run(
        [sys.executable, "-c", FORGE_A_TABLE_ROW, str(socket_dir / "site.sock")],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    listed, read, bound, holder = json.loads(done.stdout)
    assert listed, "the forged row never reached the table, so this proves nothing"
    assert read
    assert (bound, holder) == (False, None)


DEVICE, MOUNT, ELSEWHERE = 0x500029, 0x50002A, 0x500030


@pytest.mark.parametrize(
    ("listener", "mount", "found"),
    [
        ((7, DEVICE, b"anything"), MOUNT, True),
        ((8, DEVICE, b"app.sock"), MOUNT, False),
        ((7, ELSEWHERE, b"app.sock"), MOUNT, False),
        ((7, MOUNT, b"../run/app.sock"), MOUNT, True),
        ((7, MOUNT, b"/other/subvolume/their.sock"), MOUNT, False),
        ((7, ELSEWHERE, b"app.sock"), DEVICE, False),
        ((7, ELSEWHERE, b"app.sock"), None, False),
    ],
    ids=[
        "the file itself",
        "another inode",
        "another filesystem",
        "the mount's device, and the name agrees",
        "the mount's device, and the name does not",
        "stat gives the mount's device",
        "the mount is not listed",
    ],
)
def test_a_device_stat_does_not_report_is_read_off_the_mount(
    socket_dir, unix_sockets, monkeypatch, listener, mount, found
) -> None:
    """INV-3 of LWSM-1020 on btrfs and overlayfs, whose `stat` may give a
    device the kernel's list does not. There two files can share an inode
    number, so the name has to agree too."""
    path = str(socket_dir / "app.sock")
    bound_unix(unix_sockets, path)
    real = os.fstat

    def fstat(file: int) -> os.stat_result:
        fields = list(real(file))
        # An inode past 32 bits, of which the kernel sends the low half.
        fields[1], fields[2] = 7 + (5 << 32), os.makedev(5, 41)
        return os.stat_result(fields)

    assert sockdiag.kernel_device(5, 41) == DEVICE
    monkeypatch.setattr(ports_module.os, "fstat", fstat)
    monkeypatch.setattr(ports_module, "_mount_device", lambda file: mount)
    file_inode, device, name = listener

    inodes = ports_module._listening_at(
        path, [sockdiag.Listener(77, file_inode, device, name)]
    )

    assert inodes == ({77} if found else set())


@pytest.mark.integration
def test_a_mounts_device_is_the_kernels_for_a_file_on_it(
    socket_dir, unix_sockets
) -> None:
    """INV-3 of LWSM-1020: the two agree on this machine's own filesystem,
    whichever it is, through the kernel and not through a fake."""
    path = str(socket_dir / "app.sock")
    sock = bound_unix(unix_sockets, path)
    sock.listen(1)
    (mine,) = [
        one
        for one in sockdiag.unix_listeners()
        if one.inode == os.fstat(sock.fileno()).st_ino
    ]
    file = os.open(path, os.O_PATH)
    try:
        assert ports_module._mount_device(file) == mine.file_device
    finally:
        os.close(file)


def record_connections(monkeypatch) -> list[str]:
    """`net_connections` answering pid 42 on 5005. Returns the kinds asked."""
    kinds: list[str] = []

    def recorded(kind: str) -> list:
        kinds.append(kind)
        return [FakeConn(psutil.CONN_LISTEN, FakeAddr(5005), 42)]

    monkeypatch.setattr(psutil, "net_connections", recorded)
    return kinds


TCP_ONLY = PortSnapshot(frozenset({5005}), {5005: 42}, frozenset({5005}), {})


def test_no_socket_paths_reads_tcp_only(monkeypatch) -> None:
    """INV-4 of LWSM-1020: a user with no such project pays nothing for them."""
    kinds = record_connections(monkeypatch)

    def refused(*_args, **_kwargs):
        raise AssertionError("the unix sockets were read")

    monkeypatch.setattr(sockdiag, "unix_listeners", refused)
    monkeypatch.setattr(ports_module, "_processes_holding", refused)
    monkeypatch.setattr("builtins.open", refused)

    snapshot = PortProbe().snapshot()

    assert kinds == ["tcp"]
    assert snapshot == TCP_ONLY


def test_socket_paths_still_make_one_call(monkeypatch, socket_dir) -> None:
    """INV-4 of LWSM-1020: psutil is asked for TCP alone, once. A `kind` that
    takes in unix sockets raises on a name any account can bind."""
    kinds = record_connections(monkeypatch)

    snapshot = PortProbe().snapshot((str(socket_dir / "app.sock"),))

    assert kinds == ["tcp"]
    assert snapshot == TCP_ONLY


def test_no_process_is_walked_while_no_server_listens(
    monkeypatch, socket_dir, unix_sockets
) -> None:
    """INV-4 of LWSM-1020: a stopped socket project costs a poll no walk."""
    path = str(socket_dir / "app.sock")
    bound_unix(unix_sockets, path)
    real = os.listdir
    monkeypatch.setattr(
        ports_module.os,
        "listdir",
        lambda folder: pytest.fail("walked") if folder == "/proc" else real(folder),
    )

    assert not PortProbe().snapshot((path,)).socket_bound(path)


def test_unreadable_unix_sockets_cost_tcp_projects_nothing(monkeypatch, caplog) -> None:
    """INV-4 of LWSM-1020. A container or an old kernel may never answer: the
    ports are read all the same, the sockets are marked unread, not free, and
    the log says so once and not once a second."""
    record_connections(monkeypatch)
    answers: list[object] = [
        OSError(2, "No such file or directory"),
        sockdiag.SockDiagError("a reply ends inside a record"),
        [],
        PermissionError(13, "denied"),
    ]

    def unix_listeners() -> object:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(sockdiag, "unix_listeners", unix_listeners)
    probe = PortProbe()
    path = "/run/user/1000/site.sock"
    with caplog.at_level("WARNING", logger=ports_module.log.name):
        read = [probe.snapshot((path,)) for _ in range(4)]

    assert [one.sockets_read for one in read] == [False, False, True, False]
    assert all(one.holder(5005) == 42 for one in read)
    assert not any(one.socket_bound(path) for one in read)
    assert len(caplog.records) == 2, caplog.text
    assert "No such file" in caplog.records[0].getMessage()
    assert "denied" in caplog.records[1].getMessage(), "a new failure went unlogged"


@pytest.mark.parametrize(
    "pids", [set(), {os.getpid(), 1}], ids=["no process", "two, and not one server"]
)
def test_an_unnamed_socket_listener_has_no_holder(
    monkeypatch, socket_dir, unix_sockets, pids
) -> None:
    """INV-5 of LWSM-1020: another account's server, and an ambiguous pair.
    Dies on the first pid seen being taken as the holder."""
    path = str(socket_dir / "app.sock")
    bound_unix(unix_sockets, path).listen(1)
    monkeypatch.setattr(
        ports_module,
        "_processes_holding",
        lambda inodes: {inode: pids for inode in inodes if pids},
    )

    snapshot = PortProbe().snapshot((path,))

    assert snapshot.socket_bound(path)
    assert snapshot.socket_holder(path) is None


def test_a_process_that_vanishes_mid_walk_is_passed_over(
    monkeypatch, socket_dir, unix_sockets
) -> None:
    """INV-5 of LWSM-1020: neither a process nor a descriptor that went away
    costs the poll its answer, or names anybody."""
    sock = bound_unix(unix_sockets, str(socket_dir / "app.sock"))
    inode = os.fstat(sock.fileno()).st_ino
    real = os.listdir

    def listdir(folder: str) -> list[str]:
        if folder == "/proc":
            return ["self", "999999999", str(os.getpid())]
        return ["999999", *real(folder)]

    monkeypatch.setattr(ports_module.os, "listdir", listdir)

    assert ports_module._processes_holding({inode}) == {inode: {os.getpid()}}


# --- LWSM-1638: a socket path on a dead network mount ------------------------


def test_a_socket_on_a_dead_mount_does_not_hold_the_snapshot(
    dead_mount, monkeypatch
) -> None:
    """INV-4 of LWSM-1020: trouble with a unix socket costs the TCP projects
    nothing. The path was opened on the poll's own thread, so it cost every
    project its state. Its row reads `unknown`: "nobody listens there" is not
    what was seen. That is said of it alone, not of every project on a socket."""
    monkeypatch.setattr(sockdiag, "unix_listeners", list)
    dead = f"{dead_mount.path}/app.sock"

    snapshot = PortProbe().snapshot({dead, "/run/free.sock"})

    assert dead_mount.held == [], "the poll's thread asked the dead mount"
    assert snapshot.socket_unread(dead)
    assert not snapshot.socket_unread("/run/free.sock")
    assert not snapshot.socket_bound("/run/free.sock")


@pytest.mark.parametrize(
    ("code", "unread"),
    [
        (errno.EACCES, True),
        (errno.ENOTCONN, True),
        (errno.EIO, True),
        (errno.ENOENT, False),
        (errno.ENOTDIR, False),
    ],
)
def test_a_socket_nobody_may_look_at_is_not_a_stopped_one(
    monkeypatch, code: int, unread: bool
) -> None:
    """A folder this account may not enter, or a mount that fails at once, read
    as "no server there" and the row said `stopped`. Only a path that is not
    there says that.

    Dies on taking every error for a missing file."""
    monkeypatch.setattr(sockdiag, "unix_listeners", list)
    asked = "/run/private/app.sock"
    real = os.open

    def refuse(path, *args, **kwargs):
        if path == asked:
            raise OSError(code, os.strerror(code), path)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(ports_module.os, "open", refuse)

    snapshot = PortProbe().snapshot({asked, "/run/free.sock"})

    assert snapshot.socket_unread(asked) is unread
    assert not snapshot.socket_bound(asked)
    assert not snapshot.socket_unread("/run/free.sock")


@pytest.mark.integration
@pytest.mark.parametrize("fails", ["fstat", "mount"])
def test_a_socket_that_fails_once_opened_costs_only_its_own_project(
    monkeypatch, socket_dir, unix_sockets, fails
) -> None:
    """LWSM-1694. A share may fail between two calls, and the error reached the
    snapshot: every project on a socket read `unknown` because of one."""
    bad, good = str(socket_dir / "bad.sock"), str(socket_dir / "good.sock")
    for path in (bad, good):
        bound_unix(unix_sockets, path).listen(1)
    real_fstat, real_mount = os.fstat, ports_module._mount_device

    def is_bad(file: int) -> bool:
        return os.readlink(f"/proc/self/fd/{file}") == bad

    def fstat(file: int) -> os.stat_result:
        if not is_bad(file):
            return real_fstat(file)
        if fails == "fstat":
            raise OSError(errno.ESTALE, "Stale file handle")
        # A device the kernel reports for no listener, so the mount is asked.
        fields = list(real_fstat(file))
        fields[2] = os.makedev(4000, 1)
        return os.stat_result(fields)

    def mount_device(file: int) -> int | None:
        if is_bad(file):
            raise OSError(errno.EIO, "Input/output error")
        return real_mount(file)

    monkeypatch.setattr(ports_module.os, "fstat", fstat)
    monkeypatch.setattr(ports_module, "_mount_device", mount_device)

    snapshot = PortProbe().snapshot((bad, good))

    assert snapshot.sockets_read
    assert snapshot.socket_unread(bad)
    assert not snapshot.socket_unread(good)
    assert snapshot.socket_holder(good) == os.getpid()


def test_a_silent_socket_folder_is_logged_once(dead_mount, monkeypatch, caplog) -> None:
    """A poll comes every second."""
    monkeypatch.setattr(sockdiag, "unix_listeners", list)
    probe = PortProbe()
    dead = f"{dead_mount.path}/app.sock"

    with caplog.at_level("WARNING", logger="lwsm.ports"):
        for _ in range(3):
            probe.snapshot({dead})

    assert len([m for m in caplog.messages if dead in m]) == 1


def test_a_service_is_named_beside_the_manager_that_listens_for_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LWSM-1635: an older systemd shows its user manager's descriptors, so a
    service its `.socket` unit started had two holders and nobody was named: the
    row read `port blocked`, with no Stop."""
    monkeypatch.setattr(ports_module, "is_user_manager", lambda pid: pid == 1)
    monkeypatch.setattr(ports_module.os, "getpgid", lambda pid: pid)

    assert ports_module._one_server({1, 4242}) == 4242
    assert ports_module._one_server({1}) == 1


@pytest.mark.gui
def test_an_unread_table_is_told_in_the_users_language(qapp, monkeypatch) -> None:
    """LWSM-1478."""

    def denied(**_: object) -> list:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(psutil, "net_connections", denied)
    with pytest.raises(ProbeError) as failed:
        PortProbe().snapshot()

    said = (
        "could not read the socket table: PermissionError: [Errno 13] Permission denied"
    )
    assert str(failed.value) == said
    with core_translated():
        assert shown(why(failed.value)) == f"<{said}>"
