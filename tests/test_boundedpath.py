"""LWSM-1589: resolving a path on a dead mount must not hang the caller."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest

from lwsm import boundedpath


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
