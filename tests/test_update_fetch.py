"""LWSM-1548 — the self-update's requests, driven without a network.

INV-6, INV-10 and INV-11 of `docs/specs/LWSM-1548-appimage-self-update.md`.
Every handler is fed injected status, final URL and byte chunks; `start()` is
never called on a URL that would leave the machine.
"""

from __future__ import annotations

import base64
import os
import socket
import tempfile
import threading
import time
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from lwsm import update, update_fetch, update_key
from lwsm.update import Release
from lwsm.update_fetch import Download, UpdateCheck, UpdateInstaller

HTTPS = "https://github.invalid/asset"


class Outcome:
    """Every signal a `Download` emits, recorded."""

    def __init__(self, download: Download) -> None:
        self.finished: list[bytes] = []
        self.failed: list[str] = []
        download.finished.connect(self.finished.append)
        download.failed.connect(self.failed.append)


def _over_cap(download: Download, cap: int) -> None:
    """One byte over `cap`, in two chunks, with no Content-Length anywhere."""
    download.receive(b"a" * cap)
    download.receive(b"b")


# INV-10


@pytest.mark.parametrize(
    ("cap", "exact"),
    [(update_fetch.LIST_CAP, None), (update_fetch.SIGNATURE_CAP, None)],
    ids=["list", "signature"],
)
def test_a_read_one_byte_over_its_cap_is_aborted(cap: int, exact) -> None:
    download = Download(HTTPS, cap, exact=exact)
    seen = Outcome(download)

    _over_cap(download, cap)
    download.complete(error=False, status=200, final_url=HTTPS)

    assert seen.failed == [update_fetch.TOO_LARGE]
    assert seen.finished == []
    assert download._buffer == bytearray()


def test_a_full_page_of_the_largest_measured_release_fits_the_list_cap() -> None:
    """LWSM-1583. A page of 30 releases could outgrow LIST_CAP, and an
    over-cap list offers no update at all. Measured 2026-12-05: v0.1.0 is
    the largest release object in the list, 83,245 bytes of JSON.

    Dies on a page size that a run of such releases would push over the cap."""
    per_page = int(update_fetch.RELEASES_URL.rsplit("per_page=", 1)[1])
    largest_measured = 83_245
    assert per_page * largest_measured < update_fetch.LIST_CAP


def test_the_caps_are_the_specified_sizes() -> None:
    assert update_fetch.LIST_CAP == 1024 * 1024
    assert update_fetch.SIGNATURE_CAP == 1024
    assert update_fetch.APPIMAGE_CAP == 256 * 1024 * 1024


def test_the_appimage_download_is_aborted_past_its_cap(monkeypatch) -> None:
    """The AppImage's own download, built by the installer. Its cap is shrunk
    for the test, because filling 256 MiB to prove one byte more is refused
    costs that much memory on every run; the value is pinned above."""
    monkeypatch.setattr(update_fetch, "APPIMAGE_CAP", 4096)
    monkeypatch.setattr(Download, "start", lambda self: None)
    installer = UpdateInstaller(_release(), "/nonexistent/app.AppImage")
    failures: list[tuple[str, str]] = []
    installer.failed.connect(lambda kind, detail: failures.append((kind, detail)))

    installer.on_signature(bytes(64))
    appimage = installer._active
    assert appimage is not None
    _over_cap(appimage, 4096)

    assert failures == [(update_fetch.INSTALL_INCOMPLETE, update_fetch.TOO_LARGE)]
    assert appimage._buffer == bytearray()


def test_a_signature_must_be_exactly_64_bytes() -> None:
    for size in (63, 65):
        download = Download(HTTPS, update_fetch.SIGNATURE_CAP, exact=64)
        seen = Outcome(download)
        download.receive(bytes(size))
        download.complete(error=False, status=200, final_url=HTTPS)
        assert seen.failed == [update_fetch.WRONG_SIZE]
        assert seen.finished == []
    download = Download(HTTPS, update_fetch.SIGNATURE_CAP, exact=64)
    seen = Outcome(download)
    download.receive(bytes(64))
    download.complete(error=False, status=200, final_url=HTTPS)
    assert seen.finished == [bytes(64)]


# INV-11


def test_an_http_url_never_reaches_a_request() -> None:
    download = Download("http://github.invalid/asset", update_fetch.LIST_CAP)
    seen = Outcome(download)

    download.start()

    assert seen.failed == [update_fetch.INSECURE]
    assert download._manager is None


def test_a_reply_that_ended_on_http_is_refused() -> None:
    download = Download(HTTPS, update_fetch.LIST_CAP)
    seen = Outcome(download)

    download.receive(b"[]")
    download.complete(
        error=False, status=200, final_url="http://objects.github.invalid/asset"
    )

    assert seen.failed == [update_fetch.INSECURE]
    assert seen.finished == []
    assert download._buffer == bytearray()


