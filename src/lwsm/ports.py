"""Socket-table inspection: the only place that knows how ports are looked at.

Core module — of Qt, only `message.py`'s marker
(`docs/standards/coding-overrides.md § O1`). Contract:
`docs/specs/LWSM-1005-vertical-slice.md § 4.2`.
"""

from __future__ import annotations

import contextlib
import ipaddress
import os
import stat
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from functools import partial
from itertools import chain
from typing import Any, Protocol

import psutil
from PySide6.QtCore import QT_TRANSLATE_NOOP

from lwsm import boundedpath, sockdiag
from lwsm.applog import get_logger
from lwsm.configfile import display_text
from lwsm.message import Message
from lwsm.service import is_user_manager

log = get_logger(__name__)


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
    # Every pid on each port `localhost` reaches that has no holder though all of
    # them are named: the workers of a server whose parent does not listen, or
    # strangers to each other. It says nothing of which; whoever reads it asks
    # about every pid (LWSM-1694).
    shared: Mapping[int, frozenset[int]] = field(default_factory=dict)
    # Of the socket paths this snapshot was asked about, the ones a server is
    # listening on, spelt as they were asked (LWSM-1020).
    sockets: frozenset[str] = frozenset()
    # Who listens on each of those, where one process or one server can be
    # named. Partial for `holders`' reason.
    socket_holders: Mapping[str, int] = field(default_factory=dict)
    # False when the unix sockets could not be read. The two fields above are
    # then empty and say nothing: a socket project is unknown, not stopped.
    sockets_read: bool = True
    # The asked paths nobody could look at: on a dead mount, say, or in a folder
    # this account may not enter. Each says as little, and the others are as read.
    sockets_unanswered: frozenset[str] = frozenset()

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

    def socket_unread(self, path: str) -> bool:
        """Whether nobody could look at `path`: not evidence that it is free."""
        return not self.sockets_read or path in self.sockets_unanswered

    def socket_bound(self, path: str) -> bool:
        """Is a server listening on the unix socket at `path`?"""
        return path in self.sockets

    def socket_holder(self, path: str) -> int | None:
        """The pid listening on the unix socket at `path`, or None, which is
        no more evidence than `holder`'s None is."""
        return self.socket_holders.get(path)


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

    def __init__(self) -> None:
        # Whether the last read of the unix sockets failed, so a kernel that
        # never answers is one line in the log and not one per poll.
        self._sockets_failed = False
        # The paths nobody could look at last time, for the same reason.
        self._unanswered: frozenset[str] = frozenset()

    def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
        """One reading. With no `sockets`, only the TCP table is read, so a
        user with no unix-socket project pays nothing for them (LWSM-1020)."""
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
            tcp = _tcp_snapshot(psutil.net_connections(kind="tcp"))
        except Exception as exc:
            raise ProbeError(
                Message(
                    QT_TRANSLATE_NOOP(
                        "Core", "could not read the socket table: %1: %2"
                    ),
                    type(exc).__name__,
                    exc,
                )
            ) from exc
        if not sockets:
            return tcp
        # Contained apart from the TCP read, whose projects it must not cost
        # their states: a sandbox or an old kernel may refuse this one.
        try:
            holders, unanswered = _socket_holders(frozenset(sockets))
        except Exception as exc:
            if not self._sockets_failed:
                log.warning(
                    "could not read the unix sockets, so projects on one read "
                    "unknown: %s",
                    display_text(f"{type(exc).__name__}: {exc}"),
                )
            self._sockets_failed = True
            return replace(tcp, sockets_read=False)
        self._sockets_failed = False
        for path in sorted(unanswered - self._unanswered):
            log.warning(
                "the socket %s could not be looked at, so its project reads unknown",
                display_text(path),
            )
        self._unanswered = unanswered
        return replace(
            tcp,
            sockets_unanswered=unanswered,
            sockets=frozenset(holders),
            socket_holders={
                path: pid for path, pid in holders.items() if pid is not None
            },
        )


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
    # process on two sockets" have to be told apart below. psutil names one
    # process for each socket, so `_first_holder` looks for its master.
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
            claimants.setdefault(port, set()).add(_first_holder(conn.pid, conn.fd))
        else:
            unnamed.add(port)
    # A port normally carries two listening sockets, IPv4 and IPv6,
    # belonging to one process -- one pid, no ambiguity. Two DIFFERENT
    # pids are one server where each has a socket of its own on the port and
    # `_master_of` names their root. Otherwise they are possible on two loopback
    # addresses, and nothing here can say which one `localhost` reaches.
    # Taking the first made the answer depend on psutil's undocumented
    # return order (LWSM-1232); no answer is ADR-0004's safe direction,
    # the same one already taken for a holder the kernel will not name.
    holders: dict[int, int] = {}
    shared: dict[int, frozenset[int]] = {}
    for port, pids in claimants.items():
        if port in unnamed:
            continue
        holder = _one_server(pids)
        if holder is not None:
            holders[port] = holder
        else:
            shared[port] = frozenset(pids)
    return PortSnapshot(
        frozenset(listening),
        holders,
        frozenset(local),
        {port: frozenset(pids) for port, pids in elsewhere.items()},
        shared,
    )


