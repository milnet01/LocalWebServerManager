"""LWSM-1020 § 4.3 — the netlink reply is read strictly, and never waited on for
long. What a real kernel answers is tested in `test_ports.py`."""

from __future__ import annotations

import socket
import struct

import pytest

from lwsm import sockdiag
from lwsm.sockdiag import Listener, SockDiagError, unix_listeners

KERNEL, SOMEBODY = (0, 0), (4242, 0)


def message(body: bytes, kind: int = 20, flags: int = 2, length: int | None = None):
    size = 16 + len(body) if length is None else length
    padding = b"\0" * (-len(body) % 4)
    return struct.pack("=IHHII", size, kind, flags, 1, 0) + body + padding


def attribute(kind: int, value: bytes, length: int | None = None) -> bytes:
    size = 4 + len(value) if length is None else length
    return struct.pack("=HH", size, kind) + value + b"\0" * (-len(value) % 4)


def one_socket(*attributes: bytes, kind: int = 1, state: int = 10) -> bytes:
    return struct.pack("=BBBBIII", 1, kind, state, 0, 77, 1, 2) + b"".join(attributes)


NAME = attribute(0, b"a\nb.sock\0")
FILE = attribute(1, struct.pack("=II", 7, 0x800021))
RQLEN = attribute(4, b"\0" * 8)
GOOD = message(one_socket(NAME, RQLEN, FILE))
FOUND = Listener(77, 7, 0x800021, b"a\nb.sock")
DONE = message(struct.pack("=i", 0), kind=3)


class FakeNetlink:
    """A netlink socket answering `replies`, then going silent."""

    replies: list[tuple[bytes, int, tuple[int, int]]] = []
    opened = 0

    def __init__(self, family: int, _kind: int, protocol: int) -> None:
        assert (family, protocol) == (socket.AF_NETLINK, 4)
        type(self).opened += 1
        self.timeout: float | None = None

    def __enter__(self) -> FakeNetlink:
        return self

    def __exit__(self, *_exc: object) -> None:
        pass

    def settimeout(self, seconds: float) -> None:
        self.timeout = seconds

    def sendto(self, _request: bytes, address: tuple[int, int]) -> None:
        assert address == KERNEL

    def recvmsg(self, _size: int):
        assert self.timeout is not None and 0 < self.timeout <= sockdiag.REPLY_SECONDS
        if not self.replies:
            raise TimeoutError("timed out")
        data, flags, sender = self.replies.pop(0)
        return data, [], flags, sender


@pytest.fixture
def netlink(monkeypatch) -> type[FakeNetlink]:
    FakeNetlink.replies = []
    FakeNetlink.opened = 0
    monkeypatch.setattr(sockdiag.socket, "socket", FakeNetlink)
    return FakeNetlink


def answer(*parts: bytes) -> list[tuple[bytes, int, tuple[int, int]]]:
    return [(part, 0, KERNEL) for part in parts]


def test_a_listing_in_several_parts_is_read_whole(netlink) -> None:
    """Listening stream sockets with a file, and nothing else: an abstract
    one has no file, and a reply from another program is not the kernel's."""
    others = [
        message(one_socket(NAME)),
        message(one_socket(NAME, FILE, kind=2)),
        message(one_socket(NAME, FILE, state=7)),
        message(b"", kind=1),
    ]
    netlink.replies = [
        (GOOD, 0, SOMEBODY),
        *answer(GOOD + b"".join(others), GOOD, DONE),
    ]

    assert unix_listeners() == [FOUND, FOUND]


@pytest.mark.parametrize(
    "reply",
    [
        b"",
        GOOD[:10],
        GOOD[:-4],
        GOOD + b"\0\0",
        message(one_socket(NAME, FILE), length=15),
        message(one_socket(NAME, FILE), length=4096),
        message(one_socket(NAME, FILE)[:9]),
        message(one_socket(NAME, attribute(1, b"", length=3))),
        message(one_socket(NAME, attribute(1, b"abcd", length=400))),
        message(one_socket(NAME, FILE) + b"\0"),
        message(one_socket(NAME, attribute(1, b"abcd"))),
        message(struct.pack("=i", -2) + b"\0" * 16, kind=2),
        message(struct.pack("=i", 0) + b"\0" * 16, kind=2),
        message(b"", kind=2),
        message(struct.pack("=i", -12), kind=3),
        message(b"", kind=4),
    ],
    ids=[
        "nothing",
        "half a header",
        "a message cut short",
        "bytes after the last message",
        "a length below its header",
        "a length past the reply",
        "half a socket",
        "an attribute length below its header",
        "an attribute length past the message",
        "a byte after the last attribute",
        "half a file",
        "an error",
        "an acknowledgement in place of a listing",
        "an error cut short",
        "a listing that failed at its end",
        "an overrun",
    ],
)
def test_a_reply_that_does_not_add_up_is_refused(netlink, reply) -> None:
    """INV-4 of LWSM-1020: raised, never answered with the part that parsed. A
    short list reads as a stopped server."""
    netlink.replies = answer(GOOD, reply, DONE)

    with pytest.raises(SockDiagError):
        unix_listeners()


def test_the_kernels_reason_is_kept(netlink) -> None:
    """A kernel built without `unix_diag` answers "No such file or directory"."""
    netlink.replies = answer(message(struct.pack("=i", -2) + b"\0" * 16, kind=2))

    with pytest.raises(OSError, match="No such file") as refused:
        unix_listeners()

    assert refused.value.errno == 2


def test_a_reply_the_buffer_cut_is_refused(netlink) -> None:
    netlink.replies = [(GOOD, socket.MSG_TRUNC, KERNEL), *answer(DONE)]

    with pytest.raises(SockDiagError):
        unix_listeners()


def test_a_poll_never_waits_long_for_the_kernel(netlink, monkeypatch) -> None:
    """INV-4 of LWSM-1020: silence, a list with no end, and one that trickles
    past the time each stop."""
    with pytest.raises(TimeoutError):
        unix_listeners()

    netlink.replies = answer(*[GOOD] * 50)
    monkeypatch.setattr(sockdiag, "REPLY_BYTES", 10 * len(GOOD))
    with pytest.raises(SockDiagError, match="too long"):
        unix_listeners()
    assert len(netlink.replies) == 39

    netlink.replies = [(GOOD, 0, SOMEBODY)] * 50
    clock = iter(step * 0.4 for step in range(100))
    monkeypatch.setattr(sockdiag.time, "monotonic", lambda: next(clock))
    with pytest.raises(SockDiagError, match="too long"):
        unix_listeners()
    assert len(netlink.replies) == 48


def test_a_listing_that_changed_is_asked_for_again(netlink) -> None:
    """The kernel marks a dump that may have missed an entry."""
    changed = message(one_socket(NAME, FILE), flags=2 | 0x10)
    netlink.replies = answer(changed, DONE, GOOD, DONE)
    assert unix_listeners() == [FOUND]
    assert netlink.opened == 2

    netlink.replies = answer(*[changed, DONE] * sockdiag.ATTEMPTS)
    with pytest.raises(SockDiagError, match="kept changing"):
        unix_listeners()
