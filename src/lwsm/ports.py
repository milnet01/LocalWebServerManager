"""Socket-table inspection: the only place that knows how ports are looked at.

Core module — no Qt at all, not even QtCore (`docs/standards/coding-overrides.md § O1`).
Contract: `docs/specs/LWSM-1005-vertical-slice.md § 4.2`.
"""

from __future__ import annotations

import ipaddress
import os
import socket
import stat
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from itertools import chain
from typing import Any, Protocol

import psutil


def _answers_localhost(ip: str) -> bool:
    """Would a connection to `localhost` arrive on a socket bound to `ip`?

    The two addresses `localhost` resolves to, `127.0.0.1` and `::1`, or a
    wildcard, which accepts on every interface including loopback. The rest of
    127/8 does not: a socket on 127.0.0.2 never receives a connection sent to
    `localhost` (review-code 2026-10-08 L02-M2). A LAN address answers the
    machine's own name and not `localhost`, which is the URL Open builds
    (LWSM-1232).

    An address the stdlib cannot parse answers False. That direction is the
    conservative one for the caller that matters: the row reads `stopped`
    rather than offering an Open that reaches nothing.
    """
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return False
    # `::ffff:127.0.0.1` is a v6 object whose loopback test is False, because
    # `::1` is the v6 loopback. The embedded v4 address is what it answers on.
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        address = mapped
    return address in _LOCALHOST or address.is_unspecified


_LOCALHOST = (ipaddress.ip_address("127.0.0.1"), ipaddress.ip_address("::1"))

# The kernel's table of unix sockets, and the `Flags` bit it sets on a listener
# (`__SO_ACCEPTCON`). Read directly: psutil gives every unix socket the status
# `NONE`, so it cannot tell a listener from one only bound (LWSM-1020 § 4.3).
_UNIX_TABLE = "/proc/net/unix"
_ACCEPTING = 0x10000


class ProbeError(Exception):
    """The socket table could not be read.

    One exception type for the poll loop to handle, so a partial or failed
    read never reaches a caller looking like an empty one (INV-4b).
    """


@dataclass(frozen=True)
class PortSnapshot:
    """One socket-table reading: every listening TCP port, and who holds it,
    and the same for the unix socket paths it was asked about.

    ADR-0004 names two questions this must answer -- *what holds the effective
    port?* as well as *is anything listening?* -- and only the second was ever
    implemented, which is what made `RowView.managed` untrue (LWSM-1167).

    `holders` is deliberately PARTIAL, and its gaps are load-bearing.
    `psutil.net_connections` reports no pid for a socket owned by another user
    unless we are root, so a port can be in `listening` and absent from
    `holders`. ADR-0004 makes that the safe direction: a holder we cannot name
    is not ours, so the project reads as not-managed rather than as managed on
    a stranger's evidence.
    """

    # EVERY listening port, on any address. That is the right answer for
    # "can this port be bound?", which is what the supervisor's pre-flight
    # asks: a LAN-only listener still takes the port from a server that wants
    # to bind the wildcard.
    listening: frozenset[int]
    # Defaulted so every existing fake probe keeps constructing, and so the
    # default is "we do not know who holds this" rather than a claim.
    holders: Mapping[int, int] = field(default_factory=dict)
    # The subset of `listening` that a connection to `localhost` would reach.
    # `None` means this snapshot was built with no address information -- every
    # fake that predates LWSM-1232 -- and answers from `listening`, so a fake
    # stays exactly as expressive as it was.
    local: frozenset[int] | None = None
    # Who listens on each port on an address `localhost` does NOT reach, every
    # pid named. Not a holder of the port: `holder` stays the localhost
    # question. Read only to tell our own child it has bound, if not where
    # Open looks (LWSM-1500), and defaulted for `holders`' reason.
    elsewhere: Mapping[int, frozenset[int]] = field(default_factory=dict)
    # Of the socket paths this snapshot was asked about, the ones a server is
    # listening on, as normalised absolute paths (LWSM-1020).
    sockets: frozenset[str] = frozenset()
    # Who listens on each of those, where one process or one server can be
    # named. Partial for `holders`' reason.
    socket_holders: Mapping[str, int] = field(default_factory=dict)

    def is_bound(self, port: int) -> bool:
        """Is anything listening on `port`, on any address?

        The binding question. NOT the question a project's status asks -- see
        `answers_localhost`, which the two were sharing wrongly (LWSM-1232).
        """
        return port in self.listening

    def answers_localhost(self, port: int) -> bool:
        """Would `http://localhost:<port>/` reach something?

        The status question, and the one Open is gated behind. A process on
        192.168.1.5:5000 made an unrelated project read `running` and offered
        an Open that reached nothing.
        """
        if self.local is None:
            return port in self.listening
        return port in self.local

    def holder(self, port: int) -> int | None:
        """The pid listening on `port`, or None.

        None covers several facts on purpose: nothing is listening, another
        account's listener the kernel will not name, a listener only on an
        address `localhost` does not reach, an unnamed listener beside a named
        one, and several pids that are not one server. None of them is evidence
        that the port is ours, which is the question most callers ask.
        """
        return self.holders.get(port)

    def socket_bound(self, path: str) -> bool:
        """Is a server listening on the unix socket at `path`?"""
        return os.path.normpath(path) in self.sockets

    def socket_holder(self, path: str) -> int | None:
        """The pid listening on the unix socket at `path`, or None, which is
        no more evidence than `holder`'s None is."""
        return self.socket_holders.get(os.path.normpath(path))


