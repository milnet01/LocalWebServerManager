"""The kernel's list of listening unix sockets, over netlink `sock_diag`.

Core module — no Qt at all, not even QtCore (`docs/standards/coding-overrides.md § O1`).
Contract: `docs/specs/LWSM-1020-unix-socket-servers.md § 4.3`.

Not `/proc/net/unix`: that prints a socket's name raw, so a name holding a
newline forges a line of the table. A netlink reply gives every name its
length. It needs no privilege, and lists this network namespace's sockets only.

The layouts and numbers are the kernel's: `linux/netlink.h`,
`linux/sock_diag.h` and `linux/unix_diag.h`. Everything is host byte order.
"""

from __future__ import annotations

import os
import socket
import struct
import time
from collections.abc import Iterator
from typing import NamedTuple

NETLINK_SOCK_DIAG = 4
SOCK_DIAG_BY_FAMILY = 20
NLMSG_NOOP, NLMSG_ERROR, NLMSG_DONE = 1, 2, 3
NLM_F_REQUEST, NLM_F_DUMP_INTR, NLM_F_DUMP = 0x01, 0x10, 0x300
UDIAG_SHOW_NAME, UDIAG_SHOW_VFS = 0x1, 0x2
UNIX_DIAG_NAME, UNIX_DIAG_VFS = 0, 1
# `TCP_LISTEN`, which the kernel uses for unix sockets too.
LISTENING = 10

NLMSGHDR = struct.Struct("=IHHII")  # length, type, flags, sequence, port
NLATTR = struct.Struct("=HH")  # length, type
# family, protocol, pad, states, inode, show, cookie
UNIX_DIAG_REQ = struct.Struct("=BBHIIIII")
# family, type, state, pad, inode, cookie
UNIX_DIAG_MSG = struct.Struct("=BBBBIII")
UNIX_DIAG_VFS_DATA = struct.Struct("=II")  # inode, device
ERROR_CODE = struct.Struct("=i")

# A poll waits this long in all, so it is bounded however many sockets exist:
# the kernel answers at once, and a listing past the size is refused whole.
REPLY_SECONDS = 1.0
REPLY_BYTES = 16 * 1024 * 1024
# A dump the kernel says changed under it is asked for again this many times.
ATTEMPTS = 3


class SockDiagError(OSError):
    """The list could not be had, or could not be trusted whole."""


class Listener(NamedTuple):
    """One listening stream socket bound to a file."""

    # The socket's own inode, as `/proc/<pid>/fd` links name it.
    inode: int
    # The file it is bound to. The kernel sends the low 32 bits of its inode,
    # and its filesystem's device as `kernel_device` packs one.
    file_inode: int
    file_device: int
    # As its server passed it to `bind`: maybe relative, and only a label.
    name: bytes


def kernel_device(major: int, minor: int) -> int:
    """A device number packed as the kernel holds it, which is not `st_dev`."""
    return (major << 20 | minor) & 0xFFFFFFFF


def unix_listeners() -> list[Listener]:
    """Every listening stream socket bound to a file. Raises `OSError`."""
    deadline = time.monotonic() + REPLY_SECONDS
    for _attempt in range(ATTEMPTS):
        found = _dump(deadline)
        if found is not None:
            return found
    raise SockDiagError("the list kept changing while it was read")


