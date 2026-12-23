"""LWSM-1589: resolving a path on a dead mount must not hang the caller."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest

from core_translator import in_capitals
from lwsm import boundedpath
from lwsm.message import shown


@pytest.fixture
def hung(monkeypatch):
    """`os.path.realpath` blocks on one path until released, like `lstat` on a
    hard-mounted share whose server is down."""
    release = threading.Event()
    calls: list[str] = []
    real = os.path.realpath

    def blocking(path, *args, **kwargs):
        text = os.fspath(path)
        calls.append(text)
        if text.startswith("/mnt/dead"):
            release.wait(timeout=10)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os.path, "realpath", blocking)
    monkeypatch.setattr(boundedpath, "_stuck", {})
    yield release, calls
    release.set()


def test_a_reachable_path_is_resolved(tmp_path: Path) -> None:
    link = tmp_path / "link"
    link.symlink_to(tmp_path)
    assert boundedpath.resolve(link) == os.path.realpath(tmp_path)


def test_a_path_on_a_dead_mount_gives_up_in_time(hung) -> None:
    """Dies on resolving inline: the call would block until released."""
    started = time.monotonic()
    assert boundedpath.resolve("/mnt/dead/site", seconds=0.1) is None
    assert time.monotonic() - started < 2


def test_a_path_still_stuck_is_not_tried_again(hung) -> None:
    """One stuck thread per path, not one per poll: a mount down for an hour
    would otherwise leave a thread behind every few seconds.

    Dies on starting a new resolve while the last one for the path is stuck."""
    release, calls = hung
    boundedpath.resolve("/mnt/dead/site", seconds=0.1)
    assert boundedpath.resolve("/mnt/dead/site", seconds=0.1) is None
    assert calls == ["/mnt/dead/site"]

    release.set()
    deadline = time.monotonic() + 5
    while boundedpath._stuck["/mnt/dead/site"].is_alive():
        assert time.monotonic() < deadline
        time.sleep(0.01)
    assert boundedpath.resolve("/mnt/dead/site", seconds=1) == "/mnt/dead/site"


# --- LWSM-1638: any question about a path, not only where it leads ----------


def test_what_the_question_raises_comes_through() -> None:
    """A missing file is an answer. Dies on turning every error into a timeout,
    which would read as a dead mount."""

    def missing() -> None:
        raise FileNotFoundError(2, "no such file")

    with pytest.raises(FileNotFoundError):
        boundedpath.ask("/x", missing)


def test_a_dead_folder_costs_its_neighbours_nothing(dead_mount, tmp_path) -> None:
    """One time limit for them all, and only the dead ones go unanswered. Dies
    on asking one after another, each with a limit of its own."""
    dead = [f"{dead_mount.path}/{n}" for n in range(20)]
    paths = [*dead, str(tmp_path)]
    started = time.monotonic()

    found = boundedpath.ask_all({p: lambda p=p: os.path.realpath(p) for p in paths})

    assert found == {str(tmp_path): os.path.realpath(tmp_path)}
    assert time.monotonic() - started < 20 * boundedpath.RESOLVE_SECONDS
    assert dead_mount.held == []


def test_one_caller_cannot_use_up_the_whole_limit(dead_mount) -> None:
    """A profile may name 64 folders. Asked all at once, a dead share left
    `MAX_STUCK` threads, and from then on nobody's question was asked."""
    paths = [f"{dead_mount.path}/{n}" for n in range(boundedpath.MAX_STUCK + 20)]

    found = boundedpath.ask_all({p: lambda p=p: os.path.realpath(p) for p in paths})

    assert found == {}
    assert len(boundedpath._stuck) < boundedpath.MAX_STUCK / 2
    assert boundedpath.ask("another caller", lambda: "answered") == "answered"
    assert dead_mount.held == []


def test_a_group_that_answers_costs_no_time(tmp_path) -> None:
    """The bound is on the waiting, not on how many are asked."""
    paths = [str(tmp_path / str(n)) for n in range(100)]

    found = boundedpath.ask_all({p: lambda p=p: os.path.realpath(p) for p in paths})

    assert list(found) == paths


def test_resolving_several_leaves_out_only_those_with_no_answer(
    dead_mount, tmp_path
) -> None:
    """Dies on letting one bad path end the asking for the others."""
    link = tmp_path / "link"
    link.symlink_to(tmp_path)
    paths = [f"{dead_mount.path}/x", "/a\0b", str(link)]

    assert boundedpath.resolve_all(paths) == {str(link): os.path.realpath(tmp_path)}


# --- LWSM-1478: what the window shows is translated -------------------------


@pytest.mark.gui
def test_a_question_with_no_answer_says_so_in_the_users_language(hung, qapp) -> None:
    with pytest.raises(TimeoutError) as caught:
        boundedpath.ask(
            "/mnt/dead/x", lambda: os.path.realpath("/mnt/dead/x"), seconds=0.1
        )

    assert caught.value.strerror == "did not answer in time"
    with in_capitals():
        assert shown(caught.value.strerror) == "DID NOT ANSWER IN TIME"


def test_a_look_at_files_has_longer_than_a_look_at_a_folder(monkeypatch) -> None:
    """LWSM-1695. It reads and hashes them, which a busy disk makes slow.

    Dies on asking with the folder's limit."""
    monkeypatch.setattr(boundedpath, "RESOLVE_SECONDS", 0.0)
    monkeypatch.setattr(boundedpath, "FILES_SECONDS", 60.0)
    slow = threading.Event()

    answer = boundedpath.ask_files(
        Path("/srv/site"), ("./start.sh",), lambda: slow.wait(0.2) or "read"
    )

    assert answer == "read"