# Ports from 1024 up that a browser refuses to open whatever is listening: the
# "bad port" table in the Fetch standard, fetch.spec.whatwg.org § Port blocking.
# Free by every check here, a suggestion on one would still fail at Open.
BROWSER_BLOCKED_PORTS = frozenset(
    {
        1719,
        1720,
        1723,
        2049,
        3659,
        4045,
        4190,
        5060,
        5061,
        6000,
        6566,
        6665,
        6666,
        6667,
        6668,
        6669,
        6679,
        6697,
        10080,
    }
)


def free_port(
    snapshot: PortSnapshot, avoid: Collection[int], start: int, low: int, high: int
) -> int | None:
    """The first usable port from `start` up, then from `low`, or None (LWSM-1037).
    An empty range (`low` above `high`) has none.

    Usable means in `low`..`high`, not in `avoid`, not one a browser refuses,
    and with no listener on any address: `is_bound` is the binding question.
    """
    if low > high:
        return None
    first = min(max(start, low), high)
    for port in chain(range(first, high + 1), range(low, first)):
        if (
            port not in avoid
            and port not in BROWSER_BLOCKED_PORTS
            and not snapshot.is_bound(port)
        ):
            return port
    return None


class SupportsSnapshot(Protocol):
    """What `ProjectController` needs from a probe.

    Declared so the fakes injected by INV-3, INV-11, INV-12 and INV-16 are the
    contract rather than a duck-typing workaround the annotation contradicts.
    """

    def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
        """The TCP table, and who listens on each unix socket in `sockets`."""
        ...


class PortProbe:
    """The real probe. One socket-table read per call, never one per project."""

    def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
        """One reading. With no `sockets`, only the TCP table is read, so a
        user with no unix-socket project pays nothing for them (LWSM-1020)."""
        asked = frozenset(os.path.normpath(path) for path in sockets)
        # Deliberately wider than psutil.Error, which is NOT the whole surface
        # (LWSM-1069): psutil's own _pslinux.process_inet parses /proc/net/tcp
        # unguarded, so a malformed line raises a bare RuntimeError, and
        # hidepid, an LSM or a /proc-less container raise OSError — neither of
        # which subclasses psutil.Error. This method's contract is one
        # exception type for the poll loop to handle, so anything the read
        # raises becomes a ProbeError, with the original kept as __cause__ so
        # the log can name it. The parsing is inside too: malformed output
        # raised a bare AttributeError from here (LWSM-1111).
        try:
            if not asked:
                return _tcp_snapshot(psutil.net_connections(kind="tcp"))
            return _snapshot_with_sockets(asked)
        except Exception as exc:
            raise ProbeError(
                f"could not read the socket table: {type(exc).__name__}: {exc}"
            ) from exc


