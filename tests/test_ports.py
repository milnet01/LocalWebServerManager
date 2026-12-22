"""LWSM-1005 INV-9, INV-3b — the probe reports what is actually listening.

Ports come from binding 0 and asking the socket, never a literal
(`docs/standards/testing-overrides.md § T3`), and every socket is closed in teardown
(`§ T5`).
"""

from __future__ import annotations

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

from lwsm import ports as ports_module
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
    """review-code 2026-10-01 L3-M3: psutil lists one entry per process holding
    the socket, so a pre-fork server (gunicorn workers, node cluster) shows
    several pids on one port, and `len(pids) == 1` made its holder None — the
    row read as not managed. Several pids in ONE process group, one of them
    the parent of the rest, are one server: its master holds the port.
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
    """INV-1 of LWSM-1020. psutil calls every unix socket's status NONE and
    gives no path for one holding a space, so both facts come from the kernel's
    own table. Dies on taking every bound socket as a listening one."""
    spaced_dir = socket_dir / "a b"
    spaced_dir.mkdir()
    live, quiet, spaced = (
        str(socket_dir / "live.sock"),
        str(socket_dir / "quiet.sock"),
        str(spaced_dir / "app.sock"),
    )
    listener = bound_unix(unix_sockets, live)
    listener.listen(1)
    bound_unix(unix_sockets, quiet)
    bound_unix(unix_sockets, spaced).listen(1)
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    unix_sockets.append(client)
    client.connect(live)
    accepted, _ = listener.accept()
    unix_sockets.append(accepted)
    # Asked with a needless `.`, as a user may type it.
    asked = (live, quiet, str(spaced_dir) + "/./app.sock")

    snapshot = PortProbe().snapshot(asked)

    assert snapshot.socket_bound(live)
    assert snapshot.socket_holder(live) == os.getpid()
    assert not snapshot.socket_bound(quiet), "bound, and nothing accepts on it"
    assert snapshot.socket_holder(quiet) is None
    assert snapshot.socket_bound(asked[2])
    assert snapshot.socket_holder(asked[2]) == os.getpid()

    # The accepted connection stays open, and carries the listener's path.
    listener.close()
    after = PortProbe().snapshot(asked)
    assert not after.socket_bound(live), "a closed listener still reads bound"
    assert after.socket_holder(live) is None


@pytest.mark.integration
def test_a_relatively_bound_socket_is_matched_through_its_holders_cwd(
    socket_dir, unix_sockets, monkeypatch
) -> None:
    """INV-2 of LWSM-1020. The kernel lists the path as bound, and the inode
    says which process it is relative to: two sockets here are both called
    `app.sock`."""
    here, other = socket_dir / "here", socket_dir / "other"
    here.mkdir()
    other.mkdir()
    script = (
        "import os, socket, sys, time\n"
        "os.chdir(sys.argv[1])\n"
        "sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)\n"
        "sock.bind('app.sock')\n"
        "sock.listen(1)\n"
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
        listening, quiet = str(here / "app.sock"), str(other / "app.sock")

        snapshot = PortProbe().snapshot((listening, quiet))

        assert snapshot.socket_bound(listening)
        assert snapshot.socket_holder(listening) == child.pid
        assert not snapshot.socket_bound(quiet)
    finally:
        child.kill()
        child.wait(timeout=5)
        if child.stdout is not None:
            child.stdout.close()


UNIX_HEADING = "Num       RefCount Protocol Flags    Type St Inode Path\n"


def unix_table(monkeypatch, tmp_path: Path, *rows: tuple[int, str]) -> Path:
    """A `/proc/net/unix` listing a listener per (inode, path) in `rows`."""
    table = tmp_path / "unix"
    table.write_text(
        UNIX_HEADING
        + "".join(
            f"0000000000000000: 00000002 00000000 00010000 0001 01 {inode} {path}\n"
            for inode, path in rows
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(ports_module, "_UNIX_TABLE", str(table))
    return table


@pytest.mark.integration
def test_a_listener_whose_file_is_gone_is_not_bound(
    socket_dir, unix_sockets, monkeypatch, tmp_path
) -> None:
    """INV-3 of LWSM-1020. A server whose file was deleted answers nobody, and
    any local user can forge a row with a newline in a path. The file on disk
    settles both."""
    gone, forged = str(socket_dir / "gone.sock"), str(socket_dir / "forged.sock")
    bound_unix(unix_sockets, gone).listen(1)
    assert PortProbe().snapshot((gone,)).socket_bound(gone)
    os.unlink(gone)

    assert not PortProbe().snapshot((gone,)).socket_bound(gone)

    unix_table(monkeypatch, tmp_path, (77, forged))
    assert not PortProbe().snapshot((forged,)).socket_bound(forged)
    Path(forged).write_text("a plain file")
    assert not PortProbe().snapshot((forged,)).socket_bound(forged)


class FakeSocket(FakeConn):
    """A psutil entry with the fields a `kind="all"` read is sorted by."""

    def __init__(self, family, kind, status, laddr, pid=None, fd=-1) -> None:
        super().__init__(status, laddr, pid)
        self.family = family
        self.type = kind
        self.fd = fd


def tcp_listener(port: int, pid: int | None, ip: str = "127.0.0.1") -> FakeSocket:
    return FakeSocket(
        socket.AF_INET,
        socket.SOCK_STREAM,
        psutil.CONN_LISTEN,
        FakeAddr(port, ip),
        pid,
    )


def record_connections(monkeypatch, entries, failing: tuple[str, ...] = ()) -> list:
    """`net_connections` answering `entries` for each kind it is asked for,
    raising for the `failing` ones. Returns the kinds asked for."""
    kinds: list[str] = []

    def recorded(kind: str) -> list:
        kinds.append(kind)
        if kind in failing:
            raise RuntimeError("error while parsing /proc/net/unix")
        if kind == "tcp":
            return [entry for entry in entries if entry.family != socket.AF_UNIX]
        return entries

    monkeypatch.setattr(psutil, "net_connections", recorded)
    return kinds


def test_no_socket_paths_reads_tcp_only(monkeypatch) -> None:
    """INV-4 of LWSM-1020: a user with no such project pays nothing for them."""
    kinds = record_connections(monkeypatch, [tcp_listener(5005, 42)])
    opened: list[object] = []

    def recorded(path, *_args, **_kwargs):
        opened.append(path)
        raise AssertionError("a file was opened")

    monkeypatch.setattr("builtins.open", recorded)
    snapshot = PortProbe().snapshot()

    assert kinds == ["tcp"]
    assert opened == []
    assert snapshot == PortSnapshot(
        frozenset({5005}), {5005: 42}, frozenset({5005}), {}
    )


def test_socket_paths_still_make_one_call(monkeypatch, tmp_path) -> None:
    """INV-4 of LWSM-1020: one descriptor walk per poll, whose TCP half is what
    a TCP read gives. The UDP entry is one `kind="all"` adds."""
    entries = [
        tcp_listener(5005, 42),
        tcp_listener(6006, 43, ip="192.168.1.5"),
        tcp_listener(7007, None),
        FakeSocket(
            socket.AF_INET, socket.SOCK_DGRAM, psutil.CONN_NONE, FakeAddr(5353), 44
        ),
        FakeSocket(socket.AF_UNIX, socket.SOCK_STREAM, psutil.CONN_NONE, "", 45),
    ]
    unix_table(monkeypatch, tmp_path)
    kinds = record_connections(monkeypatch, entries)
    asked = PortProbe().snapshot((str(tmp_path / "app.sock"),))
    assert kinds == ["all"]

    record_connections(monkeypatch, entries[:3])
    assert asked == PortProbe().snapshot()


def test_a_failing_all_read_falls_back_to_tcp(
    monkeypatch, socket_dir, unix_sockets, tmp_path
) -> None:
    """INV-4 of LWSM-1020: psutil raises on a unix path holding a newline and a
    space, which any local user can bind. The TCP projects are read all the
    same, and an asked socket is held by nobody we can name."""
    path = str(socket_dir / "app.sock")
    bound_unix(unix_sockets, path)
    unix_table(monkeypatch, tmp_path, (77, path))
    kinds = record_connections(monkeypatch, [tcp_listener(5005, 42)], ("all",))

    snapshot = PortProbe().snapshot((path,))

    assert kinds == ["all", "tcp"]
    assert snapshot.holder(5005) == 42
    assert snapshot.socket_bound(path)
    assert snapshot.socket_holder(path) is None


@pytest.mark.parametrize(
    "pids",
    [(), (None,), (os.getpid(), 1)],
    ids=["no entry", "an entry with no pid", "two processes, not one server"],
)
def test_an_unnamed_socket_listener_has_no_holder(
    monkeypatch, socket_dir, unix_sockets, tmp_path, pids
) -> None:
    """INV-5 of LWSM-1020, for LWSM-1366's reason. Dies on the first pid seen
    being taken as the holder."""
    path = str(socket_dir / "app.sock")
    bound_unix(unix_sockets, path)
    unix_table(monkeypatch, tmp_path, (77, path))
    monkeypatch.setattr(ports_module, "_socket_inode", lambda pid, fd: "77")
    record_connections(
        monkeypatch,
        [
            FakeSocket(
                socket.AF_UNIX, socket.SOCK_STREAM, psutil.CONN_NONE, path, pid, 5
            )
            for pid in pids
        ],
    )

    snapshot = PortProbe().snapshot((path,))

    assert snapshot.socket_bound(path)
    assert snapshot.socket_holder(path) is None