def _socket_holders(
    asked: frozenset[str],
) -> tuple[dict[str, int | None], frozenset[str]]:
    """Each `asked` path a server listens on, and who that is where one process
    or one server can be named, by the rules a port's holder follows; then the
    paths nobody could look at."""
    listeners = sockdiag.unix_listeners()
    # Within a time limit: a path on a dead mount would hold the snapshot every
    # project shares.
    answers = boundedpath.ask_all(
        {path: partial(_listening_at, path, listeners) for path in sorted(asked)}
    )
    found = {path: inodes for path, inodes in answers.items() if inodes}
    holding = _processes_holding(set().union(*found.values()))
    holders = {
        path: _one_server({pid for inode in inodes for pid in holding.get(inode, ())})
        for path, inodes in found.items()
    }
    seen = {path for path, inodes in answers.items() if inodes is not None}
    return holders, asked - seen


def _listening_at(path: str, listeners: Iterable[sockdiag.Listener]) -> set[int] | None:
    """The inodes of the listening sockets bound to the file now at `path`, or
    None where nobody could look: a folder this account may not enter, say.

    By the file and never by the name a server passed to `bind`, which any
    account can make read like `path`. A file that was deleted or replaced is
    another file, so the server bound to the old one is not here.

    A device and an inode name one file, and one file has one socket. On btrfs
    and overlayfs `stat` may give a device the kernel does not report. Its
    device for the mount is compared instead, and there two files can share an
    inode number, so the name's last part has to match as well.
    """
    try:
        file = os.open(path, os.O_PATH | os.O_CLOEXEC)
    except (FileNotFoundError, NotADirectoryError):
        return set()
    except OSError:
        return None
    try:
        found = os.fstat(file)
        if not stat.S_ISSOCK(found.st_mode):
            return set()
        # The kernel sends 32 bits of the inode.
        same_inode = [
            one for one in listeners if one.file_inode == found.st_ino & 0xFFFFFFFF
        ]
        if not same_inode:
            return set()
        device = sockdiag.kernel_device(os.major(found.st_dev), os.minor(found.st_dev))
        exact = {one.inode for one in same_inode if one.file_device == device}
        if exact:
            return exact
        mounted = _mount_device(file)
    except OSError:
        # A share may fail between the two calls: this path alone is unread.
        return None
    finally:
        os.close(file)
    if mounted == device:
        return set()
    name = os.path.basename(os.fsencode(path))
    return {
        one.inode
        for one in same_inode
        if one.file_device == mounted and os.path.basename(one.name) == name
    }