def _dump(deadline: float) -> list[Listener] | None:
    """One listing, or None when it changed while the kernel wrote it."""
    request = UNIX_DIAG_REQ.pack(
        socket.AF_UNIX,
        0,
        0,
        1 << LISTENING,
        0,
        UDIAG_SHOW_NAME | UDIAG_SHOW_VFS,
        0,
        0,
    )
    header = NLMSGHDR.pack(
        NLMSGHDR.size + len(request),
        SOCK_DIAG_BY_FAMILY,
        NLM_F_REQUEST | NLM_F_DUMP,
        1,
        0,
    )
    found: list[Listener] = []
    changed = False
    received = 0
    with socket.socket(
        socket.AF_NETLINK, socket.SOCK_RAW | socket.SOCK_CLOEXEC, NETLINK_SOCK_DIAG
    ) as asking:
        asking.settimeout(REPLY_SECONDS)
        asking.sendto(header + request, (0, 0))
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SockDiagError("the list took too long")
            asking.settimeout(remaining)
            data, _ancillary, flags, sender = asking.recvmsg(65536)
            if sender[0] != 0:
                continue  # not from the kernel
            received += len(data)
            if flags & socket.MSG_TRUNC or received > REPLY_BYTES or not data:
                raise SockDiagError("a reply was cut short, or the list is too long")
            for kind, message_flags, body in _messages(data):
                changed = changed or bool(message_flags & NLM_F_DUMP_INTR)
                if kind in (NLMSG_DONE, NLMSG_ERROR):
                    _refuse_error(kind, body)
                    return None if changed else found
                if kind == NLMSG_NOOP:
                    continue
                if kind != SOCK_DIAG_BY_FAMILY:
                    raise SockDiagError(f"an unexpected message of type {kind}")
                listener = _listener(body)
                if listener is not None:
                    found.append(listener)


def _refuse_error(kind: int, body: bytes) -> None:
    """Raise unless this last message says the listing is complete."""
    if len(body) < ERROR_CODE.size:
        if kind == NLMSG_DONE:
            return  # the status is optional
        raise SockDiagError("an error reply was cut short")
    (code,) = ERROR_CODE.unpack_from(body)
    if code or kind == NLMSG_ERROR:
        raise SockDiagError(-code, os.strerror(-code) if code else "no listing")


def _messages(data: bytes) -> Iterator[tuple[int, int, bytes]]:
    """Each message's type, flags and body."""
    for start, length in _records(data, NLMSGHDR, "I"):
        _length, kind, flags, _sequence, _port = NLMSGHDR.unpack_from(data, start)
        yield kind, flags, data[start + NLMSGHDR.size : start + length]


def _records(
    data: bytes, header: struct.Struct, length: str
) -> Iterator[tuple[int, int]]:
    """Where each length-first record of `data` starts, and how long it is.

    Messages and attributes share this shape: the length counts the header,
    and each record is padded to four bytes. A length that does not fit the
    data means nothing after it can be placed, so the listing is refused.
    """
    start = 0
    while start < len(data):
        if len(data) - start < header.size:
            raise SockDiagError("a reply ends inside a record")
        (size,) = struct.unpack_from("=" + length, data, start)
        if not header.size <= size <= len(data) - start:
            raise SockDiagError("a record's length does not fit its reply")
        yield start, size
        start += (size + 3) & ~3


def _listener(body: bytes) -> Listener | None:
    """The socket one message describes, or None for one bound to no file."""
    if len(body) < UNIX_DIAG_MSG.size:
        raise SockDiagError("a socket's record was cut short")
    family, kind, state, _pad, inode, _cookie0, _cookie1 = UNIX_DIAG_MSG.unpack_from(
        body
    )
    if (family, kind, state) != (socket.AF_UNIX, socket.SOCK_STREAM, LISTENING):
        return None
    attributes = body[UNIX_DIAG_MSG.size :]
    name = b""
    vfs: tuple[int, int] | None = None
    for start, length in _records(attributes, NLATTR, "H"):
        _length, attribute = NLATTR.unpack_from(attributes, start)
        value = attributes[start + NLATTR.size : start + length]
        if attribute == UNIX_DIAG_NAME:
            name = value.split(b"\0", 1)[0]
        elif attribute == UNIX_DIAG_VFS:
            if len(value) < UNIX_DIAG_VFS_DATA.size:
                raise SockDiagError("a socket's file was cut short")
            vfs = UNIX_DIAG_VFS_DATA.unpack_from(value)
    if vfs is None:
        return None  # abstract, or bound to nothing
    return Listener(inode, *vfs, name)
