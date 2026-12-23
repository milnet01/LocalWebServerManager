"""The Open link file (LWSM-1587, ADR-0006 § The Open link file).

`conftest.py` points `XDG_RUNTIME_DIR` at a directory each test owns, so every
path here is under it.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from lwsm import openlink

PROJECT = Path("/srv/token-app")


def write_link(text: str, project: Path = PROJECT) -> Path:
    path = openlink.prepare(project)
    assert path is not None
    path.write_text(text, encoding="utf-8")
    return path


def test_a_project_on_a_dead_mount_does_not_hold_its_link(dead_mount) -> None:
    """Open reads the link on the window's own thread. Dies on resolving inline."""
    assert openlink.read_link(Path(dead_mount.path) / "site", 5005) is None
    assert dead_mount.held == []


def test_prepare_makes_a_private_directory_under_the_runtime_dir() -> None:
    path = openlink.prepare(PROJECT)

    assert path is not None and path.is_absolute()
    runtime = Path(os.environ["XDG_RUNTIME_DIR"])
    assert path.parent.parent.parent == runtime / "lwsm"
    for directory in (path.parent, path.parent.parent, path.parent.parent.parent):
        assert stat.S_IMODE(directory.lstat().st_mode) == 0o700
    assert not path.exists(), "the app writes the file, not the manager"


def test_the_same_project_always_gets_the_same_file_and_another_project_not() -> None:
    """A relaunched manager finds an adopted server's file by its project alone."""
    first = openlink.prepare(PROJECT)
    assert openlink.link_dir(PROJECT) == first.parent
    assert openlink.link_dir(Path("/srv/other")) != first.parent


def test_prepare_empties_what_an_earlier_server_left() -> None:
    stale = write_link("http://localhost:8611/?token=old")

    fresh = openlink.prepare(PROJECT)

    assert fresh == stale
    assert not fresh.exists()


def test_no_usable_runtime_dir_means_no_file(monkeypatch) -> None:
    for value in ("", "relative/dir", "/nonexistent/runtime"):
        monkeypatch.setenv("XDG_RUNTIME_DIR", value)
        assert openlink.prepare(PROJECT) is None
        assert openlink.read_link(PROJECT, 8611) is None


def test_a_directory_open_to_others_is_refused(caplog) -> None:
    path = openlink.prepare(PROJECT)
    lwsm_dir = path.parent.parent.parent
    lwsm_dir.chmod(0o755)

    assert openlink.prepare(PROJECT) is None
    assert "open to other users" in caplog.text


def test_discard_removes_the_directory_and_its_contents() -> None:
    path = write_link("http://localhost:8611/?token=x")

    openlink.discard(PROJECT)

    assert not path.parent.exists()
    openlink.discard(PROJECT)  # already gone: no error


def test_read_link_returns_the_first_line() -> None:
    write_link("http://127.0.0.1:8611/login?token=abc\nignored\n")

    assert openlink.read_link(PROJECT, 8611) == "http://127.0.0.1:8611/login?token=abc"


def test_no_file_means_the_plain_url() -> None:
    openlink.prepare(PROJECT)
    assert openlink.read_link(PROJECT, 8611) is None


@pytest.mark.parametrize(
    "link",
    [
        "http://localhost:9999/?token=x",
        "http://evil.example:8611/?token=x",
        "http://localhost:8611@evil.example/",
        "http://user:pw@localhost:8611/",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "http://localhost/?token=x",
        "http://localhost:8611/a b",
        "http://localhost:notaport/",
        "",
    ],
    ids=[
        "other port",
        "remote host",
        "userinfo trick",
        "credentials",
        "file",
        "javascript",
        "no port",
        "space",
        "bad port",
        "empty",
    ],
)
def test_anything_but_a_loopback_link_on_the_rows_port_is_refused(link, caplog) -> None:
    write_link(link + "\n")

    assert openlink.read_link(PROJECT, 8611) is None
    assert "token=x" not in caplog.text, "a refused link must not reach the log"


@pytest.mark.parametrize(
    "link",
    ["https://localhost:8611/", "http://[::1]:8611/?t=1", "http://LOCALHOST:8611/"],
)
def test_every_loopback_form_is_accepted(link) -> None:
    write_link(link)
    assert openlink.read_link(PROJECT, 8611) == link


@pytest.mark.parametrize(
    ("link", "port", "accepted"),
    [
        ("http://localhost/?t=1", 80, True),
        ("https://localhost/?t=1", 443, True),
        ("http://localhost:80/?t=1", 80, True),
        ("https://localhost/?t=1", 80, False),
        ("http://localhost/?t=1", 443, False),
    ],
)
def test_a_link_naming_no_port_means_its_scheme_s_own(link, port, accepted) -> None:
    """LWSM-1640 (review 07.7)."""
    write_link(link)
    assert openlink.read_link(PROJECT, port) == (link if accepted else None)


def test_a_symlink_or_an_oversized_file_is_not_read(tmp_path) -> None:
    path = openlink.prepare(PROJECT)
    target = tmp_path / "elsewhere"
    target.write_text("http://localhost:8611/", encoding="utf-8")
    path.symlink_to(target)
    assert openlink.read_link(PROJECT, 8611) is None

    path.unlink()
    path.write_text("http://localhost:8611/" + "a" * openlink.MAX_LINK_BYTES)
    assert openlink.read_link(PROJECT, 8611) is None


def test_a_fifo_does_not_block_the_read() -> None:
    path = openlink.prepare(PROJECT)
    os.mkfifo(path)
    assert openlink.read_link(PROJECT, 8611) is None


def test_prepare_gives_no_file_when_the_old_directory_could_not_be_removed(
    monkeypatch, caplog
) -> None:
    """LWSM-1602. `discard` logs and swallows its own failure, so `prepare`
    went on to accept the half-removed directory and hand it out, stale link
    and all. A directory that is still there after `discard` means no file.
    """
    write_link("http://localhost:8611/?token=old")

    def refuse(path, *args, **kwargs):
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(openlink.shutil, "rmtree", refuse)

    assert openlink.prepare(PROJECT) is None
    assert "could not remove" in caplog.text


def test_open_does_not_read_a_link_prepare_could_not_clear(monkeypatch) -> None:
    """LWSM-1621. `prepare` refused the directory it could not clear, but
    `read_link` read it all the same, so Open could send the old, spent
    link. It is not read until a later `prepare` or `discard` clears it.

    Dies on reading the stale file."""
    write_link("http://localhost:8611/?token=old")

    def refuse(path, *args, **kwargs):
        raise PermissionError(13, "Permission denied", str(path))

    with monkeypatch.context() as patch:
        patch.setattr(openlink.shutil, "rmtree", refuse)
        assert openlink.prepare(PROJECT) is None

    assert openlink.read_link(PROJECT, 8611) is None
    write_link("http://localhost:8611/?token=new")
    assert openlink.read_link(PROJECT, 8611) == "http://localhost:8611/?token=new"
