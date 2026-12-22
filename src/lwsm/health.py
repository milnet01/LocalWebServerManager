"""Asking a running site for one page, and whether it speaks http or https: the
only place this app makes a request to a project.

Core module — no Qt at all, not even QtCore (`docs/standards/coding-overrides.md § O1`).
Contracts: `docs/specs/LWSM-1034-health-check.md § 4.1`, and
`docs/specs/LWSM-1020-unix-socket-servers.md § 4.7` for `ask_socket`.
"""

from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
import threading
import time
from dataclasses import dataclass

from lwsm import __version__

# Per socket operation: `http.client` applies it to the connect and to each
# read, so a server trickling its status line resets it with every byte.
HEALTH_TIMEOUT_SECONDS = 2.0
# For the whole call. Without it four trickling servers held all four health
# threads for as long as they liked (review-code 2026-10-08 L02-L5).
HEALTH_DEADLINE_SECONDS = 5.0
# Interim replies skipped before the call gives up with no answer. Each read
# is still under the per-socket timeout, and the whole call under the deadline.
MAX_INTERIM_REPLIES = 10
# How long Open waits for each step of `speaks_https`. Short, because the user is
# waiting for a browser: a TLS server refuses plain http as soon as it reads it,
# so a silent server is almost always a slow http one.
OPEN_TIMEOUT_SECONDS = 0.5

# How a TLS alert record begins: its type, 21, then the major version (RFC 8446
# §§ 5.1 and 6). `http.client` hands the line over as latin-1 text.
_TLS_ALERT = "\x15\x03"
# OpenSSL's reason when the first bytes sent back to a ClientHello are no TLS
# record: "Doesn't look like TLS" in ssl/record/methods/tlsany_meth.c (3.5, read
# 2026-12-22). A closed connection and a TLS alert each have a reason of their own.
_NOT_TLS = "WRONG_VERSION_NUMBER"

_USER_AGENT = f"LocalWebServerManager/{__version__} health check"


@dataclass(frozen=True)
class Reply:
    """What `ask` learned from one server."""

    code: int | None  # None: no HTTP answer
    https: bool | None  # what the server speaks; None: no clear answer


def ask(
    port: int,
    path: str,
    *,
    https: bool | None = None,
    timeout: float = HEALTH_TIMEOUT_SECONDS,
    deadline: float = HEALTH_DEADLINE_SECONDS,
) -> Reply:
    """GET `path` from localhost:`port`, over TLS where the server wants it.

    `https` is what this server is already known to speak. When it is None the
    request goes in plain http, and only a reply that a TLS server gives
    (`_answer`) is followed by a second one over TLS, so an ordinary server sees
    one plain request. If the handshake then fails, the first answer's code
    stands. `deadline` bounds both together.
    """
    ends = time.monotonic() + deadline
    code: int | None = None
    if not https:
        plain = http.client.HTTPConnection("localhost", port, timeout=timeout)
        code, wants_tls = _answer(plain, path, deadline)
        if https is False or not wants_tls:
            return Reply(code, None if code is None else False)
    left = ends - time.monotonic()
    if left <= 0:
        return Reply(code, None)
    secure = _TlsConnection(port, timeout)
    secure_code, _ = _answer(secure, path, left)
    return Reply(secure_code if secure.https else code, secure.https)


def speaks_https(port: int, *, timeout: float = OPEN_TIMEOUT_SECONDS) -> bool | None:
    """Whether localhost:`port` speaks https, for Open; None for no clear answer.

    The plain request is `ask`'s, for `/`, the page Open is about to load. A TLS
    server is asked for no page: its handshake is the answer.
    """
    plain = http.client.HTTPConnection("localhost", port, timeout=timeout)
    code, wants_tls = _answer(plain, "/", timeout)
    if wants_tls:
        secure = _TlsConnection(port, timeout)
        try:
            secure.connect()
        except OSError:
            pass  # `https` says what the failure showed
        finally:
            secure.close()
        return secure.https
    return None if code is None else False


class _TlsConnection(http.client.HTTPConnection):
    """An HTTP connection to localhost over TLS, whose certificate is NOT checked.

    A server on this computer usually has a self-signed certificate, which no
    check would pass, and the request carries nothing secret: no cookie, no
    password, and its reply is only a status code. That holds for this computer
    alone, so a peer that is not a loopback address is refused before the
    handshake, wherever the name `localhost` led.
    """

    # What the handshake showed. True: it succeeded. False: the reply was no TLS
    # record. None: anything else, such as a server too busy to finish it, which
    # must not be taken for an http server.
    https: bool | None = None

    def __init__(self, port: int, timeout: float) -> None:
        super().__init__("localhost", port, timeout=timeout)

    def connect(self) -> None:
        super().connect()
        if not _is_loopback(self.sock.getpeername()[0]):
            raise OSError("not a loopback address, so its certificate matters")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        # The handshake is a separate step so that `_shut_down` can find its socket.
        self.sock = secure = context.wrap_socket(
            self.sock, server_hostname="localhost", do_handshake_on_connect=False
        )
        try:
            secure.do_handshake()
        except ssl.SSLError as exc:
            if exc.reason == _NOT_TLS:
                self.https = False
            raise
        self.https = True


def _is_loopback(address: str) -> bool:
    return ipaddress.ip_address(address).is_loopback


def ask_socket(
    socket_path: str,
    path: str,
    *,
    timeout: float = HEALTH_TIMEOUT_SECONDS,
    deadline: float = HEALTH_DEADLINE_SECONDS,
) -> int | None:
    """`ask`, over the unix socket at `socket_path` (LWSM-1020)."""
    code, _ = _answer(_SocketConnection(socket_path, timeout), path, deadline)
    return code