def _tcp_snapshot(connections: Iterable[Any]) -> PortSnapshot:
    """The TCP half, from psutil's TCP entries.

    The laddr guard is belt-and-braces: no listening entry has a falsy laddr
    on this machine, but the field is typed as possibly empty and an
    AttributeError mid-tick would take the poll down.
    """
    listening: set[int] = set()
    local: set[int] = set()
    # Every pid seen holding a port on an address `localhost` reaches.
    # A set rather than one pid, because "two processes" and "one
    # process on two sockets" have to be told apart below.
    claimants: dict[int, set[int]] = {}
    # Ports `localhost` reaches where some listener has no pid: psutil
    # names no socket of another account's. That listener is a second
    # claimant we cannot see, so the port has no holder (LWSM-1366).
    unnamed: set[int] = set()
    # Pids on addresses `localhost` does not reach (LWSM-1500).
    elsewhere: dict[int, set[int]] = {}
    for conn in connections:
        if conn.status != psutil.CONN_LISTEN or not conn.laddr:
            continue
        port = conn.laddr.port
        listening.add(port)
        if not _answers_localhost(conn.laddr.ip):
            if conn.pid is not None:
                elsewhere.setdefault(port, set()).add(conn.pid)
            continue
        local.add(port)
        if conn.pid is not None:
            claimants.setdefault(port, set()).add(conn.pid)
        else:
            unnamed.add(port)
    # A port normally carries two listening sockets, IPv4 and IPv6,
    # belonging to one process -- one pid, no ambiguity. Two DIFFERENT
    # pids are the one server a pre-fork server is, which `_master_of`
    # names by its root. Otherwise they are possible on two loopback
    # addresses, and nothing here can say which one `localhost` reaches.
    # Taking the first made the answer depend on psutil's undocumented
    # return order (LWSM-1232); no answer is ADR-0004's safe direction,
    # the same one already taken for a holder the kernel will not name.
    holders: dict[int, int] = {}
    for port, pids in claimants.items():
        if port in unnamed:
            continue
        holder = _one_server(pids)
        if holder is not None:
            holders[port] = holder
    return PortSnapshot(
        frozenset(listening),
        holders,
        frozenset(local),
        {port: frozenset(pids) for port, pids in elsewhere.items()},
    )


def _snapshot_with_sockets(asked: frozenset[str]) -> PortSnapshot:
    """The TCP half, and which of the `asked` unix sockets are held, by whom.

    One `kind="all"` call rather than two: psutil walks every process's
    descriptors once per call (LWSM-1020 § 13). It raises on a line of the
    unix table it cannot split, which any local user can write by binding a
    path holding a newline and a space. The TCP table is then read on its own,
    and each asked socket still listening is held with nobody named, so one
    hostile path cannot freeze every project's state.

    The unix table is read first: a server that binds while psutil walks the
    processes is then missed until the next poll, where read last it would be
    held by nobody and its starting row would read `failed`.
    """
    listeners = _unix_listeners()
    holders: dict[str, int] = {}
    try:
        connections = psutil.net_connections(kind="all")
    except Exception:
        tcp: list[Any] = list(psutil.net_connections(kind="tcp"))
        bound = {
            path
            for _inode, listed in listeners
            if os.path.isabs(listed) and (path := os.path.normpath(listed)) in asked
        }
    else:
        tcp = [
            conn
            for conn in connections
            if conn.family in (socket.AF_INET, socket.AF_INET6)
            and conn.type == socket.SOCK_STREAM
        ]
        unix = [conn for conn in connections if conn.family == socket.AF_UNIX]
        bound, holders = _socket_holders(asked, listeners, unix)
    sockets = frozenset(path for path in bound if _is_socket_file(path))
    return replace(
        _tcp_snapshot(tcp),
        sockets=sockets,
        socket_holders={path: holders[path] for path in sockets & holders.keys()},
    )