def _mount_device(file: int) -> int | None:
    """The device of the mount an open file is on, as the kernel packs it."""
    with open(f"/proc/self/fdinfo/{file}", "rb") as info:
        mount = next(
            (line.split()[1] for line in info if line.startswith(b"mnt_id:")), None
        )
    # Mount id, parent id, major:minor. A space in a path is escaped there.
    with open("/proc/self/mountinfo", "rb") as mounts:
        for line in mounts:
            fields = line.split(None, 3)
            if fields[0] == mount:
                major, minor = fields[2].split(b":")
                return sockdiag.kernel_device(int(major), int(minor))
    return None


def _processes_holding(inodes: set[int]) -> dict[int, set[int]]:
    """Each socket's inode, and every process with a descriptor of it.

    Only processes whose descriptors this account may read: the rest are
    another account's, so a socket only they hold has nobody named. With no
    `inodes`, as for a stopped project, nothing is walked.
    """
    links = {f"socket:[{inode}]": inode for inode in inodes}
    holding: dict[int, set[int]] = {}
    for entry in os.listdir("/proc") if links else ():
        if not entry.isdecimal():
            continue
        folder = f"/proc/{entry}/fd"
        try:
            descriptors = os.listdir(folder)
        except OSError:
            continue  # gone since, or not ours to read
        for descriptor in descriptors:
            try:
                inode = links.get(os.readlink(f"{folder}/{descriptor}"))
            except OSError:
                continue
            if inode is not None:
                holding.setdefault(inode, set()).add(int(entry))
    return holding


def _first_holder(pid: int, descriptor: int) -> int:
    """The topmost process above `pid` that holds the same socket, or `pid`.

    A pre-fork server, such as gunicorn or `uvicorn --workers`, shares one socket,
    and psutil names one process for it: the last it read, normally a worker. A
    worker stopped alone is started again by its master (LWSM-1655). Only a process
    of the same group that has the socket open counts, so the shell or terminal the
    server was started from never does. `pid` stands where that cannot be read."""
    first = pid
    try:
        name = os.readlink(f"/proc/{pid}/fd/{descriptor}")
        if not name.startswith("socket:"):
            # Closed since, and its number given to a file many may have open.
            return pid
        group = os.getpgid(pid)
        above = psutil.Process(pid).ppid()
        while above > 0 and os.getpgid(above) == group:
            if _has_open(above, name):
                first = above
            above = psutil.Process(above).ppid()
    except (OSError, psutil.Error):
        pass
    return first


def _has_open(pid: int, name: str) -> bool:
    """Whether one of the process's descriptors is `name`, as `/proc` spells it."""
    folder = f"/proc/{pid}/fd"
    for descriptor in os.listdir(folder):
        # One may be closed between the two reads.
        with contextlib.suppress(FileNotFoundError):
            if os.readlink(f"{folder}/{descriptor}") == name:
                return True
    return False


def _one_server(pids: set[int]) -> int | None:
    """The one process a set of holders stands for, or None if none does.

    The user's service manager keeps the socket of a service its `.socket` unit
    started, where an older systemd lets it be seen: the service is the server."""
    if len(pids) > 1:
        pids = {pid for pid in pids if not is_user_manager(pid)}
    if not pids:
        return None
    return next(iter(pids)) if len(pids) == 1 else _master_of(pids)


def _master_of(pids: set[int]) -> int | None:
    """The one process the others descend from, when they are one server.

    Several processes hold one unix socket, or each a socket of its own on one TCP
    port (review-code 2026-10-01 L3-M3). They are one server when they share a
    process group and exactly one of them has no parent among the rest. Anything
    else stays `None`, LWSM-1232's safe direction: two unrelated listeners on two
    loopback addresses are not told apart here.
    """
    try:
        groups = {os.getpgid(pid) for pid in pids}
        roots = [pid for pid in pids if psutil.Process(pid).ppid() not in pids]
    except (OSError, psutil.Error):
        return None
    if len(groups) != 1 or len(roots) != 1:
        return None
    return roots[0]
