"""LWSM-1034 INV-1, INV-2 — `health.ask` reports what a real server answers.

Every server binds port 0 and is asked for what it got
(`docs/standards/testing-overrides.md § T3`), and each is shut down in teardown
(`§ T5`).
"""

from __future__ import annotations

import http.client
import http.server
import socket
import threading
import time
from collections.abc import Iterator

import pytest

from lwsm.health import MAX_INTERIM_REPLIES, ask, ask_socket


class _Server(http.server.ThreadingHTTPServer):
    """Records each request target, and answers it from `answers`."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Recorder)
        self.seen: list[str] = []
        self.answers = {"/ok": 200, "/broken": 500, "/moved": 302}


class _Recorder(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        assert isinstance(self.server, _Server)
        self.server.seen.append(self.path)
        code = self.server.answers.get(self.path, 200)
        self.send_response(code)
        if code == 302:
            # Somewhere that answers nothing: a client that followed this would
            # report no answer instead of the 302.
            self.send_header("Location", "http://localhost:1/")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def server() -> Iterator[_Server]:
    httpd = _Server()
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def _port(httpd: _Server) -> int:
    return httpd.server_address[1]


@pytest.mark.integration
@pytest.mark.parametrize(("page", "code"), [("/ok", 200), ("/broken", 500)])
def test_the_status_code_is_what_the_server_sent(server, page, code) -> None:
    """INV-1 of LWSM-1034: a 500 is an answer, not an error."""
    assert ask(_port(server), page) == code


@pytest.mark.integration
def test_a_redirect_is_reported_and_not_followed(server) -> None:
    """INV-1 of LWSM-1034: following the 302 would reach port 1 and report None."""
    assert ask(_port(server), "/moved") == 302
    assert server.seen == ["/moved"]


@pytest.mark.integration
def test_a_closed_port_is_no_answer() -> None:
    """INV-1 of LWSM-1034: a refused connection."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    assert ask(port, "/") is None


