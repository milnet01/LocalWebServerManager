"""A real local server that speaks only https, for LWSM-1632's tests.

Its certificate is made for the run by `cryptography`, which the app already
depends on, so no key is ever in the repository and no tool is needed.
"""

from __future__ import annotations

import datetime
import http.server
import socket
import ssl
import threading
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
)
from cryptography.x509.oid import NameOID

# What each kind of TLS server does when it is sent plain http; `health._answer`
# names the source of each. `closed` is Python's own TLS server, so OpenSSL's.
REFUSALS = {
    "closed": None,
    "alert": bytes((21, 3, 3, 0, 2, 2, 50)),
    "400": b"HTTP/1.0 400 Bad Request\r\n\r\n"
    b"Client sent an HTTP request to an HTTPS server.\n",
}


def make_certificate(folder: Path) -> Path:
    """A self-signed certificate for `localhost` and its key, in one file."""
    key = ec.generate_private_key(ec.SECP384R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA384())
    )
    path = folder / "localhost.pem"
    path.write_bytes(
        key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
        + certificate.public_bytes(Encoding.PEM)
    )
    return path


class TlsServer(http.server.ThreadingHTTPServer):
    """Counts plain requests, and records each page asked for over TLS."""

    def __init__(self, certificate: Path, refusal: str = "closed") -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(certificate)
        self.refusal = REFUSALS[refusal]
        self.stalls = 0  # how many handshakes to leave unanswered first
        self.plain = 0
        self.handshakes = 0
        self.pages: list[str] = []
        self.headers: list[dict[str, str]] = []
        self.code = 200
        self._thread = threading.Thread(target=self.serve_forever, daemon=True)
        self._thread.start()

    @property
    def port(self) -> int:
        return self.server_address[1]

    def finish_request(self, request, client_address) -> None:
        first = request.recv(1, socket.MSG_PEEK)
        if first == b"\x16" and self.stalls > 0:
            self.stalls -= 1
            while request.recv(4096):
                pass  # until the client gives up
            return
        if first == b"\x16":  # a TLS handshake record
            with self.context.wrap_socket(request, server_side=True) as secure:
                self.handshakes += 1
                super().finish_request(secure, client_address)
            return
        self.plain += 1
        if self.refusal is not None:
            request.recv(4096)
            request.sendall(self.refusal)
            return
        try:
            self.context.wrap_socket(request, server_side=True).close()
        except ssl.SSLError:
            pass  # "http request", and OpenSSL closes the connection

    def handle_error(self, request, client_address) -> None:
        pass  # a client that left after the handshake, which is Open's question

    def stop(self) -> None:
        self.shutdown()
        self.server_close()
        self._thread.join(timeout=5)


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        assert isinstance(self.server, TlsServer)
        self.server.pages.append(self.path)
        self.server.headers.append(dict(self.headers))
        self.send_response(self.server.code)
        self.send_header("Set-Cookie", "session=1")
        if self.server.code == 302:
            self.send_header("Location", "http://localhost:1/")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        pass