def test_an_error_or_a_non_200_status_is_unreachable() -> None:
    for error, status in ((True, None), (False, 403), (False, 404), (False, None)):
        download = Download(HTTPS, update_fetch.LIST_CAP)
        seen = Outcome(download)
        download.receive(b"[]")
        download.complete(error=error, status=status, final_url=HTTPS)
        assert seen.failed == [update_fetch.UNREACHABLE]
        assert seen.finished == []


@pytest.mark.gui
def test_why_a_request_failed_is_in_the_app_log(qtbot, caplog) -> None:
    """LWSM-1672. Offline, refused and rate-limited all read "unreachable"."""
    with socket.socket() as held:  # bound and not listening, so it refuses
        held.bind(("127.0.0.1", 0))
        url = f"https://127.0.0.1:{held.getsockname()[1]}/asset"
        download = Download(url, update_fetch.LIST_CAP)
        seen = Outcome(download)

        download.start()
        qtbot.waitUntil(lambda: bool(seen.failed), timeout=5000)

        assert seen.failed == [update_fetch.UNREACHABLE]
        assert f"{url}: no answer to use: HTTP status None" in caplog.text
        assert "ConnectionRefusedError" in caplog.text


# The release-list check's reading of a reply (feeds INV-15's wording).


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (b"not json", ("failed", update_fetch.CHECK_UNREADABLE)),
        (b'{"message": "rate limited"}', ("failed", update_fetch.CHECK_UNREADABLE)),
        (b"\xff\xfe", ("failed", update_fetch.CHECK_UNREADABLE)),
        (b"[]", ("found", [])),
        (b"[" * 200_000, ("failed", update_fetch.CHECK_UNREADABLE)),
    ],
    ids=["not-json", "object", "not-utf8", "empty-list", "too-deep"],
)
def test_the_check_reads_only_a_list(body: bytes, expected) -> None:
    check = UpdateCheck()
    got: list[tuple[str, object]] = []
    check.found.connect(lambda releases: got.append(("found", releases)))
    check.failed.connect(lambda why: got.append(("failed", why)))

    check.download.receive(body)
    check.download.complete(error=False, status=200, final_url=HTTPS)

    assert got == [expected]


def test_a_refused_check_is_unreachable() -> None:
    check = UpdateCheck()
    got: list[str] = []
    check.failed.connect(got.append)

    check.download.complete(error=True, status=403, final_url=HTTPS)

    assert got == [update_fetch.CHECK_UNREACHABLE]


# INV-6


def _release() -> Release:
    name = "https://github.invalid/LocalWebServerManager-0.6.0-x86_64.AppImage"
    return Release((0, 6, 0), "", name, name + ".sig", 10)


@pytest.fixture
def signing_key(monkeypatch) -> Ed25519PrivateKey:
    key = Ed25519PrivateKey.generate()
    raw = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    monkeypatch.setattr(
        update_key, "RELEASE_PUBLIC_KEY_B64", base64.b64encode(raw).decode()
    )
    return key


@pytest.fixture
def target(tmp_path: Path) -> Path:
    path = tmp_path / "LocalWebServerManager-0.5.1-x86_64.AppImage"
    path.write_bytes(b"old app")
    path.chmod(0o755)
    return path


def _listing(*folders: str | Path) -> list[set[str]]:
    return [set(os.listdir(folder)) for folder in folders]


@pytest.mark.gui
def test_nothing_reaches_the_disk_before_verify_returns(
    qtbot, monkeypatch, signing_key, target: Path
) -> None:
    monkeypatch.setattr(Download, "start", lambda self: None)
    # A private temp folder, so parallel tests writing to /tmp cannot change
    # the listing; code using `tempfile` lands here all the same.
    private_tmp = target.parent / "tmp"
    private_tmp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(private_tmp))
    folders = (target.parent, tempfile.gettempdir())
    before = _listing(*folders)
    during: list[list[set[str]]] = []
    real_verify = update.verify

    def watching_verify(data: bytes, signature: bytes, version: str) -> None:
        during.append(_listing(*folders))
        real_verify(data, signature, version)

    monkeypatch.setattr(update, "verify", watching_verify)
    installer = UpdateInstaller(_release(), str(target))
    done: list[Path] = []
    installer.installed.connect(done.append)
    data = b"new app bytes"

    installer.on_signature(signing_key.sign(update.signed_message(data, "0.6.0")))
    installer.on_appimage(data)

    # On a worker since LWSM-1592: the result arrives as the signal.
    qtbot.waitUntil(lambda: done == [target], timeout=5000)
    assert during == [before]
    assert target.read_bytes() == data