@pytest.fixture
def raw_server() -> Iterator[tuple[int, list[bytes]]]:
    """A socket server whose single reply is set by the test; None means silence."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    replies: list[bytes] = []
    held: list[socket.socket] = []
    done = threading.Event()

    def serve() -> None:
        try:
            conn, _ = sock.accept()
        except OSError:
            return
        held.append(conn)
        conn.recv(4096)
        if replies:
            conn.sendall(replies[0])
            conn.close()
        else:
            done.wait(5)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield sock.getsockname()[1], replies
    finally:
        done.set()
        for conn in held:
            conn.close()
        sock.close()
        thread.join(timeout=5)


@pytest.mark.integration
def test_a_server_that_never_replies_is_no_answer(raw_server) -> None:
    """INV-1 of LWSM-1034: a timeout is `OSError`, and caught."""
    port, _replies = raw_server
    assert ask(port, "/", timeout=0.2) is None


@pytest.fixture
def trickling_server(request: pytest.FixtureRequest) -> Iterator[int]:
    """Sends a valid status line one byte every 0.1 s: each read is quick, so a
    per-operation timeout never fires, and the whole line takes 1.7 s. An
    indirect parameter is sent at once first."""
    prefix: bytes = getattr(request, "param", b"")
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    done = threading.Event()

    def serve() -> None:
        try:
            conn, _ = sock.accept()
        except OSError:
            return
        with conn:
            conn.recv(4096)
            conn.sendall(prefix)
            for byte in b"HTTP/1.1 200 OK\r\n\r\n":
                if done.wait(0.1):
                    return
                try:
                    conn.sendall(bytes([byte]))
                except OSError:
                    return

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield sock.getsockname()[1]
    finally:
        done.set()
        sock.close()
        thread.join(timeout=5)


@pytest.mark.integration
@pytest.mark.parametrize(
    "trickling_server",
    [b"", b"HTTP/1.1 103 Early Hints\r\nConnection: close\r\n\r\n"],
    ids=["status-line", "after-an-interim-reply-saying-close"],
    indirect=True,
)
def test_a_trickling_server_is_cut_off_at_the_deadline(trickling_server) -> None:
    """review-code 2026-10-08 L02-L5: the timeout is per socket operation, so a
    server dribbling its status line held a health thread for as long as it
    liked, and four such servers held all four. The call as a whole now ends
    at `deadline`.

    LWSM-1514: a reply saying `Connection: close` makes `http.client` drop
    `connection.sock`, so the deadline found no socket to shut down while the
    interim-reply loop read on."""
    started = time.monotonic()
    answer = ask(trickling_server, "/", timeout=0.5, deadline=0.5)
    elapsed = time.monotonic() - started

    assert answer is None
    assert elapsed < 1.2, f"held for {elapsed:.2f} s"


@pytest.mark.integration
def test_a_deadline_passed_while_connecting_still_cuts_the_call_off(
    trickling_server, monkeypatch
) -> None:
    """LWSM-1456. The deadline's timer shuts the socket down, and found none
    while name lookup or connect was still running, so it did nothing; the
    trickling reply then held the thread for as long as it liked.

    Connect is slowed past the deadline. Dies on not checking it afterwards."""
    real = http.client.HTTPConnection.connect

    def slow(self) -> None:
        time.sleep(0.6)
        real(self)

    monkeypatch.setattr(http.client.HTTPConnection, "connect", slow)
    started = time.monotonic()
    answer = ask(trickling_server, "/", timeout=0.5, deadline=0.5)
    elapsed = time.monotonic() - started

    assert answer is None
    assert elapsed < 1.2, f"held for {elapsed:.2f} s"


@pytest.mark.integration
def test_a_reply_that_is_not_http_is_no_answer(raw_server) -> None:
    """INV-1 of LWSM-1034: `BadStatusLine` is an `HTTPException`, and caught."""
    port, replies = raw_server
    replies.append(b"hello\r\n")
    assert ask(port, "/", timeout=2) is None


@pytest.mark.integration
def test_an_early_hints_reply_is_skipped_for_the_final_answer(raw_server) -> None:
    """INV-1 of LWSM-1034 (LWSM-1458): a `103 Early Hints` is interim, as a
    `100 Continue` is, so the answer is the status line that follows it.
    503 rather than 200, so a check that ignored the reply cannot pass."""
    port, replies = raw_server
    replies.append(
        b"HTTP/1.1 103 Early Hints\r\nLink: </style.css>; rel=preload\r\n\r\n"
        b"HTTP/1.1 100 Continue\r\n\r\n"
        b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\n\r\n"
    )
    assert ask(port, "/", timeout=2) == 503


@pytest.mark.integration
def test_a_server_sending_only_interim_replies_is_no_answer(raw_server) -> None:
    """LWSM-1458: interim replies are skipped up to `MAX_INTERIM_REPLIES`,
    so a server that sends nothing else is no answer rather than its 1xx."""
    port, replies = raw_server
    hint = b"HTTP/1.1 103 Early Hints\r\n\r\n"
    replies.append(hint * (MAX_INTERIM_REPLIES + 1) + b"HTTP/1.1 200 OK\r\n\r\n")
    assert ask(port, "/", timeout=2) is None


@pytest.mark.integration
def test_the_page_cannot_move_the_request_off_localhost(server) -> None:
    """INV-2 of LWSM-1034: built as a URL and parsed, this path would make
    `example.invalid` the host. As a request target it reaches the local
    server unchanged."""
    assert ask(_port(server), "@example.invalid/") == 200
    assert server.seen == ["@example.invalid/"]


# --- LWSM-1020: a project on a unix socket ------------------------------------


class _UnixServer(_Server):
    """`_Server` on a unix socket, recording each request's `Host` too."""

    address_family = socket.AF_UNIX

    def __init__(self, path: str) -> None:
        self.path = path
        self.hosts: list[str | None] = []
        super().__init__()

    def server_bind(self) -> None:
        # Not `HTTPServer`'s, which reads a host and a port off the address.
        self.socket.bind(self.path)
        self.server_name, self.server_port = "localhost", 0

    def get_request(self):
        # A unix client has no address, and the handler wants one.
        request, _ = super().get_request()
        return request, ("unix", 0)


class _UnixRecorder(_Recorder):
    def do_GET(self) -> None:
        assert isinstance(self.server, _UnixServer)
        self.server.hosts.append(self.headers["Host"])
        super().do_GET()


@pytest.fixture
def unix_server(tmp_path_factory) -> Iterator[_UnixServer]:
    # Its own short folder: a socket path holds at most 107 bytes.
    httpd = _UnixServer(str(tmp_path_factory.mktemp("s") / "app.sock"))
    httpd.RequestHandlerClass = _UnixRecorder
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


@pytest.mark.integration
@pytest.mark.parametrize(("page", "code"), [("/ok", 200), ("/broken", 500)])
def test_a_socket_health_check_reads_the_status_code(unix_server, page, code) -> None:
    """INV-10 of LWSM-1020. The `Host` is the literal name, never the path."""
    assert ask_socket(unix_server.path, page) == code
    assert unix_server.seen == [page]
    assert unix_server.hosts == ["localhost"]


@pytest.mark.integration
def test_a_socket_redirect_is_reported_and_not_followed(unix_server) -> None:
    """INV-10 of LWSM-1020: followed, the 302 would leave for port 1."""
    assert ask_socket(unix_server.path, "/moved") == 302
    assert unix_server.seen == ["/moved"]


def test_a_missing_socket_is_no_answer(tmp_path_factory) -> None:
    """INV-10 of LWSM-1020. `filterwarnings = error` also fails this on a
    socket left open by the refused connection."""
    folder = tmp_path_factory.mktemp("s")
    assert ask_socket(str(folder / "none.sock"), "/") is None