def _unix_listeners() -> set[tuple[str, str]]:
    """Each listening stream socket's inode, and its path as its server bound it.

    Pairs rather than a map by inode, which a forged row could overwrite.

    Bytes, split on newlines only: a path may hold any other character, spaces
    included, so a row has at most eight fields. One with fewer has no path,
    and one starting with `@` is abstract, with no file.
    """
    listeners: set[tuple[str, str]] = set()
    with open(_UNIX_TABLE, "rb") as table:
        for line in table:
            fields = line.rstrip(b"\n").split(None, 7)
            if len(fields) < 8 or fields[7].startswith(b"@"):
                continue
            try:
                flags = int(fields[3], 16)
            except ValueError:
                continue  # the heading, or a line a path's newline forged
            if flags & _ACCEPTING and fields[4] == b"0001":
                listeners.add((os.fsdecode(fields[6]), os.fsdecode(fields[7])))
    return listeners


def _socket_holders(
    asked: frozenset[str],
    listeners: Iterable[tuple[str, str]],
    connections: Iterable[Any],
) -> tuple[set[str], dict[str, int]]:
    """The `asked` paths a listener is bound to, and the holders of those
    where one can be named, by the rules a port's holder follows.

    Listeners and holders are matched by inode: psutil gives an empty path for
    one holding a space. A path bound relatively means what it did to its
    holder, so it is joined to that process's working directory, and one with
    no holder cannot be placed.
    """
    possible = [
        (inode, path)
        for inode, path in listeners
        if not os.path.isabs(path) or os.path.normpath(path) in asked
    ]
    pids: dict[str, set[int]] = {inode: set() for inode, _path in possible}
    # No descriptor is read while nothing could match, as for a stopped server.
    for conn in connections if pids else ():
        if conn.pid is None:
            continue
        inode = _socket_inode(conn.pid, conn.fd)
        if inode in pids:
            pids[inode].add(conn.pid)

    claimants: dict[str, set[int]] = {}
    # Held by a listener psutil names no process for: a second claimant we
    # cannot see, as for a port (LWSM-1366).
    unnamed: set[str] = set()
    for inode, path in possible:
        holding = pids[inode]
        if not os.path.isabs(path):
            folder = _working_directory(_one_server(holding))
            if folder is None:
                continue
            path = os.path.join(folder, path)
        path = os.path.normpath(path)
        if path not in asked:
            continue
        claimants.setdefault(path, set()).update(holding)
        if not holding:
            unnamed.add(path)
    holders = {
        path: holder
        for path, holding in claimants.items()
        if path not in unnamed and (holder := _one_server(holding)) is not None
    }
    return set(claimants), holders


def _socket_inode(pid: int, fd: int) -> str | None:
    """The inode of the socket behind a process's descriptor, or None."""
    try:
        target = os.readlink(f"/proc/{pid}/fd/{fd}")
    except OSError:
        return None
    if not target.startswith("socket:["):
        return None
    return target.removeprefix("socket:[").removesuffix("]")


def _working_directory(pid: int | None) -> str | None:
    if pid is None:
        return None
    try:
        return psutil.Process(pid).cwd() or None
    except (OSError, psutil.Error):
        return None


def _is_socket_file(path: str) -> bool:
    """Whether a client could reach the listener: its file may have been
    deleted, and a path holding a newline can forge a row of the table."""
    try:
        return stat.S_ISSOCK(os.stat(path).st_mode)
    except OSError:
        return False


def _one_server(pids: set[int]) -> int | None:
    """The one process a set of holders stands for, or None if none does."""
    return next(iter(pids)) if len(pids) == 1 else _master_of(pids)


def _master_of(pids: set[int]) -> int | None:
    """The one process the others descend from, when they are one server.

    A pre-fork server — gunicorn or uvicorn workers, a node cluster — holds one
    socket from several processes, and psutil lists each (review-code
    2026-10-01 L3-M3). They are one server when they share a process group and
    exactly one of them has no parent among the rest. Anything else stays
    `None`, LWSM-1232's safe direction: two unrelated listeners on two loopback
    addresses are not told apart here.
    """
    try:
        groups = {os.getpgid(pid) for pid in pids}
        roots = [pid for pid in pids if psutil.Process(pid).ppid() not in pids]
    except (OSError, psutil.Error):
        return None
    if len(groups) != 1 or len(roots) != 1:
        return None
    return roots[0]