class _SocketConnection(http.client.HTTPConnection):
    """An HTTP connection over a unix socket. Its host is the literal
    `localhost`, which is all the `Host` header says; no name is looked up."""

    def __init__(self, socket_path: str, timeout: float) -> None:
        super().__init__("localhost", timeout=timeout)
        self._socket_path = socket_path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.settimeout(self.timeout)
            sock.connect(self._socket_path)
        except BaseException:
            sock.close()
            raise
        self.sock = sock


def _answer(
    connection: http.client.HTTPConnection, path: str, deadline: float
) -> tuple[int | None, bool]:
    """The status code `connection` answers a GET of `path` with, or None; and
    whether a plain request was answered as a TLS server answers one.

    `http.client`, not `urllib`: it follows no redirect, so a 302 is reported
    rather than obeyed and the request cannot leave the project's server; and a
    4xx or 5xx is an answer, where `urlopen` raises. `path` is the request
    target only, so it cannot change the host — the registry has already
    refused anything not shaped like a path (`registry.health_path_ok`).

    None covers a refused or reset connection, a timeout (all `OSError`), a
    reply that is not HTTP (`HTTPException`), a server sending more than
    `MAX_INTERIM_REPLIES` interim replies, and a call still unanswered at
    `deadline`, whose socket is shut down so the blocked read returns. Anything
    else is a defect and propagates, so the caller can log it.

    A TLS server sent plain http does one of three things (sources read
    2026-12-22): it closes the connection with no reply (OpenSSL 3.5,
    ssl/record/methods/tlsany_meth.c; Node 24, lib/https.js), sends a TLS alert
    (rustls 0.23, rustls/src/conn.rs), or replies `400` with a sentence in the
    body (nginx 1.29, src/http/ngx_http_special_response.c; Apache httpd 2.4,
    modules/ssl/ssl_engine_kernel.c; Go 1.25, src/net/http/server.go). The body
    is never read, so any `400` counts: the handshake that follows decides.
    """
    fired = threading.Event()
    held: list[socket.socket] = []
    cutoff = threading.Timer(deadline, _shut_down, args=(connection, held, fired))
    cutoff.daemon = True
    cutoff.start()
    try:
        connection.connect()
        if connection.sock is not None:
            held.append(connection.sock)
        if fired.is_set():
            # The deadline passed during name lookup or connect, when there
            # was no socket yet to shut down (LWSM-1456).
            return None, False
        connection.request(
            "GET", path, headers={"User-Agent": _USER_AGENT, "Connection": "close"}
        )
        # The status line is the answer; the body is never read.
        code = _final_status(connection.getresponse())
        return code, code == http.client.BAD_REQUEST
    except (OSError, http.client.HTTPException) as exc:
        # Only after connecting, and not when our own deadline cut the call off.
        reached = bool(held) and not fired.is_set()
        return None, reached and _closed_or_alerted(exc)
    finally:
        cutoff.cancel()
        connection.close()


def _closed_or_alerted(exc: Exception) -> bool:
    """Whether `exc` is a connection the server closed, or a TLS alert record."""
    if isinstance(exc, http.client.BadStatusLine):
        # Checked first: a connection closed with no reply is one of these too.
        if str(exc.args[0]).startswith(_TLS_ALERT):
            return True
    return isinstance(exc, ConnectionError)


def _final_status(response: http.client.HTTPResponse) -> int | None:
    """The first status that is not interim, read off the same stream.

    `http.client` skips only `100 Continue`, so a `103 Early Hints`
    (RFC 8297) would be reported as the answer (LWSM-1458). A 1xx has no
    body, so the next status line follows its headers at once; a new
    `HTTPResponse` over the same buffered reader parses it, since a second
    `makefile` would lose what the first has already buffered. 101 is left
    as the answer: it ends HTTP on the connection, so nothing follows it.

    Each interim reply hands its reader on (`fp = None`): a reply that is
    closed or collected closes its reader, and the next reply reads from it.
    """
    for _ in range(MAX_INTERIM_REPLIES):
        status = response.status
        if not 100 <= status < 200 or status == 101:
            return status
        stream = response.fp
        response.fp = None  # type: ignore[assignment]  # None: how the stdlib marks it closed
        response = http.client.HTTPResponse(_SameStream(stream), method="GET")  # type: ignore[arg-type]
        response.begin()
    return None


class _SameStream:
    """Hands `HTTPResponse` the reader it already has instead of a new one."""

    def __init__(self, stream: object) -> None:
        self._stream = stream

    def makefile(self, _mode: str) -> object:
        return self._stream


def _shut_down(
    connection: http.client.HTTPConnection,
    held: list[socket.socket],
    fired: threading.Event,
) -> None:
    """Unblock a read past the deadline. `shutdown`, not `close`: a read
    blocked in another thread returns at once only on a shutdown. `fired`
    tells `ask` the deadline passed, for a connect that had no socket yet.

    `held` is the socket `ask` kept after connecting. A reply saying
    `Connection: close` makes `http.client` set `connection.sock` to None,
    while `_final_status` reads on through the response's reader, which still
    holds the descriptor open (LWSM-1514).
    """
    fired.set()
    sock = held[0] if held else connection.sock
    if sock is None:
        return
    try:
        # The plain socket's own method: `SSLSocket.shutdown` also drops the TLS
        # state that the blocked read is using.
        socket.socket.shutdown(sock, socket.SHUT_RDWR)
    except OSError:
        pass  # already closed or never connected: nothing is waiting