@pytest.mark.gui
def test_installing_does_not_hold_the_window_while_it_writes(
    qtbot, monkeypatch, signing_key, target: Path
) -> None:
    """LWSM-1592 (review row 09.7). `verify` and `install` ran in the reply's
    slot on the GUI thread, so the window froze for a write of about 50 MB
    and nothing in it could be pressed. They run on a worker now, and the
    result comes back as the same signals.

    Dies on writing inside `on_appimage`."""
    release = threading.Event()
    real_install = update.install

    def slow_install(data: bytes, appimage: str) -> Path:
        release.wait(timeout=10)
        return real_install(data, appimage)

    monkeypatch.setattr(update, "install", slow_install)
    # No real download: one that failed first ended the install, so the
    # result was dropped (CI run 47494984410, where it failed fast).
    monkeypatch.setattr(Download, "start", lambda self: None)
    installer = UpdateInstaller(_release(), str(target))
    done: list[Path] = []
    installer.installed.connect(done.append)
    failures: list[tuple[str, str]] = []
    installer.failed.connect(lambda kind, detail: failures.append((kind, detail)))
    downloaded: list[None] = []
    installer.downloaded.connect(lambda: downloaded.append(None))
    data = b"new app bytes"
    installer.on_signature(signing_key.sign(update.signed_message(data, "0.6.0")))
    assert not downloaded

    started = time.monotonic()
    try:
        installer.on_appimage(data)
        assert time.monotonic() - started < 2, "the write held the GUI thread"
        assert len(downloaded) == 1, "Cancel would stay, and stop nothing"
    finally:
        release.set()
    qtbot.waitUntil(lambda: bool(done or failures), timeout=5000)
    assert failures == [] and done == [target]
    assert target.read_bytes() == data


@pytest.mark.gui
def test_a_signature_that_fails_never_installs(
    qtbot, monkeypatch, signing_key, target: Path
) -> None:
    monkeypatch.setattr(Download, "start", lambda self: None)
    installs: list[object] = []
    monkeypatch.setattr(update, "install", lambda *a: installs.append(a))
    installer = UpdateInstaller(_release(), str(target))
    failures: list[tuple[str, str]] = []
    installer.failed.connect(lambda kind, detail: failures.append((kind, detail)))
    data = b"new app bytes"

    other = Ed25519PrivateKey.generate()
    installer.on_signature(other.sign(update.signed_message(data, "0.6.0")))
    installer.on_appimage(data)

    qtbot.waitUntil(lambda: bool(failures), timeout=5000)
    assert failures == [(update_fetch.INSTALL_UNVERIFIED, "")]
    assert installs == []
    assert target.read_bytes() == b"old app"


def test_a_cancelled_download_installs_nothing(
    monkeypatch, signing_key, target: Path
) -> None:
    monkeypatch.setattr(Download, "start", lambda self: None)
    installer = UpdateInstaller(_release(), str(target))
    failures: list[tuple[str, str]] = []
    installer.failed.connect(lambda kind, detail: failures.append((kind, detail)))

    installer.start()
    installer.cancel()

    assert failures == [(update_fetch.INSTALL_INCOMPLETE, update_fetch.CANCELLED)]
    assert target.read_bytes() == b"old app"


@pytest.mark.gui
def test_a_check_of_the_signature_that_breaks_never_installs_and_is_told(
    qtbot, monkeypatch, signing_key, target: Path, caplog
) -> None:
    """LWSM-1640 (review 12.5). Only a refusal was reported, so the dialog waited for
    ever on anything else.

    Dies on letting the exception end the worker."""
    monkeypatch.setattr(Download, "start", lambda self: None)

    def broken(*_args) -> None:
        raise MemoryError("no room")

    monkeypatch.setattr(update, "verify", broken)
    installer = UpdateInstaller(_release(), str(target))
    failures: list[tuple[str, str]] = []
    installer.failed.connect(lambda kind, detail: failures.append((kind, detail)))
    installer.on_signature(b"x" * 64)
    installer.on_appimage(b"new app bytes")

    qtbot.waitUntil(lambda: bool(failures), timeout=5000)
    assert failures == [(update_fetch.INSTALL_UNVERIFIED, "")]
    assert target.read_bytes() == b"old app"
    assert "update 0.6.0 could not be verified" in caplog.text


@pytest.mark.gui
def test_an_update_that_is_not_installed_is_in_the_app_log(
    qtbot, monkeypatch, signing_key, target: Path, caplog
) -> None:
    """LWSM-1640 (review 12.3): a folder that cannot be written, and a download."""
    monkeypatch.setattr(Download, "start", lambda self: None)

    def refuse(_data, _appimage) -> Path:
        raise update.UpdateInstallError(target.parent)

    monkeypatch.setattr(update, "install", refuse)
    data = b"new app bytes"
    installer = UpdateInstaller(_release(), str(target))
    failures: list[str] = []
    installer.failed.connect(lambda kind, _detail: failures.append(kind))
    installer.on_signature(signing_key.sign(update.signed_message(data, "0.6.0")))
    installer.on_appimage(data)
    qtbot.waitUntil(lambda: bool(failures), timeout=5000)
    assert f"update 0.6.0 not written: cannot write to {target.parent}" in caplog.text

    caplog.clear()
    cut = UpdateInstaller(_release(), str(target))
    cut.start()
    cut.cancel()
    assert "the update was not installed: " in caplog.text
    assert update_fetch.CANCELLED in caplog.text
